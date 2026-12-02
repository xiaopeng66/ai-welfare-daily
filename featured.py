"""精选项目：从 store + 正文缓存里筛"值得薅的鸡蛋"，维护 15 天上架周期。

纯规则、离线、**零 token**：额度 / 条件 / 入口 / 有效期全部正则抽取，摘要只从正文或标题里选句
（不改写、不编数字）。状态存 data/featured.jsonl（一行一条 = 整卡快照）——
即使帖子被 300 行 store 窗口挤出去，板上内容也照常显示到"上架 15 天 / 限时到期"为止。

门槛（用户 2026-10-16 口径）：
  · 赠送 / 抽奖：score >= MIN_SCORE(5.0)
  · 免费：必须有入口 + 发放语境 + 说得清"能拿到什么" + (正文>=150 字 或 >=60 字且命中强发放词)
  · 需充值才拿到的不算鸡蛋；"几十家合集"帖里金额属于别家站点，不当卡
产品口径：
  · 时间窗最近 3 天；活动身份用 offer.campaign（v8 正文层专为这个板块加的）
  · 一个活动一张卡（冠军帖）：卡上的额度/条件/摘要/入口都取自同一条帖子
  · 按最新时间排序；限时活动到点自动下架，其余上架 15 天到期下架
  · 同活动后来发了新帖 → 换最新那条当原帖、重新总结，但上架日不重置
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

CST = timezone(timedelta(hours=8))
WINDOW_DAYS = 3
LIFE_DAYS = 15
MAX_ITEMS = 300
STATE_KEYS = ("t", "listed_iso", "listed_sim", "withdrawn", "review_checks", "member_rows")   # 只写状态文件、不进页面


def load_topics(path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def load_cache(cache_dir, ttl_h: float | None = None, now: float | None = None) -> dict:
    """读正文缓存目录；目录不存在 = 空缓存，不是异常。

    ttl_h 仅供实时精选重建排除过期正文；冻结语料默认保留历史文件，便于长期复现。
    2026-10-23 审计 P1-11：缓存目录是 gitignored 的，CI 检出仓库后**必然**没有，
    os.listdir 直接抛 FileNotFoundError → 精选板整块消失（32 张卡）；而失败路径
    又返回 baked_at=0，让 CI 的停更门把自己锁死。这里只修"缺缓存不至于空板"。
    """
    out = {}
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return out
    clock = time.time() if now is None else float(now)
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(cache_dir, name)
        try:
            if ttl_h is not None and clock - os.path.getmtime(path) > ttl_h * 3600:
                continue
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("url"):
            out[d["url"]] = d
    return out


def load_state(path) -> dict:
    try:
        rows = load_topics(path)
    except OSError:
        return {}
    return {e["key"]: e for e in rows if isinstance(e, dict) and e.get("key")}


def save_state(path, board: list[dict]) -> None:
    """整文件原子重写：条目几十条，重写比按行改简单可靠。"""
    path = os.fspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        for item in board:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def update(rows, cache_or_dir, state_path, now: datetime | None = None):
    """跑一轮：返回 (页面用 payload, 统计)。调用方要自己 try/except（主站页面不能被它拖停）。"""
    now = now or datetime.now(CST)
    if isinstance(cache_or_dir, dict):
        cache = cache_or_dir
    else:
        from content import DEFAULT_TTL_H
        cache = load_cache(cache_or_dir, ttl_h=DEFAULT_TTL_H, now=now.timestamp())
    state = load_state(state_path)
    fresh = build_items(rows, cache, now, state)
    board, stats = merge_board(state, fresh, now, PASSED)
    stats["candidates"] = len(PASSED.keys() | REJECT_REASON.keys())
    stats["passed"] = sum(value is True for value in PASSED.values())
    stats["rejected"] = sum(value is False for value in PASSED.values())
    stats["missing"] = sum(reason == "正文缓存缺失" for reason in REJECT_REASON.values())
    stats["errors"] = sum(reason == "解析异常" for reason in REJECT_REASON.values())
    save_state(state_path, board)
    payload = [{k: v for k, v in it.items() if k not in STATE_KEYS} for it in board]
    return payload, stats


_MEMBER_FIELDS = ("id", "url", "title", "source", "tags", "created_at", "fetched_at", "offer")


def _active_card(card, now):
    try:
        listed = card.get("listed_iso") or card.get("listed_sim") or now.date().isoformat()
        deadline = (card.get("f") or {}).get("deadline")
        return ((now.date() - datetime.fromisoformat(listed).date()).days < LIFE_DAYS
                and not (deadline and deadline <= now.timestamp()))
    except (ValueError, TypeError, OverflowError):
        return False


def record_evidence(state_path, withdrawals=None, reviews=(), now=None):
    """fetch→generate 的小型证据交接，复用精选快照；不因窗口缺席撤稿。"""
    now = now or datetime.now(CST)
    state = load_state(state_path)
    changed = False
    review_by_url = {r.get("url"): r for r in reviews if r.get("_review_attempted_at")}
    for card in state.values():
        urls = {card.get("url")} | {m.get("u") for m in card.get("dupsList") or []}
        urls.update((card.get("member_rows") or {}).keys())
        for url, reason in (withdrawals or {}).items():
            if url not in urls:
                continue
            previous = (card.get("withdrawn") or {}).get(url) or {}
            if previous.get("reason") != reason:
                card.setdefault("withdrawn", {})[url] = {"reason": reason, "at": int(now.timestamp())}
                changed = True
        for url in urls & review_by_url.keys():
            row = review_by_url[url]
            checked = {"attempted_at": row["_review_attempted_at"]}
            offer = row.get("offer") or {}
            if offer.get("at") and offer["at"] >= int(row["_review_attempted_at"]):
                checked["checked_at"] = offer["at"]
                card.setdefault("member_rows", {})[url] = {k: row[k] for k in _MEMBER_FIELDS if k in row}
            card.setdefault("review_checks", {})[url] = checked
            if offer.get("deleted"):
                card.setdefault("withdrawn", {}).setdefault(url, {"reason": "404/410", "at": int(now.timestamp())})
            changed = True
    if changed:
        save_state(state_path, list(state.values()))
    return changed


def review_candidates(state, rows, now, cache_fresh=None):
    """复核在架卡片的窗外原帖成员；只回填正文队列，不重新插入 topics。"""
    present = {r.get("url") for r in rows}
    result = {}
    for key, card in state.items():
        if not _active_card(card, now):
            continue
        originals = dict(card.get("member_rows") or {})
        url = card.get("url")
        if url and url not in originals:
            originals[url] = {"id": "review:" + key, "url": url, "title": card.get("title", ""),
                              "source": card.get("source", ""), "tags": list(card.get("tags") or []),
                              "created_at": datetime.fromtimestamp(card["t"], CST).isoformat() if card.get("t") else card.get("listed_iso"),
                              "offer": {"key": key, "campaign": key, "site": card.get("entry", ""), "brand": card.get("brand", "")}}
        for url, original in originals.items():
            if not url or url in present or url in (card.get("withdrawn") or {}):
                continue
            offer = original.get("offer") or {}
            if offer.get("deleted"):
                continue
            check = (card.get("review_checks") or {}).get(url) or {}
            attempted = float(check.get("attempted_at") or 0)
            if now.timestamp() - attempted < 3600 or (cache_fresh and cache_fresh(url)):
                continue
            candidate = {**original, "url": url, "_review_due_at": attempted}
            # cache_fresh 已判定需要复核；旧 offer.at 不能再次把这条证据挡回去。
            candidate["offer"] = {**offer, "at": 0}
            result.setdefault(url, candidate)
    return sorted(result.values(), key=lambda r: (r["_review_due_at"], r.get("url", "")))


# 常量只在这里定义一次（2026-10-24 体检）：WINDOW_DAYS / LIFE_DAYS / MAX_ITEMS
# 原来在文件里出现了两遍，后一份静默覆盖前一份 —— 与当年「双份 build_items」事故
# 同一形态（改上面那份不生效）。REPO / OUT / STATE 三个旧草稿路径只有定义没有使用，
# 一并删掉。tests/test_featured.py 加了「常量不得重复定义」的断言防止回潮。
MIN_SCORE = 5.0            # 赠送/抽奖类门槛（用户 2026-10-16：调高一点）
CNY_PER_USD = 7.0
MIN_AMOUNT_USD = 10.0     # 币种额度下限（用户口径：限制10$）；token 类不折算、不受此限

CARRIER_HOSTS = (
    "t.co", "bit.ly", "github.com", "gitlab.com", "gitee.com", "pan.baidu.com", "lanzou", "drive.google",
    "docs.google", "apps.apple.com", "play.google.com", "x.com", "twitter.com", "bilibili.com",
    "nodeseek.com", "v2ex.com", "hostloc.com", "linux.do", "linux.sb", "baipiao.org", "t.me", "telegram",
    "qq.com", "weixin", "youtube.com", "esimplus.me", "cdk.linux.do",
    "nodeloc.com", "nextbuf.com", "w2solo.com", "v2ex.co",
)

# 活动别名表：与 content.py 的 CAMPAIGN_ALIASES 对齐（一个活动多个入口，卡片按活动聚合）
CAMPAIGN_ALIASES = {
    "muse": ("muse.ai", "t.me/satudigitalbot"),
    # 与 content.py 的 CAMPAIGN_ALIASES 保持一致（2026-10-24 加；两份表漂移过一次，
    # tests/test_featured.py 有同步断言盯着）。
    "zcode": (),
    "hyxapi": ("hyxware.com",),
    # 2026-11-05 用户点名：HyAPI 系列（无外链、标题即活动名）；与 content.py 同步。
    "hyapi": (),
}


def host_of(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url or "")
    return (m.group(1) if m else "").lower()


def when(r: dict) -> datetime | None:
    for k in ("created_at", "fetched_at"):
        v = r.get(k)
        if v:
            try:
                return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(CST)
            except ValueError:
                pass
    return None


# ---------------------------------------------------------------- 额度（只在送礼语境里算数）
GIFT_WORD = re.compile(r"送|赠|领|得|返|注册|试用|免费|白嫖|名额|先到|最高|合计|到手|补贴|福利|限时|回复后可见|兑换码|兑换|换|口令|号池|key|丢|蹬|放出|白送|无偿|鸡蛋|补偿")
# token 量纲族：每项先换成真实 token 数，评分再换算为亿，显示统一为 B/M/K。
# B/M/K 裸写（无 token 后缀）靠发放语境窗口防误伤（"送5M"=5M token，圈子默认写法）；
# "5km""10MB" 这类由字母边界 (?![a-zA-Z]) 排除。
AMOUNT_PATTERNS = (
    (re.compile(r"\$\s?(\d+(?:\.\d+)?)"), "usd", None),
    (re.compile(r"(\d+(?:\.\d+)?)\s*\$"), "usd", None),
    (re.compile(r"[￥¥]\s?(\d+(?:\.\d+)?)"), "cny", None),
    (re.compile(r"(\d+(?:\.\d+)?)\s*[￥¥]"), "cny", None),        # 2$ / 2￥（数字在前，实测常写）
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:刀|美刀|美元|usd)", re.I), "usd", None),
    (re.compile(r"(\d+(?:\.\d+)?)\s*元"), "cny", None),
    (re.compile(r"(\d+(?:\.\d+)?)\s*亿"), "token", 1e8),                              # N亿
    (re.compile(r"(\d+(?:\.\d+)?)\s*[bB](?![a-zA-Z])"), "token", 1e9),                # NB
    (re.compile(r"(\d+(?:\.\d+)?)\s*[mM](?![a-zA-Z])"), "token", 1e6),                # NM
    (re.compile(r"(\d+(?:\.\d+)?)\s*[kK](?![a-zA-Z])"), "token", 1e3),              # NK（千，不是万）
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:万|w|W)\s*(?:token|词元|额度)"), "token", 1e4),     # N万token
)
LINE_SPLIT = re.compile(r"[\n\r]+|(?<=[。！!？?;；])\s*")
# 上限词：只看数字**前面**的窗口——「最高可🉐300亿」的 300亿 是上限；
# 「30亿token，最高可🉐300亿」里的最高管的是后面的 300亿，不关 30亿 的事。
# 数字后面的「封顶/为止」另算（也封这一个数字）。
CAP_HINT = re.compile(r"最高|至多|可🉐|上限|不超过|最大")
CAP_AFTER = re.compile(r"封顶|为止")
# token 语境词：token 候选（B/M/K/亿/万）的窗口凭它自证是"额度"而非别处的数字
TOKEN_CTX = re.compile(r"token|词元|算力|模型|额度|积分|api|key|接口", re.I)
# 价格/门槛语境：数字附近出现这些词说明它是售价或消费门槛，不是发放额度
PRICE_CTX = re.compile(r"起|折|倍率|门槛|满|消费|付款|付费|购买|套餐|会员|订阅|价格|售价|原价|月费|年费|续费")


def _band_usd(v: float) -> float:
    for cut, score in ((200, 6), (100, 5), (50, 4.5), (20, 4), (10, 3), (5, 2), (2, 1)):
        if v >= cut:
            return float(score)
    return 0.0


def _display_amount(raw: str) -> str:
    """金额显示统一为 数字+单位符号（用户 2026-10-17 口径）：刀/美元/美刀 → $，元 → ￥，挤掉空格。"""
    s = re.sub(r"\s+", "", raw)
    return s.replace("美元", "$").replace("美刀", "$").replace("刀", "$").replace("元", "￥").replace("¥", "￥")


def _near(pattern, window: str, anchor: int):
    """窗口内 pattern 各命中点离 anchor 的最短距离；无命中返回 None。"""
    hits = [mm.start() for mm in pattern.finditer(window)]
    return min((abs(h - anchor) for h in hits), default=None)


def _display_token(tokens: float) -> str:
    """真实 token 数统一显示：十亿 B、百万 M、千 K；不足一千不缩写。"""
    for factor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if tokens >= factor:
            return f"{tokens / factor:g}{suffix}"
    return f"{tokens:g}"


# 保留原始span/语境供种类判断，不能拿显示换算后的5B回正文寻找50亿。
class _AmountCandidate(NamedTuple):
    score: float
    display: str
    unit: str
    usd: float | None
    value: float
    start: int
    end: int
    window: str
    capped: bool
    pooled: bool
    referral: bool
    historical: bool
    individual: bool


_CLAUSE_BREAK = re.compile(r"[\n\r，,。！？!?；;]")
_POOL_HINT = re.compile(r"总价值|总奖池|总池|奖池|总额|总计|共计|合计|总投放|累计投放|共(?:赠?送|发放)")
_PERSON_HINT = re.compile(r"每(?:人|位|份|个(?:人|账号|账户)?)|单(?:人|份|个账号)|一人")
_LOTTERY = re.compile(r"抽奖|开奖|抽码|抽\s*[\d一二三四五六七八九十百两]+\s*(?:个|名|位|人|份)")
_HISTORY = re.compile(r"上次|上期|往期|此前|之前|曾经|过去|历史|回顾|已(?:经)?(?:结束|开奖)")
_CURRENT = re.compile(r"现在|本次|本期|目前|当前|今天")


def _select_amount(text: str) -> _AmountCandidate | None:
    """确定值 > 拉新值 > 上限/总池；单人/单份优先，分数和显示取同一候选。"""
    t = CLEAN_URL.sub(" ", text or "")
    candidates = []
    for pat, unit, yi in AMOUNT_PATTERNS:
        for m in pat.finditer(t):
            w_start = max(0, m.start() - 10)
            window = t[w_start:m.end() + 10]
            anchor = m.start() - w_start
            # 额度词可跨行；价格/消费门槛仍由离数字更近的语境否决。
            gift_d = _near(GIFT_WORD, window, anchor)
            if not (gift_d is not None or (unit == "token" and TOKEN_CTX.search(window))):
                continue
            price_d = _near(PRICE_CTX, window, anchor)
            if price_d is not None and (gift_d is None or price_d < gift_d):
                continue
            before = t[max(0, m.start() - 32):m.start()]
            prefix = _CLAUSE_BREAK.split(before)[-1]
            suffix = _CLAUSE_BREAK.split(t[m.end():m.end() + 16])[0]
            person_at = max((hit.start() for hit in _PERSON_HINT.finditer(prefix)), default=-1)
            pool_at = max((hit.start() for hit in _POOL_HINT.finditer(prefix)), default=-1)
            individual = person_at >= 0 and person_at > pool_at
            pooled = pool_at >= 0 and not individual
            capped = bool(CAP_HINT.search(prefix[-16:]) or CAP_AFTER.search(suffix[:6]))
            referral = bool(re.search(r"拉新|拉人|邀请好友", prefix[-12:]))
            # 历史段落止于明确的当前活动提示，不把过去抽奖当成现在的注册送。
            history_context = _CURRENT.split(prefix)[-1]
            historical = bool(_HISTORY.search(history_context) or _HISTORY.search(suffix))
            v = float(m.group(1))
            value = v * (yi or 1)
            usd = None
            if unit == "usd":
                score, usd = _band_usd(v), v
            elif unit == "cny":
                usd = v / CNY_PER_USD
                score = _band_usd(usd)
            else:
                v_yi = value / 1e8
                score = _band_usd(v_yi / 10.0) if v_yi >= 10 else (1.5 if v_yi >= 3 else 1.0)
            display = _display_token(value) if unit == "token" else _display_amount(m.group(0).strip())
            if pooled:
                display = "总池 " + display
            elif capped:
                display = "最高 " + display
            # 种类语境不越过标题换行或完整句号；额度自证仍可跨行。
            kind_before = re.split(r"[\n\r。；;！？!?]", t[w_start:m.start()])[-1]
            kind_after = re.split(r"[\n\r。；;！？!?]", t[m.end():m.end() + 10])[0]
            kind_window = kind_before + m.group(0) + kind_after
            candidates.append(_AmountCandidate(score, display, unit, usd, value, m.start(), m.end(),
                                               kind_window, capped, pooled, referral, historical, individual))
    if not candidates:
        return None
    # 只写了过去活动的数额也不能冒充当前额度。
    candidates = [c for c in candidates if not c.historical]
    if not candidates:
        return None
    return max(candidates, key=lambda c: (0 if (c.capped or c.pooled) else 1 if c.referral else 2,
                                          c.individual, c.score, -c.start))


def amount_of(text: str) -> tuple[float, str, str, float | None]:
    """(所选额度分, 展示文本, 单位, 折算美元值)，保留四元组公共接口。"""
    pick = _select_amount(text)
    return (pick.score, pick.display, pick.unit, pick.usd) if pick else (0.0, "", "", None)


# ---------------------------------------------------------------- 条件（否定前缀 + 剥 URL）
CLEAN_URL = re.compile(r"https?://\S+")
NEG = re.compile(r"(?:不用|无需|不需要|不必|免|无需再|不须)")
STEPS = (
    ("需首充", re.compile(r"首充|充值后|充值才|充值解锁|需要充值|需充值|充值满|累计充值|充值达标|购买套餐|付费解锁|付费才能|开通会员|先充")),
    ("需运气", re.compile(_LOTTERY.pattern + r"|随机|拼手气|概率|大奖|中奖")),
    ("需邀请码", re.compile(r"邀请码|邀请链接|invite")),
    ("需回复", re.compile(r"回帖|回复.{0,2}可见|评论|盖楼")),
    ("需拉人", re.compile(r"拉新|拉人|邀请好友|推广给")),
    ("需签到", re.compile(r"签到|每日打卡")),
    ("需手机号", re.compile(r"手机号")),
    ("需邮箱", re.compile(r"邮箱")),
    ("需绑TG", re.compile(r"绑定\s*(?:telegram|tg)|telegram\s*绑定")),
    ("需外网", re.compile(r"需要魔法|科学上网|需开梯子|开🪜")),
    ("限量", re.compile(r"限量|名额有限|先到先得|仅限")),
    ("限时", re.compile(r"限时|限\s?\d+\s?(?:个)?小时")),
)


def steps_of(text: str) -> tuple[list[str], bool]:
    """命中 + 否定过滤：只有"命中点前 4 字内没有否定词"才算一条门槛。

    为什么不能在整段上预剥否定词：`免` 本身是否定词缀，预剥会把「**免费**」吃成「费」，
    于是免费福利全被判成"没有免费证据"（v3 实测：bolt.new / llm.pm 因此被漏掉）。
    """
    t = CLEAN_URL.sub(" ", text or "")
    tags = []
    for label, pat in STEPS:
        for m in pat.finditer(t):
            prefix = t[max(0, m.start() - 4):m.start()]
            if not re.search(NEG.pattern + r"\s*$", prefix):
                tags.append(label)
                break
    free = bool(re.search(r"免费|白嫖|零门槛|注册即送|注册送|注册得|0元|免费试用", t))
    return tags, free


def deadline_of(text: str, posted: datetime) -> tuple[str, float | None]:
    """确定的截止时间才倒计时；无效日期/歧义写法返回未知，不拖停其它卡。"""
    t = CLEAN_URL.sub(" ", text or "")
    default_label = "开奖" if "开奖" in t else "截止" if re.search(r"截止|结束", t) else ""

    def clock(hour, minute, period=""):
        hh, mm = int(hour), int(minute)
        if not 0 <= hh <= 24 or not 0 <= mm <= 59 or (hh == 24 and (mm or period)):
            raise ValueError("invalid clock")
        if period:
            if "上午" in period and hh == 12:
                hh = 0
            elif ("下午" in period or "晚上" in period) and 1 <= hh < 12:
                hh += 12
        return hh, mm

    try:
        for pattern, unit in (
            (r"限时[^\d]{0,12}?(\d+)\s*(?:个)?\s*小时", "hours"),
            (r"限时[^\d]{0,12}?(\d+)\s*天", "days"),
            (r"(\d+)\s*(?:个)?\s*小时[^\d]{0,4}?(?:内有效|内领取|内截止)", "hours"),
            (r"(\d+)\s*(?:个)?\s*天[^\d]{0,4}?(?:内有效|内截止|后截止)", "days"),
        ):
            m = re.search(pattern, t)
            if m:
                return "领取截止", (posted + timedelta(**{unit: int(m.group(1))})).timestamp()

        date_expr = (r"(?<!\d)(?:(?P<year>\d{4})\s*年\s*)?"
                     r"(?P<month>\d{1,2})\s*月\s*(?P<dom>\d{1,2})\s*日\s*"
                     r"(?:[（(][^）)]{0,10}[）)]\s*)?"
                     r"(?P<period>[上下]午\s*|晚上\s*)?"
                     r"(?:(?P<hour>\d{1,2})\s*[:：]\s*(?P<minute>\d{2})(?!\d))?")
        patterns = (r"(?P<kind>开奖|截止|结束)[^，,。\n]{0,20}?" + date_expr,
                    date_expr + r"\s*(?:前)?\s*(?P<kind>开奖|截止|结束)")
        dates = []
        for clause in LINE_SPLIT.split(t):
            for pattern in patterns:
                for m in re.finditer(pattern, clause):
                    month, dom = int(m.group("month")), int(m.group("dom"))
                    year = int(m.group("year")) if m.group("year") else posted.year
                    # 仅明确的12月→1月写法跨年；过去的月日不能自动续期一年。
                    if not m.group("year") and posted.month == 12 and month == 1:
                        year += 1
                    hh, mm = clock(m.group("hour"), m.group("minute"), m.group("period") or "") if m.group("hour") else (23, 59)
                    label = "开奖" if m.group("kind") == "开奖" else "截止"
                    stamp = (datetime(year, month, dom, tzinfo=CST) + timedelta(hours=hh, minutes=mm)).timestamp()
                    dates.append((clause, (label, stamp)))
        if dates:
            choices = {date for _, date in dates}
            if len(choices) > 1:
                # 同帖可列多场活动。只在所选额度与日期同句且唯一时采信，不能用首个日期误剪板。
                amount = _select_amount(t)
                choices = {date for clause, date in dates if amount and any(
                    float(m.group(1)) * (scale or 1) == amount.value
                    for pattern, unit, scale in AMOUNT_PATTERNS if unit == amount.unit
                    for m in pattern.finditer(clause)
                )}
            return next(iter(choices)) if len(choices) == 1 else (default_label, None)

        relative = (r"(?P<day>今|明)天\s*(?P<period>[上下]午\s*|晚上\s*)?"
                    r"(?P<hour>\d{1,2})\s*[:：]\s*(?P<minute>\d{2})(?!\d)")
        for pattern in (relative + r"\s*(?:前)?\s*(?P<kind>开奖|截止|结束)",
                        r"(?P<kind>开奖|截止|结束)[^。\n]{0,20}?" + relative):
            m = re.search(pattern, t)
            if m:
                period = m.group("period") or ""
                hh, mm = clock(m.group("hour"), m.group("minute"), period)
                offset = int(m.group("day") == "明")
                if "晚上" in period and int(m.group("hour")) == 0:
                    offset += 1
                day = posted.date() + timedelta(days=offset)
                label = "开奖" if m.group("kind") == "开奖" else "截止"
                return label, (datetime(day.year, day.month, day.day, tzinfo=CST) + timedelta(hours=hh, minutes=mm)).timestamp()

        m = re.search(r"截止[^\d]{0,10}?(\d{1,2})\s*(?:号|日)", t)
        if m:
            dom, year, month = int(m.group(1)), posted.year, posted.month
            return "截止", datetime(year, month, dom, 23, 59, tzinfo=CST).timestamp()
    except (ValueError, OverflowError, OSError):
        return default_label, None
    return ("开奖", None) if default_label else ("", None)


def expiry_of(text: str) -> str:
    t = CLEAN_URL.sub(" ", text or "")
    m = re.search(r"限时\s*(\d+)\s*(?:个)?小时", t)
    if m:
        return f"限时 {m.group(1)} 小时"
    m = re.search(r"(?:有效期|时长|可用|限)\s*(\d+)\s*天", t)
    if m:
        return f"有效期 {m.group(1)} 天"
    if re.search(r"限时开放|限时", t):
        return "限时"
    if re.search(r"免费试用", t):
        return "免费试用"
    if re.search(r"每周", t):
        return "每周活动"
    if re.search(r"每日|每天", t):
        return "每日可领"
    return ""


KEY_HINT = re.compile(r"送|赠|免费|额度|刀|亿|token|注册|邀请|有效期|天|次|抽|每天|每周|首充|领"
                     r"|free|credit|trial|giveaway", re.I)   # 英文福利词：中英混排帖的描述行也要能参与排名


def clean_lines(body: str) -> list[str]:
    text = CLEAN_URL.sub(" ", body or "").replace("\u200b", " ")
    out = []
    for p in LINE_SPLIT.split(text):
        p = re.sub(r"\s+", " ", p).strip(" ·|-—…。")
        if len(p) >= 6 and re.search(r"[\u4e00-\u9fffA-Za-z]", p):
            out.append(p)
    return out


DOMAIN_RE = re.compile(r"[a-z0-9-]+\.(?:com|cn|net|ai|io|eu|cc|top|xyz|vip|org|me|dev|pro|surf|tech)", re.I)
BENEFIT_EN = re.compile(r"\b(?:free|token|credit|trial|giveaway|bonus)\b", re.I)


def _bare_domain(line: str) -> bool:
    """整行就是个裸域名（或域名+时间戳之类），没有信息量，不该当摘要。"""
    stripped = (line or "").strip().strip("·|-—…。:：")
    return bool(stripped) and len(stripped) < 24 and bool(DOMAIN_RE.fullmatch(stripped))


def _foreign_host(line: str, entry: str) -> bool:
    """这一行提到了别家域名吗（与卡片入口不同的站点）。

    两个不算"别家"的情况：邮箱地址（undyingapi@gmail.com 里的域名）、
    同品牌不同后缀（logicc.ai 与 logicc.com 是同一家）。
    """
    text = re.sub(r"[\w.+-]+@[\w.-]+", " ", line or "")
    entry_host = (entry or "").split("/")[0].lower()
    entry_label = entry_host.split(".")[0]
    for host in DOMAIN_RE.findall(text):
        host = host.lower()
        if not entry_host:
            return True
        if entry_host not in host and host not in entry_host and host.split(".")[0] != entry_label:
            return True
    return False


CONCRETE_RE = re.compile(r"claude|gpt|gemini|grok|deepseek|glm|qwen|kimi|llama|opus|sonnet|haiku"
                         r"|token|词元|额度|次数|分组|倍率|签到|试用|积分|兑换"
                         r"|图像|视频|生图|画图|模型|接口|api|key|号池|每日|每周", re.I)


def relevant_len(body: str) -> int:
    """与主题相关的正文字数：只统计含中文、≥10 字、且命中福利/模型词表的行。

    免费门槛的"内容丰富"原本看全文字数——omnirush 实测：一整段个人简历把字数堆过线，
    正文真正说福利的就两行。灌水行不含任何模型/额度词，这里直接不计。
    """
    total = 0
    for ln in clean_lines(body):
        if len(ln) < 10 or not re.search(r"[\u4e00-\u9fff]", ln):
            continue
        if KEY_HINT.search(ln) or CONCRETE_RE.search(ln):
            total += len(ln)
    return total


def summarize(body: str, title: str, entry: str = "") -> tuple[list[str], str]:
    lines = clean_lines(body)
    if not lines:
        return ([title.strip()] if title else []), "title"
    # 提到别家域名的行降权：宁可换一句，也别让摘要里的站跟卡片标题对不上
    lines = [ln for ln in lines if not _bare_domain(ln)]
    # 摘要行必须"说得出好处"：中文行要命中发放词/关键词提示，英文行要含福利词。
    # 挡两类实测噪音（t.me/Tkmb678）：门槛句「可能需要0.1刀的验证」（条件已在 reqs 里展示，
    # 且它比描述行短、零命中时按长度排会抢到第一行）和页头残留「Pricing | PayPerQ」。
    # 过滤后一行不剩 → 回退标题（原有行为），不会开天窗。
    lines = [ln for ln in lines
             if (re.search(r"[\u4e00-\u9fff]", ln) and (GIFT_WORD.search(ln) or KEY_HINT.search(ln)))
             or BENEFIT_EN.search(ln)]
    if not lines:
        return ([title.strip()] if title else []), "title"
    ranked = sorted(range(len(lines)),
                    key=lambda i: (-len(KEY_HINT.findall(lines[i])) - (3 if _foreign_host(lines[i], entry) else 0),
                                   len(lines[i])))
    out, total = [], 0
    for i in sorted(ranked[:2]):
        s = lines[i]
        if total + len(s) > 150 and out:
            break
        out.append(s)
        total += len(s)
    return out[:2], "body"


# ---------------------------------------------------------------- 选品（冠军帖）
def _champion_rank(m: dict, cache: dict) -> tuple:
    """同活动择优，避免额度更大的合集或付费帖挤掉可领取的福利。"""
    record = cache[m["url"]]
    body = record["body"]
    text = f"{m.get('title','')}\n{body}"
    score, _, _, _ = amount_of(text)
    tags, _free = steps_of(text)
    links = record.get("meta", {}).get("links") or []
    aggregator = len(links) >= 12 or body.count("http") >= 6
    gift = bool(GIFT_WORD.search(CLEAN_URL.sub(" ", text)))
    return (not aggregator, "需首充" not in tags, gift, score,
            (when(m) or datetime.min.replace(tzinfo=CST)).timestamp(), len(body))


def norm_link(u: str) -> str:
    """把链接化成 host+path（小写、去尾斜杠），用于和活动身份比对。"""
    m = re.match(r"https?://([^?#]+)", u or "")
    return (m.group(1) if m else "").lower().rstrip("/")


def pick_entry(key: str, site: str, links: list[str]) -> str:
    """入口必须和卡片标题（活动身份）对得上 —— 对不上就不显示，不拿无关域名凑数。

    身份候选 = 活动别名表的成员 → offer.site → 活动 key（含 t.me/xxx 这种）。
    匹配顺序：链接的 host+path 命中候选 → 候选本身看起来是站点（含点）就直接用。
    """
    cands = list(CAMPAIGN_ALIASES.get(key, ())) + [c for c in (site, key) if c]
    norm = [norm_link("https://" + c) if not c.startswith("http") else norm_link(c) for c in cands]
    hosts = [norm_link(u) for u in links]
    for c, want in zip(cands, norm):
        for h in hosts:
            if h and want and (h == want or h.startswith(want + "/") or h.endswith("." + want.split("/")[0])):
                return c                     # 回身份本身（=卡片标题那份写法），保证标题与入口对得上
    for c in cands:                      # 没有可核对的链接时，用身份本身（只认"像域名"的）
        if "." in c.split("/")[0]:
            return c
    return ""


PASSED: dict[str, bool] = {}      # 本轮里每个活动键是否过门槛（供旧条目重判用）
REJECT_REASON: dict[str, str] = {}   # 每个被拒键的原因（健康度日报用，P3）


def _build_card(key, members, champ, cache, now, old):
    """所有展示字段取自同一条已过门槛、仍有效的帖子。"""
    record = cache[champ["url"]]
    body = record["body"]
    links = record.get("meta", {}).get("links") or []
    if len(links) >= 12 or body.count("http") >= 6:
        return None, "合集帖"
    text = f"{champ.get('title','')}\n{body}"
    selected = _select_amount(text)
    score, amount, unit, amount_usd = ((selected.score, selected.display, selected.unit, selected.usd)
                                      if selected else (0.0, "", "", None))
    tags, free = steps_of(text)
    expiry = expiry_of(text)
    entry_pre = pick_entry(key, (champ.get("offer") or {}).get("site") or "", links)
    lines, src = summarize(body, champ.get("title", ""), entry_pre)
    cd_label, cd_deadline = deadline_of(text, when(champ) or now)
    entry = entry_pre
    gift_evidence = bool(GIFT_WORD.search(CLEAN_URL.sub(" ", text)))
    # 免费类的专门门槛（用户：尤其免费福利要仔细甄别）：说得清"能拿到什么"才算
    # "具体可得"词表：模型名 + 图像/视频/生图 + 额度/次数/接口 这类能核对的实物
    concrete = bool(CONCRETE_RE.search(text))
    strong_free = bool(re.search(r"免费试用|限时免费|白嫖|0\s*倍率|0倍率|免费使用|免费领|注册即送|无需付费", text))
    valid = relevant_len(body)          # 所有种类都进 ev 快照（复核要用），不只免费类
    hard = "需首充" in tags
    lucky = "需运气" in tags
    paid_verify = bool(re.search(r"[\d.]{1,6}\s*(?:刀|美元|美刀|\$|￥|元)\s*的?\s*(?:验证|押金|保证金|激活)",
                                 text))
    if hard:
        return None, "需首充"
    if not gift_evidence:                          # 正文/标题里没有任何发放语境 → 广告或倍率表
        return None, "无发放语境"
    if not amount and not free:                    # 连"免费"都没写、又没数字 → 站点推广，不当鸡蛋
        return None, "无额度无免费"
    if paid_verify and not amount:                 # 先掏钱验证才给用的"免费"不是鸡蛋
        return None, "付费验证"
    if amount_usd is not None and amount_usd < MIN_AMOUNT_USD:
        return None, "额度不足$10"

    title_lot = bool(_LOTTERY.search(str(champ.get("title") or "")))
    # 直接沿用所选额度的原始span窗口；显示换算、币种替换不再丢失上下文。
    amt_win = selected.window if selected else ""
    has_grant = bool(re.search(r"赠|送|领|注册|体验|试用|免费|解锁", amt_win))
    # 奖品表没有紧贴发放词时仍保守按抽奖；当前注册送不被历史抽奖带偏。
    kind = ("lottery" if (amount and (_LOTTERY.search(amt_win) or (lucky and not has_grant)))
            else "gift" if amount
            else "lottery" if (cd_label == "开奖" or title_lot)
            else "free")
    # 明确抽奖机制且没有充值门槛，视为免费参与；不能要求原帖再写一次“免费”。
    non_paid_lottery = kind == "lottery" and not hard
    ease = 2.0 if ((free or non_paid_lottery) and not hard) else (1.0 if not hard else -3.0)
    ease -= 0.5 * len([t for t in tags if t in ("需回复", "需邀请码", "需拉人", "需签到", "需外网", "限量")])
    ease -= 0.5 * len([t for t in tags if t in ("需邮箱", "需手机号", "需绑TG")])
    if lucky and kind == "lottery":
        # 免费参与的抽奖只轻打；需要先充值/消费才抽的重罚（原来看齐 -1.5 误伤了免费抽奖）
        ease -= 1.5 if hard else 0.5
    ease = max(-4.0, ease)
    evidence = (1.0 if len(body) >= 200 else 0.0) + (1.0 if len(body) >= 600 else 0.0) + (1.0 if entry else 0.0)
    if len(body) < 40:
        evidence -= 2.0
    if len(links) > 10:                             # 汇总帖（几十个站点的 aff 列表）
        evidence -= 2.5
    recency = 0.5 if (when(champ) or now) >= now - timedelta(days=1) else 0.0
    total = score + ease + evidence + recency
    if kind == "free":
        # 免费类：必须有入口、有发放语境，且"具体可得"（正文≥150 字，或 ≥60 字 + 强发放词）
        rich = valid >= 150 or (valid >= 60 and strong_free)
        if not (entry and gift_evidence and concrete and rich):
            return None, "免费门槛"
    elif total < MIN_SCORE:
        return None, "总分不足"
    champ_time = when(champ) or now
    listed = old.get("listed_iso") or old.get("listed_sim")
    life_start = datetime.fromisoformat(listed).date() if listed else champ_time.date()
    left = LIFE_DAYS - (now.date() - life_start).days
    if left <= 0:
        return None, "15天到期"
    if cd_deadline and cd_deadline <= now.timestamp():
        return None, "限时已过"
    item = {
        "key": key,
        "brand": (champ.get("offer") or {}).get("brand") or "",
        "amount": ("抽奖 " + amount if kind == "lottery" else amount)
                   or ("抽奖" if kind == "lottery" else
                       "限时免费" if "限时" in expiry else "免费试用" if "试用" in expiry else "免费福利"),
        "kind": kind,
        "unit": unit,
        "score": round(total, 1),
        "level": ("需充值" if hard else "需运气" if (kind == "lottery" and lucky) else
                  "零门槛" if (free and not [t for t in tags if t in ("需回复", "需邀请码", "需签到", "需拉人", "需手机号", "需绑TG", "需外网")])
                  else "低门槛"),
        "level_class": ("hard" if hard else "luck" if (kind == "lottery" and lucky) else
                        "free" if (free and not [t for t in tags if t in ("需回复", "需邀请码", "需签到", "需拉人", "需手机号", "需绑TG", "需外网")])
                        else "mid"),
        "reqs": " · ".join(tags[:4]),
        "expiry": expiry,
        "cd_label": cd_label,
        "deadline": cd_deadline,
        "lines": lines,
        "summary_src": src,
        "entry": entry,
        "url": champ.get("url", ""),
        "title": champ.get("title", ""),
        "source": champ.get("source", ""),
        "tags": list(champ.get("tags") or []),
        "when": champ_time.strftime("%m-%d %H:%M"),
        "t": champ_time.timestamp(),
        "n": len(members),
        "on": now.strftime("%m-%d"),            # 上架日 = 进板当天（跟 listed_iso 同一口径）
        "left": LIFE_DAYS,
        "listed_iso": now.date().isoformat(),   # 上架日 = 进板当天（用户口径：上架 15 天）
        "listed_sim": champ_time.date().isoformat(),   # 草稿里按"帖子当天就上架"模拟，正式形态用 listed_iso
        "dups": len(members),
        "dupwhy": "offer",
        "dupkey": "F:" + key,
        "dupsList": [
            {"t": m.get("title", ""), "u": m.get("url", ""), "at": m.get("created_at") or m.get("fetched_at") or ""}
            for m in members
        ],
    }
    # 整卡快照（页面直接用这份渲染；状态文件里也存它 —— 这样 store 把帖子挤出去也不影响显示）
    item["f"] = {
        "name": key, "brand": item["brand"], "amount": item["amount"], "level": item["level"],
        "level_class": item["level_class"], "reqs": item["reqs"], "expiry": item["expiry"],
        "lines": item["lines"], "entry": item["entry"], "when": item["when"], "on": item["on"],
        "cd_label": item["cd_label"], "deadline": item["deadline"], "kind": item["kind"],
        "amt_pre": "抽奖" if str(item["amount"]).startswith("抽奖 ") else "",
        "amt_main": str(item["amount"])[3:] if str(item["amount"]).startswith("抽奖 ") else item["amount"],
        "left": item["left"], "n": item["n"], "src": item["summary_src"],
        # 证据快照：帖子出了 3 天窗口后，靠它复核（否则只能干等到 15 天）
        "ev": {"body": len(body), "valid": valid, "concrete": concrete,
               "strong_free": strong_free, "entry": entry},
    }
    item["member_rows"] = {m["url"]: {k: m[k] for k in _MEMBER_FIELDS if k in m} for m in members}
    for field in ("withdrawn", "review_checks"):
        if old.get(field):
            item[field] = old[field]
    item["f"]["listed_iso"] = item["listed_iso"]
    return item, ""


def build_items(rows: list[dict], cache: dict, now: datetime,
                state: dict | None = None) -> list[dict]:
    PASSED.clear()
    REJECT_REASON.clear()
    cut = now - timedelta(days=WINDOW_DAYS)
    groups: dict[str, list[dict]] = {}
    by_url = {r.get("url"): r for r in rows}
    active = {key: card for key, card in (state or {}).items() if _active_card(card, now)}
    originals_in_board = {card.get("url") for card in active.values()}
    withdrawn = {r.get("url") for r in rows if (r.get("offer") or {}).get("deleted")}
    for old in (state or {}).values():
        withdrawn.update((old.get("withdrawn") or {}).keys())
    unavailable = {}

    def has_body(url):
        return bool((cache.get(url) or {}).get("body"))

    for r in rows:
        t = when(r)
        url = r.get("url")
        if not t or t < cut or url in withdrawn:
            continue
        offer = r.get("offer") or {}
        if url in originals_in_board and offer.get("provisional"):
            continue                             # 临时身份不能把在架原帖拆到另一组
        key = offer.get("campaign") or offer.get("key")
        if key:
            groups.setdefault(key, []).append(r)
    for key, old in active.items():
        groups.setdefault(key, [])
        pinned = old.get("url")
        if pinned in withdrawn:
            unavailable[key] = "原帖已撤稿"
        originals = dict(old.get("member_rows") or {})
        for member in old.get("dupsList") or []:
            url = member.get("u")
            if url != pinned and url in by_url:
                originals.setdefault(url, by_url[url])
        if pinned not in originals:
            stamp = datetime.fromtimestamp(old["t"], CST).isoformat() if old.get("t") else old.get("listed_iso")
            originals[pinned] = {"url": pinned, "title": old.get("title", ""),
                "created_at": stamp, "source": old.get("source", ""), "tags": list(old.get("tags") or []),
                "offer": {"campaign": key, "key": key, "site": old.get("entry", ""), "brand": old.get("brand", "")}}
        for url, saved in originals.items():
            if not url or url in withdrawn:
                continue
            original = by_url.get(url) or saved
            if (original.get("offer") or {}).get("provisional"):
                original = saved
            offer = original.get("offer") or {}
            identity = offer.get("campaign") or offer.get("key")
            if offer.get("deleted"):
                if url == pinned:
                    unavailable[key] = "原帖已撤稿"
                continue
            if identity and identity != key:
                if url == pinned and not offer.get("provisional") and has_body(url):
                    unavailable[key] = "原帖活动身份已变"
                continue
            if not any(r.get("url") == url for r in groups[key]):
                groups[key].append(original)

    items = []
    for key, members in groups.items():
        members.sort(key=lambda r: when(r) or now, reverse=True)
        old = active.get(key, {})
        pinned = old.get("url")
        ranked, rejected, errors = [], {}, set()
        for member in members:
            url = member["url"]
            if not has_body(url):
                continue
            try:
                ranked.append((_champion_rank(member, cache), member))
            except Exception as exc:  # 单条证据异常不能否决整组
                errors.add(url)
                print(f"[featured] {key}: {type(exc).__name__}（单条跳过）", file=sys.stderr)
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        # 新活动沿用首选帖门槛；在架活动复核可继续尝试有效替补。
        for _, champ in (ranked if old else ranked[:1]):
            url = champ["url"]
            try:
                item, reason = _build_card(key, members, champ, cache, now, (state or {}).get(key, {}))
            except Exception as exc:
                errors.add(url)
                print(f"[featured] {key}: {type(exc).__name__}（单条跳过）", file=sys.stderr)
                continue
            if item:
                PASSED[key] = True
                items.append(item)
                break
            rejected[url] = reason
        else:
            # 只有原帖本身的负面证据才允许剪旧卡；别的成员失败不能代替原帖复核。
            reason = ((unavailable.get(key) or rejected.get(pinned)) if old
                      else next(iter(rejected.values()), None))
            if reason:
                PASSED[key] = False
            elif pinned in errors or (not old and errors):
                reason = "解析异常"
            else:
                reason = "正文缓存缺失"
            REJECT_REASON[key] = reason

    items.sort(key=lambda x: -x["t"])
    return items[:MAX_ITEMS] if len(items) > MAX_ITEMS else items


def merge_board(state: dict, fresh: list[dict], now: datetime,
                 recheck: dict | None = None) -> tuple[list[dict], dict]:
    """精选板 = 旧板（≤15 天、未过期）+ 本次新入选；同活动有更新的帖 → 换原帖重总结，但**不重算上架日**。

    为什么要有这层：主信息列表只留 300 行（约 60 天滚动窗口），而精选板承诺"上架 15 天"。
    一旦某条帖被 store 挤出去（或被过滤），只要它还在板上，就必须照常显示 —— 所以卡片数据
    存在板上（featured-state.json），不依赖 topics.jsonl。
    """
    fresh_by_key = {it["key"]: it for it in fresh}
    recheck = recheck or {}
    board, stats = [], {"kept": 0, "updated": 0, "added": 0, "dropped": 0, "pruned": 0}
    for key, old in state.items():
        listed = old.get("listed_iso") or old.get("listed_sim") or now.date().isoformat()
        if not _active_card(old, now):
            stats["dropped"] += 1
            continue
        days = (now.date() - datetime.fromisoformat(listed).date()).days
        if days >= LIFE_DAYS:
            stats["dropped"] += 1
            continue
        dl = (old.get("f") or {}).get("deadline")
        if dl and dl <= now.timestamp():
            stats["dropped"] += 1
            continue
        new = fresh_by_key.pop(key, None)
        if new is None and key in recheck and not recheck[key]:
            stats["dropped"] += 1
            stats["pruned"] += 1
            continue                                           # 帖子还在库里但已过不了新门槛 → 下架
        # 没有本轮正文判据（key不在recheck）时只保快照，不用旧分数/片面ev剪板。
        # 有正文的窗外旧卡已由build_items重建或明确否决；寿命和截止仍在上方检查。
        if new:
            merged = dict(new)
            merged["listed_iso"] = listed                      # 上架日沿用第一次进板那天
            merged["on"] = datetime.fromisoformat(listed).strftime("%m-%d")
            merged["left"] = LIFE_DAYS - days
            merged["f"] = dict(new["f"])
            merged["f"]["on"] = merged["on"]
            merged["f"]["left"] = merged["left"]
            merged["f"]["listed_iso"] = listed
            if new["t"] > old.get("t", 0):
                merged["f"]["updated"] = True                  # 有更新的同活动帖 → 卡片已刷新
                stats["updated"] += 1
            board.append(merged)
        else:
            old["listed_iso"] = listed
            old["left"] = LIFE_DAYS - days
            old["f"]["left"] = old["left"]
            old["f"]["listed_iso"] = listed
            if old.get("withdrawn"):
                old["dupsList"] = [m for m in old.get("dupsList") or [] if m.get("u") not in old["withdrawn"]]
                old["n"] = old["dups"] = old["f"]["n"] = len(old["dupsList"]) or 1
            board.append(old)                                  # store 里已经没有它了，照样留着
            stats["kept"] += 1
    for it in fresh_by_key.values():
        board.append(it)
        stats["added"] += 1
    board.sort(key=lambda x: -x["t"])
    return board, stats

#!/usr/bin/env python3
"""精选规则（featured.py）的单元测试：上限值口径 / 灌水免疫 / 种类窗口 / 控制字符卫生。

2026-10-17 建立——双份 build_items 事故（三个修复打了死代码上、潜伏两天）的直接教训：
featured.py 此前没有任何直接单测，规则回归只能靠整板肉眼。
"""
import datetime
import sys
from pathlib import Path

# 自己的 stdio 也钉成 UTF-8：断言文案/失败详情里会出现非 GBK 字符（✕ 🔥 🉐 等），
# 一旦 stdout 被重定向而 PYTHONIOENCODING 没设（手工 `python tests/xxx.py > log`），
# print 会当场 UnicodeEncodeError —— 与内容正确性无关的崩溃，还可能专挑打印失败详情
# 时炸，把真正的失败盖掉。reconfigure 不可用（stdout 被换成 StringIO 等）就跳过。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import featured

CST = featured.CST
NOW = datetime.datetime.now(CST)
failed = 0
checked = 0


def check(ok, msg, extra=None):
    global failed, checked
    checked += 1
    if not ok:
        failed += 1
    print(("ok    " if ok else "FAIL  ") + msg + ("" if ok else f" :: {extra}"))


# ---------------------------------------------------------------- R1 上限值口径
muse = featured.amount_of("回到你的muse即可看到30亿token , 最高可🉐300亿")
check(muse[1] == "3B", "R1 上限词不抢显示：显示确定发放的 30亿（R7 统一为 3B）", muse)
# 2026-12-01 新口径：打分必须对应最终选择的额度，不能借总池/上限撑分。
check(muse[0] == 1.0, "R1 分数跟随确定发放的 3B，不借 30B 上限撑分", muse)
check(featured.amount_of("最高可🉐300亿")[1] == "最高 30B", "R1 只有上限时明确标注，不冒充无条件单人额度")
check(featured.amount_of("注册送20刀，最高可🉐100刀")[1] == "20$", "R1 确定值优先于上限值（显示统一）")
check(featured.amount_of("免费领取20美元额度，月费99美元") == (4.0, "20$", "usd", 20.0),
      "R1 不影响既有价格语境判定（99美元 是价格、20美元 是发放）")

# ---------------------------------------------------------------- R6 额度下限 + 显示统一
check(featured.amount_of("注册送100刀，先到先得") == (5.0, "100$", "usd", 100.0),
      "R6 刀 → $，显示为 数字+符号")
check(featured.amount_of("注册送99元")[1] == "99￥", "R6 元 → ￥", featured.amount_of("注册送99元"))
check(featured.amount_of("送 25 刀 额度")[1] == "25$", "R6 挤掉空格")
check(featured.amount_of("送10美元 额度")[1] == "10$", "R6 美元 → $")
check(featured.amount_of("注册送30亿token 额度")[3] is None, "R6 token 类不折算美元（不受下限影响）")
check(featured.amount_of("注册送2刀 额度")[3] == 2.0, "R6 币种候选带美元值（供下限门槛判）")

# ---------------------------------------------------------------- R4 灌水免疫
padded = "核心工作经历：主导核心业务交易引擎的底层重构，将单体架构迁移至分布式微服务架构，系统吞吐量提升。" * 3
real = ("注册就送 claude 和 gpt 的免费额度，每天都能领，无需付费，模型随便用。"
        "另外还有图像和视频模型的免费试用名额，先到先得。")
check(featured.relevant_len(padded) < 60, "R4 无主题词的灌水长文不计字数", featured.relevant_len(padded))
check(featured.relevant_len(real) >= 60, "R4 真实福利描述行计字数", featured.relevant_len(real))


# ------------------------------------------------------- 种类由额度 ±10 字窗口定
def row(key, title, body, hours_ago=6):
    t = (NOW - datetime.timedelta(hours=hours_ago)).isoformat()
    return {"id": key, "title": title, "url": f"https://x.test/post/{key}",
            "created_at": t, "fetched_at": t, "published_verified": True,
            "tags": [], "score": 0, "source": "test",
            "offer": {"v": 8, "key": key, "site": key, "campaign": key,
                      "amount": "", "brand": "", "at": t}}


def kind_of(title, body):
    r = row("probe.test", title, body)
    cache = {r["url"]: {"body": body, "meta": {"links": []}}}
    items = featured.build_items([r], cache, NOW)
    return items[0]["f"]["kind"] if items else None


# docode 实测：标题带"每日无条件抽奖"，但 300刀来自「使用邀请码赠送300刀」→ 送的，不是抽的
check(kind_of("【DoCode 专属福利】注册即送300刀免费额度，每日无条件抽奖",
              "注册后在控制台创建 API Key，复制接口地址。注册充值五重好礼："
              "1、使用邀请码赠送300刀。2、使用专属agent可领额度。一定要使用邀请码才可以获得300刀额度。"
              ) == "gift",
      "种类：额度行是「赠送」→ gift，不被标题里的抽奖带偏")

# undy 实测：额度就在抽奖句里（「评论抽奖送$500」）→ 抽奖
check(kind_of("【 Undy 】评论抽奖",
              "回帖参与评论抽奖，送$500 额度，10个名额，周五开奖。模型支持 gemini 和 gpt，注册即可使用。"
              ) == "lottery",
      "种类：额度行带「抽奖」→ lottery")

# nexotoken 实测：额度在奖品表里（窗口无抽奖也无发放动词），全帖在聊抽奖 → 保守按抽奖
check(kind_of("【Nexo】每周四免费抽奖",
              "本周奖品如下。奖品 名额 有效期：$10 平台虚拟额度 2 份，到账后 14 天。"
              "每周四开奖，请关注公告。"
              ) == "lottery",
      "种类：窗口无发放动词而全帖抽奖 → 保守 lottery")

# ---------------------------------------------------------------- 2026-12-01 真实语料脱敏回归
# 仅保留与规则有关的公开摘句；不包含正文中的链接、邀请码或任何 API key。
_RUN_TITLE = "送1000000刀为止，每天签到领 2～20 元，评论领10元"
_RUN_BODY = "每日签到：每天签到一次，随机领 2～20 元余额。回帖送10元余额。送到100w为止"
_MUSE_TITLE = "抽十个佬友每人50亿词元充值到你的账户（一人仅有一次机会）"
_MUSE_BODY = ("抽奖主题：十份50亿词元额度。[奖品]：总价值500亿词元。回帖免费参与抽奖。"
              + "支持多种模型和接口，领取后可以在控制台查看额度与使用方式。" * 8)
_ZERO_BODY = "抽奖规则：本帖每满 10 楼，就在这 10 楼里随机抽 1 位佬友，送 ¥10 站内额度。"

for _text, _unit, _usd, _display in (
        ("注册送¥70额度", "cny", 10.0, "￥70"),
        ("注册送￥70额度", "cny", 10.0, "￥70"),
        ("注册送70¥额度", "cny", 10.0, "70￥"),
        ("注册送70￥额度", "cny", 10.0, "70￥"),
        ("注册送$10额度", "usd", 10.0, "$10"),
        ("注册送10$额度", "usd", 10.0, "10$")):
    _got = featured.amount_of(_text)
    check((_got[0], _got[1], _got[2], _got[3]) == (3.0, _display, _unit, _usd),
          "币种符号、统一显示及美元下限折算：" + _text, _got)

for _case_no, (_text, _want) in enumerate((
        (_RUN_TITLE + "\n" + _RUN_BODY, (1.0, "20￥", "cny", 20 / 7)),
        (_MUSE_TITLE + "\n" + _MUSE_BODY, (2.0, "5B", "token", None)),
        ("每人送$20，共十份，总价值$200", (4.0, "$20", "usd", 20.0)),
        ("总价值$200，抽十位，每人送$20", (4.0, "$20", "usd", 20.0)),
        ("共送$200额度，每份$20，抽十位", (4.0, "$20", "usd", 20.0)),
        ("每人送50亿token共十份总价值500亿token", (2.0, "5B", "token", None)),
        ("总计送$200额度每份$20", (4.0, "$20", "usd", 20.0)),
        ("注册送10美元，另有总奖池500亿token", (3.0, "10$", "usd", 10.0)),
        ("注册送10亿token，最高可领100美元", (0.0, "1B", "token", None)),
        ("注册送10元，邀请好友再领100美元", (0.0, "10￥", "cny", 10 / 7)),
        ("邀请好友领20美元，最高可领100美元", (4.0, "20$", "usd", 20.0)),
        ("总奖池共送500亿token", (4.5, "总池 50B", "token", None)),
        ("送1000000刀为止", (6.0, "最高 1000000$", "usd", 1000000.0)),
        ("上期抽奖送500美元。现在注册送20美元。", (4.0, "20$", "usd", 20.0)),
        ("上次抽100亿token的活动已经结束。现在注册送30亿token。", (1.0, "3B", "token", None)),
        ("免费领取20美元额度，月费99美元", (4.0, "20$", "usd", 20.0)),
        ("消费$200固定返$10", (3.0, "$10", "usd", 10.0)),
        ("注册链接 https://unit.test/i/EXAMPLE73B", (0.0, "", "", None))), start=1):
    _got = featured.amount_of(_text)
    check(_got == _want, f"额度选择、语境及分数 case {_case_no}", _got)

check("需运气" in featured.steps_of("抽 1 位佬友送额度")[0],
      "抽N位也识别为需运气，不只识别抽奖二字")
for _title, _body, _want in (
        (_MUSE_TITLE, _MUSE_BODY, "lottery"),
        ("免费领词元", "抽 2 位每人赠送50亿token，注册后联系客服领取福利。", "lottery"),
        ("之前抽奖送过额度", "上期抽奖送500美元。现在注册送20美元额度，可在控制台免费领取。", "gift"),
        ("注册免费领词元，每日还有抽奖", "注册送30亿token，支持 API 接口和多种模型。" + "模型可免费体验。" * 5 + "每日抽奖。", "gift"),
        ("免费抽额度", "随机抽 1 位送$70额度，注册后可在控制台领取。", "lottery")):
    _got = kind_of(_title, _body + "\n" + "支持多种模型和接口，可在控制台免费体验。" * 12)
    check(_got == _want, "种类保留原始额度span：" + _title, _got)

for _key, _title, _body in (
        ("daily.test", _RUN_TITLE, _RUN_BODY),
        ("prize.test", "新分组上线，评论抽额度", _ZERO_BODY)):
    _row = row(_key, _title, _body)
    _items = featured.build_items([_row], {_row["url"]: {"body": _body, "meta": {"links": []}}}, NOW)
    check(not _items and featured.REJECT_REASON.get(_key) == "额度不足$10",
          "人民币实际低于$10应下架：" + _key, _items)

# 同一发放活动不能借总池/上限提分，进而改变入选结果。
_score_body = "注册送100元额度。最高可领1000000刀。" + "支持各种模型与接口，可在控制台领取免费额度。" * 4
_score_row = row("score.test", "注册送额度", _score_body)
_score_items = featured.build_items([_score_row], {_score_row["url"]: {"body": _score_body, "meta": {"links": []}}}, NOW)
check(bool(_score_items) and _score_items[0]["score"] == 6.5,
      "整卡score采用实际选择的100元，不借百万美元上限撑分", _score_items)

# 纯文字回帖参与、不要求付费的抽奖应按免费参与处理。每份额度评分仍用5B，
# 不能让旧总奖池50B撑分；该活动仍通过既有综合质量线。
_MUSE_NONPAID_BODY = ("抽奖主题：十份50亿词元额度。[奖品]：总价值500亿词元。回帖参与抽奖。"
                      + "支持多种模型和接口，领取后可以在控制台查看额度与使用方式。" * 8)
_muse_row = row("muse", _MUSE_TITLE, _MUSE_NONPAID_BODY, hours_ago=30)
_muse_items = featured.build_items(
    [_muse_row], {_muse_row["url"]: {"body": _MUSE_NONPAID_BODY, "meta": {"links": []}}}, NOW)
check(bool(_muse_items) and _muse_items[0]["amount"] == "抽奖 5B"
      and _muse_items[0]["kind"] == "lottery"
      and _muse_items[0]["score"] == featured.MIN_SCORE,
      "不需付费的实际奖项抽奖可按每份额度通过综合门槛", _muse_items)
# ---------------------------------------------------------------- 控制字符卫生
# 2026-10-24 体检：原检查只查 \x08 一个字符，其它控制字符（\x00-\x1f、\x7f）混进
# 源码照样绿。现在查整个 C0/C1 区（\t\n\r 除外）—— 退格符只是当年抓到的那一个，
# 这一族的问题是"看不见的字符被复制进词表"，所以按类查。
import re as _re
_CTRL = _re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
for mod in (featured, sys.modules["content"] if "content" in sys.modules else None):
    if mod is None:
        continue
    _src = open(mod.__file__, encoding="utf-8").read()
    _bad = _CTRL.findall(_src)
    check(not _bad,
          f"{mod.__name__}.py 无控制字符残留（C0/C1 全区，不只退格符）",
          sorted({"U+%04X" % ord(ch) for ch in _bad}))

# ---------------------------------------------------------------- 常量不得重复定义（2026-10-24 加）
# 由头：featured.py 里 WINDOW_DAYS / LIFE_DAYS / MAX_ITEMS 各定义了**两遍**，
# 后一份静默覆盖前一份 —— 与「双份 build_items」事故同一形态（改上面那份不生效）。
# 这条断言用 AST 查模块级赋值是否重名，一旦再有重复定义立刻红。
import ast as _ast
_TOOL = Path(__file__).resolve().parent.parent
for _name in ("featured.py", "content.py", "fetch.py", "generate.py"):
    _tree = _ast.parse((_TOOL / _name).read_text(encoding="utf-8"))
    _assigned = {}
    for _node in _tree.body:                      # 只看模块级
        if isinstance(_node, _ast.Assign):
            for _t in _node.targets:
                if isinstance(_t, _ast.Name):
                    _assigned.setdefault(_t.id, []).append(_node.lineno)
    _dups = {k: v for k, v in _assigned.items() if len(v) > 1}
    check(not _dups, f"{_name} 无模块级常量重复定义（静默覆盖会在这里红）", _dups)


# ---------------------------------------------------------------- 活动别名表同步（2026-10-24 加）
# featured.py 与 content.py 各有一份 CAMPAIGN_ALIASES（"双份 build_items"事故的同族）。
# 2026-10-24 给两份同时加了 zcode / hyxapi；这条断言钉住"以后只改一份必红"。
import content as _content_mod
check(featured.CAMPAIGN_ALIASES == _content_mod.CAMPAIGN_ALIASES,
      "featured 与 content 的活动别名表完全一致（漂移会在这里红）",
      f"featured={sorted(featured.CAMPAIGN_ALIASES)} content={sorted(_content_mod.CAMPAIGN_ALIASES)}")


# ---------------------------------------------------------------- CI 复现（2026-10-24 加）
# 云端 CI 检出仓库后**没有** data/cache/content（gitignored）—— 原来 load_cache 直接
# os.listdir 抛异常 → featured.update 崩 → build_featured 兜底成空载荷 → 线上精选板整块消失。
# P1-11 修的是"缺缓存不至于空板/自锁"。缓存缺失时不得用标题-only信息重建或剪掉旧卡，
# 也不依赖 gitignored 的 cache 目录。稳定内容沿用已提交快照；剩余天数按当前日期递减，
# 15天寿命或绝对截止已过的条目照常下架。
#
# 这条也回答了"正文缓存要不要入库"：不要。单元测试验证没有缓存仍保留有效精选卡与内容，
# 入库只会多背 2.3MB 抓取正文。
import json as _json
import shutil as _shutil
import tempfile as _tempfile

def old_card(key, title, age_days=6, listed_days=4, score=9.0):
    stamp = NOW - datetime.timedelta(days=age_days)
    listed = (NOW - datetime.timedelta(days=listed_days)).date().isoformat()
    return {"key": key, "title": title, "url": f"https://x.test/post/{key}",
            "source": "test", "tags": [], "t": stamp.timestamp(), "score": score,
            "entry": key, "amount": "1000000$", "kind": "gift", "unit": "usd",
            "listed_iso": listed, "on": listed[5:], "left": 15 - listed_days,
            "f": {"name": key, "kind": "gift", "amount": "1000000$",
                  "amt_main": "1000000$", "amt_pre": "", "entry": key,
                  "deadline": None, "left": 15 - listed_days, "on": listed[5:]}}


def offline_round(rows, cache, state):
    # 真正跑 update 的落盘边界，但所有写入都落在测试临时目录。
    with _tempfile.TemporaryDirectory(prefix="feat-recheck-") as directory:
        path = Path(directory) / "featured.jsonl"
        featured.save_state(path, list(state.values()))
        payload, stats = featured.update(rows, cache, path, NOW)
        saved = featured.load_state(path)
        return payload, stats, saved


_old = old_card("pool.test", _MUSE_TITLE)
_cache = {_old["url"]: {"body": _MUSE_BODY, "meta": {"links": []}}}
for _include_row in (False, True):
    _rows = [row("pool.test", _MUSE_TITLE, _MUSE_BODY, hours_ago=6 * 24)] if _include_row else []
    _payload, _stats, _saved = offline_round(_rows, _cache, {_old["key"]: _old})
    _rebuilt = _saved.get("pool.test") or {}
    check(len(_payload) == 1 and _rebuilt.get("amount") == "抽奖 5B"
          and _rebuilt.get("f", {}).get("amt_main") == "5B" and _rebuilt.get("unit") == "token",
          "窗外旧卡按正文重建（store中%s原帖）" % ("有" if _include_row else "无"), _payload)
    check(_rebuilt.get("listed_iso") == _old["listed_iso"] and _rebuilt.get("left") == 11,
          "旧卡纠正不重置上架日与剩余天数", _rebuilt)

_old_small = old_card("small.test", "评论抽额度")
_payload, _stats, _saved = offline_round([], {_old_small["url"]: {"body": _ZERO_BODY}}, {_old_small["key"]: _old_small})
check(not _payload and not _saved and _stats["pruned"] == 1,
      "有正文的窗外旧卡以新币种规则剪除，不再保留错误美元快照", _stats)

# 即使快照按新门槛会低分/缺证据，缺正文时也不能臆测剪板。
for _cache_entry in (None, {}, {"body": ""}):
    _missing = old_card("missing.test", "免费额度", score=0.0)
    _missing["f"]["kind"] = "free"
    _missing["f"]["src"] = "title"
    _cache = {} if _cache_entry is None else {_missing["url"]: _cache_entry}
    _payload, _stats, _saved = offline_round([], _cache, {_missing["key"]: _missing})
    check(len(_payload) == 1 and _stats["pruned"] == 0 and _saved.get("missing.test", {}).get("amount") == "1000000$",
          "无正文/空缓存旧卡沿用快照，不按片面证据剪板：" + repr(_cache_entry), _stats)

# 一轮否决状态不能污染下一轮缺缓存的保板路径。
_rejected_row = row("small.test", "评论抽额度", _ZERO_BODY)
featured.build_items([_rejected_row], {_rejected_row["url"]: {"body": _ZERO_BODY}}, NOW)
check(featured.PASSED.get("small.test") is False, "为跨轮污染回归建立真实本轮否决")
_stale = old_card("small.test", "评论抽额度")
_payload, _stats, _saved = offline_round([], {}, {_stale["key"]: _stale})
check(len(_payload) == 1 and _stats["pruned"] == 0,
      "build_items每轮清空PASSED；前轮失败不污染缺缓存旧卡", _stats)

_unlisted = row("unlisted.test", "注册送100美元额度", "注册送100美元额度", hours_ago=6 * 24)
_payload, _stats, _saved = offline_round([_unlisted], {_unlisted["url"]: {"body": "注册送100美元额度"}}, {})
check(not _payload and not _saved, "窗外未上架贴不会因新增旧卡重验而重新上架", _payload)

_expired = old_card("expired.test", "注册送100美元", age_days=17, listed_days=16)
_payload, _stats, _saved = offline_round([], {_expired["url"]: {"body": "注册送100美元额度"}}, {_expired["key"]: _expired})
check(not _payload and not _saved, "过15天寿命的旧卡即使缓存合格也不复活", _stats)

_dead = old_card("deadline.test", "注册送100美元")
_dead["f"]["deadline"] = (NOW - datetime.timedelta(hours=1)).timestamp()
_payload, _stats, _saved = offline_round([], {_dead["url"]: {"body": "注册送100美元额度"}}, {_dead["key"]: _dead})
check(not _payload and not _saved, "已过领取截止的旧卡不会借重建缓存复活", _stats)

_muse_posted = datetime.datetime(2026, 12, 1, 0, 44, tzinfo=CST)
_muse_deadline_title = "抽十个佬友每人50亿词元，开奖时间为今天晚上0：00"
_muse_deadline = datetime.datetime(2026, 12, 2, 0, 0, tzinfo=CST).timestamp()
_deadline_label, _deadline_value = featured.deadline_of(_muse_deadline_title, _muse_posted)
check(_deadline_label == "开奖" and _deadline_value == _muse_deadline,
      "标题里的今天晚上0点按发帖当地日历解析为次日午夜", (_deadline_label, _deadline_value))
_muse_deadline_row = row("muse.deadline", _muse_deadline_title, _MUSE_NONPAID_BODY)
_muse_deadline_row["created_at"] = _muse_posted.isoformat()
_muse_deadline_rows = [_muse_deadline_row]
_muse_deadline_cache = {_muse_deadline_row["url"]: {"body": _MUSE_NONPAID_BODY, "meta": {"links": []}}}
_deadline_now = datetime.datetime(2026, 12, 2, 1, 0, tzinfo=CST)
_deadline_items = featured.build_items(_muse_deadline_rows, _muse_deadline_cache, _deadline_now)
check(not _deadline_items and featured.REJECT_REASON.get("muse.deadline") == "限时已过",
      "已过午夜的单人50亿抽奖自动下架", featured.REJECT_REASON.get("muse.deadline"))

_latest_missing = row("pool.test", "注册送1000000美元额度", "")
_latest_missing["url"] += "/new"
_payload, _stats, _saved = offline_round([_latest_missing], {_old["url"]: {"body": _MUSE_BODY}}, {_old["key"]: _old})
check(_saved.get("pool.test", {}).get("amount") == "抽奖 5B",
      "同活动新帖缺缓存时仍用已上架原帖正文重验，不让标题值压过证据", _stats)

_late_listed = old_card("long-post.test", "注册送100美元", age_days=16, listed_days=14)
_payload, _stats, _saved = offline_round([], {_late_listed["url"]: {"body": "注册送100美元额度"}}, {_late_listed["key"]: _late_listed})
check(_saved.get("long-post.test", {}).get("amount") == "100$"
      and _saved.get("long-post.test", {}).get("left") == 1,
      "旧卡重验按上架15天而非帖子15天，原始发帖时间不重置", _stats)

_new_expiry = old_card("expired-rule.test", "注册送100美元额度，限时1小时")
_payload, _stats, _saved = offline_round([], {_new_expiry["url"]: {"body": "注册送100美元额度"}}, {_new_expiry["key"]: _new_expiry})
check(not _payload and _stats["pruned"] == 1,
      "正文新解出的过期截止也明确否决，不能被旧快照继续保板", _stats)

_ROOTDIR = Path(__file__).resolve().parent.parent
_STORE = _ROOTDIR / "data" / "topics.jsonl"
_BOARD = _ROOTDIR / "data" / "featured.jsonl"
if _STORE.exists() and _BOARD.exists():
    _rows = [_json.loads(line) for line in _STORE.read_text(encoding="utf-8").splitlines() if line.strip()]
    _committed = [_json.loads(line) for line in _BOARD.read_text(encoding="utf-8").splitlines() if line.strip()]
    _ci_now = datetime.datetime.now(CST)
    _today = _ci_now.date()
    _now_stamp = _ci_now.timestamp()
    _expected_active = []
    for _item in _committed:
        _listed = _item.get("listed_iso") or _item.get("listed_sim")
        _age = (_today - datetime.date.fromisoformat(_listed)).days if _listed else 0
        _deadline = (_item.get("f") or {}).get("deadline")
        if _age >= featured.LIFE_DAYS or (_deadline and _deadline <= _now_stamp):
            continue
        _expected_active.append(_item)

    def without_countdown(_item):
        _stable = {k: v for k, v in _item.items() if k not in featured.STATE_KEYS and k != "left"}
        _fresh = dict(_stable.get("f") or {})
        _fresh.pop("left", None)
        _stable["f"] = _fresh
        return _stable

    _tmpdir = Path(_tempfile.mkdtemp(prefix="feat-ci-"))
    _statefile = _tmpdir / "featured.jsonl"
    _shutil.copy(_BOARD, _statefile)
    _ci_payload, _ci_stats = featured.update(_rows, str(_tmpdir / "no-such-cache"), str(_statefile), _ci_now)
    _content_kept = sorted((without_countdown(it) for it in _ci_payload), key=lambda it: it.get("key", ""))
    _content_expected = sorted((without_countdown(it) for it in _expected_active), key=lambda it: it.get("key", ""))
    check(_json.dumps(_content_kept, ensure_ascii=False, sort_keys=True)
          == _json.dumps(_content_expected, ensure_ascii=False, sort_keys=True),
          "缓存缺失（CI）保留未过期快照内容，允许按日期更新倒计时",
          f"{len(_ci_payload)} vs {len(_expected_active)}")
    _expected_by_key = {item["key"]: item for item in _expected_active}

    def expected_left(item):
        saved = _expected_by_key[item["key"]]
        listed = saved.get("listed_iso") or saved.get("listed_sim")
        return featured.LIFE_DAYS - (_today - datetime.date.fromisoformat(listed)).days

    _left_correct = all(
        item.get("left") == expected_left(item)
        and (item.get("f") or {}).get("left") == item.get("left")
        for item in _ci_payload)
    check(_left_correct, "缓存缺失（CI）仍按首次上架日推进剩余天数")
    check(len(_ci_payload) > 0, "缓存缺失不再产出空板", len(_ci_payload))
    _shutil.rmtree(_tmpdir, ignore_errors=True)
else:
    check(True, "跳过 CI 复现用例（没有 store/board 数据文件）")

print(f"\n{checked - failed}/{checked} checks passed" + (f"，{failed} FAILED" if failed else "，全部通过"))
sys.exit(1 if failed else 0)

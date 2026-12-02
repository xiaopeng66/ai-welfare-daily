#!/usr/bin/env python3
"""Generate the single-page site from topics.jsonl (v6 template).

The page shell lives in template.html at the repo root (design v6). This script only:
  1. loads the store,
  2. embeds the rows as the `const cards=[...]` payload the template's JS renders,
  3. injects the source-label / category-order / category-tone maps from the
     authoritative constants below (the template's own buttons are derived from
     the data at runtime, so a new source or category needs no template edit).

The page stays a pure function of the store: no wall-clock values are baked in.
The "最近收录" badge is rendered client-side from max(fetched_at).
"""
import argparse
import json
import os
import re
import sys
import time
import tempfile
from datetime import datetime, timezone
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "template.html"
FEATURED_STATE = Path(__file__).resolve().parent / "data" / "featured.jsonl"
FEATURED_CACHE = Path(__file__).resolve().parent / "data" / "cache" / "content"

# ---- authoritative display maps (mirror of fetch.py's category authority) ----
# fetch.py owns tagging; generate.py owns display. tests/test_site.py asserts
# every category in fetch.CATEGORY_KEYWORDS appears in ALL of the three tables
# below AND in the rendered page's JS, keeping template and tagger in lockstep.
SOURCE_LABELS = {
    'baipiao': 'baipiao.org',
    'nodeloc': 'nodeloc.com',
    'linuxdo': 'linux.do',
    'vibex': 'vibex.iflow.cn',
    'nextbuf': 'nextbuf.com',
    'sb': 'sb.sb',
    # linux.sb 2026-11-24 曾停用（历史行当时已清空；2026-11-27 源恢复抓取），
    # 但**这张表必须留着它**。
    # 页面折叠键 T:来源|#|标题 与 fetch.activity_source 同构；表里少一个来源，
    # sourceKey() 就只能退回原始 source 串，折叠键跟着变 —— 页面与 store 的
    # 活动计数会在"哪天数据库里又出现这个源的行"时分叉。来源筛选按钮由数据派生，
    # 没有行就不会出现这个按钮，所以留着这一项对用户不可见。
    'linuxsb': 'linux.sb',
}
CATEGORY_ORDER = ['中转站', '公益站', '鸡蛋', '兑换码', '额度', '体验金', '免费放粮', '抽奖', '优惠渠道']
CATEGORY_TONES = {
    '中转站': 'blue', '公益站': 'green', '鸡蛋': 'amber', '兑换码': 'pink',
    '额度': 'purple', '体验金': 'cyan', '免费放粮': 'teal', '抽奖': 'red',
    '优惠渠道': 'orange',
}


def load_topics(path):
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


def _atomic_write(path, text):
    """Temp file + os.replace: a killed run must not leave a half-written page."""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        # Windows：杀毒/索引器会短暂锁住目标文件，os.replace 抛 WinError 5（拒绝访问）。
        # 瞬时锁，指数退避重试是标准解法——不重试会让 test_guards/生产写入整轮失败
        # （2026-10-17 实测：主站腿连续 22 轮被这一个瞬时错误挡住，全站停更）。
        last_err = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                last_err = None
                break
            except PermissionError as e:
                last_err = e
                time.sleep(0.15 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _write_if_changed(path, text):
    """Write only when the content differs; return whether we wrote.

    The page is a pure function of the store, so on a run with no new posts the
    rendered HTML is byte-identical to what is already on disk. Rewriting it
    anyway just churns a 100+ KB file (and its mtime) for nothing - the
    scheduled job already has the store side of this handled in fetch.py.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            if f.read() == text:
                return False
    except (OSError, UnicodeDecodeError):
        pass
    _atomic_write(path, text)
    return True


def _js_payload(topics):
    """JSON for the embedded <script> payload.

    json.dumps leaves '<' untouched, so a scraped title containing "</script>"
    would break out of the embedding <script> block (stored XSS on the public
    Pages site). Escape the HTML-sensitive characters; the JSON parser on the
    page still yields the original strings.
    """
    return (
        json.dumps(topics, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


TOKEN_RE = re.compile(r"__[A-Z_]{3,}__")


def render(topics, featured_payload=None, featured_baked_at=0):
    try:
        template = TEMPLATE.read_text(encoding="utf-8")
    except OSError as e:
        raise SystemExit(f"template missing: {TEMPLATE} ({e}); cannot render the page")

    # 单遍替换：re.sub 不会回头重扫已经插入的内容。
    # 2026-10-23 审计 P0-2：原来是六次顺序 str.replace，__CARDS_JSON__ 先插入帖子
    # 数据，后面替换 __SOURCE_LABELS_JSON__ 等会**重扫已插入的 JSON** —— 一个标题
    # 只要含这些字面量，JSON 就被改坏 → <script> 语法错误 → cards 不存在 → 整页白。
    # 末尾的"残留 token"检查抓不到（token 确实被替换了，只是替换进了数据里）。
    table = {
        "__FEATURED_JSON__": _js_payload(featured_payload),
        "__FEATURED_BAKED_AT__": str(int(featured_baked_at)),
        "__CARDS_JSON__": _js_payload(topics),
        "__SOURCE_LABELS_JSON__": json.dumps(SOURCE_LABELS, ensure_ascii=False),
        "__CATEGORY_TONES_JSON__": json.dumps(CATEGORY_TONES, ensure_ascii=False),
        "__CATEGORY_ORDER_JSON__": json.dumps(CATEGORY_ORDER, ensure_ascii=False),
    }

    def substitute(match):
        token = match.group(0)
        if token not in table:
            raise SystemExit(f"template contains unknown token {token}")
        return table[token]

    html = TOKEN_RE.sub(substitute, template)
    # 注意：不能再对 html 做"残留 token"检查 —— 单遍替换后，数据里**合法地**含有
    # 这些字面量（标题里就可能有 __FEATURED_JSON__），扫整页会把正常数据误判成
    # 未替换。模板里的未知 token 已由 substitute 在替换时立刻报错。
    return html


FEATURED_REPORT = Path(__file__).resolve().parent / "data" / "featured-report.jsonl"


def _append_featured_report(row):
    """精选健康度日报（P3）：每轮一行追加。只在板子有变化或跨天时记，否则一天 48 行重复。"""
    lines = FEATURED_REPORT.read_text(encoding="utf-8").splitlines() if FEATURED_REPORT.exists() else []
    last = json.loads(lines[-1]) if lines else {}
    changed = any(row.get(k, 0) for k in ("added", "updated", "dropped", "pruned"))
    if lines and not changed and last.get("ts", "")[:10] == row["ts"][:10]:
        return                                       # 无变化且当天已记 → 不追加
    with FEATURED_REPORT.open("a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _data_stamp(topics) -> int:
    """页面里唯一的时间基准：store 里最新的 fetched_at（epoch 秒）。

    2026-10-23 审计 P1-10：原来烘焙 time.time() —— 没新帖也每轮生成不同字节、
    每轮提交+部署；RULES.md 声称的"逐字节相同"已被提交 d449946 证伪。
    现在页面是 store 的纯函数：输入不变 → 字节不变；有变化时时间戳也跟着数据走。
    """
    best = 0.0
    for t in topics or []:
        raw = t.get("fetched_at") or t.get("created_at")
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        best = max(best, dt.timestamp())
    return int(best)


def build_featured(topics):
    """精选板：读 store+正文缓存 → 过门槛 → 合并状态 → 返回 (payload, baked_at)。

    离线、零 token。**任何异常都吞掉**：主站页面不能因为精选板块挂掉而不生成。
    """
    import time
    try:
        import featured
        payload, stats = featured.update(topics, FEATURED_CACHE, FEATURED_STATE)
        # `updated` 是**本轮**的状态位（有更新的同活动帖时置 True），不是页面内容：
        # 它会让同一份 store 在相邻两轮生成出不同字节，进而每轮留下一个未提交的
        # docs/index.html；数据安静的时段（>100 分钟没有新帖）合并器判"产物旧→跳过"，
        # 这份脏页面就留在工作区，下一轮 pull --autostash 最终冲突中止
        # （2026-11-08 06:37 实锤：暂存区白名单中止 + 之后一轮 UU 冲突）。
        # 页面 JS 不消费这个字段（.pick-updated 样式是死类），渲染前剥掉，
        # 让页面回到「store + 精选状态的纯函数」。
        for _it in payload:
            _f = _it.get("f")
            if isinstance(_f, dict):
                _f.pop("updated", None)
        print("[featured] {} 项（新增 {added} / 刷新 {updated} / 沿用 {kept} / 下架 {dropped}，其中复核下架 {pruned}）".format(
            len(payload), **stats), file=sys.stderr)
        try:
            report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.gmtime(time.time() + 8 * 3600)),
                      "board": len(payload), "candidates": stats.get("candidates", 0),
                      "passed": stats.get("passed", 0), "rejected": stats.get("rejected", 0),
                      "missing": stats.get("missing", 0), "errors": stats.get("errors", 0),
                      "added": stats.get("added", 0), "updated": stats.get("updated", 0),
                      "kept": stats.get("kept", 0), "dropped": stats.get("dropped", 0),
                      "pruned": stats.get("pruned", 0), "by_kind": {}, "reject_top3": {}}
            for it in payload:
                k = (it.get("f") or {}).get("kind") or "?"
                report["by_kind"][k] = report["by_kind"].get(k, 0) + 1
            for why in getattr(featured, "REJECT_REASON", {}).values():
                report["reject_top3"][why] = report["reject_top3"].get(why, 0) + 1
            report["reject_top3"] = dict(sorted(report["reject_top3"].items(), key=lambda kv: -kv[1])[:3])
            _append_featured_report(report)
        except Exception as _re:                       # noqa: BLE001 —— 日报失败不拖停页面
            print(f"[featured-report] 跳过（{_re.__class__.__name__}: {_re}）", file=sys.stderr)
        return payload, _data_stamp(topics)
    except Exception as exc:                      # noqa: BLE001 —— 明确兜住，不能拖停主站
        # 失败也返回 store 的时间戳：返回 0 会让 CI 停更门把"精选板空了"误判成
        # "页面停更"而自锁（P1-11）。精选区置空，主列表照常。
        print(f"[featured] 跳过（{type(exc).__name__}: {exc}）—— 页面照常生成，精选区置空", file=sys.stderr)
        return [], _data_stamp(topics)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", "-i", default="data/topics.jsonl")
    ap.add_argument("--output", "-o", default="docs/index.html")
    args = ap.parse_args()

    topics = load_topics(args.input)
    featured_payload, featured_baked_at = build_featured(topics)
    html = render(topics, featured_payload, featured_baked_at)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    wrote = _write_if_changed(args.output, html)
    print(
        "[done] {} cards -> {}{}".format(
            len(topics), args.output, "" if wrote else " (unchanged, left alone)"
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()

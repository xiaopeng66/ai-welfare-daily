#!/usr/bin/env python3
"""正文层（content.py）的离线测试：五个源的正文抽取 + offer 判定 + annotate 预算/缓存。

为什么必须有这些夹具：2026-10-15 muse 30 亿被十几个人各发一条（近 48h 22 条 / 22 个
标题，占线上整页 10.3%），标题级折叠一条都折不掉 —— 判定「是不是同一份 offer」只能
看正文。这里的样例页来自当天真实抓取（tests/evidence/content-20261015/），
offers 的判定必须钉死在"同一份合并、不同份绝不合"两侧。

跑：python3 tests/test_content.py
"""
import json
import os
import shutil
import sys
import tempfile

# 自己的 stdio 也钉成 UTF-8：断言文案/失败详情里会出现非 GBK 字符（✕ 🔥 🉐 等），

# 一旦 stdout 被重定向而 PYTHONIOENCODING 没设（手工 `python tests/xxx.py > log`），

# print 会当场 UnicodeEncodeError —— 与内容正确性无关的崩溃，还可能专挑打印失败详情

# 时炸，把真正的失败盖掉。reconfigure 不可用（stdout 被换成 StringIO 等）就跳过。

for _stream in (sys.stdout, sys.stderr):

    try:

        _stream.reconfigure(encoding="utf-8", errors="replace")

    except Exception:

        pass





sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datetime as _dt
import time as _time

import content as c  # noqa: E402

# 连最早的隐身通道用例也隔离；任何测试都不能读写生产正文缓存。
_suite_cache = tempfile.TemporaryDirectory(prefix="content-tests-")
c.CACHE_DIR = _suite_cache.name

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence", "content-20261015")
RESULTS = []


def check(ok, msg, extra=None):
    print(("ok    " if ok else "FAIL  ") + msg + ("" if ok else f"   ← {extra}"))
    RESULTS.append(bool(ok))


def fixture(name: str) -> str:
    return open(os.path.join(FX, name), encoding="utf-8").read()


# 页面家具：正文抽取把「点赞打赏/登录可见/展开全文」带进来就是回归（原型第一版踩过）。
FURNITURE = ("展开全文", "点赞打赏", "登录可见", "发表回复", "注册登录", "人次打赏", "Processed in")

print("== 正文抽取：五个源各一个真实样例 ==")
BODY_CASES = [
    ("linuxsb", "linuxsb-topic-25907.html", "jojatoken.com", 80),
    ("baipiao", "baipiao-topic-766.html", "console.river.ai", 120),
    ("nextbuf", "nextbuf-topic-342.html", "monetwl.com", 30),
    ("vibex", "vibex-topic-6716.json", "workbuddy", 150),
]
for src, name, needle, min_len in BODY_CASES:
    raw = fixture(name)
    body, meta = c.EXTRACTORS[src](raw, "https://example.invalid")
    check(len(body) >= min_len, f"{src}: 正文抽出来了（{len(body)} 字 ≥ {min_len}）", body[:80])
    check(needle in body, f"{src}: 正文含关键内容 {needle!r}")
    bad = [w for w in FURNITURE if w in body]
    check(not bad, f"{src}: 正文不含页面家具", bad)

# sb.sb（2026-11-07 新增）：楼主正文是第一个 .post-content，回复不能混进来。
# 页面是服务端直出的（不是 Discourse/Flarum），所以用内联夹具而不是整页样本。
SB_RAW = (
    '<div class="post-main"><div class="post-body"><div class="post-head">'
    '<span class="post-user-group post-user-group--op">楼主</span>'
    '<span class="post-time"><time datetime="2026-11-06T12:40:18Z">3 小时前</time></span>'
    '</div><div class="post-content"><p>注册送 $100，每日签到 $20</p>'
    '<p><a href="https://example.com/register?aff=1">注册入口</a></p></div></div></div>'
    '<div class="post-main"><div class="post-content"><p>这是别人的回复，不该进正文</p></div></div>'
)
body, meta = c.EXTRACTORS["sb"](SB_RAW, "https://sb.sb/t/1/")
check("注册送 $100" in body, "sb: 楼主正文抽出来了", body[:80])
check("别人的回复" not in body, "sb: 回复不进正文", body[:120])
check("https://example.com/register?aff=1" in meta.get("links", []),
      "sb: 正文链接被保留", meta.get("links"))
check(c.content_url("sb", "https://sb.sb/t/1/") == "https://sb.sb/t/1/",
      "sb: 正文地址就是主题页（无 .json 端点）")

print("\n== sb.sb 区域封锁页不许进正文缓存 ==")
# 大陆直连拿到的是 HTTP 200 的封锁页；若按「正文为空」处理，_fetch_with_cache 会把
# 空判定连缓存写 24h，sb 的行整段时间判不出 offer。body_sb 必须抛错 → 单行失败。
import fetch as _fetch  # noqa: E402  （只取常量做同步断言，不触网）

check(_fetch.SB_REGION_BLOCK == c.SB_BLOCK_MARKER,
      "封锁页特征串在 fetch/content 两处保持一致",
      (_fetch.SB_REGION_BLOCK, c.SB_BLOCK_MARKER))
try:
    c.EXTRACTORS["sb"](_fetch.SB_REGION_BLOCK, "https://sb.sb/t/2/")
    check(False, "sb: 封锁页必须抛错而不是返回空正文", "没有抛")
except ValueError:
    check(True, "sb: 封锁页抛错（按失败处理，下轮重试）", None)

# _fetch_with_cache 对「抽取器抛错」的处置：返回 None（单行失败），且不落缓存。
_sb_tmp_cache = tempfile.mkdtemp()
_old_sb_cache = c.CACHE_DIR
c.CACHE_DIR = _sb_tmp_cache
try:
    got = c._fetch_with_cache(
        {"id": "2", "source": "sb_AI", "url": "https://sb.sb/t/2/"},
        lambda url, timeout: _fetch.SB_REGION_BLOCK,
        "https://sb.sb/t/2/", 0, 5, 24)
    check(got is None, "sb: 封锁页按单行失败处理（返回 None）", got)
    check(os.listdir(_sb_tmp_cache) == [], "sb: 失败页不写缓存（否则 24h 判不出 offer）",
          os.listdir(_sb_tmp_cache))
finally:
    c.CACHE_DIR = _old_sb_cache
    shutil.rmtree(_sb_tmp_cache, ignore_errors=True)

print("\n== v2 规则：站点归一 / 传送宿主排除 / 身份不含品牌 ==")
# 审计（2026-10-15 真实 store）发现的误拆分与误合并，逐条钉死：
check(c.offer_of("a", "https://www.workbuddy.ai/x")["key"]
      == c.offer_of("b", "https://workbuddy.ai/y")["key"] == "workbuddy.ai",
      "www 前缀归一（实测 www.workbuddy.ai 与 workbuddy.ai 曾是两把 key）")
check(c.offer_of("a", "https://console.river.ai/")["key"]
      == c.offer_of("b", "https://river.ai/")["key"] == "river.ai",
      "同站子域归一到注册域（console.river.ai 与 river.ai）")
check(c.offer_of("claude 免费领", "https://dzhsmartai.com/a")["key"]
      == c.offer_of("deepseek 送额度", "https://dzhsmartai.com/b")["key"],
      "身份不含品牌：同一站标题分别写 claude/deepseek 也合并（实测被拆成四份）")
check(c.normalize_site("developer.amd.com.cn") == "amd.com.cn",
      "两段式后缀（com.cn）按注册域取；*.cd 这类免费二级域见 v4 一节（保留全名）")
for u, host in [("https://github.com/x/y", "github.com"), ("https://t.co/abc", "t.co"),
                ("https://www.nodeseek.com/post-1", "nodeseek.com"),
                ("https://wwbpt.lanzouw.com/xyz", "蓝奏云"), ("https://apps.apple.com/cn/app/x", "App Store"),
                ("https://drive.google.com/file/d/1", "Google Drive")]:
    check(c.offer_of("某帖", u)["key"] is None, f"{host} 是传送/平台宿主，不构成 offer 身份")
check(c.offer_of("a", "https://a.github.io/x")["key"] != c.offer_of("b", "https://b.github.io/y")["key"],
      "多租户平台保留完整主机名：两个 pages 部署不合并")
check(c.normalize_site("laisiai.tw.cpolar.io") == "laisiai.tw.cpolar.io",
      "隧道域名（cpolar.io）不算可归一的注册域")
check(c.offer_of("muse 30亿", "https://t.co/abc 短链 https://satudigital.bot.cd/join 真目标")["site"]
      == "satudigital.bot.cd", "短链跳过、取后面的真实目标（v4：免费二级域保留全名）")

print("\n== v3 规则：静态资源与自身 CDN 不算目标 ==")
# 实测（2026-10-15）：Discourse 的 cooked 里图片常包在 <a href="...png"> 里，
# ldstatic.com（linux.do 的静态资源 CDN）因此成了 7 条不相干帖子的共同身份。
check(c.skipped_host("ldstatic.com") and c.skipped_host("cdn.ldstatic.com"),
      "linux.do 的静态资源 CDN（ldstatic.com）计入自身域名")
check(c.offer_of("某帖", "看这张图 https://img.example.com/a.png")["site"] == "",
      "纯文本里的图片链接不算推广目标")
check(c.offer_of("某帖", "图 https://img.example.com/a.png 真站 https://station-z.com/reg")["site"]
      == "station-z.com", "跳过图片后取后面的真目标")
check(c._links_from('<a href="https://ldstatic.com/x.png"><img src="x"></a>') == [],
      "容器 href 里的资源 URL 一律丢弃（cooked 的图片包裹链接）")
check(c._links_from('<a href="https://t.me/somebot?start=1">进群</a>') == ["https://t.me/somebot?start=1"],
      "正常链接照旧保留")

print("\n== v6 规则：正文声明「回复可见」时只认入口形状的 URL ==")
# 实测（身份审计）：linux.sb/23823（Zynk）正文写「链接🔗：🔒 回复后可见」，可见外链只有
# `modeloc.com/r/…` 与一份检测报告 → 被并进了 modeloc 组（3 行）。真链接被藏起来时，
# 只认「入口形状」的 URL（根路径 /v1|/api / register|sign-up|invite / t.me），
# 报表、推广位这类顺带提到的链接不做身份。
_zynk = c.offer_of("【Zynk API】平价优惠站点免费发福利",
                   "链接🔗： 🔒 回复后可见 回复本主题后即可查看这部分内容。 倍率 "
                   "https://modeloc.com/r/abc123 检测报告 https://mozhenzhen.com/reports/MZ1?from=verify", [])
check(_zynk["key"] is None, "隐藏正文 + 只有报表/推广位链接 → 不判身份（不再误并 modeloc 组）", _zynk)
check(c.target_of("api地址 https://sub.lunarfox.cn/v1  key 🔒 回复后可见", []) == "lunarfox.cn",
      "对照：/v1 端点是入口形状，仍是身份（6 条 key 分享帖靠它）", None)
check(c.target_of("base url: https://laisiai.tw.cpolar.io/v1 key: 回复后可见", []) == "laisiai.tw.cpolar.io",
      "对照：同站不同子域的 /v1 各自成身份（cpolar 多租户保留全名）", None)
check(c.target_of("注册 https://a.example.com/register?aff=x 送10刀", []) == "example.com",
      "对照：普通登记链接照旧", None)

print("\n== v4 规则：免费二级域保留全名 + 自身域按边界判断 ==")
# 审计（2026-10-15 第二轮）：`bot.cd` 上同时挂着 Zynk API 与另一个 Codex 招募站，
# 按注册域归一就把两家并成一份；而自身域用子串判断则会把 mylinux.sbsite.com 当论坛自身。
check(c.normalize_site("zynk.bot.cd") == "zynk.bot.cd"
      and c.normalize_site("codex.bot.cd") == "codex.bot.cd",
      "免费二级域（*.bot.cd）保留完整主机名，不同服务不合并")
check(c.normalize_site("console.river.ai") == "river.ai",
      "普通域名仍归一到注册域（对照组）")
check(not c.skipped_host("mylinux.sbsite.com") and not c.skipped_host("notlinux.do.example.com"),
      "自身域按域名边界判断：只是「含」linux.sb 的域名不算论坛自身")
check(c.skipped_host("linux.sb") and c.skipped_host("www.linux.sb") and c.skipped_host("api.linux.do"),
      "论坛自身的各子域照旧跳过")

print("\n== linux.do：隐身通道（v2 新增）==")
LD = '{"post_stream":{"posts":[{"username":"alice","cooked":"<p>https://station-y.com/reg 送 20 刀</p>"}]}}'
def boom(*a, **k):
    raise OSError("匿名 403")
ld_rows = [{"id": "9", "source": "linuxdo_welfare", "url": "https://linux.do/t/topic/9",
            "title": "linux.do 的帖", "created_at": "2026-10-15T09:00:00+00:00"}]
n_ld = c.annotate([dict(ld_rows[0])], boom, limit=0, stealth_fetch=lambda url, timeout=20: LD,
                  stealth_limit=1, delay=0, timeout=1, log=lambda _m: None)
probe = dict(ld_rows[0]); probe.pop("offer", None)
c.annotate([probe], boom, limit=0, stealth_fetch=lambda url, timeout=20: LD,
           stealth_limit=1, delay=0, timeout=1, log=lambda _m: None)
check(n_ld == 1 and probe.get("offer", {}).get("site") == "station-y.com",
      "linux.do 经 stealth_fetch 判出身份（site=station-y.com）", probe.get("offer"))
check(probe.get("offer", {}).get("key") == "station-y.com", "linux.do 的 offer.key 就是站点", probe.get("offer"))
check(c.content_url("linuxdo", "https://linux.do/t/topic/9") == "https://linux.do/t/topic/9.json",
      "linux.do 走 /t/topic/{id}.json 端点")
probe2 = dict(ld_rows[0]); probe2.pop("offer", None)
n_no = c.annotate([probe2], boom, limit=10, delay=0, timeout=1, log=lambda _m: None)
check(n_no == 0 and "offer" not in probe2,
      "没传 stealth_fetch 时 linux.do 不抓、不写（CI/无 scrapling 环境行为同 v1）")

print("\n== 链接提取：锚点文字 + /jump?to= 跳转（linux.sb 的真实外链形态）==")
# 实测：linux.sb 正文里外链是「锚点文字 + href」，strip_tags 后只剩「👉 TG机器人」；
# 而 href 又套了一层 /jump?to=<urlencoded> —— 只读纯文本会判不出任何 offer。
raw_lsb = fixture("linuxsb-topic-25907.html")
_body, _meta = c.body_linuxsb(raw_lsb, "https://linux.sb/topic/25907")
check(any("jojatoken.com" in u for u in _meta.get("links") or []),
      "linuxsb 夹具：/jump?to= 解码出真实外链（jojatoken.com）", _meta.get("links"))
check(c.offer_of("抽奖 周末福利", _body, _meta["links"])["site"] == "jojatoken.com",
      "判出的推广目标是 jojatoken.com 而不是 linux.sb")
frag = '<p>👉 <a href="/jump?to=https%3A%2F%2Ft.me%2Fsatudigitalbot%3Fstart%3D1">TG机器人</a></p>'
raw2 = '<div class="post-readability-content">' + frag + "</div>"
_b2, _m2 = c.body_linuxsb(raw2, "")
check(_m2.get("links") == ["https://t.me/satudigitalbot?start=1"],
      "锚点文字链接取到真实 URL 并解码查询串", _m2.get("links"))
check(c.offer_of("免费领3B Muse 额度", _b2, _m2["links"])["site"] == "t.me/satudigitalbot",
      "锚点文字形式的链接也能定出 TG 机器人（纯文本路径会漏）")
check(c.target_of("", ["//t.me/somebot?start=1"]) == "t.me/somebot",
      "协议相对链接（//t.me/...）补 https 后仍能定目标")

print("\n== Discourse JSON 的 .json 端点映射 ==")
check(c.content_url("nodeloc", "https://www.nodeloc.com/t/113917")
      == "https://www.nodeloc.com/t/113917", "nodeloc 改版后正文走主题页 HTML（无 .json）")

# nodeloc 2026-11 改版：楼主正文在 .op-body 的第一个 .prose；回复的 .prose 不进正文
NODELOC_RAW = (
    '<div class="op-body"><div class="prose"><p>NexoToken 注册送 10 刀，每日签到</p>'
    '<p><a href="https://example.com/reg">注册入口</a></p></div></div>'
    '<div class="prose"><p>这是别人的回复，不该进正文</p></div>'
)
_nb, _nm = c.EXTRACTORS["nodeloc"](NODELOC_RAW, "https://www.nodeloc.com/t/1")
check("NexoToken" in _nb, "nodeloc：楼主正文抽出来了", _nb[:80])
check("别人的回复" not in _nb, "nodeloc：回复不进正文", _nb[:120])
check("https://example.com/reg" in _nm.get("links", []), "nodeloc：正文链接被保留",
      _nm.get("links"))
check(c.content_url("vibex", "https://vibex.iflow.cn/t/topic/6716") .endswith("6716.json"),
      "vibex 走 .json 端点")
check(c.content_url("linuxsb", "https://linux.sb/topic/25907").endswith("/topic/25907"),
      "linuxsb 直接用主题页")

print("\n== offer 判定：同一份必须合并 ==")
# muse 刷屏的真实形状：标题各不相同、正文都指向同一个 TG 机器人。
muse_bodies = [
    "https://t.me/satudigitalbot?start=ref_5312014808 增加您的 Muse 配额，每个账户最高可达 30B。",
    "免费领 30 亿 muse token  https://t.me/satudigitalbot?start=ref_6242888658 然后把邀请码发给机器人",
    "tg bot 把 muse 的价格打下来了，免费领 30 亿 token https://t.me/satudigitalbot?start=ref_8795121393",
]
keys = {c.offer_of(t, b)["key"] for t, b in zip(
    ["速领30亿token，机器人灌满muse，耍疯喽", "白嫖30亿muse token", "tg bot 把 muse 的价格打下来了"],
    muse_bodies)}
check(len(keys) == 1 and None not in keys, "muse 三条不同标题 → 同一把 offer key", keys)
# 2026-10-24 口径更新（用户点名 zcode/hyxapi 两个案例）：别名命中的活动，
# key = 活动名 —— 链接帖（t.me 机器人）与只在标题里写活动名的转帖必须同一个键。
# 防误合的边界是**人工维护的别名表**（加条目要实测证据），不是"一律不许跨入口"。
check(keys.pop() == "muse",
      "key = 活动名（别名命中；品牌进 offer.brand，ref 推广号不进 key）")

print("\n== offer 判定：不同份绝不能合并 ==")
gpt_a = c.offer_of("注册送20刀 0.15倍率gpt", "https://www.primerelay.online/register?aff=X 注册进群领10刀")
gpt_b = c.offer_of("注册送10刀 0.15倍率gpt", "https://code.wahh.cloud/register 注册就送")
gpt_c = c.offer_of("注册送gpt2亿", "https://api.moremark.app/register 送2亿token")
check(len({gpt_a["key"], gpt_b["key"], gpt_c["key"]}) == 3,
      "三家不同中转站 → 三把 key（按域名区分，不按品牌）",
      [gpt_a["key"], gpt_b["key"], gpt_c["key"]])
muse_10 = c.offer_of("Muse兑换 10亿额度", muse_bodies[0].replace("30B", "10B").replace("30 亿", "10 亿"))
check(muse_10["key"] == c.offer_of("白嫖30亿muse token", muse_bodies[1])["key"],
      "同一个机器人、量值写法不同（10亿/30亿/3B）→ 同一把 key（量值不参与身份）")
check(muse_10["amount"] != c.offer_of("白嫖30亿muse token", muse_bodies[1])["amount"],
      "但量值仍被抽出来放进 offer.amount（展示/精选要用）",
      (muse_10["amount"], c.offer_of("白嫖30亿muse token", muse_bodies[1])["amount"]))
check(c.offer_of("分享一个羊毛", "正文里没有任何链接，只有一句描述")["key"] is None,
      "没有推广链接 → key 为 None（不参与折叠）")
check(c.offer_of("某站", "https://linux.sb/topic/29999 论坛自己的链接")["key"] is None,
      "论坛自身链接不算推广目标")
check(c.offer_of("某站", "https://qm.qq.com/q/abc 群链接 https://t.me/somebot?start=1")["site"]
      == "t.me/somebot", "QQ 群链接跳过、TG 机器人当目标")

print("\n== 活动级身份（2026-10-16）：一个活动多个入口 ==")
# 实测：muse 一个活动在 store 里同时是 muse.ai（官网邀请码）、t.me/satudigitalbot（电报
# 机器人）、以及别人的转帖（正文没有链接，标题只写「Muse 兑换 10亿额度」）。精选要
# 「一个活动一张卡」，站点级 key 合不掉这三种入口 —— 所以加 campaign 这一层。
muse_site = c.offer_of("muse AI免费领鸡蛋邀请码",
                       "加入后的 48 小时内兑现我的邀请码，我们就能分别获得 10 亿个词元 https://muse.ai/join")
muse_bot = c.offer_of("鸡蛋！加入频道能领30亿的token",
                      "电报加入频道可以领30亿muse的token https://t.me/satudigitalbot?start=ref_1")
muse_repost = c.offer_of("Muse兑换 10亿额度", "自己把邀请码扔给机器人,上面有教程 99积分撬动10亿额度")
check(muse_site["campaign"] == muse_bot["campaign"] == muse_repost["campaign"] == "muse",
      "官网 / 电报机器人 / 无链接转帖 → 同一个活动身份",
      [muse_site["campaign"], muse_bot["campaign"], muse_repost["campaign"]])
# 2026-10-24 口径更新：三个入口 → 同一个 key（此前站点级 key 一分为三，页面三张卡）。
# 防误合的边界 = 别名表人工维护（RULES.md v9），站点字段 offer.site 仍如实保留。
check(muse_site["key"] == muse_bot["key"] == muse_repost["key"] == "muse",
      "官网 / 电报机器人 / 无链接转帖 → 同一个 key（一个活动一张卡）",
      [muse_site["key"], muse_bot["key"], muse_repost["key"]])
check(c.offer_of("注册送20刀 gpt", "https://a-relay.example/register 送20刀")["campaign"] == "a-relay.example"
      and c.offer_of("注册送10刀 gpt", "https://b-relay.example/register 送10刀")["campaign"] == "b-relay.example",
      "别名表外的一律退回站点身份（两家 gpt 中转站不会被并成一个活动）")

# 2026-11-05 用户点名：linux.sb「HyAPI体验额度兑换-*」5 条（DeepSeek ￥10 / GPT $10 / $30 /
# $30 补充 / 哈基米），正文只有"具体兑换方式请查看主贴详情"、没有外链 → site 为空。
# 标题就是活动名，别名命中后 5 条落同一个 key，页面折成一张卡（弹窗列各面额/型号）。
hyapi_titles = [
    "HyAPI体验额度兑换-DeepSeekv4.1Flash-1017￥10卡",
    "HyAPI体验额度兑换-GPT6Astra$30卡 补充",
    "HyAPI体验额度兑换-GPT6Astra$30卡",
    "HyAPI体验额度兑换-GPT6Astra$10卡",
    "HyAPI体验额度兑换-哈基米",
]
hyapi = [c.offer_of(t, "") for t in hyapi_titles]
check({o["key"] for o in hyapi} == {"hyapi"},
      "HyAPI 系列（不同面额/型号/补充）→ 同一个活动 key", [o["key"] for o in hyapi])
check(all(o["site"] == "" and o["campaign"] == "hyapi" for o in hyapi),
      "无外链时靠标题识别活动（site 保持为空，campaign=hyapi）")
check(c.offer_of("HyAPI体验额度兑换-某卡", "https://hyapi.example/x")["key"] == "hyapi.example",
      "有外链的帖子仍按站点 key（不被标题别名劫持）")
check(c.offer_of("Hyxapi公益站", "")["key"] == "hyxapi",
      "HyAPI 别名不会误吞 Hyxapi（hyapi 不是 hyxapi 的子串）")
check(c.offer_of("羊毛分享", "正文只在结尾提了一句 muse，没有链接")["campaign"] == "",
      "站点为空时只看标题：正文顺带提到的品牌不算这个活动")

print("\n== 量值抽取的上下界 ==")
_, tok, label = c.amount_of("送 30 亿 token")
check(tok == 3e9 and label == "30亿token", "亿级 token 取值正确", label)
_, _, label2 = c.amount_of("送 $25 额度，另有 6.5e13 的数字串")
check(c.amount_of("一串乱数字 " + "9" * 20)[1] <= c.TOKEN_CAP, "token 量有上限（防数字串误抽）")
check(label2.startswith("$"), "美元与 token 比大小后取大的做标签", label2)

print("\n== 量值：单位边界 / 领取语境 / 价格语境（2026-10-15 审计）==")
# 8 行库存曾被 `…/i/4JHSM73B` 污染成「730 亿 token」；模型参数、文件大小、限速也都被
# 当成过额度。左边界 + B/M 需要 token 语境 + 优先取领取语境，三条一起解决。
for text, want_tok, why in [
        ("注册领3B token", 3e9, "3B token 是真额度"),
        ("MUSE token 免费3B TG注册机", 3e9, "token 在附近也算语境"),
        ("注册链接 https://modeloc.com/i/EXAMPLE73B", 0.0, "URL 邀请码里的 73B 不是额度"),
        ("可用模型 Qwen3.8 27B", 0.0, "27B 是模型参数规模"),
        ("下载文件 10MB，版本2.0", 0.0, "10MB 是文件大小"),
        ("模型延迟 10ms", 0.0, "10ms 是延迟"),
        ("每分钟10M吞吐", 0.0, "10M 是吞吐指标"),
        ("欢迎加入10万人社区", None, "人数不生成 token 标签")]:
    tok = c.amount_of(text)[1]
    if want_tok is None:
        check(c.amount_of(text)[2] == "", f"量值标签为空（{why}）", c.amount_of(text))
    else:
        check(tok == want_tok, f"token 取数正确（{why}）", (tok, c.amount_of(text)))
check(c.amount_of("免费领取20美元额度，月费99美元")[0] == 20.0,
      "领取语境的 20 美元胜过价格语境的 99 美元", c.amount_of("免费领取20美元额度，月费99美元"))
check(c.amount_of("需买7元套餐")[0] == 0.0, "价格语境的金额不算送的额度", c.amount_of("需买7元套餐"))
check(c.amount_of("充值送20刀")[0] == 20.0, "价格词后面跟着发放动词的照旧算", c.amount_of("充值送20刀"))

print("\n== 量值：字母紧贴的数量与「个亿」（2026-10-16 实测盲点）==")
# 真实语料里这三条都被旧边界挡掉，精选筛查时全部落进「量值不可判」：
# `注册送gpt2亿`、`再发一次dp4.1f2亿token`、`大概还有60个亿`。
for text, want_tok, why in [
        ("注册送gpt2亿", 2e8, "品牌名紧贴数量（gpt2亿）"),
        ("下课了好伤心，那就再发一次dp4.1f2亿token", 2e8, "模型名紧贴数量（f2亿）"),
        ("臭鸡蛋glm-5.3-flash，大概还有60个亿，到9点", 6e9, "口语写法「60个亿」")]:
    check(c.amount_of(text)[1] == want_tok, f"量值取数正确（{why}）", c.amount_of(text))
check(c.amount_of("注册链接 https://modeloc.com/i/EXAMPLE73B")[1] == 0.0,
      "URL 邀请码里的 73B 仍不算额度（B/M 的字母边界与 token 语境不动）")
check(c.amount_of("送个100$额度的deepseek-v4.1-flash")[0] == 100.0,
      "美元符号写在数字后面的写法（100$）也算金额",
      c.amount_of("送个100$额度的deepseek-v4.1-flash"))

print("\n== 预算按尝试计数（2026-10-15 审计：失败风暴放大请求）==")
_tmp = tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(__file__)) or ".")
_old_cache = c.CACHE_DIR
c.CACHE_DIR = _tmp
try:
    calls = []
    def _broken(url, timeout=20):
        calls.append(url)
        raise OSError("injected outage")
    rows_fail = [{"id": str(i), "source": "linuxsb_首页", "url": f"https://linux.sb/topic/{i}",
                  "title": "公益站 送额度", "created_at": "2026-10-15T09:00:00+00:00"} for i in range(1, 5)]
    n = c.annotate(rows_fail, _broken, limit=1, delay=0, timeout=1, log=lambda _m: None)
    check(n == 0 and len(set(calls)) == 1 and len(calls) == 2,
          "limit=1 时只尝试 1 行（失败重试一次），不再横扫全批", (n, len(calls), len(set(calls))))

    calls.clear()
    rows_cap = [{"id": str(i), "source": "linuxsb_首页", "url": f"https://linux.sb/topic/{i}",
                 "title": "公益站 送额度", "created_at": "2026-10-15T09:00:00+00:00"}
                for i in range(1, c.PER_SOURCE_CAP + 3)]
    c.annotate(rows_cap, _broken, limit=1000, delay=0, timeout=1, log=lambda _m: None)
    check(len(set(calls)) == c.PER_SOURCE_CAP,
          "单源上限按尝试计数（失败也占额度）", (len(set(calls)), c.PER_SOURCE_CAP))

    calls.clear()
    def _unusable(url, timeout=20):
        calls.append(url)
        return "<html>challenge page</html>" + " " * 200
    rows_ld = [{"id": str(i), "source": "linuxdo_welfare", "url": f"https://linux.do/t/topic/{i}",
                "title": "linux.do 帖", "created_at": "2026-10-15T09:00:00+00:00"} for i in range(1, 6)]
    c.annotate(rows_ld, lambda *a, **k: (_ for _ in ()).throw(OSError()), limit=0, delay=0,
               stealth_fetch=_unusable, stealth_limit=1, stealth_delay=0, log=lambda _m: None)
    check(len(calls) == 1, "隐身通道「200 但正文不可用」也占额度、也计入熔断", len(calls))

    print("\n== 正文不可用也写 offer（thin），不再每轮占预算（2026-10-16 实测）==")
    # 52 行「回复可见 / 只有一张图 / 就一句标题」的短正文，旧行为是「不写 offer」，
    # 于是每轮都被当成「没判过」重新排进预算 —— 一轮 60 条预算被它们吃掉大半。
    calls_thin = []

    def _hidden(url, timeout=20):
        calls_thin.append(url)
        return '<div class="post-readability-content">请回复后查看内容。</div>'

    rows_thin = [{"id": "9", "source": "linuxsb_首页", "url": "https://linux.sb/topic/9",
                  "title": "送个100$额度的deepseek-v4.1-flash", "created_at": "2026-10-15T09:00:00+00:00"}]
    n_thin = c.annotate(rows_thin, _hidden, limit=5, delay=0, timeout=1, log=lambda _m: None)
    check(n_thin == 0, "正文不可用不计成功（隐身通道的熔断与计数保持原样）", n_thin)
    check(rows_thin[0].get("offer", {}).get("thin") is True
          and rows_thin[0]["offer"].get("v") == c.OFFER_V
          and rows_thin[0]["offer"].get("amount") == "$100",
          "但仍写 offer（量值从标题抽：thin + $100）", rows_thin[0].get("offer"))
    calls_thin.clear()
    n_thin2 = c.annotate(rows_thin, _hidden, limit=5, delay=0, timeout=1, log=lambda _m: None)
    check(n_thin2 == 0 and not calls_thin, "下一轮不再重判、也不再重抓（TTL 到了才重判）",
          (n_thin2, calls_thin))

    print("\n== offer 过期后会重判（缓存过期不该只让缓存失效）==")
    import time as _time
    now = _time.time()
    rows_exp = [{"id": "1", "source": "linuxsb_首页", "url": "https://linux.sb/topic/900",
                 "title": "旧行", "created_at": "2026-10-15T09:00:00+00:00",
                 "offer": {"v": c.OFFER_V, "key": "old.example", "site": "old.example",
                           "amount": "", "brand": "", "at": int(now - 25 * 3600)}}]
    calls.clear()
    def _new_body(url, timeout=20):
        calls.append(url)
        return '<div class="post-readability-content">https://new.example/reg 领取测试额度三十天有效。"' + '"' * 0 + "</div>"
    n = c.annotate(rows_exp, _new_body, limit=5, delay=0, timeout=1, now=now + 1, log=lambda _m: None)
    check(n == 1 and rows_exp[0]["offer"]["key"] == "new.example",
          "过期的 offer 会被重判并换成新身份", (n, rows_exp[0]["offer"].get("key")))
    calls.clear()
    n2 = c.annotate([{"id": "2", "source": "linuxsb_首页", "url": "https://linux.sb/topic/901",
                      "title": "新行", "created_at": "2026-10-15T09:00:00+00:00",
                      "offer": {"v": c.OFFER_V, "key": "fresh.example", "site": "fresh.example",
                                "amount": "", "brand": "", "at": int(now)}}],
                    _new_body, limit=5, delay=0, timeout=1, now=now + 1, log=lambda _m: None)
    check(n2 == 0 and not calls, "没过期的 offer 不重判（否则每天白跑一遍全库）", (n2, calls))
finally:
    c.CACHE_DIR = _old_cache
    shutil.rmtree(_tmp, ignore_errors=True)

print("\n== 落盘：offer 必须活着穿过 store 写盘（字段白名单）==")
# 2026-10-15 实测踩坑：annotate 报「annotated 25 row(s)」，store 里却 0 行带 offer ——
# 写盘是按字段白名单重建 dict，新字段没进白名单就被静默丢掉。这里钉死它。
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("fetch_for_row", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fetch.py"))
fm = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(fm)
_row = {"id": "1", "title": "t", "url": "u", "tags": ["额度"], "score": 1, "source": "linuxsb_首页",
        "created_at": "2026-10-15T00:00:00+00:00", "published_verified": True,
        "offer": {"v": 1, "key": "muse|t.me/satudigitalbot", "site": "t.me/satudigitalbot", "amount": "30亿token"}}
out_row = fm.store_row(_row, "2026-10-15T01:00:00+00:00")
check(out_row.get("offer", {}).get("key") == "muse|t.me/satudigitalbot",
      "store_row 保留 offer（字段白名单里有它）", out_row.get("offer"))
_row2 = dict(_row); _row2.pop("offer")
check("offer" not in fm.store_row(_row2, "2026-10-15T01:00:00+00:00"),
      "没有 offer 的行不写这个键（保持逐字节不变）")
check(fm._row_changed({"offer": None}, {"offer": {"v": 1}}),
      "offer 的出现算「行变了」（fetched_at 要更新、要有提交）")
# 列表重抓不能把已判的 offer 弄丢（2026-10-15 实测：v2 行 143 → 85）
_prev = {"created_at": "2026-10-15T00:00:00+00:00", "published_verified": True,
         "title": "t", "url": "u",
         "offer": {"v": 2, "key": "t.me/satudigitalbot", "site": "t.me/satudigitalbot"}}
_fresh = {"id": "1", "title": "t", "url": "u", "source": "linuxsb_首页"}   # 列表行：没有 offer/created_at
fm.carry_forward(_prev, _fresh)
check(_fresh.get("offer", {}).get("key") == "t.me/satudigitalbot",
      "carry_forward：重抓的行继承上一轮的 offer（否则每轮重抓都白判）", _fresh.get("offer"))
check(_fresh.get("created_at") == "2026-10-15T00:00:00+00:00" and _fresh.get("published_verified") is True,
      "carry_forward：created_at / published_verified 照旧继承")
_own = {"offer": {"v": 2, "key": "new.example"}}
fm.carry_forward(_prev, _own)
check(_own["offer"]["key"] == "new.example", "carry_forward：新行自己判出的 offer 不被旧值覆盖")
# 输入变了（URL 或标题被编辑过）→ 不继承旧身份，留给正文层重判
_url_changed = {"id": "1", "title": "t", "url": "u2", "source": "linuxsb_首页"}
fm.carry_forward(_prev, _url_changed)
check("offer" not in _url_changed, "carry_forward：URL 变了不继承旧 offer（换推广站/改活动）")
_title_changed = {"id": "1", "title": "t2", "url": "u", "source": "linuxsb_首页"}
fm.carry_forward(_prev, _title_changed)
check("offer" not in _title_changed, "carry_forward：标题变了不继承旧 offer")

# ---------------------------------------------------------------- 合并键：活动名优先（2026-10-24）
# 由头：zcode 1024"端内领 5 亿"的活动没有任何网页链接（8+ 条帖跨 3 个源，各算各的卡）；
# hyxapi 的站点域名是 hyxware.com，转帖标题只写 "Hyxapi公益站" —— 活动名与域名不同名。
# 规则：key = 活动名（别名命中，链接帖与标题帖同一个键）→ 站点 → None。
# 品牌与量值仍然不参与（那是两条有语料教训的明文决策，不能因为这次改动回潮）。
check(c.offer_of("muse 送 30 亿", "", ("https://muse.ai/x",))["key"] == "muse",
      "合并键：muse 的链接帖 → 活动名 muse（不再用域名当键）")
check(c.offer_of("鸡蛋！！MUSE 电报领 30 亿", "", ("https://t.me/satudigitalbot",))["key"] == "muse",
      "合并键：muse 的另一个入口（t.me 机器人）→ 同一个键 muse（此前一分为二）")
check(c.offer_of("muse AI免费领鸡蛋邀请码", "", ())["key"] == "muse",
      "合并键：无链接、标题认得出活动 → 也能并进 muse")
check(c.offer_of("HyxAPI新公益站，签到10刀以上", "", ("https://hyxware.com/auth?mode=register&aff=BBpX",))["key"] == "hyxapi",
      "合并键：hyxware.com 的链接帖 → 活动名 hyxapi")
check(c.offer_of("Hyxapi公益站", "", ())["key"] == "hyxapi",
      "合并键：只在标题里写 Hyxapi（linux.do 那条未判定帖）→ 同一个键 hyxapi")
check(c.offer_of("zcode 1024端内送5亿token额度", "", ())["key"] == "zcode",
      "合并键：端内活动无链接（zcode）→ 标题里的活动名当键")
_zk = c.offer_of("快去白嫖zcode领取5亿可用glm5.3", "", ())
check(_zk["key"] == "zcode" and "5亿" not in _zk["key"] and "glm" not in _zk["key"],
      "合并键：量值与品牌仍不参与（zcode 就是键，5亿/glm 都不是）", _zk)
check(c.offer_of("某站注册送 10 刀", "", ("https://dzhsmartai.com/",))["key"] == "dzhsmartai.com",
      "合并键：没进别名表的站，行为不变（key == 站点）")
check(c.offer_of("免费领取5亿token庆祝1024节", "", ())["key"] is None,
      "合并键：无链接且标题认不出活动 → 仍是 None（等正文判定，不瞎猜）")

print("\n== 正文队列：死帖不吃预算 / 限速不算失败 / 新帖优先（2026-10-24）==")
# 由头：linux.do 待判 95 条里 44 条 >72h 老帖（最旧的已 404），按"最旧优先"每轮
# 吃光预算 → 新帖永远轮不到（hyxapi 那条就是这么漏的）；而且 429 被当失败，
# 一轮成功 1-2 条就熔断。
import urllib.error as _ue
_now = _time.time()
_TTL = 1e9      # 不让 TTL 干扰

def _row(lid, hours_ago, url=None):
    return {"id": lid, "source": "linuxdo_welfare_p1",
            "url": url or ("https://linux.do/t/topic/%s" % lid),
            "title": "测试帖 %s" % lid,
            "created_at": _dt.datetime.fromtimestamp(_now - hours_ago * 3600, _dt.timezone.utc).isoformat()}

# ① 404 → DeletedOnSource，且该行标 deleted、下一轮不再进待判队列
_calls = []
def _f404(url, timeout=20):
    _calls.append(url)
    raise _ue.HTTPError(url, 404, "Not Found", None, None)
_rows = [_row("404a", 100)]
c.annotate(_rows, _f404, limit=0, delay=0, timeout=1, now=_now, ttl_h=_TTL,
           stealth_fetch=_f404, stealth_limit=5, stealth_delay=0, log=lambda _m: None)
check(_rows[0].get("offer", {}).get("deleted") is True,
      "404 的帖子被标记 deleted（不再重试）", _rows[0].get("offer"))
check(c._offer_stale(_rows[0], _TTL, _now) is False,
      "已删帖不再进待判队列（下一轮不花预算）")
_calls.clear()
c.annotate(_rows, _f404, limit=0, delay=0, timeout=1, now=_now, ttl_h=_TTL,
           stealth_fetch=_f404, stealth_limit=5, stealth_delay=0, log=lambda _m: None)
check(len(_calls) == 0, "第二轮对已删帖零请求", len(_calls))

# ①b 普通通道（非 linux.do）的 404 也必须就地吃掉，不许把整轮 annotate 带走
# 由头：2026-11-01 05:45 / 06:45 两轮主站腿的日志里只有一行
# `[content] annotate failed (ignored): DeletedOnSource('404 https://linux.sb/topic/28500')`
# —— 一条已删的老帖把当轮 60 条正文预算全部作废（隐身通道有处理，普通通道漏了）。
_normal_calls = []
def _f_normal_mixed(url, timeout=20):
    _normal_calls.append(url)
    if "dead" in url:
        raise _ue.HTTPError(url, 404, "Not Found", None, None)
    return ('<div class="post-readability-content">站点 https://ok.example 注册送 10 刀额度</div>')
_rows = [
    {"id": "dead1", "source": "linuxsb_首页", "url": "https://linux.sb/topic/dead1",
     "title": "已删老帖", "created_at": _dt.datetime.fromtimestamp(
         _now - 1 * 3600, _dt.timezone.utc).isoformat()},
    {"id": "live1", "source": "linuxsb_首页", "url": "https://linux.sb/topic/live1",
     "title": "站点 https://ok.example 注册送 10 刀额度", "created_at": _dt.datetime.fromtimestamp(
         _now - 2 * 3600, _dt.timezone.utc).isoformat()},
]
_norm_cache = tempfile.mkdtemp()            # 别把测试正文写进真实缓存（下一轮会被当真数据用）
try:
    _old_cache_norm = c.CACHE_DIR
    c.CACHE_DIR = _norm_cache
    try:
        n_norm = c.annotate(_rows, _f_normal_mixed, limit=10, delay=0, timeout=1,
                            now=_now, ttl_h=_TTL, log=lambda _m: None)
    finally:
        c.CACHE_DIR = _old_cache_norm
except c.DeletedOnSource as exc:            # 修复前就是这个异常冒出来
    n_norm = None
    _normal_boom = repr(exc)
else:
    _normal_boom = None
finally:
    shutil.rmtree(_norm_cache, ignore_errors=True)
check(_normal_boom is None, "普通通道的 404 不再冒泡出 annotate（整轮不被带走）", _normal_boom)
check(_rows[0].get("offer", {}).get("deleted") is True,
      "普通通道的已删帖同样被标记 deleted", _rows[0].get("offer"))
check(_rows[1].get("offer", {}).get("at"),
      "同轮后面的帖照常补判（404 没有吃掉整轮预算）", _rows[1].get("offer"))
check(n_norm == 1, "返回值只数真判成功的行（已删帖不算）", n_norm)

# ② 429 → 不算失败、不放弃整轮：每行第一次 429、第二次成功 → 后面的帖仍会被处理
_per_url = {}
def _f_mixed(url, timeout=20):
    _per_url[url] = _per_url.get(url, 0) + 1
    if _per_url[url] == 1:
        raise _ue.HTTPError(url, 429, "Too Many Requests", None, None)
    return '{"post_stream": {"posts": [{"cooked": "<p>站点 https://ok.example 注册送 10 刀额度</p>"}]}}'
_rows = [_row("429a", 1), _row("429b", 2), _row("429c", 3)]
_old_cache = c.CACHE_DIR; c.CACHE_DIR = tempfile.mkdtemp()
try:
    n = c.annotate(_rows, lambda u, t=20: (_ for _ in ()).throw(AssertionError("normal path")),
                   limit=0, delay=0, timeout=1, now=_now, ttl_h=_TTL,
                   stealth_fetch=_f_mixed, stealth_limit=5, stealth_delay=0, log=lambda _m: None)
finally:
    c.CACHE_DIR = _old_cache
# 本轮遇 2 次 429 后主动收手是**有意的防封**（实测连打必定持续 429）；
# 这里要钉的是「429 不算失败」：不能被记成该行失败、也不能被写成已判定。
# 每条帖第一次都 429、第二次成功。真实策略是「连续 2 次 429 就收手」（防封）：
# 所以本轮不一定能判完全部，但必须做到 ①429 不被记成失败 ②换到下一条继续试
# ③被判成功的行真的拿到身份。
_done = [r for r in _rows if (r.get("offer") or {}).get("key")]
check(len(_per_url) >= 2,
      "429 之后换到下一条继续试（不因一条限速就放弃整轮）", _per_url)
check(all(r.get("offer", {}).get("key") for r in _done) and n == len(_done),
      "成功判出的行都有身份（429 没有被当成判定失败写进去）",
      [(r["id"], (r.get("offer") or {}).get("key")) for r in _rows])
check(all((r.get("offer") or {}).get("at") is None for r in _rows if r not in _done),
      "因 429 收手而没判的行保持“未判定”（下一轮会重试）",
      [(r["id"], (r.get("offer") or {}).get("at")) for r in _rows])

# ③ 排序：新帖优先于 >72h 老帖
_rows = [_row("old", 100), _row("new", 2), _row("mid", 40)]
_seen = []
def _f_track(url, timeout=20):
    _seen.append(url)
    return '{"post_stream": {"posts": [{"cooked": "<p>正文足够长的一行说明 https://a.example 送额度</p>"}]}}'
_old_cache = c.CACHE_DIR; c.CACHE_DIR = tempfile.mkdtemp()   # 空缓存：否则命中缓存看不到调用顺序
try:
    c.annotate(_rows, _f_track, limit=0, delay=0, timeout=1, now=_now, ttl_h=_TTL,
               stealth_fetch=_f_track, stealth_limit=1, stealth_delay=0, log=lambda _m: None)
finally:
    c.CACHE_DIR = _old_cache
check(_seen and _seen[0].endswith("/new.json"),
      "预算只有 1 条时，先判最新的帖（而不是最旧的）", _seen[:2])

print("\n== 隐身通道的墙钟预算（2026-11-24 腿超时 exit=124 的修复）==")
# 12 条隐身正文能把整轮 fetch 拖过 40 分钟腿超时（腿 exit=124）。加了墙钟预算后必须按时
# 收手，剩下的行下一轮再判 —— 正文只影响折叠，不影响入库。
_budget_cache = tempfile.mkdtemp()
_old_budget_cache = c.CACHE_DIR
c.CACHE_DIR = _budget_cache
try:
    _brows = [{"id": str(900 + i), "source": "linuxdo_welfare_p1",
               "url": "https://linux.do/t/topic/%d" % (900 + i),
               "title": "linux.do 公益站 %d" % i,
               "created_at": "2026-10-15T06:00:00+00:00"} for i in range(6)]
    _seen_calls = []

    def _slow_stealth(url, *a, **k):
        _seen_calls.append(url)
        _time.sleep(0.35)               # 每次都要起一个真浏览器
        return ('{"post_stream":{"posts":[{"cooked":'
                '"<p>注册送 10 刀 https://x%d.com/reg</p>"}]}}' % len(_seen_calls))

    _bn = c.annotate(_brows, lambda *a, **k: (_ for _ in ()).throw(OSError("no net")),
                     limit=0, delay=0, stealth_fetch=_slow_stealth, stealth_limit=6,
                     stealth_delay=0, stealth_budget_s=0.8, now=_time.time(), ttl_h=24)
    check(len(_seen_calls) < 6, "墙钟预算用尽即收手（没有把 6 条全抓）", len(_seen_calls))
    check(len(_seen_calls) >= 1, "预算内至少判到一条", _seen_calls)
    check(0 <= _bn <= len(_seen_calls), "判出条数不超过实际请求数（判定失败不计数）",
          (_bn, len(_seen_calls)))
finally:
    c.CACHE_DIR = _old_budget_cache
    shutil.rmtree(_budget_cache, ignore_errors=True)

# 普通通道的墙钟预算（2026-12-17：连续 6 轮主站腿 exit=124，py-spy 停在 annotate 的
# TLS 握手 —— 普通通道只有条数上限，网络退化时 60 条 × 40s 直接撞穿腿超时）。
_old_budget_cache = c.CACHE_DIR
_budget_cache = tempfile.mkdtemp()
c.CACHE_DIR = _budget_cache
try:
    _nrows = [{"id": str(950 + i), "source": "linuxsb_首页",
               "url": "https://linux.sb/topic/%d" % (950 + i),
               "title": "普通通道预算 %d" % i,
               "created_at": "2026-10-15T06:00:00+00:00"} for i in range(8)]
    _n_calls = []

    def _slow_normal(url, timeout=20):
        _n_calls.append(url)
        _time.sleep(0.35)               # 模拟「每条都要耗满超时」的网络退化
        raise OSError("handshake timed out")

    _n_done = c.annotate(_nrows, _slow_normal, limit=8, delay=0,
                         normal_budget_s=0.8, now=_time.time(), ttl_h=24)
    check(len(_n_calls) < 8, "普通通道墙钟预算用尽即收手（没有把 8 条全试满）", len(_n_calls))
    check(len(_n_calls) >= 1, "普通通道预算内至少试过一条", _n_calls)

    _n_calls2 = []
    c.annotate(_nrows, lambda u, timeout=20: (_n_calls2.append(u) or (_ for _ in ()).throw(OSError("x"))),
               limit=8, delay=0, normal_budget_s=0, now=_time.time(), ttl_h=24)
    check(not _n_calls2, "普通通道预算 0 = 本轮不判（不会退化成无上限）", _n_calls2)
finally:
    c.CACHE_DIR = _old_budget_cache
    shutil.rmtree(_budget_cache, ignore_errors=True)

print("\n== annotate：预算、缓存、失败跳过 ==")
tmp = tempfile.mkdtemp()
old_cache = c.CACHE_DIR
c.CACHE_DIR = tmp
try:
    rows = [
        {"id": "1", "source": "linuxsb_首页", "url": "https://linux.sb/topic/1",
         "title": "白嫖30亿muse token", "created_at": "2026-10-15T08:00:00+00:00"},
        {"id": "2", "source": "linuxsb_首页", "url": "https://linux.sb/topic/2",
         "title": "免费Muse 30亿token", "created_at": "2026-10-15T07:00:00+00:00"},
        {"id": "3", "source": "nextbuf_首页", "url": "https://www.nextbuf.com/t/3",
         "title": "别家鸡蛋", "created_at": "2026-10-15T06:00:00+00:00"},
        {"id": "4", "source": "linuxdo_welfare", "url": "https://linux.do/t/topic/4",
         "title": "linux.do 的帖（v1 不抓正文）", "created_at": "2026-10-15T05:00:00+00:00"},
    ]
    calls = []

    def fake_fetch(url, timeout=20):
        calls.append(url)
        if url.endswith("/topic/1"):
            return '<div class="post-readability-content">' + muse_bodies[0] + "</div>"
        if url.endswith("/t/3"):
            return '<div class="markdown-body"><p>http://station-x.com/reg 送 5 刀</p></div>'
        if url.endswith("/topic/5"):
            return ('<div class="post-readability-content">送 30 亿 muse token，'
                    '点此 https://t.me/satudigitalbot?start=555 进机器人领</div>')
        raise OSError("boom")            # 2 号帖：两次都失败 → 跳过、不写 offer

    n = c.annotate(rows, fake_fetch, limit=10, delay=0, timeout=1, log=lambda _m: None)
    check(n == 2, "处理了两条（1 号成功、3 号成功、2 号失败被跳过）", n)
    check(rows[0].get("offer", {}).get("key") == "muse",
          "1 号帖写入 offer key（别名活动 → 活动名）", rows[0].get("offer"))
    check("offer" not in rows[1], "抓失败的 2 号帖不写 offer（下轮再试）")
    check("offer" not in rows[3], "linux.do 不在 EXTRACTORS 里 → 不抓、不写（行为同今天）")
    check(rows[2].get("offer", {}).get("site") == "station-x.com", "nextbuf 的 offer 判定生效")

    calls.clear()
    n2 = c.annotate(rows, fake_fetch, limit=10, delay=0, timeout=1, log=lambda _m: None)
    check(n2 == 0, "第二次 annotate 不再改动任何行", n2)
    check(set(calls) == {"https://linux.sb/topic/2"},
          "只重试了当时抓失败的那条（两次尝试），命中缓存的 1/3 号帖零请求", calls)

    rows5 = [{"id": "5", "source": "linuxsb_首页", "url": "https://linux.sb/topic/5",
              "title": "新帖", "created_at": "2026-10-15T09:00:00+00:00"}]
    c.annotate(rows5, fake_fetch, limit=1, delay=0, timeout=1, log=lambda _m: None)
    check("offer" in rows5[0], "预算不挡新行（limit=1 时该行仍被处理）")
finally:
    c.CACHE_DIR = old_cache
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 量值单位与在架复核调度")
# content 的额度判断仍保留原领额度语境/价格排除/展示门槛；只补等价写法。
for text, want in [("免费送5K token", 5_000.0), ("注册领2k tokens", 2_000.0)]:
    check(c.amount_of(text)[1] == want, f"token K 单位取值正确（{text}）", c.amount_of(text))
for text in ("￥70", "¥70", "70￥", "70¥"):
    check(abs(c.amount_of(text)[0] - 10.0) < 1e-9,
          f"人民币符号前后缀都能换算为 USD（{text}）", c.amount_of(text))
for text, want in [("USD 12.5", 12.5), ("12.5 USD", 12.5)]:
    check(c.amount_of(text)[0] == want, f"USD 标识完整前后缀取值（{text}）", c.amount_of(text))
check(c.amount_of("paidUSD12") [0] == 0.0 and c.amount_of("12 USDX") [0] == 0.0,
      "USD 必须是完整标识，不能从相邻字母中误识别")
check(c.amount_of("注册送2K token") [2] == "",
      "K token 数仍受 MIN_TOKEN_LABEL 约束，不生成低量值标签")
check(c.amount_of("需买￥70套餐") [0] == 0.0,
      "新增人民币写法仍遵守价格语境排除")

import inspect as _inspect
_REVIEW_API = "review_urls" in _inspect.signature(c.annotate).parameters
check(_REVIEW_API, "annotate 提供末尾可选 review_urls / review_limit API")
if _REVIEW_API:
    _review_saved_env = {key: os.environ.get(key) for key in ("LINUXSB_ENABLED", "LINUXDO_ENABLED", "SB_ENABLED")}
    os.environ.update({key: "1" for key in _review_saved_env})
    _review_now = _time.time()
    _review_created = _dt.datetime.fromtimestamp(_review_now - 3600, _dt.timezone.utc).isoformat()
    _review_body = ('<div class="post-readability-content">测试正文长度超过三十字，'
                    '网址 https://review-target.example/register 领取额度</div>')
    _review_ld_body = json.dumps({"post_stream": {"posts": [{"cooked":
        "A sufficiently long offline review body at https://review-target.example/register with token credits"}]}})

    def _review_row(url, source="linuxsb_review", due=0, created=None, offer=None):
        row = {"id": "review-" + url.rsplit("/", 1)[-1], "source": source,
               "url": url, "title": "离线复核候选", "created_at": created or _review_created,
               "_review_due_at": due,
               "offer": offer or {"v": c.OFFER_V, "key": "old.example", "at": 0}}
        return row

    def _normal_row(url, created=None):
        return {"id": "normal-" + url.rsplit("/", 1)[-1], "source": "linuxsb_welfare",
                "url": url, "title": "新候选", "created_at": created or _review_created}

    print("-- URL 去重、正常候选优先、复核 due 轮转")
    _calls = []

    def _review_fetch(url, timeout=20):
        _calls.append(url)
        return _review_body

    _normal_old = _normal_row("https://linux.sb/topic/normal-old",
                              _dt.datetime.fromtimestamp(_review_now - 7200, _dt.timezone.utc).isoformat())
    _normal_new = _normal_row("https://linux.sb/topic/normal-new")
    _duplicate_review = _review_row(_normal_old["url"], due=0)
    _review_old_due = _review_row("https://linux.sb/topic/review-old-due", due=0,
                                  created=_dt.datetime.fromtimestamp(_review_now - 100 * 3600,
                                                                      _dt.timezone.utc).isoformat())
    _review_new_due = _review_row("https://linux.sb/topic/review-new-due", due=100)
    _dedupe_rows = [_normal_old, _normal_new, _duplicate_review, _review_new_due, _review_old_due]
    _dn = c.annotate(_dedupe_rows, _review_fetch, limit=3, delay=0, now=_review_now,
                     review_urls={r["url"] for r in _dedupe_rows[2:]}, review_limit=2,
                     log=lambda _m: None)
    check(_dn == 3 and len(_calls) == len(set(_calls)) == 3,
          "同一次 annotate 按 URL 去重且普通预算总量不超 limit", (_dn, _calls))
    check(_calls[0] == _normal_new["url"], "有复核名额时仍优先处理最新普通候选", _calls)
    check(_calls[1:] == [_review_old_due["url"], _review_new_due["url"]],
          "复核子队列先按 _review_due_at 升序，再按常规顺序打平", _calls)
    check("_review_attempted_at" not in _duplicate_review
          and _review_old_due.get("_review_attempted_at") == _review_now
          and _review_new_due.get("_review_attempted_at") == _review_now,
          "只在真正尝试的复核行上写 clock 临时字段",
          [_duplicate_review, _review_old_due, _review_new_due])

    print("-- 复核总名额、隐身通道上限、限速熔断")
    _normal_reviews = [_review_row(f"https://linux.sb/topic/nr{i}", due=i)
                       for i in range(7)]
    _stealth_reviews = [_review_row(f"https://linux.do/t/topic/sr{i}", "linuxdo_review", due=i)
                        for i in range(5)]
    _stealth_regular = [{"id": "stealth-regular", "source": "linuxdo_welfare",
                        "url": "https://linux.do/t/topic/regular", "title": "普通隐身行",
                        "created_at": _review_created}]
    _all_calls = []

    def _normal_track(url, timeout=20):
        _all_calls.append(("normal", url))
        return _review_body

    def _stealth_track(url, timeout=60):
        _all_calls.append(("stealth", url))
        return _review_ld_body

    _all_rows = _normal_reviews + _stealth_reviews + _stealth_regular
    _total_review_done = c.annotate(
        _all_rows, _normal_track, limit=20, delay=0, now=_review_now,
        stealth_fetch=_stealth_track, stealth_limit=2, stealth_delay=0,
        stealth_budget_s=60, review_urls={r["url"] for r in _normal_reviews + _stealth_reviews},
        review_limit=4, log=lambda _m: None)
    _attempted_reviews = [r for r in _normal_reviews + _stealth_reviews
                          if r.get("_review_attempted_at") == _review_now]
    _attempted_stealth_reviews = [r for r in _stealth_reviews
                                  if r.get("_review_attempted_at") == _review_now]
    check(len(_attempted_reviews) == 4 and len(_attempted_stealth_reviews) == 1,
          "普通/隐身复核合计不超 review_limit，隐身复核最多 1 条",
          (len(_attempted_reviews), len(_attempted_stealth_reviews), _all_calls))
    check(sum(kind == "stealth" for kind, _url in _all_calls) <= 2
          and len(_all_calls) <= 20 + 2,
          "复核与普通候选共用既有 normal/stealth 总预算", _all_calls)
    check(_total_review_done == len(_all_calls), "返回值仍是成功判定行数", _total_review_done)

    print("-- 关闭源、失败/429 熔断、已删帖与新鲜缓存")
    _saved_linuxsb = os.environ.get("LINUXSB_ENABLED")
    os.environ["LINUXSB_ENABLED"] = "0"
    try:
        _disabled = _review_row("https://linux.sb/topic/disabled")
        _disabled_calls = []
        _disabled_done = c.annotate([_disabled],
            lambda url, timeout=20: _disabled_calls.append(url) or _review_body,
            limit=5, delay=0, now=_review_now, review_urls={_disabled["url"]},
            review_limit=4, log=lambda _m: None)
    finally:
        if _saved_linuxsb is None:
            os.environ.pop("LINUXSB_ENABLED", None)
        else:
            os.environ["LINUXSB_ENABLED"] = _saved_linuxsb
    check(_disabled_done == 0 and not _disabled_calls and "_review_attempted_at" not in _disabled,
          "LINUXSB_ENABLED=0 时复核不发请求也不标记已尝试", (_disabled_done, _disabled_calls, _disabled))

    _saved_linuxdo = os.environ.get("LINUXDO_ENABLED")
    os.environ["LINUXDO_ENABLED"] = "0"
    try:
        _ld_disabled = _review_row("https://linux.do/t/topic/disabled", "linuxdo_review")
        _ld_calls = []
        _ld_disabled_done = c.annotate([_ld_disabled], _normal_track, limit=5, delay=0,
            now=_review_now, stealth_fetch=_stealth_track, stealth_limit=3, stealth_delay=0,
            review_urls={_ld_disabled["url"]}, review_limit=4, log=lambda _m: None)
    finally:
        if _saved_linuxdo is None:
            os.environ.pop("LINUXDO_ENABLED", None)
        else:
            os.environ["LINUXDO_ENABLED"] = _saved_linuxdo
    check(_ld_disabled_done == 0 and "_review_attempted_at" not in _ld_disabled,
          "LINUXDO_ENABLED=0 时隐身复核遵守源开关", (_ld_disabled_done, _ld_disabled))

    _fail_review = _review_row("https://linux.sb/topic/failure")
    _fail_calls = []
    def _review_fail(url, timeout=20):
        _fail_calls.append(url)
        raise OSError("injected offline failure")
    _fail_done = c.annotate([_fail_review], _review_fail, limit=1, delay=0,
        now=_review_now, review_urls={_fail_review["url"]}, review_limit=4,
        log=lambda _m: None)
    check(_fail_done == 0 and len(_fail_calls) == 2
          and _fail_review.get("_review_attempted_at") == _review_now
          and "offer" in _fail_review,
          "普通复核失败重试仍限于一行、记录尝试时刻且不误写 offer",
          (_fail_done, _fail_calls, _fail_review))

    _dead_review = _review_row("https://linux.sb/topic/deleted")
    _dead_calls = []
    def _review_deleted(url, timeout=20):
        _dead_calls.append(url)
        raise _ue.HTTPError(url, 404, "Not Found", None, None)
    c.annotate([_dead_review], _review_deleted, limit=1, delay=0, now=_review_now,
        review_urls={_dead_review["url"]}, review_limit=4, log=lambda _m: None)
    _deleted_again = c.annotate([_dead_review], _review_deleted, limit=1, delay=0,
        now=_review_now + 1, review_urls={_dead_review["url"]}, review_limit=4,
        log=lambda _m: None)
    check(_deleted_again == 0 and len(_dead_calls) == 1
          and _dead_review["offer"].get("deleted") is True,
          "404 复核标记源站已删，后续复核不请求、不复活", (_dead_calls, _dead_review))

    _cached_review = _review_row("https://linux.sb/topic/fresh-cache")
    c._cache_save(_cached_review["url"], "新鲜缓存正文支持模型API和免费领取额度，可离线重判。" * 3, {})
    _cached_calls = []
    _cached_done = c.annotate([_cached_review],
        lambda url, timeout=20: _cached_calls.append(url) or _review_body,
        limit=1, delay=0, now=_review_now, review_urls={_cached_review["url"]},
        review_limit=4, log=lambda _m: None)
    check(_cached_done == 1 and not _cached_calls,
          "新鲜正文缓存可以本地重判，但不产生源站请求", (_cached_done, _cached_calls))

    _rl_review = _review_row("https://linux.sb/topic/review-rate-limit")
    _rl_calls = []
    def _review_rate_limited(url, timeout=20):
        _rl_calls.append(url)
        raise _ue.HTTPError(url, 429, "Too Many Requests", None, None)
    c.annotate([_rl_review], _review_rate_limited, limit=1, delay=0, now=_review_now,
               review_urls={_rl_review["url"]}, log=lambda _m: None)
    check(len(_rl_calls) == 1 and _rl_review.get("_review_attempted_at") == _review_now
          and not _rl_review["offer"].get("deleted"),
          "复核429只记录尝试，不热重试、不误判删除", (_rl_calls, _rl_review))

    # 不看日志计数，直接数发给隐身 fetcher 的尝试（429 本身不重试）。
    for _case, _limited, _with_review, _want_calls in (
        ("复核429计入隐身批次的尝试上限", "review", True, 8),
        ("混合批次中普通候选429也计入隐身尝试上限", "regular-0", True, 8),
        ("纯普通隐身批次的429保持原有名额退还", "regular-0", False, 9),
    ):
        _prefix = f"https://linux.do/t/topic/budget-429-{_limited}-{_with_review}"
        _mixed_rows = [{"id": f"regular-{i}", "url": f"{_prefix}-regular-{i}",
                        "source": "linuxdo_welfare", "title": "普通隐身候选",
                        "created_at": _review_created} for i in range(8 if _with_review else 9)]
        _mixed_review = _review_row(f"{_prefix}-review", "linuxdo_review")
        _mixed_urls = set()
        if _with_review:
            _mixed_rows.append(_mixed_review)
            _mixed_urls.add(_mixed_review["url"])
        _mixed_calls = []
        _limited_url = f"{_prefix}-{_limited}.json"

        def _stealth_rate_limited(url, timeout=60):
            _mixed_calls.append(url)
            if url == _limited_url:
                raise _ue.HTTPError(url, 429, "Too Many Requests", None, None)
            return _review_ld_body

        _mixed_done = c.annotate(_mixed_rows, _normal_track, limit=0, delay=0,
            stealth_fetch=_stealth_rate_limited, stealth_limit=8, stealth_delay=0,
            review_urls=_mixed_urls, log=lambda _m: None)
        check(len(_mixed_calls) == _want_calls and _mixed_done == _want_calls - 1
              and _mixed_calls.count(_limited_url) == 1
              and (not _with_review or _mixed_review.get("_review_attempted_at")),
              _case, {"expected": _want_calls, "calls": len(_mixed_calls), "done": _mixed_done})

    _wall_review = _review_row("https://linux.do/t/topic/review-budget", "linuxdo_review")
    _wall_calls = []
    c.annotate([_wall_review], _normal_track, limit=5, delay=0,
               now=_time.time() - 100, stealth_fetch=lambda *a: _wall_calls.append(a),
               stealth_limit=3, stealth_budget_s=1,
               review_urls={_wall_review["url"]}, log=lambda _m: None)
    check(not _wall_calls and "_review_attempted_at" not in _wall_review,
          "复核同样受特殊通道墙钟预算约束", _wall_review)
    for _env_key, _env_value in _review_saved_env.items():
        if _env_value is None:
            os.environ.pop(_env_key, None)
        else:
            os.environ[_env_key] = _env_value

print(f"\n{sum(RESULTS)}/{len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)

# AI 福利日报

聚合七个中文论坛的 **AI 中转站 / 公益站 / 额度福利**帖，每小时自动抓取、去重、打标，生成一个纯静态页面发布到 GitHub Pages —— 无后端、无数据库、无人工。

**在线访问：** https://xiaopeng66.github.io/ai-welfare-daily/

[![daily-update](../../actions/workflows/daily-update.yml/badge.svg)](../../actions/workflows/daily-update.yml)

## 数据源

| 站点 | 抓取范围 |
|------|----------|
| linux.sb | 首页、福利放送、推广、抽奖、发卡；2026-11-27 恢复采集 |
| baipiao.org | 全站最新 |
| nodeloc.com | 全站最新、抽奖福利 |
| vibex.iflow.cn | 补给站 |
| linux.do | 福利羊毛 |
| nextbuf.com | 首页（全部板块混排；只能取到相对时间，见下） |
| sb.sb | AI、优惠、分享（发布时间取自主题页；本机需走境外代理） |

> nextbuf.com 的列表与主题页都只有相对时间（"17天前"、"31分钟前"），没有绝对发布时间，
> 它的 `created_at` 是按抓取时刻倒推的估算值（归整到本小时 / 当天 / 当月 1 号），
> 因此不会标为「发布时间已核实」，同一批帖的时间精度也只到这些桶。
>
> sb.sb 的列表行时间是「最后回复」，不能当发布时间；`fetch_sb()` 只为过闸门的
> 候选逐条请求主题页，取楼主头部的 `.post-time`（与页面 JSON-LD 的
> `datePublished` 一致）。大陆直连会拿到区域封锁页（HTTP 200），所以本机腿依赖
> FlClash；GitHub runner 侧已恢复采集（`SB_ENABLED=1`），被区域封锁时保留旧数据，见 RULES.md。

## 站点功能

- **两种分区**：近 24 小时 / 24 小时前，另有按日期分组的视图。
- **两个筛选维度**：按来源、按分类（标签由标题关键词自动打出）。
- **两种排序**：按匹配度、按时间。
- **重复折叠**：同一来源下标题相同的重复帖、以及正文判定为同一份福利的多条帖（如被多人转发的同一个活动），都只显示最新一条，角标 ×N 表示折叠条数。
- **「近 24 小时」实时计算**：用读者浏览器时钟判定，不是抓取时冻结的标记。
- **全站北京时间**：跨时区访问时日期分组与卡片时间一致。
- **匹配度**：标题关键词的机械匹配分，不代表推荐或背书。
- **纯静态单文件**：无 CDN、无框架、无外部依赖，可直接离线打开。
- **精选项目**：赠送/抽奖/免费三板块；额度单位统一，明确截止或上架15天到期即下架。倒计时与上新标签按当前时间计算，同源校时失败不阻塞浏览。
- **失效联动**：明确结束或404/410的原帖不再借旧缓存留在精选；有同活动的有效替补就换原帖，不重置上架日。窗口淘汰、缺正文或临时标题身份变化都不会单独触发下架。

## 使用方式

打开 https://xiaopeng66.github.io/ai-welfare-daily/ 即可，**没有登录、没有 API、没有配置**，页面自助筛选。

## 本地运行

```bash
python3 fetch.py -o data/topics.jsonl                            # 抓取（含正文层的 offer 判定）
python3 fetch.py -o data/topics.jsonl --content-limit 0          # 只抓取、不抓正文
python3 fetch.py -o data/topics.jsonl --content-stealth-limit 0  # 不抓 linux.do 的正文（免隐身浏览器）
python3 generate.py -i data/topics.jsonl -o docs/index.html      # 生成页面
```

`tests/test_content.py` 覆盖正文层（解析 + offer 判定 + 预算/缓存），离线可跑。
在架但已离开主列表的原帖通过同一次正文调度限额复核（最多4个名额，特殊通道最多1条），不增加原有总预算，不另开抓取通道。
本地发布门禁与CI均包含 `test_featured.py`、`test_featured_lifecycle.py`、`test_fetch_lifecycle.py` 和 `test_fallback_gate.py`；页面时钟与到期筛选由 `test_page_js.mjs` 离线覆盖。

| 环境变量 | 默认 | 用途 |
|----------|------|------|
| `LINUXDO_ENABLED` | `1` | 设 `0` 跳过 linux.do（CI 与 WSL 调试用） |
| `FLCLASH_PROXY_HOST` / `FLCLASH_PROXY_PORT` | `127.0.0.1` / `7890` | 代理地址；设 `FLCLASH_PROXY_PORT=0` 直连 |

## 目录结构

```
fetch.py             抓取 + 合并 + 落盘
generate.py          渲染 docs/index.html
run-update.ps1       更新入口（抓取 → 生成 → 提交）
tests/               离线测试套件、A/B 对拍及可复核语料证据
data/topics.jsonl    store：一行一个 JSON
docs/index.html      生成的站点（GitHub Pages 直接服务这个目录）
```

## 规则离线验证

`python3 tests/test_ab_rules.py` 验证 A/B 报告不会原地改写库存行，统计保留行的标签或分数变化，并逐条显示旧值与新值，且同标题不同 URL 的候选各有独立 JSONL 判定。对拍工具通过复制输入行隔离原地打标签函数；`--jsonl PATH` 对每条闸前候选及库存行用两版规则各自计算闸门、标签、分数与 URL；损坏的语料行会按行号报告并跳过，完整扫描后才写结果；`tests/evidence/rules-20261006/generate_report.py` 从 `verdicts.jsonl` 重新生成人读报告。新增规则断言还须运行 `python3 tests/test_parsers.py`（真实正反例）；正式规则评估须对同一份 `--dump-candidates` 闸前语料执行 `tests/ab_rules.py`；无标签数量不代表分类准确率。详见 [RULES.md](RULES.md)。本轮逐条差异与冻结输入见 [规则修复证据](tests/evidence/rules-20261006/REPORT.md)。

固定语料还可用 `python3 tools/ab_featured.py --evidence PATH --base SHA --lifecycle` 对比新旧精选完整生命周期（含窗口外快照），审查新增、下架、字段和摘要四张表；正文不入库。

## 更新管道

- **Windows 计划任务**（主）：住宅 IP，每小时（任务每 30 分钟触发，但两条腿只在 `:37 ±6` 窗口轮跑，与推荐页同轮次、同一次提交），包含 linux.do。
- **Hermes cron**（兜底）：无登录会话时接替计划任务，每小时 :30；窗口内轮次超过 75 分钟没出现才补跑两条腿。
- **GitHub Actions**（兜底）：每小时 `:17` 检查，不依赖本机开机，但跳过 linux.do。页面不足 3 小时即轻量结束；达到阈值才运行离线测试、重新确认远端仍停更，再抓取、生成和提交。GitHub 定时调度可能延迟或丢弃，不能保证一小时内接管。

本机两条触发链共享发布锁；Actions 的互斥组只约束云端工作流，不锁住本机。停更门和接管前复查用于减少多写者，发布器仍需处理分支前进与产物冲突。

## 免责声明

本站仅聚合各站点**公开可见**的帖子标题与链接，不镜像正文、不代理登录、不绕过任何访问控制。所有内容版权归原发帖人与原站点所有。

---

> 抓取规则、合并策略、失败处理、调度配合与踩过的坑，见 **[RULES.md](RULES.md)**。

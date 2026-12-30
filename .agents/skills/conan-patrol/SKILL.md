---
name: conan-patrol
description: 一键执行柯南框架 A 股实战组合与观察池深度巡检（多设备断点续扫 + 买卖点预警 + 巨潮高信号公告红线裁决 + 刷新可视化看板）。当用户说“跑一次柯南巡检”、“柯南巡检”、“巡检组合”、“巡检观察池”、“组合巡检”或“conan patrol”时触发。
---

# 柯南组合一键巡检技能（`conan-patrol`）

本技能让用户在任意一台同步了项目的电脑上、任意一个全新会话中，只需输入 **“跑一次柯南巡检”**，即可自动完成全套低噪、断点续扫、红线裁决闭环（0 外部 LLM API 消耗）。

## 目录自动定位规则

先确认监控目录 `<MONITOR_DIR>`（按以下优先级检查）：
1. `<workspace>/reports/monitor`（当工作区为 `conanskill` 主仓库时）
2. `<workspace>/monitor`（当工作区直接打开私有 `conan-reports` 仓库时）

记 `<REPORTS_DIR>` 为 `<MONITOR_DIR>` 的上一级目录。

## 标准 5 步巡检 SOP

### 第 1 步：同步私有库最新云端状态
- 检查 `<REPORTS_DIR>/.git` 是否存在。
- 若存在且配置了 `origin` 远程，先执行：
  ```bash
  git -C "<REPORTS_DIR>" pull --rebase --autostash
  ```
  以拉取云端 GitHub Actions 哨兵或另一台设备刚更新的 `last_scan_state.json`、`watchlist.yaml` 与历史研报。

### 第 2 步：运行断点回溯扫描（严格使用 `--mode agy` 独立书签）
- 执行扫描脚本（优先 `uv`，若环境无 `uv` 则用 `python3`）：
  ```bash
  uv run --no-project --with pyyaml python3 "<MONITOR_DIR>/monitor_scan.py" --config "<MONITOR_DIR>/watchlist.yaml" --mode agy --update-state
  ```
- **关键规则**：
  - 必须传 `--mode agy`，绝不覆盖 GitHub Actions 云端哨兵的 `sentinel` 书签；
  - 若用户指定了回溯范围（如“回溯 30 天”），追加 `--days 30`；否则脚本自动依据 `last_scan_state.json` 里的 `agy` 书签补扫自上次 AGY 深度巡检至今的全部窗口期；
  - 如沙箱拦截外网请求，按规范重试运行该采集脚本。

### 第 3 步：AGY 大脑深度红线裁决
- 读取 `<MONITOR_DIR>/latest_brief.md` 全文。
- 重点核查以下 3 类信号，并对照 `<MONITOR_DIR>/watchlist.yaml`（`<10万` 实战池）、`<MONITOR_DIR>/study_watchlist.yaml`（创业板/科创板/港股/美股学习池，默认静音不发邮件）与 `<REPORTS_DIR>/<A股|港股|美股及海外>/<代码>_<公司简称>/` 最新报告中的估值底数与一票证伪红线：
  1. **🎯 价格预警（`BUY_DEEP` / `BUY` / `NEAR_BUY` / `SELL`）**：优先裁决实战池的现价、一手金额、A/H 溢价与分层建仓/止盈纪律；若学习池有标的跌入黄金买点（`BUY_DEEP`/`BUY`），顺带简短播报供学习复盘（明确标注门槛，绝不诱导越界操作）。
  2. **📢 新增未读（`🆕 NEW`）高信号官方公告**：
     - 对每条重要公告（年报/季报、业绩预告、分红派息、回购注销、商誉减值、重大投资/并购、产销快报、转债转股/强赎、监管问询等），必要时联网检索或读取公告摘要核实关键数字；
     - 逐条给出结构化标签裁决：
       - **`🟢 正向催化 / 验收通过`**（如大额注销落地、提分红、实控人增持、产销超预期）
       - **`🟡 中性跟踪 / 轻度警戒`**（需持续观察但未触发证伪）
       - **`🔴 触发证伪红线 / 高度警报`**（如失控百亿 CapEx、大额商誉减值、毛利率破底、削减分红承诺）
  3. **⏰ 临近复盘节点（`≤14 天`）**：提醒即将到期的财报或关键事件。
- **反噪音原则**：若本次窗口期既无价格触发，也无任何新增高信号公告，简明回报 **“今日/本周期风平浪静，继续严守祖训躺平”**，仅列出距离击球买点最近的 Top 3 标的与最新 10Y 国债锚即可，绝不注水。

### 第 4 步：输出可视化看板与深度更新建议
- 附上可点击链接：
  - 可视化看板：`<MONITOR_DIR>/dashboard.html`
  - 巡检简报：`<MONITOR_DIR>/latest_brief.md`
- **月度台账回测与财报季预测记分卡**：每月首次巡检时，先运行 `python3 "<MONITOR_DIR>/ledger_backfill.py"` 刷新 `ledger.jsonl`，再运行 `uv run "<MONITOR_DIR>/ledger_backtest.py"` 并附上回测看板链接 `<MONITOR_DIR>/ledger_backtest.md`；每年 **4 月底 / 8 月底 / 10 月底**财报季首次巡检时，额外运行 `python3 "<MONITOR_DIR>/forecast_scorecard.py"` 并附上 `<MONITOR_DIR>/forecast_scorecard.md`（若尚无已披露 `fwd_fy` 样本则跳过）。
- **财报/异动复评自动分流推荐（`update` vs `deep`）**：若发现核心池或一级/二级池标的披露新财报、重大公告或价格大幅异动，按以下边界自动向用户推荐对应模式（绝不笼统全推全量重写）：
  - **推荐 `update`（≤2,000 字轻量复评，省 Token）**：仅披露常规一季报 / 半年报 / 三季报、常规分红回购落地，且未触发 🔴 红线、无商业模式/治理剧变、旧报告未满 6 个月；
  - **推荐 `deep`（全量重跑）**：满足以下任一条件——① 披露**正式年报**；② 触发 **🔴 证伪红线** 或重大并购/分拆/关税/高管剧变；③ 单季毛利/净利骤变 `>3pct`；④ 股价较旧报告涨跌 `>30%` 或砸穿买点下沿 / 冲进卖点区；⑤ 旧报告超 `6 个月` 或拟加仓至 `≥10%` 重仓前。

### 第 5 步：同步更新后的 `agy` 书签回私有库
- 若 `<REPORTS_DIR>/.git` 存在且 `monitor/` 文件有变更：
  - 先提交本地 `monitor/last_scan_state.json`、`monitor/latest_brief.md`、`monitor/dashboard.html`；
  - 提示用户（或经用户确认后）执行 `git -C "<REPORTS_DIR>" push`，确保另一台设备下次打开时无缝接力。

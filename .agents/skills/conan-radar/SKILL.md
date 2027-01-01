---
name: conan-radar
description: 柯南框架上游分市场选股雷达（按 A股 / 港股 / 美股 三份独立漏斗文件运行：左侧错杀 / 右侧加速 / 守正复利 / 宏观特例轨 + 只标记不硬滤教训探针 + 历史正反案卷回归审计）。当用户说“跑一次柯南雷达”、“跑A股漏斗”、“跑港股漏斗”、“跑美股漏斗”、“S&P500盲筛”、“跑历史案卷校准”、“校验漏斗规则”或“conan radar”时触发。
---

# 柯南框架 · 上游寻宝雷达技能（`conan-radar`）

> **三段式投研流水线定位**：
> - **上游雷达（本技能 `conan-radar`）**：按 **A 股 / 港股 / 美股** 三个独立市场分文件盲筛、教训探针自动打标，并在每份漏斗文档逐行自动标注 **`✅ deep` / `🔎 quick` / `🛑 Pass` / `⏭️ 跳过` / `🆕 未研`**（含 A+H 同公司穿透）；
> - **中游裁判（`conan-stock-valuation`）**：对选中的靶子先走默认 **`quick` 初筛**（不归档），过关（`S / 复利A` 或已进买点）再一键升级 `deep` 归档，淘汰则记入 `pass_list.yaml`；
> - **下游哨兵（`conan-patrol`）**：对入池标的做日常价格预警、公告红线裁决、财报复评自动分流（`update`/`deep`）与月度回测。

---

## 一、核心配置文件（全声明式 YAML，零改代码拓展）

监控目录 `<MONITOR_DIR>` 默认位于 `<workspace>/reports/monitor`：
1. **`funnels.yaml`**：A 股 / 港股 / 美股常驻正交轨参数与正反案例锚；
2. **`trap_detectors.yaml`**：可插拔历史教训探针库（**只标记、不硬滤**，自动将周期顶低 PE、一次性损益、扩产洪峰分流至 `🟡 复核区`）；
3. **`pass_list.yaml`**：免打扰 / Pass 簿（支持 `until` 到期日自动解除，折叠噪音但不删底表）；
4. **`historical_cases.yaml`**：历史正反案卷测试集（改参数后回归审计用）；
5. **`special_tracks.yaml`**：可退役宏观特例轨注册表（如 `ai_capex_shock_2026` 及自动退出风向标）。

---

## 二、标准操作指令（按三市场独立运行，不再跑旧版全市场合并扫描）

统一执行前缀：
```bash
RUN_RADAR="uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests python3 <MONITOR_DIR>/screen_multi_market.py"
```

### 1. 三大市场独立漏斗盲筛（固定覆盖 `<MONITOR_DIR>/funnels/` 下三份文件）

| 市场 | 命令参数 | 强制刷新缓存 | 覆盖输出文件 | 包含轨道（全市场统一 4 轨架构） |
| :--- | :--- | :--- | :--- | :--- |
| **A 股**（全市场：主板/创业板/科创板） | `--a-only` | `--refresh-a` | `funnels/A股_漏斗.md` | **4 轨**：左侧错杀 + 右侧加速 + 守正复利 + 宏观特例轨（自动按主板 0 门槛 / 10 万 / 50 万分层；当前无在役 A 股特例轨时自动留空待扩展） |
| **港股**（全港股 2,800+ 只） | `--hk-only` | `--refresh-hk` | `funnels/港股_漏斗.md` | **4 轨**：左侧深度折价 + 右侧业绩低 PEG + 守正复利（方案 A+）+ 宏观特例轨 |
| **美股**（S&P 500 全量） | `--us-only` | `--refresh-sp500` | `funnels/美股_漏斗.md` | **4 轨**：左侧错杀（台积电原型）+ 右侧加速（英伟达原型）+ 守正复利 + 宏观特例轨 |

- **说明**：① 三个市场均默认优先复用当日缓存（`cache/`），需拉最新数据时再加对应 `--refresh-*` 开关；② 用户说“跑一次柯南雷达”且未指定市场时，优先询问要跑哪个市场（或按需依次执行 `--a-only` / `--hk-only` / `--us-only`），**不再调用无参的旧版全市场合并模式**。

### 2. 离线重算、历史回归审计与特例轨体检

```bash
# ① 0 秒离线重算最新 A/美/港缓存并刷新 funnels/ 下的漏斗报告
uv run --offline --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --refresh-inbox

# ② 改参数后必跑：历史正反案卷回归审计（预警与显式权衡，不硬锁死）
uv run --offline --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --calibrate

# ③ 15 秒宏观特例轨退出风向标体检
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --check-tracks

# ④ 漏斗结构性召回诊断（仅查 bug/数据缺失/宇宙缺口，严禁为个股调阈值）
uv run --offline --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --recall-audit
```

---

## 三、Agent 解读与半自动交付纪律

1. **全量去重总表 + 本季进度透视（不截断 Top-K）**：三份漏斗文档顶部含去重候选总表（标注 `本季进度：🟢本季已研 / 🟡上季已研 / ⚪旧研 / 🆕未研`、`所在池/护城河`、`入围(总/连)` 与综合分）及末尾 `🔍 数据缺失复核`，供用户自主挑选 `quick / update / deep`（已关闭 Top-K 截断）；
2. **绝不把漏斗命中当买点**：明确提示“漏斗只抓财务形似，是否能买必须过 `conan-stock-valuation` 排雷与行业总开关核验”；
3. **两段式单真相源闭环（已废弃独立待研清单）**：所有候选状态直接沉淀在三份漏斗文档（由 `reports/` + `pass_list.yaml` 自动驱动，不再维护额外待研清单）；询问用户挑哪 1~3 只启动 `conan-stock-valuation` 默认 **`quick` 初筛**（过关再一键升级 `deep` 归档），未达买点或淘汰标的直接写入 `pass_list.yaml` 并 `--refresh-inbox` 自动打标。

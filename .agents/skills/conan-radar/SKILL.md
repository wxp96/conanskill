---
name: conan-radar
description: 柯南框架上游多市场选股雷达（三正交常驻轨：守正复利 / 左侧错杀 / 右侧加速 + 宏观特例轨 + 只标记不硬滤教训探针 + 历史正反案卷回归审计）。当用户说“跑一次柯南雷达”、“跑美股漏斗”、“S&P500盲筛”、“跑历史案卷校准”、“校验漏斗规则”或“conan radar”时触发。
---

# 柯南框架 · 上游寻宝雷达技能（`conan-radar`）

> **三段式投研流水线定位**：
> - **上游雷达（本技能 `conan-radar`）**：全市场盲筛、教训探针自动打标、去重分流，推送全新 `🟢` 增量候选；
> - **中游裁判（`conan-stock-valuation`）**：对选中的靶子做 6 步排雷、行业总开关核验与估值算买点；
> - **下游哨兵（`conan-patrol`）**：对入池标的做日常价格预警、公告红线裁决与论文漂移巡检。

---

## 一、核心配置文件（全声明式 YAML，零改代码拓展）

监控目录 `<MONITOR_DIR>` 默认位于 `<workspace>/reports/monitor`：
1. **`funnels.yaml`**：3 条常驻正交轨参数（美股 `us_archetype_funnels` / A 股 `a_archetype_funnels` / 港股通 `hk_archetype_funnels`），每条规则旁直接挂接正反案例锚；
2. **`trap_detectors.yaml`**：可插拔历史教训探针库（**只标记、不硬滤**，自动将周期顶低 PE、一次性损益、扩产洪峰分流至 `🟡 复核区`）；
3. **`pass_list.yaml`**：免打扰 / Pass 簿（支持 `until` 到期日自动解除，折叠噪音但不删底表）；
4. **`historical_cases.yaml`**：历史正反案卷测试集（用于改参数后的回归审计）；
5. **`special_tracks.yaml`**：可退役宏观特例轨注册表（如 `ai_capex_shock_2026` 及自动退出风向标）。

---

## 二、三大标准操作指令

### 1. 美股 S&P 500 全量双漏斗盲筛（推荐月度/回调期高频运行）
```bash
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --us-only
```
- 复用当日缓存可加 `--offline` 秒跑；如需强制刷新成分股与行情快照，追加 `--refresh-sp500`。
- 输出全量 4 轨报告（固定覆盖）：`<MONITOR_DIR>/funnels/美股_漏斗.md`（原始 JSON 统一存于 `<MONITOR_DIR>/cache/`）。

### 1.5 A 股全市场（主板/创业板/科创板）左侧 & 右侧双漏斗盲筛
```bash
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --a-only
```
- 复用当日东财三表缓存可加 `--offline` 0 秒重算；如需强制刷新当日三表缓存，追加 `--refresh-a`。
- 输出全量报告（固定覆盖）：`<MONITOR_DIR>/funnels/A股_漏斗.md`（自动按 `主板 0门槛 / 创业板 10万 / 科创板 50万` 分层并置顶全新增量与双轨共振；原始 JSON 统一存于 `<MONITOR_DIR>/cache/`）。

### 1.8 全港股（含非港股通，2,800+ 只）四轨盲筛
```bash
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --hk-only
```
- 复用当日缓存秒跑；强制刷新追加 `--refresh-hk`。
- 输出全量 4 轨报告（固定覆盖）：`<MONITOR_DIR>/funnels/港股_漏斗.md`（左侧 + 右侧 + 守正复利方案 A+ + 宏观特例轨）。

### 2. 历史正反案卷回归审计 & 离线刷新最新漏斗报告（改参数后必跑）
```bash
# 历史回归审计（变更影响预警与权衡校验）
uv run --offline --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --calibrate

# 0 秒离线重算最新 A/美/港缓存并刷新 funnels/ 下的最新报告
uv run --offline --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --refresh-inbox
```
- **预警与显式权衡纪律**：正样本（如 16Q2 苹果、22 底台积电、23Q4 英伟达、24 底中际旭创）预期命中且不误入复核区；反样本（如 21 底光伏顶、22 海运顶、22 英特尔）预期被拦截或标黄移入复核区。若收紧参数导致某案卷 `FAIL`，系统给出**明确提醒**而非硬锁死——由决策者显式确认“是否愿意为更严筛选承担漏掉此类样本的代价”后再决定上线。
- **直接交付**：A/港/美最新漏斗报告直接固定覆盖写入 `<MONITOR_DIR>/funnels/`，自带 `🟢全新 / 📚已归档 / 📝待研 / ⏭️Pass` 状态与主视线/复核区分栏，不再另建冗余复筛文件；**绝不自动写入 `待研究标的清单.md`**，须人工确认后再晋升。

### 3. 全市场常规复利 + 宏观特例轨退出体检
```bash
# 全市场扫描（A 股创业板/科创板 + 港股通 + 美股 S&P 500 + 宏观特例轨）
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py"

# 15 秒宏观特例轨退出快速体检
uv run --no-project --with akshare --with yfinance --with pandas --with pyyaml --with requests \
  python3 "<MONITOR_DIR>/screen_multi_market.py" --check-tracks
```

---

## 三、Agent 解读与交付纪律

1. **先看 `🌟 本期优先聚焦区`**：优先向用户汇报已自动扣除 `reports/` 已归档、`待研究标的清单.md` 已在列、`pass_list.yaml` 免打扰与 `🟡` 复核区后的 **全新 `🟢` 增量与 `🔥` 双轨共振标的**；
2. **绝不把漏斗命中当买点**：必须明确提醒“漏斗只抓财务形似，是否真能买必须移交 `conan-stock-valuation` 核验行业总开关与护城河”；
3. **半自动闭环**：询问用户哪些新面孔需要收入 `待研究标的清单.md`、哪些需要加入 `pass_list.yaml` 免打扰、以及是否直接挑 1~2 只启动 `conan-stock-valuation` 深度体检。

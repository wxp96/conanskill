# `conan-stock-valuation` Skill 完全体升级路线（To-Do List）

> 目标：将基于多行业公开投研案例沉淀的柯南价值估值框架，从“纯文字方法论 V1”升级为“**带实时取数工具 + 确定性估值计算器 + 防过期动态口径 + 护城河/管理层定性内核 + 跨市场公告巡检**”的实战级股票分析 Skill。

---

## Phase 1：阶段 5 —— 5 期跨行业留出集盲测校准
- [x] **1.1 闭卷盲考**：在不读取 `data/holdout/` 原文的前提下，使用初版 `skills/conan-stock-valuation/` 结合公开财报数据，独立输出 5 份盲测报告至 `data/eval/`：
  - `042` 海康威视（`2026-10-02`）→ [blind_042_hikvision.md](data/eval/blind_042_hikvision.md)
  - `049` 中国海油（`2026-10-22`）→ [blind_049_cnooc.md](data/eval/blind_049_cnooc.md)
  - `052` 福耀玻璃（`2026-11-01`）→ [blind_052_fuyao.md](data/eval/blind_052_fuyao.md)
  - `055` 海尔智家（`2026-11-10`）→ [blind_055_haier.md](data/eval/blind_055_haier.md)
  - `057` 中国平安（`2026-11-17`）→ [blind_057_pingan.md](data/eval/blind_057_pingan.md)
- [x] **1.2 五维度 Diff 校准**：对照 `data/holdout/` 原视频逐字稿，逐一比对分析顺序、遗漏关键指标、估值模型松紧度、排雷视角与结论方向，输出 [data/eval/diff_report.md](data/eval/diff_report.md)。
- [x] **1.3 方法论补丁**：已将盲测提炼的 5 项通用方法论补丁（逆向 DCF 反推隐含增速、周期可比商品均价年份成交锚+商品底价双锚、去极值历史 PE 均值折价、保险营运利润分红口径+净投资收益率、存量硬件端侧 AI 溢价/汽配就近建厂/本土并购出海法则）更新至 `skills/conan-stock-valuation/`。

---

## Phase 2：解耦时点静态数据 + 补强反方证伪视角
- [x] **2.1 清理 2026H2 静态时点锚定**：已为 `SKILL.md`、`valuation-models.md`、`industry-matrix.md`、`case-studies.md` 添加 `[历史案例·2026H2]` 显式声明与标签，并将国债利率、利差预警、扩产周期、行业渗透率、官方存栏红线与海外 CapEx 改写为动态口径；在 `checklist.md` 增加动态基准防过期核查。
- [x] **2.2 新增《反方视角 / 潜在踏空风险》模块**：已在 `SKILL.md` 标准输出模板及 `checklist.md` 强制要求报告末尾列出 2~3 条超预期爆发路径。
- [x] **2.3 补充跨 Skill 协同说明**：已在 `SKILL.md` 注明与 `financial-data`（双源财务校验）及 `investment-research` / `management-deep-dive`（重仓与长线护城河深研）的配合调用建议。

---

## Phase 3：为 Skill 配备“眼睛”（自动取数）与“计算器”（精确算账）
- [x] **3.1 新增 `skills/conan-stock-valuation/scripts/fetch_stock_data.py`**：
  - 使用 PEP 723 内联依赖头独立运行（不耦合主工程 PyTorch 环境），已接入腾讯行情、`akshare`（百度 5Y/10Y PE/PB 分位、新浪财务摘要、东财三表、分红历史、中美国债 10Y 收益率）与 `yfinance`（港/美股）；内置单接口容错隔离与 `~/.cache/conan_stock_data/` 当日缓存，并实盘跑通 `600519`（A 股）、`00700`（港股）、`AAPL`（美股）。
- [x] **3.2 新增 `skills/conan-stock-valuation/scripts/valuation_calc.py`**：
  - 零第三方依赖（纯 Python 标准库），实现 `roe-pb`、`total-return`、`sotp`、`dcf`（正算+逆向反推 $g$）、`peg`、`hist-pe`、`hk-yield` 共 7 大计算器并输出三档敏感性矩阵，全部通过柯南原视频 7 项基准算例回归验算。
- [x] **3.3 在 `SKILL.md` 更新脚本调用工作流**：已规定分析个股时先跑 `fetch_stock_data.py` 取底数、再调 `valuation_calc.py` 算账，并补齐 `scripts/` 工具路由。

---

## Phase 4：全局安装上线 & 真实个股端到端实战验收
- [x] **4.1 全局安装 Skill**：已将 `skills/conan-stock-valuation/` 完整同步至本机全局目录 `~/.gemini/config/skills/conan-stock-valuation/`，并在 `/tmp` 独立工作目录验证脚本无耦合可移植运行。
- [x] **4.2 端到端实战验收**：已对用户关注个股 **云铝股份 (`000807.SZ`)** 走完“自动取数 → 同行对比 (`601600`/`000933`) → 排雷 Checklist → 4 大 Python 模型估值与双重压测 → 反方视角报告”全流程，报告已输出至 `reports/000807_云铝股份/2026-11-25_柯南框架估值分析.md`。

---

## Phase 5：后续演进 —— 海外市场（港股 / 美股）官方公告获取与自动监控
- [ ] **5.1 港股官方公告抓取（HKEX 披露易）**：
  - 在巡检脚本 `monitor_scan.py` 中接入港交所披露易（HKEXnews）官方检索接口，覆盖 `study_watchlist.yaml` 港股标的（优先保障 8 万实战第 5 核 **腾讯控股 `00700.HK`**，以及安踏、中海油 H 等）；
  - 复用降噪过滤与高信号词库（`回购 / 翌日披露报表 / 业绩 / 派息 / 关连交易 / 股本变动 / 盈利警告`），自动提取 PDF 直达链接并写入 `latest_brief.md` 与 `dashboard.html`。
- [ ] **5.2 美股官方监管文件监控（SEC EDGAR）**：
  - 接入 SEC EDGAR 官方免费 JSON API（合规配置自定义 `User-Agent` 与限速重试），按 CIK 自动监控美股核心标杆（`NVDA / VST / NEE / BRK-B / MSFT / GOOGL` 等）的最新监管披露；
  - 聚焦高信号表单：**`8-K`**（重大事件/业绩/并购）、**`10-Q / 10-K`**（季报/年报）、**`Form 4`**（高管/董事内幕增减持）与 **`SC 13D / 13G`**（大股东举牌与仓位变动），自动过滤常规例行申报噪音。
- [ ] **5.3 跨市场告警分级与实盘核精准推送**：
  - 在 `monitor_scan.py` 中支持按标的单独配置告警级别（例如将美股粉单持仓核心 **`00700.HK / TCEHY`** 升级为高信号公告与买点邮件推送），其余海外学习观察池继续保持默认静音，实现“A 股巨潮 + 港股披露易 + 美股 SEC EDGAR”三市场统一战情室闭环。

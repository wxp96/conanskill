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

---

## Phase 6：长期知识库增量维护与投研素材筛选标准（按需迭代，不刻意堆砌）

> **维护原则**：当前 `conan-stock-valuation` 已具备较高实战成熟度，无需刻意批量采集资料；仅在日常遇到高信号素材或研究空白行业标的时按需补充，遵循**“铁打的尺子（永恒行业共性/财务法医）+ 流水的数（实时检索）”**双层架构。

- [ ] **6.1 优先补齐的 4 块空白行业拼图（`references/industry-matrix.md`）**：
  - **互联网平台 / 电商 / 本地生活 / SaaS**：GMV 与货币化率（Take Rate）、本地生活履约壁垒、SaaS 的 ARR / 净留存率（NDR）/ 获客回收期（CAC Payback）；
  - **线下连锁消费（商超 / 餐饮 / 酒店 / 黄金珠宝）**：单店模型（UE）与回本周期、同店增速（SSSG）、直营 vs 加盟坪效、存货周转与金价对冲机制；
  - **医疗服务 & OTC 消费医疗**：连锁专科医院（眼科/牙科/体检）客单价×复购×获客成本、品牌 OTC 渠道库存周期与提价天花板；
  - **航运（集运/干散/油运）与港口 / 高速公路**：集运在手订单运力比（Orderbook）、港口费率壁垒、高速特许经营剩余年限与改扩建重置成本。
- [ ] **6.2 高信号投研素材筛选雷达（值得纳入 `media2md` 蒸馏）**：
  1. **硬核财务法医 / 会计附注深挖型（S 级）**：专挖三表勾稽与附注隐蔽雷区（票据贴现美化 OCF、存货跌价猫腻、在建工程延迟转固、研发资本化、关联交易与少数股东暗账），10 年不过时；
  2. **商业模式与垂直产业链解剖型（S 级）**：不喊多空、不拍目标价，专拆生意成本曲线、上下游定价权博弈与现金流沉淀位置；
  3. **大白马坠落 / 暴雷案例复盘型（A 级）**：复盘历史知名公司走下神坛前 1~2 年财报已暴露的领先征兆，沉淀为 `checklist.md` 一票否决红线；
  4. **跨周期 / 海外成熟市场镜鉴型（A- 级）**：讲清行业从成长期切入成熟期的估值切换规律，或提供美股/日股成熟龙头横向照妖镜。
- [ ] **6.3 低价值噪音过滤清单（直接划走）**：
  - 纯财报数字念稿播报（脚本取数更快更全）、纯点位画线/情绪喊单、宏大叙事/政策猜谜小作文、缺乏同行对照与数据证伪的单边死多/死空。
- [ ] **6.4 30 秒快速筛选口诀（满足任意 2 条即值得收录）**：
  1. 把当年具体股价和财报数字全删掉，剩下的方法论 **5 年后还有用吗**？
  2. 内容有没有翻到**现金流量表、资产负债表附注**，或讲透**上下游定价权博弈**？
  3. 拆解的行业是不是上面 **6.1 尚未补齐的空白拼图**？

---

## Phase 7：上游寻宝雷达（`conan-radar`）—— 三正交漏斗 + 教训探针 + 历史案卷审计

> **架构铁律**：与中游单股裁判 `conan-stock-valuation`、下游日常哨兵 `conan-patrol` 保持物理与逻辑解耦；100% 复用 `reports/monitor/screen_multi_market.py` 底层采集引擎，常驻漏斗锁死 **3 条正交轨**（+ 1 条可退役宏观特例轨），防轨道膨胀与过拟合。

- [x] **7.1 规则手册升级（V2.2 文档先行）**：
  - ✅ 已更新 [reports/柯南框架多市场漏斗规则手册.md](reports/柯南框架多市场漏斗规则手册.md) 至 `V2.2`，正式确立「**3 条常驻正交轨**（守正复利轨 / 左侧错杀轨 / 右侧加速轨）+ **宏观特例轨**」总架构；
  - ✅ 已沉淀三大历史牛股黄金捕获节点（左侧周期底 / 右侧业绩击穿估值 / 中段恐慌回归常态）、美股 S&P 500 双漏斗精确参数、反刻舟求剑铁律与正反案例锚。
- [x] **7.2 声明式轨道与教训探针配置化（`funnels.yaml` + `trap_detectors.yaml`）**：
  - ✅ 已新增 [reports/monitor/funnels.yaml](reports/monitor/funnels.yaml)（抽离 S&P 500 双漏斗参数并直挂正反案例锚）与 [reports/monitor/trap_detectors.yaml](reports/monitor/trap_detectors.yaml)（5 大“只标记、不硬滤”通用教训探针）；
  - ✅ 已接入 `screen_multi_market.py` 并在 506 只 S&P 500 缓存上离线实跑验真：自动将周期顶低 PE（`SNDK`/`MU`/`WDC`/`STX`/油气）、一次性损益异动（`HON`/`FIS`）与高 CapEx 扩产（`CEG`/`GOOGL`）分流至 `🟡 复核区`，`CRM`/`INTU`/`NVDA`/`APP`/`VRT`/`FIX`/`APH`/`FICO`/`TDG`/`LLY` 清晰置顶 `🟢 主视线优先区`。
- [x] **7.3 控量分流与免打扰机制（增量视图 + `pass_list.yaml`）**：
  - ✅ 已新增 [reports/monitor/pass_list.yaml](reports/monitor/pass_list.yaml)（支持到期日自动解除）；
  - ✅ 已在 `screen_multi_market.py` 接入 `reports/` 自动归档扫描 + `待研究标的清单.md` 自动查重 + `pass_list.yaml` 过滤，报告顶部新增「🌟 本期优先聚焦区（🟢 全新增量 + 🔥 双轨共振）」，底表继续全量不截断归档。
- [x] **7.4 历史正反案卷审计库（`historical_cases.yaml` + `--calibrate`）**：
  - ✅ 已新增 [reports/monitor/historical_cases.yaml](reports/monitor/historical_cases.yaml)（首批 3 正：`2022Q4_TSM`/`2023Q4_NVDA`/`2024Q4_300308` + 3 反：`2021Q4_PV_PEAK`/`2022Q2_SHIPPING_PEAK`/`2022Q3_INTC_TRAP`）；
  - ✅ 已实现 `screen_multi_market.py --calibrate` 一键回归测试并实跑 **6/6 全部通过**。
- [x] **7.5 封装工作区伴生 Skill（`.agents/skills/conan-radar/SKILL.md`）**：
  - ✅ 已创建 [.agents/skills/conan-radar/SKILL.md](.agents/skills/conan-radar/SKILL.md)，与中游 `conan-stock-valuation`、下游 `conan-patrol` 物理与逻辑解耦，正式闭环三段式投研流水线。
- [x] **7.6 跨市场原型轨适配（A 股 & 港股通差异化参数，写入 `funnels.yaml`）**：
  - ✅ 已在 [reports/monitor/funnels.yaml](reports/monitor/funnels.yaml) 补齐 `a_archetype_funnels`（A 股 100~120亿 CNY 市值、硬制造营利 ≥10%~12%、有息债/商誉/3年净现比排雷）与 `hk_archetype_funnels`（港股通 ≥200亿 HKD、PE 更严、FCF 率 ≥6% 补偿流动性折价与 20% 红利税），并在 `evaluate_single_archetype_case()` 及 `--calibrate` 中完成跨市场验真。

---

## Phase 8：v1.9 回测闭环与预登记评估里程碑（2027-05 ~ 2027-11）

> **评估铁律**：所有调参门槛与样本外切分规则已冻结于 [柯南框架 v1.9 预登记评估与反过拟合协议（冻结版）](docs/EVALUATION_PROTOCOL_v1.9.md)，在客观真值落地前严禁后视调参。

- [x] **8.0 回测底座防偏差升级（`v1.9.3` 已落地）**：
  - ✅ `reports/monitor/ledger_backtest.py` 已升级为**不复权价判定买卖点触发**（防高息股前复权误触发）+ **含息复权价算收益** + **按 `(symbol, quarter)` 去重保留每季最后一篇**（防多版本重复计权）+ 新增 **`verdict_zone`** 与 **`framework_version`（`<=1.8` 对照组 vs `>=1.9` 样本外）** 切分表。
- [ ] **8.1 [2027-05 · FY2026 年报后] 首次基本面预测误差评估**：
  - 持仓与击球区标的补齐 `fwd_*` 后运行 `python3 reports/monitor/forecast_scorecard.py`；
  - 仅当某护城河/行业分组 `n ≥ 8` 且同号 Bias `|bias| > 10%` 时，在 `qualitative-moat.md` 增加预测折扣提示，否则保持不动。
- [ ] **8.2 [2027-07 起每季] `shadow.garp` 影子观察轨评估**：
  - 检查 `reports/monitor/shadow_hits.jsonl` 运行 ≥2 季后的样本外表现；仅当 `n ≥ 10` 且命中日后 6M 超额收益中位数 `> 0` 时，提交拍板转为守正复利轨 OR 分支。
- [ ] **8.3 [2027-11 起每季] 12M 前瞻收益与买卖点命中回测**：
  - 运行 `uv run reports/monitor/ledger_backtest.py`，重点检视 `framework_version >= 1.9` 样本外记录按 `verdict_zone` 分组的超额收益与胜率；
  - 仅当某护城河组 `n ≥ 20` 且 `低估配置` 组连续 2 期超额胜率 `< 50%` 时，才讨论微调 `ladder` 倍数 `±0.02`。
- [ ] **8.4 [2027-11 年度复盘] 错失大牛股两桶复盘（屏蔽小票/亏损妖股）**：
  - 先过体量与真业绩过滤阀（A 股期初市值 ≥150亿 / 港股 ≥200亿 HKD / 美股 S&P 500，且 `净利润 > 0`、`净利润同比 > 0`、12M 涨幅 ≥50%），再分两桶归因：
    - **A 桶（漏斗未抓到）**：从未进过同期 `funnel_history.jsonl` → 查首个未通过指标，分辨结构缝隙 vs 不可预测黑马；
    - **B 桶（漏斗抓到但被放进 `pass_list.yaml`）**：复盘 ROI 最高的一桶，回看当时 `reason` 检验是估值纪律正确还是护城河误判。


---
name: conan-stock-valuation
description: 柯南股票基本面与估值分析框架（Conan Stock Valuation，基于多行业公开财报案例方法论沉淀与跨行业盲测校准），对 A 股、港股或美股个股及板块进行生意属性定性、ROE 杜邦与自由现金流排雷、分行业估值锚定与风险收益比评估。
---

# 柯南框架 · 股票基本面与估值分析系统

> **核心定位**：先把公司当作**一门真实生意**来拆解（商业模式 → 行业格局 → 财务质地 → 排雷红线 → 确定性估值 → 仓位/交易匹配），再决定是“吃股息、等反转、追成长，还是直接一票否决”。
> **路径约定**：下文 `<SKILL_DIR>` 指本 `SKILL.md` 所在目录（默认 `~/.gemini/config/skills/conan-stock-valuation`）。

---

## 一、实时数据铁律（严禁财报幻觉）

分析任何具体股票前，**必须先检索并核验最新真实财务与行情数据**，严禁凭预训练记忆编造历史财报或现价：
1. **自动取数（必执行）**：先运行 `uv run <SKILL_DIR>/scripts/fetch_stock_data.py --symbol <CODE> --years 5 [--peers <P1,P2>]` 获取近 5 年财务体检表（营收/净利/扣非/ROE 杜邦/OCF/CapEx/FCF/D&A/现金/应收存货/负债/商誉/分红回购/股本）、实时估值分位、10Y 国债 $r_f$ 及波动体检；缺失细项（分部收入、产能利用率等）再检索补充。
2. **穿透市场当前交易预期（防刻舟求剑）**：实时检索**近 1~3 个月**财报电话会、政策/税负/合规变动及机构多空分歧，回答“**当下股价究竟在交易哪 1~3 个核心基本面预期**”。
   - *Token 隔离纪律*：如环境支持子 agent（如 `research`），委派子 agent 完成联网检索，仅带回 **≤800 字**的“1~3 个核心多空矛盾 + 来源链接 + 日期”，不将检索原文引入主上下文；不支持时检索次数上限 6 次。
3. **缺失与动态基准**：未查证数据显式标注 **“待核查”**；`references/` 中标注 `[历史案例·2026H2]` 的静态数字仅作示例，实战须按最新公开数据重算。
4. **跨 Skill 协同**：关键数据双源核对可配合 `financial-data`；重仓/超长线治理验证可配合 `investment-research` 或 `management-deep-dive`。

---

## 二、表达 DNA 与第一性原理

- **表达 DNA**：通俗直白、重数据实证、善用**同行照妖镜**，拒绝喊单；永远先问“你买这只股票图什么（吃股息 vs 赚股价上涨）？”
- **四条第一性原理**：
  1. **行业好 ≠ 公司赚钱 ≠ 股东赚钱**：穿透竞争壁垒、技术迭代成本与股权稀释。
  2. **PE/PB 看价格，ROE 看质地，自由现金流看含金量**：受限留存利润（银行）与可自由派现利润（茅台）定价截然不同。
  3. **股市里的便宜都有代价**：见到极低 PE/高股息先反问“市场在定价什么悲观终局”，防价值陷阱与流动性折价。
  4. **总回报三因子**：`长期年化 ≈ EPS 增速 + 分红复投股数增速 + PE 估值变动`。

---

## 三、报告模式（默认两段式：`quick` 初筛不落盘 → 过关再一键 `deep` 归档）

- **`quick`（默认 · 新票初筛，不自动写文件归档）**：≤6,000 字，直接在对话中输出：结论卡（含护城河 `S/复利A/周期A/分叉A/B` 与波动体检）→ 生意与当前交易预期（≤5 条）→ 排雷结论（只列触发项）→ `batch` 估值汇总表与赔率参考 → 5 档买卖点阶梯 → 3 条证伪信号 → 镜子测试。
  - **防噪音分流**：若结论为 **排雷 Pass**，或 **`周期A / 分叉A / B级` 且未进入买点区**（也非已持仓标的），直接结束不归档；记一行至 `reports/monitor/pass_list.yaml` 防重复研究，对非排雷 Pass 的标的**同步写入结构化 `moat_grade`、`buy_zone`、`fair_value`**（供 `monitor_scan.py` 后台静默扫价，未来暴跌砸进买点时自动弹窗提醒升级 `deep`）；**铁律：任何 `S 级` 严禁落入 `pass_list.yaml`**，`quick` 检出后必须升级 `deep` 归档并按市场永久驻留 `watchlist.yaml` 或 `study_watchlist.yaml`（除非后续财报复评降级且满足移出条件）。
  - **一键升级 `deep`**：若标的为 **`S 级 / 复利 A`**，或 **`周期A / 分叉A / B级` 已跌入买点拟下注（或已持仓待做年报分叉复核）**，文末主动询问用户是否“展开 `deep` 归档”——用户确认后直接复用本轮已拉取的财报与 `batch` 算账结果（**零重复取数、零重复算账**），补齐同行长表、正常化桥接、C3 尾部与对称双视角并落盘归档。
- **`deep`（用户直接指定“深度/完整/deep”或由 `quick` 升级时）**：按第六节完整 6 节模板输出并归档至 `reports/<市场>/<代码>_<简称>/<YYYY-MM-DD>_柯南框架估值分析.md`，落盘后**必须自动完成三件事**：① 若该股未登记于 `reports/monitor/archive_meta.yaml`，补录其 `{sector, provisional_moat, note}`；② 运行 `.venv/bin/python reports/monitor/build_archive_index.py` 刷新 `reports/研究档案总览.md`；③ 同步登记 `reports/ledger.jsonl`（schema v3：`verdict` 由 `ladder --price` 派生，必填 `fwd_fy / fwd_rev_g_pct / fwd_np_yi / fcf_basis / iv_growth_pct / div_yield_pct / framework_version`，中性锚变动 `>5%` 须填 `neutral_change_reason` 且“股价变化”非合法理由）。
- **`update`（常规季报轻量复评）**：≤2,000 字，仅输出“5 维论文漂移表 + 变化的财务/估值数字 + 更新后的买卖点”，新增日期文件，不重写未变化章节。**适用边界**：仅用于“核心逻辑未变、只换新一期常规季报数字”；凡遇**正式年报、重大黑天鹅/治理或商业模式剧变、单季毛利/净利骤变 >3pct、股价较旧报告涨跌 >30%、旧报告超 6 个月、框架大版本升级或准备重仓（≥10%）前**，必须强制升级为全量 **`deep`** 模式。

---

## 四、标准 6 步估值分析 SOP

1. **Step 1 · 生意拆解与市场当前交易预期**
   - 拆出核心收入结构、商业模式四维（资产轻重 × 毛利高低 × 迭代快慢 × 定价权）与 1~2 个核心外部变量；标定**信息丰富度（A/B/C）**（A 级巨头强制反问“聪明人为什么不买/做空”）。
   - 写清当前股价正在交易的 **1~3 个核心多空矛盾**，据此决定 Step 5 估值分子是否提前压力测试。
2. **Step 2 · 行业定位与同行照妖镜**
   - 通过 [references/industry-matrix.md](references/industry-matrix.md) 索引，**仅读取与标的匹配的 1 个分行业文件**（跨界最多 2 个），明确处于增量扩张期还是存量博弈期（存量期只看最头部）。
   - 拉 1~2 家国内外一线同行做横向对照（`fetch_stock_data.py --peers`），区分行业共性与自身掉队；**双口径纪律**：同行表保留表观 PE 作客观底座，若脚本输出「库内同财报期复用」常态 PE 则须**并列展示 `表观 / 常态`**（若触发跨新财报期熔断或库外盈利结构异常预警，仅对该同行按需核查，不盲目重扒全部同行）。
3. **Step 3 · 财务质地与含金量验证**
   - 核验连续多年 ROE（>20% 顶尖、>15% 优秀、<8% 较差）与杜邦拆解（净利率 > 周转率 > 权益乘数；区分无息经营负债与高危有息负债）；穿透扣非/归母与 OCF/FCF 含金量。
4. **Step 4 · 排雷红线一票否决（先排雷，后深挖）**
   - 对照 [references/checklist.md](references/checklist.md) 逐项排查商誉占比（>30%）、现金流失血、虚假低 PE、掏空式高股息、股权稀释、管理层诚信与跨市场摩擦；**踩中致命红线直接 Pass**。
   - 仅对通过排雷的标的按需读 [references/qualitative-moat.md](references/qualitative-moat.md)，输出**护城河定级（`S / 复利A / 周期A / 分叉A / B` + 趋势）**与**管理层体检（`A/B/C` + 承诺兑现率）**。
5. **Step 5 · 确定性批量估值与安全边际（严禁心算）**
   - 按商业模式从 [references/valuation-models.md](references/valuation-models.md) 选取 **1 个核心主模型 + 1~2 个正交校验模型**（禁止 7 模型堆砌；校验偏差 `>±15%` 须解释），严守 **FCF 三口径铁律**（FCFE 仅用 `owner_fcf`、FCFF 须传 `--net-debt` 与 `--minority`、美/港科技及大额 SBC 创新药扣 SBC）、`C1/C2/C3` 护栏、**情景内 `r`/`g` 一致 + 终值再投资校核** 纪律。
   - **优先一次批量算账（省轮次不缩水深度）**：将所有模型组织为 JSON spec，通过 `python3 <SKILL_DIR>/scripts/valuation_calc.py batch --spec -`（stdin 传入，免留垃圾文件；或传路径）**一次调用跑完**（支持 `wacc` / `dcf` / `roe-pb` / `total-return` / `terminal-pe` / `rim` / `pev` / `fade` / `sotp` / `cyclical` / `peg` / `hist-pe` / `hk-yield` / `scenario` / `ladder`）。**铁律**：`batch` 仅用于压缩工具调用轮数，严禁借此缩水 `deep` 报告第 4 节——必须完整展开正常化利润/FCF 桥接、各模型三档价格与较现价空间表、核心定价矛盾裁决、C3 离散尾部单列及可直接复跑的完整 `batch` JSON 复现卡。
   - **唯一中性锚口径铁律（严禁口径打架）**：全篇报告只能有一个**综合中性价值**（与报告头 5 档严格单调坐标完全一致）；单一模型产出统一称“`<模型名>基准测算值`”（如 `SOTP 15x 测算值`、`DCF 基准值`、`RIM 理论值`），并在 4.3 节显式交代如何由各模型收敛到最终综合中性锚。
   - **A+H 双重上市单报告双套锚铁律（严禁机械汇率照搬）**：A+H 标的只归档一份主报告、YAML 只维护一条记录，但**强制独立测算两套完整估值锚**——A 股（CNY：`buy_zone / fair_value / sell_zone`）与 H 股（HKD：`h_buy_zone / h_fair_value / h_sell_zone`）。单列「A/H 跨市场比价与双套买卖点对照卡」（A/H 现价、AH 溢价率及自身历史分位、`hk-yield` 扣 20% H 股 / 28% 红筹居民企业港股通红利税后股息率、结合该股结构性 AH 折价与离岸流动性溢价独立锚定的 H 股买点/中性/卖点，以及买 A/H 裁决）；严禁直接用 `A股锚 ÷ 汇率` 机械照搬到港股。
6. **Step 6 · 分层结论、护城河挂钩买卖点、睡眠过滤器与镜子测试**
   - 按资金目的分层（稳健收息 / 困境反转 / 景气成长 / 回避），**5 档买卖点与 `verdict` 由 `ladder --price` 派生并硬校验严格单调**（高息/周期股或结论覆盖须写 `--override-reason` / `--verdict-reason`；`周期A` 须用正常化利润口径），挂钩 `S / 复利A / 周期A / 分叉A / B` 仓位上限与中性价值卖出纪律（详见 `qualitative-moat.md` §2.2–2.3）。
   - 若 `fetch_stock_data.py` 触发 **`高波提示`**（1Y 回撤 `>45%` 或年化波动 `≥55%`，20cm 板块 `>35%` / `≥45%`）：`周期A/分叉A/B级` 压至 `≤5%` 或跳过，`S级/复利A` 保留上限但拉宽分批间距。
   - 拟买/持有标的附 **5 句话镜子测试**；新报告落盘后向 `reports/ledger.jsonl` 追加一行结构化台账记录（便于回测追踪）。

---

## 五、能力边界（Honesty Boundaries）

- **最适用**：有连续 3~5 年稳定财报、清晰商业模式与可比同行的成熟/成长期公司。
- **不适用（声明局限并拒绝强行定价）**：① 纯概念题材炒作/无商业闭环；② 极早期未盈利且管线极其复杂的创新药企；③ 极小盘妖股或短期 K 线纯技术博弈。

---

## 六、标准分析报告输出模板（`deep` 模式）

- **归档路径**：`reports/<A股|港股|美股及海外>/<股票代码>_<公司简称>/<YYYY-MM-DD>_柯南框架估值分析.md`（同公司更新时新增日期文件保留快照）。
- **归档后必做联动（防漏登总览）**：凡新落盘或升级护城河评级的报告，须检查 `reports/monitor/archive_meta.yaml`（新公司补录 `sector` / `provisional_moat` / `note`），并执行 `.venv/bin/python reports/monitor/build_archive_index.py` 重建 `reports/研究档案总览.md`。

```markdown
# <股票名称（代码）> 基本面与估值分析（柯南框架）

> **结论标签**：`<低估配置 / 合理偏悲观 / 合理观望 / 偏贵等待 / 排雷 Pass>` ｜ **护城河 / 管理层**：`<S / 复利A / 周期A / 分叉A / B 级 · 拓宽/稳固/侵蚀> / <A/B/C 级>` ｜ **波动体检**：`<低波温和 / 中等波动 / ⚠️高波提示（1Y回撤 X% / 波动率 Y%）>` ｜ **信息丰富度**：`<A/B/C>` ｜ **数据截至**：`<日期/待核查说明>`

## 1. 生意拆解、核心变量与市场当前交易预期
## 2. 行业周期与同行照妖镜
## 3. 财务质地、排雷核查与护城河/管理层定级卡（过排雷才展开）
## 4. 估值测算与悲观底线（4.1 正常化利润/FCF 桥接｜4.2 多模型三档与空间表｜4.3 唯一综合中性锚收敛与核心矛盾裁决｜4.4 C3 离散尾部单列｜4.5 可直接复跑的完整 batch JSON 复现卡；A+H 必附跨市场比价卡）
## 5. 催化条件、证伪信号、分层操作建议与 5 句话镜子测试
## 6. 对称双视角：6.1 逆向翻车预演（Top 3 死法 × 历史类比 × 领先指标）｜ 6.2 魔鬼代言人（超预期与踏空路径）
```

---

## 按需查阅参考文档与工具（Progressive Disclosure）

- **自动取数脚本**：`uv run <SKILL_DIR>/scripts/fetch_stock_data.py --symbol <CODE> [--peers <P1,P2>]`
- **确定性估值计算器（含 `batch` / `ladder` / `exp-return` / `wacc` / `scenario` / `rim` / `pev` / `fade` 等 16 子命令）**：`python3 <SKILL_DIR>/scripts/valuation_calc.py --help`（批量示例见 `templates/batch_spec_example.json`）
- **分行业矩阵索引（每次只读 1 个分文件）**：[references/industry-matrix.md](references/industry-matrix.md)
- **定量模型、WACC 自洽、护栏与择时规则**：[references/valuation-models.md](references/valuation-models.md)
- **护城河 S/A/B 定级、管理层体检、逆向翻车与论文漂移**：[references/qualitative-moat.md](references/qualitative-moat.md)
- **买入前五类 25 项排雷清单**：[references/checklist.md](references/checklist.md)（遇循环收入/表外担保/渠道压货/并购滚雪球等高阶信号时按需查阅 [references/traps/accounting-traps.md](references/traps/accounting-traps.md)）
- **5 篇跨行业标准范例（仅需范例参考时读）**：[references/case-studies.md](references/case-studies.md)

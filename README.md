# Conan Stock Valuation · 股票基本面估值与投研知识工程

> **新手/日常速查**：直接看 [v1.7 实战使用手册（USER_MANUAL_v1.7.md）](docs/USER_MANUAL_v1.7.md) ｜ 模型参数速查见 [MODEL_GUIDE.md](docs/MODEL_GUIDE.md)

本项目是一套完整的**股票基本面排雷、确定性估值与实战监控体系**，由三层架构组成：

1. **知识工程流水线（`scripts/` + `prompts/`）**：本地 GPU（FunASR）音视频转写 → 训练集/盲测集切分 → Map-Reduce 方法论蒸馏 → 留出集盲测校准 → 月度增量同步（`docs/MONTHLY_UPDATE_SOP.md`）。
2. **核心估值技能（`skills/conan-stock-valuation/`）**：跨市场实时财报取数脚本（PEP 723 独立依赖）+ 零依赖 Python 确定性估值计算器（14 子命令，支持 `batch` 一次批量核算、WACC 自洽、银行 RIM、保险 P/EV、ROIC 衰减与赔率参考）+ 按需拆分行业矩阵。
3. **上游选股与下游巡检闭环（`.agents/skills/` + `reports/monitor/`）**：`conan-radar` 多市场选股雷达 + `conan-patrol` 组合断点巡检与公告红线裁决 + 研报台账回测看板。

> **合规与免责声明**：本仓库仅开源通用投研分析框架、结构化提示词模板与公开财务数据计算脚本，**不包含任何受版权保护的第三方音视频、逐字稿或专有研究素材**；所有分析结果仅作个人学习与研究参考，不构成任何投资建议。

---

## 目录结构

- `skills/conan-stock-valuation/`：核心估值 Skill（`SKILL.md`、`references/`、`templates/`、`scripts/`、`tests/`）
- `.agents/skills/conan-patrol/` & `conan-radar/`：组合一键巡检与上游多市场选股雷达技能
- `docs/`：`MONTHLY_UPDATE_SOP.md`（月度迭代规范）、`MODEL_GUIDE.md`（估值模型速查手册）
- `scripts/`：`transcribe.py`、`split_dataset.py`、`prepare_batches.py`、`monthly_sync.py`
- `prompts/`：Map 解剖、Reduce 合成、盲测 Diff 校准提示词模板
- `reports/`：本地私有研报与监控库（已由 `.gitignore` 隔离，含 `reports/monitor/` 巡检与回测脚本）

---

## 全局安装与测试

### 1. 全局软链接安装 Skill（在仓库根目录执行，改仓库即全局生效）

```bash
ln -s "$(pwd)/skills/conan-stock-valuation" ~/.gemini/config/skills/conan-stock-valuation
```

### 2. 运行离线回归测试

- **估值计算器测试（零第三方依赖，仅 Python 标准库）**：
  ```bash
  (cd skills/conan-stock-valuation && python3 -m unittest tests.test_valuation_calc -v)
  ```
- **实时取数脚本测试（PEP 723 独立依赖，不依赖工作区 `.venv`）**：
  ```bash
  uv run --offline --with akshare --with yfinance --with pandas --with requests \
    python3 -m unittest discover -s skills/conan-stock-valuation/tests -p "test_fetch*.py" -v
  ```
- **批量估值示例演练**：
  ```bash
  python3 skills/conan-stock-valuation/scripts/valuation_calc.py batch \
    --spec skills/conan-stock-valuation/templates/batch_spec_example.json
  ```

---

## 本地多模态知识流水线（可选）

1. **准备素材**：将合规获取的本地学习音视频置于 `data/raw/`（被 `.gitignore` 隔离）。
2. **本地 GPU 批量转写**（支持断点续跑）：
   ```bash
   uv run python scripts/transcribe.py
   ```
3. **切分训练集与 5 期盲测集**：
   ```bash
   uv run python scripts/split_dataset.py --holdout-count 5 --clean
   ```
4. **打包低 Token 批次**：
   ```bash
   uv run python scripts/prepare_batches.py --batch-size 5
   ```
5. **Map → Reduce 炼化与盲测校准**：依次按 `prompts/01_map_extract.md` → `02_reduce_distill.md` → `03_blind_eval.md` 迭代更新 `skills/conan-stock-valuation/`。

# Conan Stock Valuation · 股票基本面估值与投研知识工程

本项目致力于构建一套可复用的**股票基本面排雷与确定性估值 Agent Skill（`conan-stock-valuation`）**，配套**本地多模态知识整理流水线（FunASR 转写 → Map-Reduce 蒸馏 → 盲测校准）**、**跨市场实时财务取数脚本**与**零依赖估值计算器**。

> **合规与免责声明**：本仓库仅开源通用投研分析框架、结构化提示词模板与公开财务数据计算脚本，**不包含任何受版权保护的第三方音视频、逐字稿或专有研究素材**；所有分析结果仅作个人学习与研究参考，不构成任何投资建议。

---

## 目录说明

- `tools/TikTokDownloader/`：独立 `uv` 环境安装的 DouK-Downloader（配置文件位于 `tools/TikTokDownloader/Volume/settings.json`）
- `config/hotwords.txt`：股票估值财经热词表（用于提升 FunASR 专有名词识别率）
- `scripts/transcribe.py`：批量抽取 16kHz 音频并使用 RTX 5070 Ti + FunASR 转写为 Markdown（支持断点续跑）
- `scripts/split_dataset.py`：将逐字稿切分为训练集（默认保留 5 期到 `data/holdout/`）
- `scripts/prepare_batches.py`：将训练集按每批 5 期打包，供低 Token Map 阶段提取
- `prompts/`：Map 解剖、Reduce 合成、盲测 Diff 校准提示词模板
- `data/`：`raw/`（原视频与 CSV 元数据）→ `transcripts/` → `train/` & `holdout/` → `batches/` → `cards/`
- `skills/`：最终生成的标准股票估值 Skill 目录

---

## 操作步骤

### 第一步：准备本地学习素材与配置（可选）

若使用本地多模态整理流水线处理个人合规获取的公开音视频学习资料，请将原始音视频置于 `data/raw/`（该目录已被 `.gitignore` 隔离，绝不纳入版本控制），按需配置 `tools/TikTokDownloader/Volume/settings.json` 中的 `"root": "/home/weixp/projects/conanskill/data/raw"`。

---

### 第二步：本地 GPU 批量转写（约 2~5 分钟）

回到项目根目录执行：

```bash
cd /home/weixp/projects/conanskill
uv run python scripts/transcribe.py
```

- 自动递归扫描 `data/raw/` 下的视频，内置 `imageio-ffmpeg` 提取音频。
- 自动加载 `config/hotwords.txt` + 视频标题关键词作为 FunASR 热词。
- 支持断点续跑：已转写过的视频会在 `data/transcripts/index.json` 中记录，再次运行自动跳过（加 `--force` 可强制重转）。

---

### 第四步：切分训练集 / 5 期盲测验证集

建议手动挑 5 期覆盖不同行业的视频作为盲测集（先不要读它们的逐字稿）：

```bash
uv run python scripts/split_dataset.py --holdout-files 005_xxx 018_yyy 031_zzz 044_aaa 057_bbb --clean
```

或者随机抽取 5 期：

```bash
uv run python scripts/split_dataset.py --holdout-count 5 --clean
```

然后打包训练批次（每批 5 期）：

```bash
uv run python scripts/prepare_batches.py --batch-size 5
```

---

### 第五步：Map → Reduce 炼化 & 5 期盲测校准

1. **Map 解剖**：依次把 `data/batches/batch_01.md` ... 交给 AI，按 `prompts/01_map_extract.md` 提炼到 `data/cards/`。
2. **Reduce 合成**：用 `prompts/02_reduce_distill.md` 汇总 `data/cards/`，生成 `skills/<blogger-valuation>/SKILL.md` 及 `references/`。
3. **盲测校准**：按 `prompts/03_blind_eval.md` 用 `data/holdout/` 中的 5 期视频做 Diff 校准并微调 `SKILL.md`。
4. 完成后，将 `skills/<blogger-valuation>/` 复制到你的全局 Skills 目录即可随时调用。

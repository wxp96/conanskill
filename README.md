# 抖音股票估值博主方法论炼化流水线

将一位抖音股票估值博主的约 60 期实战视频，通过 **本地采集 → 本地 GPU 热词转写（FunASR） → Map-Reduce 两阶段蒸馏 → 5 期盲测校准**，沉淀为可复用的标准 `SKILL.md`。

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

### 第一步：配置 Cookie 与目标博主链接（仅需 2 分钟）

1. 在桌面浏览器打开 [抖音网页版](https://www.douyin.com/) 并登录你的账号。
2. 按 `F12` 打开开发者工具 → 切换到 **Network（网络）** 标签 → 勾选 **Preserve log（保留日志）**。
3. 在过滤框输入 `odin_tt` 或任意点开一个视频评论，点击一条发往 `www.douyin.com` 的请求，在 **Request Headers** 中复制整段 `Cookie:` 值。
4. 编辑配置文件：
   `tools/TikTokDownloader/Volume/settings.json`
   - 填入目标博主主页链接到 `accounts_urls[0].url`（例如 `https://www.douyin.com/user/MS4wLjABAAAA...`），若只想下某个合集也可填 `mix_urls`。
   - 也可直接把 Cookie 贴进 `cookie` 字段；或者先留空，启动程序后在菜单里选“从剪贴板读取 Cookie (抖音)”。

> 已预配置 `"root": "/home/weixp/projects/douyinuserskill/data/raw"` 与 `"storage_format": "csv"`，下载的视频和元数据都会自动落盘到 `data/raw/`。

---

### 第二步：批量下载博主视频

```bash
cd tools/TikTokDownloader
uv run main.py
```

在终端交互菜单中选择 **终端交互模式 → 批量下载账号作品 (抖音)**，程序会自动读取 `settings.json` 中的 `accounts_urls` 并下载到 `data/raw/Download/`。

---

### 第三步：本地 GPU 批量转写（约 2~5 分钟）

回到项目根目录执行：

```bash
cd /home/weixp/projects/douyinuserskill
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

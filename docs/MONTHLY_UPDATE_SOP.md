# 柯南估值 Skill 月度增量自动更新 SOP（Antigravity IDE + WSL2）

> 本机制采用 **“高频轻量定时检测 + 月度幂等状态锁 + 暂存提案人工拍板 + 全局软链接热更新”**，兼顾 **非 24 小时开机的防漏跑自动化** 与 **主 Skill 方法论不漂移的高质量**。

---

## 一、人机协作硬边界表

| 阶段 | 执行方 | 说明 | 预计人工耗时 |
| :--- | :---: | :--- | :---: |
| 1. 定时轻量巡检 (`check-only`) | 🤖 Agent | 每天 `10:00` 与 `21:00` 检查 `data/monthly_state.json`。若本月已 `COMPLETED` 则 0.01 秒跳过，不耗时也不弹窗 | `0 分钟` |
| 2. 增量抓取视频 (`run-download`) | 🤖 Agent | 自动调用 `TikTokDownloader` 拉取新视频，依托 SQLite 去重库不重抓 | 联网首次点允许 |
| 3. Cookie 失效异常接管 | 👤 用户 | 若脚本返回 `STATE=NEED_COOKIE_REFRESH`，将浏览器新 Cookie 贴入 `tools/TikTokDownloader/Volume/settings.json` 并保存；脚本 3 天冷却不刷屏，检测到文件保存后下次自动续跑 | `~30 秒` |
| 4. GPU 增量转录 (`transcribe`) | 🤖 Agent | 调用 `.venv/bin/python scripts/transcribe.py`，增量编号顺延 (`061+`)；若当月待处理 `< 5` 期，自动记为 `SKIPPED_TOO_FEW` 留待下月 | `0 分钟` |
| 5. 抽卡 + 三分类 Delta Diff + 盲测 | 🤖 Agent | **A 类（真新增行业/模型）**起草最小补丁；**B 类（旧规则重大修正）**写明冲突替换；**C 类（纯老框架复述）**直接归档/抽入滚动盲测。产出 `data/updates/<YYYY-MM>/PROPOSAL.md` 与盲测对比，标记 `AWAITING_APPROVAL` | `0 分钟` |
| 6. 最终拍板与主干合入 | 👤 用户 → 🤖 Agent | 你打开 IDE 看 `PROPOSAL.md` Diff，回复“**确认合入**”（或指定保留/舍弃条目）后，Agent 合入 `skills/conan-stock-valuation/`、更新 `CHANGELOG.md`、标记 `COMPLETED`；因全局为软链接，合入即刻全局生效 | `~1 分钟` |

---

## 二、Antigravity IDE（连接 WSL）上线步骤

1. **连接 WSL 项目目录**：
   - 在 Windows 安装并打开 **Antigravity IDE** → 点击左下角远程图标 → `Connect to WSL using Distro...` → 打开目录 `/home/weixp/projects/douyinuserskill`。
2. **开启桌面通知**（如用命令行 CLI 也建议同时开启）：
   - 在 IDE `Settings → Notifications` 开启系统提醒（或 CLI 内输入 `/config` 打开 `Notifications`）。
3. **注册月度定时任务**（复制下方提示词到 `/schedule` 或左侧 Scheduled Tasks，Cron 表达式填 `0 10,21 * * *`）：

```text
请作为 conan-stock-valuation 增量维护助手，严格按以下幂等流程巡检本月增量更新（严禁未经用户确认直接修改 skills/conan-stock-valuation/ 下正式规则）：

1. 先执行 `python3 scripts/monthly_sync.py --check-only`：
   - 若输出 `STATE=SKIP_DONE` 或 `STATE=SKIP_COOLDOWN`：立即停止，简短汇报本月状态即可，不要做多余操作。
   - 若输出 `STATE=AWAITING_APPROVAL`：提醒用户查看对应 `PROPOSAL.md` 并等待“确认合入”指令，然后停止。
   - 若输出 `STATE=NEED_COOKIE_REMIND`：提醒用户更新 `tools/TikTokDownloader/Volume/settings.json` 中的抖音 Cookie 并保存，然后停止。
   - 仅当输出 `STATE=READY_TO_SYNC` 时继续下一步。

2. 执行 `python3 scripts/monthly_sync.py --run-download`（需联网；若弹出沙箱出网确认请按规则提示用户放行）：
   - 若返回 `STATE=NEED_COOKIE_REFRESH`（退出码 2）：立刻停止，向用户说明需要更新 `tools/TikTokDownloader/Volume/settings.json` 中的 Cookie（并提示保存后下次触发会自动续跑）。

3. 执行 `python3 scripts/monthly_sync.py --transcribe --min-new 5`：
   - 若输出 `STATE=SKIPPED_TOO_FEW`：向用户简要说明当前累积新增不足 5 期、已转存待下月一并处理，然后停止。
   - 仅当输出 `STATE=READY_FOR_DISTILL` 时继续下一步。

4. 读取批次文件 `data/updates/<YYYY-MM>/new_transcripts_batch.md`：
   - 为每期新视频提取解剖卡存入 `data/cards/`；
   - 对照 `skills/conan-stock-valuation/references/*.md` 做 A/B/C 三分类裁决（A=新行业/新模型/新红线；B=修正旧规则；C=纯老框架复用，仅归档不改规则）；
   - 若本批全为 C 类，直接把相关卡片标记为 `archived` 并用 `--mark-state COMPLETED` 结单、汇报“本月全为 C 类案例复用，主框架无需改动”；
   - 若存在 A/B 类真增量：在暂存目录 `data/updates/<YYYY-MM>/` 起草最小补丁 `PROPOSAL.md`（写清规则 Diff），并抽取本批 2~3 条 C 类视频作为滚动盲测对比更新前后的输出差异（写入提案）；若改到计算公式，补跑 `valuation_calc.py` 回归验算；
   - 最后执行 `python3 scripts/monthly_sync.py --mark-state AWAITING_APPROVAL --proposal data/updates/<YYYY-MM>/PROPOSAL.md --note "本月增量提案与盲测对比已就绪"`，在对话里呈现简报并等待用户拍板“确认合入”。
```

---

## 三、常用手工救援 / 核对命令

```bash
# 查看本月状态与最新简报看板
python3 scripts/monthly_sync.py --check-only && cat data/updates/LATEST_STATUS.md

# 查看台账统计（已合并 / 盲测 / 待蒸馏）
python3 scripts/monthly_sync.py --init-manifest

# 如果想强制重跑某月（例如跳过冷却或重新检查）
python3 scripts/monthly_sync.py --mark-state RESET --month 2026-12
```

"""Monthly incremental sync gatekeeper, downloader, and transcriber orchestrator.

Designed for non-24/7 WSL2 + Antigravity IDE/CLI setups:
- Keeps a monthly idempotency lock in `data/monthly_state.json`
- Tracks per-video lifecycle in `data/manifest.jsonl`
- Detects TikTokDownloader Cookie/risk failures, enforces a 3-day cooldown,
  and auto-unlocks as soon as `Volume/settings.json` mtime changes
- Bundles >= N new transcripts into `data/updates/<YYYY-MM>/new_transcripts_batch.md`
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data/raw"
TRANSCRIPTS_DIR = PROJECT_ROOT / "data/transcripts"
INDEX_JSON_PATH = TRANSCRIPTS_DIR / "index.json"
CARDS_DIR = PROJECT_ROOT / "data/cards"
HOLDOUT_DIR = PROJECT_ROOT / "data/holdout"
MANIFEST_PATH = PROJECT_ROOT / "data/manifest.jsonl"
STATE_PATH = PROJECT_ROOT / "data/monthly_state.json"
UPDATES_DIR = PROJECT_ROOT / "data/updates"
TTD_DIR = PROJECT_ROOT / "tools/TikTokDownloader"
TTD_SETTINGS = TTD_DIR / "Volume/settings.json"

MIN_NEW_VIDEOS = 5
COOLDOWN_DAYS = 3
BASELINE_MONTH = "2026-11"
MEDIA_SUFFIXES = {".mp4", ".mkv", ".mov", ".m4a", ".mp3", ".wav", ".webm"}
FAILURE_MARKERS = (
    "cookie",
    "失效",
    "风控",
    "验证码",
    "获取账号作品数据失败",
    "未获取到",
    "失败 1 个",
    "登录",
    "denied",
    "403",
)


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def current_ym() -> str:
    return now_local().strftime("%Y-%m")


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default
    except Exception:  # noqa: BLE001
        return default


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_state() -> dict[str, Any]:
    return load_json(STATE_PATH, {"current_baseline_version": "v1.0.0", "months": {}})


def load_manifest() -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if not MANIFEST_PATH.exists():
        return records
    for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        ep_id = str(item.get("id", "")).strip()
        if ep_id:
            records[ep_id] = item
    return records


def save_manifest(records: dict[str, dict[str, Any]]) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(
        records.values(),
        key=lambda x: (int(x["id"]) if str(x.get("id", "")).isdigit() else 999999, str(x.get("raw_file", ""))),
    )
    lines = [json.dumps(item, ensure_ascii=False) for item in ordered]
    MANIFEST_PATH.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def index_prefix_files(directory: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not directory.exists():
        return mapping
    for p in sorted(directory.glob("*.md")):
        m = re.match(r"^(\d{3,})_", p.name)
        if m:
            mapping[m.group(1)] = p.name
    return mapping


def extract_pub_date(title: str) -> str:
    m = re.search(r"(20\d{2}-\d{2}-\d{2})", title)
    return m.group(1) if m else ""


def reconcile_manifest() -> tuple[dict[str, dict[str, Any]], int, int]:
    """Reconcile manifest.jsonl with transcripts/index.json, cards/, and holdout/."""
    index_data = load_json(INDEX_JSON_PATH, {"items": {}})
    idx_items: dict[str, dict[str, Any]] = index_data.get("items", {})
    existing = load_manifest()
    cards_map = index_prefix_files(CARDS_DIR)
    holdout_map = index_prefix_files(HOLDOUT_DIR)

    added = 0
    for rel_source, meta in idx_items.items():
        ep_id = str(meta.get("id", "")).zfill(3)
        prev = existing.get(ep_id)
        if prev is None:
            added += 1
            prev = {}

        if ep_id in holdout_map:
            default_status = "holdout"
        elif ep_id in cards_map:
            default_status = "merged"
        else:
            default_status = "transcribed"

        prev_status = prev.get("status")
        status = prev_status if prev_status in {"merged", "holdout", "archived"} else default_status
        title = str(meta.get("title") or prev.get("title") or "")
        existing[ep_id] = {
            "id": ep_id,
            "publish_date": extract_pub_date(title) or prev.get("publish_date", ""),
            "title": title,
            "raw_file": rel_source,
            "transcript_file": meta.get("transcript_file", prev.get("transcript_file", "")),
            "card_file": cards_map.get(ep_id, prev.get("card_file", "")),
            "holdout_file": holdout_map.get(ep_id, prev.get("holdout_file", "")),
            "duration_sec": meta.get("duration_sec"),
            "char_count": meta.get("char_count"),
            "status": status,
            "updated_at": now_local().isoformat(timespec="seconds"),
        }

    save_manifest(existing)
    return existing, len(existing), added


def settings_mtime() -> float:
    return TTD_SETTINGS.stat().st_mtime if TTD_SETTINGS.exists() else 0.0


def find_powershell() -> str | None:
    exe = shutil.which("powershell.exe")
    if exe:
        return exe
    fallback = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    return str(fallback) if fallback.is_file() else None


def send_windows_toast(title: str, body: str) -> tuple[bool, str]:
    """Best-effort Windows balloon/toast notification from WSL2."""
    ps = find_powershell()
    if not ps:
        return False, "powershell.exe 不可用（可能处于受限沙箱或未启用 Windows 互操作）"

    safe_title = title.replace("'", "''")
    safe_body = body.replace("'", "''")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.BalloonTipTitle = '" + safe_title + "'; "
        "$n.BalloonTipText = '" + safe_body + "'; "
        "$n.Visible = $true; "
        "$n.ShowBalloonTip(8000); "
        "Start-Sleep -Milliseconds 1200; "
        "$n.Dispose()"
    )
    try:
        proc = subprocess.run([ps, "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=12)
        if proc.returncode == 0:
            return True, "Windows 系统提示已发送"
        return False, f"powershell 返回码 {proc.returncode}: {proc.stderr.strip()}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def write_latest_status(month: str, status: str, summary: str, details: list[str] | None = None) -> Path:
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    out = UPDATES_DIR / "LATEST_STATUS.md"
    lines = [
        f"# 月度增量状态看板（{month}）",
        "",
        f"- **更新时间**：`{now_local().isoformat(timespec='seconds')}`",
        f"- **当前状态**：`{status}`",
        f"- **摘要**：{summary}",
    ]
    if details:
        lines.extend(["", "## 详情", ""])
        lines.extend(f"- {d}" for d in details)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def cmd_init_manifest() -> int:
    records, total, added = reconcile_manifest()
    state = load_state()
    if BASELINE_MONTH not in state["months"]:
        state["months"][BASELINE_MONTH] = {
            "status": "COMPLETED",
            "updated_at": now_local().isoformat(timespec="seconds"),
            "note": f"60期初始基线完成（总计 {total} 条）",
        }
        save_json(STATE_PATH, state)

    counts: dict[str, int] = {}
    for item in records.values():
        st = item.get("status", "unknown")
        counts[st] = counts.get(st, 0) + 1
    print(f"MANIFEST_OK | total={total} | newly_added={added} | counts={json.dumps(counts, ensure_ascii=False)}")
    return 0


def cmd_check_only(month: str) -> int:
    state = load_state()
    m_state = state.get("months", {}).get(month, {})
    st = m_state.get("status", "PENDING")

    if st == "COMPLETED":
        print(f"STATE=SKIP_DONE | month={month} | reason=本月已完成增量更新")
        return 0

    if st == "AWAITING_APPROVAL":
        proposal = m_state.get("proposal", f"data/updates/{month}/PROPOSAL.md")
        print(f"STATE=AWAITING_APPROVAL | month={month} | proposal={proposal}")
        return 0

    if st == "NEED_COOKIE_REFRESH":
        cur_mtime = settings_mtime()
        prev_mtime = float(m_state.get("settings_mtime", 0.0) or 0.0)
        if cur_mtime > prev_mtime:
            print(f"STATE=READY_TO_SYNC | month={month} | reason=检测到 settings.json 已更新，自动解除冷却续跑")
            return 0
        last_str = m_state.get("last_notified_at", "")
        if last_str:
            try:
                last_dt = datetime.fromisoformat(last_str)
                if now_local() - last_dt < timedelta(days=COOLDOWN_DAYS):
                    print(f"STATE=SKIP_COOLDOWN | month={month} | reason=Cookie 仍未更新，冷却期内静默跳过")
                    return 0
            except ValueError:
                pass
        print(f"STATE=NEED_COOKIE_REMIND | month={month} | reason=Cookie 已失效超过 {COOLDOWN_DAYS} 天，请更新后保存 {TTD_SETTINGS}")
        return 0

    print(f"STATE=READY_TO_SYNC | month={month} | prev_status={st}")
    return 0


def count_media_files() -> int:
    if not RAW_DIR.exists():
        return 0
    return sum(1 for p in RAW_DIR.rglob("*") if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES)


def cmd_run_download(month: str, timeout_sec: int) -> int:
    ttd_py = TTD_DIR / ".venv/bin/python"
    if not ttd_py.is_file():
        print(f"STATE=DOWNLOAD_ERROR | reason=未找到下载器虚拟环境 {ttd_py}")
        return 1

    before_cnt = count_media_files()
    try:
        proc = subprocess.run(
            [str(ttd_py), "main.py"],
            cwd=str(TTD_DIR),
            input="5\n1\n1\nq\nq\n",
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        combined = f"{proc.stdout}\n{proc.stderr}"
    except subprocess.TimeoutExpired:
        combined = f"TikTokDownloader 执行超时（>{timeout_sec}s）"
        proc_rc = 124
    else:
        proc_rc = proc.returncode

    after_cnt = count_media_files()
    new_cnt = max(0, after_cnt - before_cnt)
    lowered = combined.lower()
    tail_lines = [ln.strip() for ln in combined.splitlines() if ln.strip()][-12:]
    tail_preview = " | ".join(tail_lines)[:400]

    has_failure = proc_rc != 0 or any(tok in lowered for tok in FAILURE_MARKERS)
    if has_failure and new_cnt == 0:
        state = load_state()
        state.setdefault("months", {})[month] = {
            "status": "NEED_COOKIE_REFRESH",
            "settings_mtime": settings_mtime(),
            "last_notified_at": now_local().isoformat(timespec="seconds"),
            "error_summary": tail_preview or f"exit_code={proc_rc}",
        }
        save_json(STATE_PATH, state)
        write_latest_status(
            month,
            "NEED_COOKIE_REFRESH",
            "抖音增量拉取疑似触发 Cookie 失效或风控，已暂停本月流程等待刷新",
            [
                f"请将浏览器新 Cookie 写入 `{TTD_SETTINGS}` 并保存",
                f"输出摘要：`{tail_preview or f'exit_code={proc_rc}'}`",
            ],
        )
        send_windows_toast(
            "柯南 Skill 月度更新：需要刷新 Cookie",
            f"{month} 拉取新视频受阻，请把新 Cookie 贴入 settings.json（保存后下次自动续跑）。",
        )
        print(f"STATE=NEED_COOKIE_REFRESH | month={month} | detail={tail_preview}")
        return 2

    print(f"STATE=DOWNLOAD_OK | month={month} | before={before_cnt} | after={after_cnt} | new_mp4={new_cnt}")
    return 0


def cmd_transcribe(month: str, min_new: int) -> int:
    proj_py = PROJECT_ROOT / ".venv/bin/python"
    py_exe = str(proj_py if proj_py.is_file() else sys.executable)
    proc = subprocess.run(
        [py_exe, str(PROJECT_ROOT / "scripts/transcribe.py")],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(f"STATE=TRANSCRIBE_ERROR | rc={proc.returncode} | detail={proc.stderr.strip() or proc.stdout.strip()}")
        return 1

    records, _, _ = reconcile_manifest()
    pending = sorted(
        (item for item in records.values() if item.get("status") == "transcribed"),
        key=lambda x: int(x["id"]) if str(x.get("id", "")).isdigit() else 999999,
    )
    pending_cnt = len(pending)

    state = load_state()
    if pending_cnt < min_new:
        state.setdefault("months", {})[month] = {
            "status": "SKIPPED_TOO_FEW",
            "pending_count": pending_cnt,
            "updated_at": now_local().isoformat(timespec="seconds"),
            "note": f"待处理新视频 {pending_cnt} 期（低于阈值 {min_new} 期），累计到下月一起蒸馏",
        }
        save_json(STATE_PATH, state)
        write_latest_status(
            month,
            "SKIPPED_TOO_FEW",
            f"新增转录累计 {pending_cnt} 期（门槛 {min_new} 期），暂不动用主 Skill，留待下月一并处理",
        )
        print(f"STATE=SKIPPED_TOO_FEW | month={month} | pending={pending_cnt} | threshold={min_new}")
        return 0

    month_dir = UPDATES_DIR / month
    month_dir.mkdir(parents=True, exist_ok=True)
    batch_path = month_dir / "new_transcripts_batch.md"

    chunks = [
        f"# {month} 增量待蒸馏转录批次（共 {pending_cnt} 期）",
        "",
        f"> 生成时间：`{now_local().isoformat(timespec='seconds')}`",
        "",
    ]
    for item in pending:
        t_file = TRANSCRIPTS_DIR / str(item.get("transcript_file", ""))
        chunks.append(f"## {item['id']}｜{item['title']}")
        chunks.append("")
        if t_file.is_file():
            chunks.append(t_file.read_text(encoding="utf-8").strip())
        else:
            chunks.append(f"（未找到转录稿文件：`{t_file}`）")
        chunks.append("\n---\n")

    batch_path.write_text("\n".join(chunks), encoding="utf-8")
    rel_batch = batch_path.relative_to(PROJECT_ROOT)
    write_latest_status(
        month,
        "READY_FOR_DISTILL",
        f"已备妥 {pending_cnt} 期新视频转录批次 `{rel_batch}`，待抽卡、Delta Diff 与盲测验证",
    )
    print(f"STATE=READY_FOR_DISTILL | month={month} | pending={pending_cnt} | batch={rel_batch}")
    return 0


def cmd_mark_state(month: str, status: str, proposal: str, note: str) -> int:
    state = load_state()
    if status == "RESET":
        state.get("months", {}).pop(month, None)
        save_json(STATE_PATH, state)
        print(f"STATE=RESET | month={month}")
        return 0

    entry: dict[str, Any] = {
        "status": status,
        "updated_at": now_local().isoformat(timespec="seconds"),
    }
    if proposal:
        entry["proposal"] = proposal
    if note:
        entry["note"] = note
    if status in {"AWAITING_APPROVAL", "NEED_COOKIE_REFRESH"}:
        entry["last_notified_at"] = now_local().isoformat(timespec="seconds")
    if status == "NEED_COOKIE_REFRESH":
        entry["settings_mtime"] = settings_mtime()

    state.setdefault("months", {})[month] = entry
    save_json(STATE_PATH, state)
    write_latest_status(month, status, note or f"状态已切换为 {status}", [f"提案路径：`{proposal}`"] if proposal else None)

    if status == "AWAITING_APPROVAL":
        send_windows_toast(
            f"柯南 Skill 月度更新待审批 ({month})",
            f"已生成增量提案与盲测报告：{proposal or 'data/updates'}，请打开 IDE 查看并确认合入。",
        )
    print(f"STATE={status} | month={month}")
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Monthly incremental sync tool for conan-stock-valuation.")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init-manifest", action="store_true", help="Initialize or reconcile data/manifest.jsonl & baseline state.")
    mode.add_argument("--check-only", action="store_true", help="Check monthly state lock and cooldown without side effects.")
    mode.add_argument("--run-download", action="store_true", help="Run TikTokDownloader incrementally and detect Cookie failures.")
    mode.add_argument("--transcribe", action="store_true", help="Run GPU transcription on new videos and bundle batch if >= min-new.")
    mode.add_argument(
        "--mark-state",
        choices=("COMPLETED", "AWAITING_APPROVAL", "SKIPPED_TOO_FEW", "NEED_COOKIE_REFRESH", "RESET"),
        help="Set explicit state for --month.",
    )
    mode.add_argument("--notify-test", action="store_true", help="Test Windows toast notification availability.")

    p.add_argument("--month", default="", help="Target YYYY-MM month (defaults to current local month).")
    p.add_argument("--min-new", type=int, default=MIN_NEW_VIDEOS, help=f"Minimum new videos to trigger distillation (default {MIN_NEW_VIDEOS}).")
    p.add_argument("--timeout", type=int, default=300, help="Download timeout in seconds (default 300).")
    p.add_argument("--proposal", default="", help="Proposal markdown path when marking AWAITING_APPROVAL.")
    p.add_argument("--note", default="", help="Human-readable status note.")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    month = args.month.strip() or current_ym()

    if args.init_manifest:
        return cmd_init_manifest()
    if args.check_only:
        return cmd_check_only(month)
    if args.run_download:
        return cmd_run_download(month, args.timeout)
    if args.transcribe:
        return cmd_transcribe(month, args.min_new)
    if args.mark_state:
        return cmd_mark_state(month, args.mark_state, args.proposal, args.note)
    if args.notify_test:
        ok, msg = send_windows_toast("柯南 Skill 增量系统测试", "WSL2 -> Windows 桌面弹窗通路测试成功。")
        print(f"NOTIFY_TEST | ok={ok} | detail={msg}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

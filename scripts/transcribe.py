"""Batch transcribe Douyin videos to structured Markdown using FunASR.

Extracts 16kHz mono WAV audio via imageio-ffmpeg's bundled binary and runs
FunASR (paraformer-zh + fsmn-vad + ct-punc) with financial hotwords plus
per-video title hotwords. Supports resuming across runs via index.json.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

import imageio_ffmpeg
import soundfile as sf
import torch

MEDIA_EXTENSIONS = {".mp4", ".mkv", ".mov", ".m4a", ".mp3", ".wav", ".webm"}
ASR_MODEL_ID = "paraformer-zh"
VAD_MODEL_ID = "fsmn-vad"
PUNC_MODEL_ID = "ct-punc"


def load_base_hotwords(path: Path) -> list[str]:
    """Load non-empty, non-comment hotword lines from config file."""
    if not path.exists():
        return []
    terms: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        terms.append(line)
    return terms


def extract_title_hotwords(title: str) -> list[str]:
    """Extract clean CJK/alphanumeric tokens from video title as dynamic hotwords."""
    # Split on punctuation/whitespace and keep meaningful tokens (2+ chars)
    raw_tokens = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", title)
    tokens: list[str] = []
    for tok in raw_tokens:
        if len(tok) >= 2 and not tok.isdigit():
            tokens.append(tok)
    return tokens


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Convert arbitrary video stem into a safe cross-platform filename."""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._")
    if not cleaned:
        cleaned = "untitled"
    return cleaned[:max_len]


def resolve_device(requested: str) -> str:
    """Select CUDA when available unless explicitly overridden."""
    if requested != "auto":
        return requested
    return "cuda:0" if torch.cuda.is_available() else "cpu"


def extract_wav_16k(ffmpeg_exe: str, src_path: Path, dst_wav: Path) -> float:
    """Extract 16kHz mono PCM WAV from media file and return duration in seconds."""
    cmd = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-acodec",
        "pcm_s16le",
        "-f",
        "wav",
        str(dst_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()}")
    info = sf.info(str(dst_wav))
    return float(info.duration)


def discover_media_files(input_dir: Path) -> list[Path]:
    """Recursively discover media files in deterministic order."""
    files = [
        p
        for p in input_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS
    ]
    return sorted(files, key=lambda p: str(p.relative_to(input_dir)))


def load_index(index_path: Path) -> dict[str, Any]:
    """Load existing transcription index or initialize an empty one."""
    if index_path.exists():
        data = json.loads(index_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "items" in data:
            return data
    return {"asr_model": ASR_MODEL_ID, "items": {}}


def save_index(index_path: Path, data: dict[str, Any]) -> None:
    """Persist transcription index atomically-ish with readable UTF-8 JSON."""
    index_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def format_markdown(
    episode_id: str,
    title: str,
    rel_source: str,
    duration_sec: float,
    text: str,
    hotwords_count: int,
    transcribed_at: str,
) -> str:
    """Format transcript document with YAML frontmatter."""
    safe_title = title.replace('"', '\\"')
    safe_source = rel_source.replace('"', '\\"')
    body = text.strip() if text.strip() else "（未检测到有效语音内容）"
    return (
        "---\n"
        f'id: "{episode_id}"\n'
        f'title: "{safe_title}"\n'
        f'source_video: "{safe_source}"\n'
        f"duration_sec: {duration_sec:.2f}\n"
        f"char_count: {len(text.strip())}\n"
        f'asr_model: "{ASR_MODEL_ID}"\n'
        f"hotwords_used: {hotwords_count}\n"
        f'transcribed_at: "{transcribed_at}"\n'
        "---\n\n"
        f"# {title}\n\n"
        f"{body}\n"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch transcribe videos via FunASR.")
    parser.add_argument("--input-dir", type=Path, default=Path("data/raw"))
    parser.add_argument("--output-dir", type=Path, default=Path("data/transcripts"))
    parser.add_argument("--hotwords", type=Path, default=Path("config/hotwords.txt"))
    parser.add_argument("--device", type=str, default="auto", help="auto | cuda:0 | cpu")
    parser.add_argument("--force", action="store_true", help="Re-transcribe existing items")
    parser.add_argument("--limit", type=int, default=0, help="Process at most N files (0 = all)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    input_dir = args.input_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if not input_dir.exists():
        print(f"[ERROR] Input directory does not exist: {input_dir}")
        return 1

    media_files = discover_media_files(input_dir)
    if not media_files:
        print(f"[INFO] No media files found under {input_dir}. Nothing to do.")
        return 0

    if args.limit > 0:
        media_files = media_files[: args.limit]

    index_path = output_dir / "index.json"
    index_data = load_index(index_path)
    items: dict[str, Any] = index_data["items"]

    # Determine which files actually need work before loading heavy ASR models.
    # Allocate incremental IDs strictly above max existing ID so new additions
    # never collide with prior episodes.
    next_id = max((int(v["id"]) for v in items.values() if str(v.get("id", "")).isdigit()), default=0) + 1
    pending: list[tuple[int, Path, str]] = []
    for media_path in media_files:
        rel_source = str(media_path.relative_to(input_dir))
        existing = items.get(rel_source)
        if not args.force and existing:
            out_file = output_dir / existing.get("transcript_file", "")
            if out_file.is_file():
                continue
        if existing and str(existing.get("id", "")).isdigit():
            ep_num = int(existing["id"])
        else:
            ep_num = next_id
            next_id += 1
        pending.append((ep_num, media_path, rel_source))

    print(
        f"[INFO] Found {len(media_files)} media file(s); "
        f"{len(media_files) - len(pending)} skipped (already done), "
        f"{len(pending)} to transcribe."
    )
    if not pending:
        return 0

    device = resolve_device(args.device)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    base_hotwords = load_base_hotwords(args.hotwords.resolve())
    print(f"[INFO] Loading FunASR ({ASR_MODEL_ID}) on device={device}, base_hotwords={len(base_hotwords)}...")

    from funasr import AutoModel  # Lazy import so --help / skip runs stay fast

    model = AutoModel(
        model=ASR_MODEL_ID,
        vad_model=VAD_MODEL_ID,
        punc_model=PUNC_MODEL_ID,
        device=device,
        disable_update=True,
    )

    failures = 0
    with tempfile.TemporaryDirectory(prefix="funasr_wav_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for idx, media_path, rel_source in pending:
            episode_id = f"{idx:03d}"
            title = media_path.stem
            out_name = f"{episode_id}_{sanitize_filename(title)}.md"
            out_path = output_dir / out_name
            tmp_wav = tmp_dir / f"{episode_id}.wav"

            try:
                duration_sec = extract_wav_16k(ffmpeg_exe, media_path, tmp_wav)
                merged_hotwords = list(dict.fromkeys(base_hotwords + extract_title_hotwords(title)))
                hotword_str = " ".join(merged_hotwords)

                res = model.generate(
                    input=str(tmp_wav),
                    batch_size_s=300,
                    hotword=hotword_str,
                )
                text = ""
                if res and isinstance(res, list):
                    text = " ".join(
                        chunk.get("text", "").strip()
                        for chunk in res
                        if isinstance(chunk, dict) and chunk.get("text")
                    ).strip()

                now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
                md_content = format_markdown(
                    episode_id=episode_id,
                    title=title,
                    rel_source=rel_source,
                    duration_sec=duration_sec,
                    text=text,
                    hotwords_count=len(merged_hotwords),
                    transcribed_at=now_iso,
                )
                out_path.write_text(md_content, encoding="utf-8")

                items[rel_source] = {
                    "id": episode_id,
                    "title": title,
                    "transcript_file": out_name,
                    "duration_sec": round(duration_sec, 2),
                    "char_count": len(text),
                    "transcribed_at": now_iso,
                }
                save_index(index_path, index_data)
                print(f"[OK] {episode_id} | {duration_sec:.1f}s | {len(text)} chars -> {out_name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"[ERROR] Failed on {rel_source}: {exc}")
            finally:
                if tmp_wav.exists():
                    tmp_wav.unlink()

    print(f"[DONE] Completed {len(pending) - failures}/{len(pending)} file(s). Index: {index_path}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

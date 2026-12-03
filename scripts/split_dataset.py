"""Split transcribed Markdown episodes into train and holdout sets."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import shutil


def clear_markdown_dir(target_dir: Path) -> None:
    """Remove generated .md files and manifest.json from a split directory."""
    if not target_dir.exists():
        return
    for item in target_dir.glob("*.md"):
        item.unlink()
    manifest = target_dir / "manifest.json"
    if manifest.exists():
        manifest.unlink()


def copy_and_manifest(files: list[Path], dst_dir: Path, split_name: str) -> dict:
    """Copy episode markdown files into dst_dir and write manifest.json."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    total_chars = 0
    for src in sorted(files, key=lambda p: p.name):
        dst = dst_dir / src.name
        shutil.copy2(src, dst)
        chars = len(src.read_text(encoding="utf-8"))
        total_chars += chars
        entries.append({"file": src.name, "chars": chars})

    manifest = {
        "split": split_name,
        "count": len(entries),
        "total_chars": total_chars,
        "files": entries,
    }
    (dst_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Split transcripts into train and holdout sets.")
    parser.add_argument("--transcripts-dir", type=Path, default=Path("data/transcripts"))
    parser.add_argument("--train-dir", type=Path, default=Path("data/train"))
    parser.add_argument("--holdout-dir", type=Path, default=Path("data/holdout"))
    parser.add_argument("--holdout-count", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--holdout-files",
        nargs="+",
        default=None,
        help="Optional explicit filenames or stems to reserve for holdout",
    )
    parser.add_argument("--clean", action="store_true", help="Clean existing split directories first")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    src_dir = args.transcripts_dir.resolve()
    if not src_dir.exists():
        print(f"[ERROR] Transcripts directory not found: {src_dir}")
        return 1

    all_md = sorted(
        p for p in src_dir.glob("*.md") if p.name.lower() != "readme.md"
    )
    if not all_md:
        print(f"[INFO] No transcript .md files found in {src_dir}. Run scripts/transcribe.py first.")
        return 0

    if args.clean:
        clear_markdown_dir(args.train_dir.resolve())
        clear_markdown_dir(args.holdout_dir.resolve())

    if args.holdout_files:
        wanted = set(args.holdout_files)
        holdout = [p for p in all_md if p.name in wanted or p.stem in wanted]
        missing = wanted - {p.name for p in holdout} - {p.stem for p in holdout}
        if missing:
            print(f"[ERROR] Requested holdout file(s) not found: {sorted(missing)}")
            return 1
        holdout_names = {p.name for p in holdout}
        train = [p for p in all_md if p.name not in holdout_names]
    else:
        if len(all_md) <= args.holdout_count:
            print(
                f"[ERROR] Only {len(all_md)} transcript(s) available; "
                f"cannot reserve {args.holdout_count} holdout files."
            )
            return 1
        rng = random.Random(args.seed)
        holdout = sorted(rng.sample(all_md, args.holdout_count), key=lambda p: p.name)
        holdout_names = {p.name for p in holdout}
        train = [p for p in all_md if p.name not in holdout_names]

    train_manifest = copy_and_manifest(train, args.train_dir.resolve(), "train")
    holdout_manifest = copy_and_manifest(holdout, args.holdout_dir.resolve(), "holdout")

    print(
        f"[DONE] Train: {train_manifest['count']} file(s) ({train_manifest['total_chars']} chars) -> {args.train_dir}\n"
        f"       Holdout: {holdout_manifest['count']} file(s) ({holdout_manifest['total_chars']} chars) -> {args.holdout_dir}"
    )
    for item in holdout_manifest["files"]:
        print(f"       [holdout] {item['file']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

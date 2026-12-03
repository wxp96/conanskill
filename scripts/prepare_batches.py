"""Pack training transcripts into small batches for low-token Map extraction."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bundle training transcripts into batches.")
    parser.add_argument("--train-dir", type=Path, default=Path("data/train"))
    parser.add_argument("--output-dir", type=Path, default=Path("data/batches"))
    parser.add_argument("--batch-size", type=int, default=5)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.batch_size <= 0:
        print("[ERROR] --batch-size must be positive.")
        return 1

    train_dir = args.train_dir.resolve()
    out_dir = args.output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in train_dir.glob("*.md") if p.name.lower() != "readme.md")
    if not files:
        print(f"[INFO] No training .md files found in {train_dir}. Run scripts/split_dataset.py first.")
        return 0

    # Clean stale batch files so re-runs with a different batch size stay consistent
    for old_batch in out_dir.glob("batch_*.md"):
        old_batch.unlink()

    batches_meta = []
    for batch_idx in range(0, len(files), args.batch_size):
        chunk = files[batch_idx : batch_idx + args.batch_size]
        batch_num = batch_idx // args.batch_size + 1
        batch_name = f"batch_{batch_num:02d}.md"
        batch_path = out_dir / batch_name

        lines = [
            f"# Map Extraction Batch {batch_num:02d}",
            "",
            "> 请严格按照 `prompts/01_map_extract.md` 的格式，为以下每期视频分别输出一张结构化解剖卡（保存至 `data/cards/`）。",
            "",
        ]
        episode_names = []
        for ep_i, ep_path in enumerate(chunk, start=1):
            episode_names.append(ep_path.name)
            lines.append("---")
            lines.append("")
            lines.append(f"## Episode {ep_i} (`{ep_path.name}`)")
            lines.append("")
            lines.append(ep_path.read_text(encoding="utf-8").strip())
            lines.append("")

        content = "\n".join(lines).rstrip() + "\n"
        batch_path.write_text(content, encoding="utf-8")
        batches_meta.append(
            {
                "batch_file": batch_name,
                "episode_count": len(chunk),
                "episodes": episode_names,
                "chars": len(content),
            }
        )

    index_path = out_dir / "index.json"
    index_path.write_text(
        json.dumps(
            {
                "batch_size": args.batch_size,
                "total_episodes": len(files),
                "total_batches": len(batches_meta),
                "batches": batches_meta,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"[DONE] Created {len(batches_meta)} batch file(s) from {len(files)} episode(s) in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

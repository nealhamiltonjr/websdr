#!/usr/bin/env python3
"""Build a student-training file from the AI-teacher dataset (slice-94).

Reads the JSONL corpus accumulated by the teacher loop
(.openwebrx-plus/recordings/ai-teacher-dataset.jsonl by default),
drops empty/duplicate exchanges, sorts chronologically, and writes a
clean train.jsonl for a future local student model. Prints before/
after stats. Run inside Docker:

    docker run --rm -v "$PWD/scripts:/bench:ro" -v "$PWD/.openwebrx-plus:/data:ro" \
        websdr-server-test python3 /bench/build_teacher_dataset.py \
        --dataset /data/recordings/ai-teacher-dataset.jsonl --out /data/teacher-train.jsonl
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from openwebrx_plus.ai_teacher import dedupe_records, dataset_stats, load_dataset_records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        default=".openwebrx-plus/recordings/ai-teacher-dataset.jsonl",
        help="input teacher JSONL dataset",
    )
    parser.add_argument("--out", default="teacher-train.jsonl", help="output training JSONL")
    args = parser.parse_args()

    records = load_dataset_records(Path(args.dataset))
    before = dataset_stats(records)
    clean = dedupe_records(records)
    clean.sort(key=lambda r: str(r.get("ts") or ""))
    after = dataset_stats(clean)

    out_path = Path(args.out)
    with out_path.open("w", encoding="utf-8") as fh:
        for rec in clean:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"dataset: {args.dataset}")
    print(f"  raw examples:      {before['examples']}  by_decoder={before['by_decoder']}")
    print(f"  deduped examples:  {after['examples']}  by_decoder={after['by_decoder']}")
    print(f"  avg teacher latency: {after['avg_latency_ms']} ms")
    print(f"wrote {len(clean)} examples -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

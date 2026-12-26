#!/usr/bin/env python3
"""Train the local student model + evaluate it honestly (slice-117).

Trains ``StudentModel`` (char LM + edit channel, see
``openwebrx_plus/student_model.py``) on the teacher corpus and writes
``datasets/student-model.json``. Evaluation is reported two ways:

* **Record split** (seeded 80/20 shuffle) — optimistic: identical
  teacher strings appear on both sides.
* **Leave-one-teacher-out CV** — honest: the held-out message text
  never appears in training, so this measures correction of unseen
  callsigns/messages.

Metrics per split: exact-match rate and character error rate (CER)
for raw decoder output (baseline) vs student-corrected output.
Noise-only ``(no signal)`` records are excluded from headlines and
reported separately.

    docker run --rm -v "$PWD/scripts:/bench:ro" -v "$PWD/datasets:/data" \
        websdr-server-test python3 /bench/train_student.py --out-dir /data
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

from openwebrx_plus.student_model import StudentModel, edit_distance, train_student

NO_SIGNAL = "(no signal)"


def cer(pred: str, truth: str) -> float:
    return edit_distance(pred, truth) / max(len(truth), 1)


def evaluate(model: StudentModel, records: list[dict]) -> dict:
    real = [r for r in records if str(r.get("teacher") or "").strip() != NO_SIGNAL]
    negs = [r for r in records if str(r.get("teacher") or "").strip() == NO_SIGNAL]
    out: dict = {"n": len(real), "n_no_signal": len(negs)}
    def predict(r: dict) -> str:
        text = str(r.get("text") or "").strip()
        snr = (r.get("context") or {}).get("snr_db")
        if model.snr_gate is not None and snr is not None and float(snr) >= model.snr_gate:
            return text  # gated: decoder output trusted as-is
        return model.correct(text)

    for key, make in (("baseline", lambda r: str(r.get("text") or "").strip()),
                      ("student", predict)):
        exact = 0
        total_cer = 0.0
        by_dec: dict[str, dict] = {}
        for rec in real:
            truth = str(rec["teacher"]).strip()
            pred = make(rec)
            e = 1.0 if pred == truth else 0.0
            c = cer(pred, truth)
            exact += int(e)
            total_cer += c
            d = str((rec.get("context") or {}).get("decoder") or "?")
            bucket = by_dec.setdefault(d, {"n": 0, "exact": 0, "cer": 0.0})
            bucket["n"] += 1
            bucket["exact"] += int(e)
            bucket["cer"] += c
        out[key] = {
            "exact": exact,
            "exact_rate": round(exact / len(real), 4) if real else None,
            "cer_mean": round(total_cer / len(real), 4) if real else None,
            "by_decoder": {
                d: {
                    "n": b["n"],
                    "exact_rate": round(b["exact"] / b["n"], 4),
                    "cer_mean": round(b["cer"] / b["n"], 4),
                }
                for d, b in sorted(by_dec.items())
            },
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default="datasets/teacher-corpus.jsonl")
    parser.add_argument("--out-dir", default="datasets")
    parser.add_argument("--edit-penalty", type=float, default=3.0,
                        help="per-edit penalty beyond channel cost (LOTO-swept)")
    parser.add_argument("--lm-w", default="0.25,0.5,0.2,0.05",
                        help="trigram,bigram,unigram,uniform LM weights")
    parser.add_argument("--max-edit-dist", type=int, default=3,
                        help="hard guard: never correct farther than this")
    parser.add_argument("--augment-callsigns", type=int, default=20,
                        help="LM augmentation variants per teacher text")
    parser.add_argument("--snr-gate", default="0",
                        help="only correct inputs with snr_db below this ('none' disables)")
    args = parser.parse_args()
    lm_w = tuple(float(x) for x in args.lm_w.split(","))  # type: ignore[assignment]
    snr_gate = None if args.snr_gate == "none" else float(args.snr_gate)

    def train(recs: list[dict]) -> StudentModel:
        return train_student(
            recs,
            edit_penalty=args.edit_penalty,
            lm_w=lm_w,  # type: ignore[arg-type]
            max_edit_dist=args.max_edit_dist,
            snr_gate=snr_gate,
            augment_callsigns=args.augment_callsigns,
        )

    corpus_path = Path(args.corpus)
    records = [
        json.loads(line)
        for line in corpus_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    print(f"corpus: {len(records)} records from {corpus_path}")

    report: dict = {}

    # --- Record split (optimistic) ---
    shuffled = records[:]
    random.Random(42).shuffle(shuffled)
    cut = int(0.8 * len(shuffled))
    train_rec, test_rec = shuffled[:cut], shuffled[cut:]
    t0 = time.monotonic()
    model_split = train(train_rec)
    report["record_split"] = evaluate(model_split, test_rec)
    print(f"[record-split] {time.monotonic() - t0:.1f}s")

    # --- Leave-one-teacher-out CV (honest) ---
    teachers = sorted(
        {str(r["teacher"]).strip() for r in records}
        - {NO_SIGNAL, ""}
    )
    t0 = time.monotonic()
    base_exact = base_cer = stud_exact = stud_cer = 0.0
    base_n = stud_n = 0
    fold_rows = []
    for held in teachers:
        tr = [r for r in records if str(r.get("teacher") or "").strip() != held]
        te = [r for r in records if str(r.get("teacher") or "").strip() == held]
        fold = evaluate(train(tr), te)
        fold_rows.append({"teacher": held, **fold})
        base_exact += fold["baseline"]["exact"]
        base_cer += fold["baseline"]["cer_mean"] * fold["n"]
        stud_exact += fold["student"]["exact"]
        stud_cer += fold["student"]["cer_mean"] * fold["n"]
        base_n += fold["n"]
        stud_n += fold["n"]
    report["leave_one_teacher_out"] = {
        "n": base_n,
        "baseline": {
            "exact": int(base_exact),
            "exact_rate": round(base_exact / base_n, 4),
            "cer_mean": round(base_cer / base_n, 4),
        },
        "student": {
            "exact": int(stud_exact),
            "exact_rate": round(stud_exact / stud_n, 4),
            "cer_mean": round(stud_cer / stud_n, 4),
        },
        "folds": fold_rows,
    }
    print(f"[leave-one-teacher-out] {time.monotonic() - t0:.1f}s")

    # --- Full model artifact ---
    full = train(records)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "student-model.json").write_text(
        json.dumps(full.to_dict()), encoding="utf-8"
    )
    report["full_train_records"] = len(records)
    (out_dir / "student-eval.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )

    def line(name: str, s: dict) -> None:
        print(
            f"{name}: exact {s['baseline']['exact_rate']:.3f} -> "
            f"{s['student']['exact_rate']:.3f} | CER "
            f"{s['baseline']['cer_mean']:.3f} -> {s['student']['cer_mean']:.3f}"
        )

    print("\n=== evaluation (baseline -> student) ===")
    line("record-split (optimistic)", report["record_split"])
    line("leave-one-teacher-out (honest)", report["leave_one_teacher_out"])
    print(f"model -> {out_dir / 'student-model.json'}")
    print(f"report -> {out_dir / 'student-eval.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

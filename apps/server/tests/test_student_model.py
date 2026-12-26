"""Student corrector tests (slice-117) — alignment, training, correction.

Trains tiny in-test corpora (the committed datasets/ corpus is
exercised by scripts/train_student.py, not unit tests).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.student_model import (  # noqa: E402
    StudentModel,
    align_ops,
    edit_distance,
    train_student,
)


def _corpus() -> list[dict]:
    texts = [
        "CQ DE DL1ABC DL1ABC K",
        "DL1ABC DE G4SJH RST 599",
        "CQ CQ DE F8XYZ K",
        "G4SJH DE DL1ABC 5NN TNX",
    ]
    corrupted = {
        "CQ DE DL1ABC DL1ABC K": "CQ DE DL1ABK DL1ABC K",
        "DL1ABC DE G4SJH RST 599": "DL1ABC DE G4SJH RST 59",
        "CQ CQ DE F8XYZ K": "CQ CQ DE F8XY K",
        "G4SJH DE DL1ABC 5NN TNX": "G4SJH DE DL1ABC 5NN TN",
    }
    records = []
    for truth in texts:
        for _ in range(6):
            records.append({"text": truth, "teacher": truth})
        records.append({"text": corrupted[truth], "teacher": truth})
    records.append({"text": "TOTAL GARBAGE", "teacher": "(no signal)"})
    return records


def test_align_ops_roundtrip() -> None:
    ops = align_ops("ABC", "ADC")
    kinds = [k for k, _, _ in ops]
    assert kinds == ["match", "sub", "match"]
    assert edit_distance("ABC", "ADC") == 1
    assert edit_distance("ABC", "ABC") == 0
    assert edit_distance("", "AB") == 2
    ins = align_ops("AB", "AXB")
    assert ("ins", "", "X") in ins


def test_correct_improves_corrupted_text() -> None:
    model = train_student(_corpus())
    broken = "CQ DE DL1ABK DL1ABC K"
    fixed = model.correct(broken)
    assert edit_distance(fixed, "CQ DE DL1ABC DL1ABC K") < edit_distance(
        broken, "CQ DE DL1ABC DL1ABC K"
    )


def test_clean_text_passes_through() -> None:
    model = train_student(_corpus())
    clean = "CQ CQ DE F8XYZ K"
    assert model.correct(clean) == clean


def test_high_edit_penalty_preserves_input() -> None:
    model = train_student(_corpus(), edit_penalty=50.0)
    broken = "CQ DE DL1ABK DL1ABC K"
    assert model.correct(broken) == broken


def test_model_dict_roundtrip() -> None:
    model = train_student(_corpus(), edit_penalty=1.5)
    restored = StudentModel.from_dict(model.to_dict())
    assert restored.alphabet == model.alphabet
    assert restored.edit_penalty == 1.5
    probe = "DL1ABC DE G4SJH RST 59"
    assert restored.correct(probe) == model.correct(probe)


def test_max_edit_dist_guard_returns_input() -> None:
    model = train_student(_corpus(), max_edit_dist=0)
    broken = "CQ DE DL1ABK DL1ABC K"
    assert model.correct(broken) == broken


def test_empty_and_whitespace_unchanged() -> None:
    model = train_student(_corpus())
    assert model.correct("") == ""
    assert model.correct("   ") == "   "

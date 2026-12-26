"""Local student corrector (slice-117) — noisy-channel text correction.

The student half of the AI-teacher loop (slice-90/94): trained on the
labeled corpus in ``datasets/`` (decoder output → ground-truth text),
it repairs weak-signal decode fragments locally, with no remote
teacher in the loop. Model: an interpolated character n-gram LM over
teacher texts times an edit channel (match/substitute/delete/insert
probabilities learned from alignments of (teacher, decode) pairs).
Correction hill-climbs single edits maximising
``log P_LM(x) + log P_channel(y|x)``; the identity candidate always
competes, so clean decodes pass through unchanged.

Pure stdlib (ADR-004: no scipy/sklearn in the live path; training is
offline counting). Train with ``scripts/train_student.py``; the
artifact is a plain JSON dict (``StudentModel.to_dict``).
"""

from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path
from typing import Any

_START = "\x02"
_END = "\x03"
_ALPHA = 0.1  # add-alpha smoothing for LM + channel distributions
_LM_W = (0.55, 0.30, 0.10, 0.05)  # trigram, bigram, unigram, uniform
_MIN_GAIN = 1e-9


def align_ops(source: str, target: str) -> list[tuple[str, str, str]]:
    """Levenshtein alignment of ``source``→``target`` as op triples.

    Each op is ``(kind, src_char, dst_char)`` with kind in
    ``{"match", "sub", "del", "ins"}`` (empty string for the absent side).
    """
    n, m = len(source), len(target)
    # dp[i][j] = edit distance source[:i] -> target[:j]
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i
    for j in range(1, m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if source[i - 1] == target[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j - 1] + cost,
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
            )
    ops: list[tuple[str, str, str]] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            cost = 0 if source[i - 1] == target[j - 1] else 1
            if dp[i][j] == dp[i - 1][j - 1] + cost:
                kind = "match" if cost == 0 else "sub"
                ops.append((kind, source[i - 1], target[j - 1]))
                i -= 1
                j -= 1
                continue
        if i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            ops.append(("del", source[i - 1], ""))
            i -= 1
            continue
        ops.append(("ins", "", target[j - 1]))
        j -= 1
    ops.reverse()
    return ops


def edit_distance(a: str, b: str) -> int:
    return sum(1 for kind, _, _ in align_ops(a, b) if kind != "match")


class StudentModel:
    """Character LM + edit channel with hill-climbing correction."""

    def __init__(self, data: dict[str, Any]) -> None:
        # Tunables persisted with the artifact (swept on LOTO-CV, slice-117):
        # edit_penalty charges per character edit beyond the channel
        # cost — without it, accumulated micro LM gains hallucinate
        # trained messages onto unseen text.
        self.edit_penalty: float = float(data.get("edit_penalty", 0.0))
        # Hard guard: never return a correction farther than this from
        # the input (swept on LOTO-CV — stops wholesale rewrites of
        # already-correct decodes of unseen messages).
        self.max_edit_dist: int = int(data.get("max_edit_dist", 10**9))
        # SNR gate (LOTO-swept): callers should only correct inputs
        # below this SNR — at/above it the decoder is usually already
        # exact and correction only adds hallucination risk. None =
        # no gate.
        raw_gate = data.get("snr_gate")
        self.snr_gate: float | None = float(raw_gate) if raw_gate is not None else None
        raw_w = data.get("lm_w") or list(_LM_W)
        self.lm_w: tuple[float, float, float, float] = (
            float(raw_w[0]), float(raw_w[1]), float(raw_w[2]), float(raw_w[3])
        )
        self.alphabet: list[str] = list(data["alphabet"])
        self.lm: dict[str, dict[str, int]] = {
            ctx: dict(counts) for ctx, counts in data["lm"].items()
        }
        self.sub: dict[str, dict[str, int]] = {
            a: dict(counts) for a, counts in data["sub"].items()
        }
        self.delete: dict[str, int] = dict(data["delete"])
        self.insert: dict[str, int] = dict(data["insert"])
        self._log_sub: dict[tuple[str, str], float] = {}
        self._log_del: dict[str, float] = {}
        self._log_ins: dict[str, float] = {}
        self._precompute_channel()

    # -- (de)serialization ---------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "alphabet": self.alphabet,
            "lm": self.lm,
            "sub": self.sub,
            "delete": self.delete,
            "insert": self.insert,
            "edit_penalty": self.edit_penalty,
            "lm_w": list(self.lm_w),
            "max_edit_dist": self.max_edit_dist,
            "snr_gate": self.snr_gate,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StudentModel:
        return cls(data)

    # -- channel probabilities ----------------------------------------------

    def _precompute_channel(self) -> None:
        a_size = len(self.alphabet)
        for a in self.alphabet:
            row = self.sub.get(a, {})
            total = sum(row.values()) + self.delete.get(a, 0)
            denom = total + _ALPHA * (a_size + 1)
            for b in self.alphabet:
                p = (row.get(b, 0) + _ALPHA) / denom
                self._log_sub[(a, b)] = math.log(p)
            self._log_del[a] = math.log((self.delete.get(a, 0) + _ALPHA) / denom)
        src_total = sum(self.delete.values()) + sum(
            sum(row.values()) for row in self.sub.values()
        )
        # Insertion probability per source char (position-independent).
        denom = src_total + _ALPHA * a_size
        for b in self.alphabet:
            self._log_ins[b] = math.log((self.insert.get(b, 0) + _ALPHA) / denom)

    def channel_logprob(self, x: str, y: str) -> float:
        """Best-alignment (Viterbi) log P(y | x) under the edit channel."""
        n, m = len(x), len(y)
        neg = -1e18
        dp = [[neg] * (m + 1) for _ in range(n + 1)]
        dp[0][0] = 0.0
        for i in range(n + 1):
            for j in range(m + 1):
                if dp[i][j] == neg and (i or j):
                    continue
                cur = dp[i][j]
                floor = -12.0  # OOV chars (decode garbage): heavy penalty
                if i < n and j < m:
                    lp = self._log_sub.get((x[i], y[j]), floor)
                    dp[i + 1][j + 1] = max(dp[i + 1][j + 1], cur + lp)
                if i < n:
                    lp = self._log_del.get(x[i], floor)
                    dp[i + 1][j] = max(dp[i + 1][j], cur + lp)
                if j < m:
                    lp = self._log_ins.get(y[j], floor)
                    dp[i][j + 1] = max(dp[i][j + 1], cur + lp)
        return dp[n][m]

    # -- language model -------------------------------------------------------

    def _level_prob(self, ctx: str, ch: str) -> float:
        counts = self.lm.get(ctx)
        if not counts:
            return 0.0
        total = sum(counts.values()) + _ALPHA * len(self.alphabet)
        return (counts.get(ch, 0) + _ALPHA) / total

    def lm_logprob(self, x: str) -> float:
        w3, w2, w1, w0 = self.lm_w
        seq = _START + _START + x + _END
        total = 0.0
        for i in range(2, len(seq)):
            ch = seq[i]
            if ch not in self.alphabet and ch != _END:
                # Out-of-alphabet characters score at the uniform floor.
                p = w0 / max(len(self.alphabet), 1)
            else:
                p = (
                    w3 * self._level_prob(seq[i - 2 : i], ch)
                    + w2 * self._level_prob(seq[i - 1 : i], ch)
                    + w1 * self._level_prob(_START, ch)
                    + w0 / max(len(self.alphabet), 1)
                )
            total += math.log(max(p, 1e-12))
        return total

    def top_chars(self, prefix: str, k: int = 8) -> list[str]:
        """Highest-probability next chars after ``prefix`` (LM-guided edits)."""
        ctx2 = (_START + _START + prefix)[-2:]
        ctx1 = ctx2[-1:]
        scored = sorted(
            self.alphabet,
            key=lambda c: -(
                self.lm_w[0] * self._level_prob(ctx2, c)
                + self.lm_w[1] * self._level_prob(ctx1, c)
            ),
        )
        return scored[:k]

    # -- scoring + correction ---------------------------------------------------

    def score(self, x: str, y: str) -> float:
        return (
            self.lm_logprob(x)
            + self.channel_logprob(x, y)
            - self.edit_penalty * edit_distance(x, y)
        )

    def correct(self, text: str, max_rounds: int = 12) -> str:
        """Hill-climb single edits maximising LM(x) + channel(y|x)."""
        y = text
        if not y.strip():
            return y
        cache: dict[str, float] = {}

        def score_of(x: str) -> float:
            if x not in cache:
                cache[x] = self.score(x, y)
            return cache[x]

        best = y
        best_score = score_of(y)
        for _ in range(max_rounds):
            improved = False
            for cand in self._neighbors(best):
                if cand == best:
                    continue
                s = score_of(cand)
                if s > best_score + _MIN_GAIN:
                    best, best_score, improved = cand, s, True
            if not improved:
                break
        if edit_distance(best, y) > self.max_edit_dist:
            return y
        return best

    def _neighbors(self, x: str) -> list[str]:
        out: list[str] = []
        for i in range(len(x)):
            out.append(x[:i] + x[i + 1 :])  # delete
            for c in self.top_chars(x[:i], k=8):
                if c != x[i]:
                    out.append(x[:i] + c + x[i + 1 :])  # substitute
            for c in self.top_chars(x[:i], k=6):
                out.append(x[:i] + c + x[i:])  # insert before i
        for c in self.top_chars(x, k=6):
            out.append(x + c)  # append
        return out


_CALLSIGN_RE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z]{1,3}$")
_CS_LETTERS = "ABCDEFGHJKLMNPRSTWXYZ"


def _augment_callsign_texts(teacher: str, count: int) -> list[str]:
    """``count`` variants of ``teacher`` with callsign tokens randomized."""
    if count <= 0:
        return []
    rng = random.Random(1234)  # deterministic augmentation
    tokens = teacher.split(" ")
    if not any(_CALLSIGN_RE.match(tok) for tok in tokens):
        return []

    def rand_callsign() -> str:
        prefix = "".join(rng.choices(_CS_LETTERS, k=rng.choice([1, 2])))
        suffix = "".join(rng.choices(_CS_LETTERS, k=rng.choice([2, 3])))
        return f"{prefix}{rng.randrange(10)}{suffix}"

    out: list[str] = []
    for _ in range(count):
        out.append(
            " ".join(rand_callsign() if _CALLSIGN_RE.match(tok) else tok for tok in tokens)
        )
    return out


def train_student(
    records: list[dict[str, Any]],
    edit_penalty: float = 0.0,
    lm_w: tuple[float, float, float, float] | None = None,
    max_edit_dist: int = 10**9,
    snr_gate: float | None = None,
    augment_callsigns: int = 0,
) -> StudentModel:
    """Fit LM + channel on corpus records ({text, teacher} pairs).

    Records whose teacher is ``"(no signal)"`` (noise-only negatives)
    are excluded from LM/channel training — reported separately in
    evaluation.
    """
    pairs: list[tuple[str, str]] = []
    for rec in records:
        teacher = str(rec.get("teacher") or "").strip()
        text = str(rec.get("text") or "").strip()
        if teacher and teacher != "(no signal)":
            pairs.append((teacher, text))
    alphabet = sorted({ch for teacher, _ in pairs for ch in teacher} | {" "})

    lm: dict[str, dict[str, int]] = {}

    def bump(ctx: str, ch: str) -> None:
        row = lm.setdefault(ctx, {})
        row[ch] = row.get(ch, 0) + 1

    sub: dict[str, dict[str, int]] = {}
    delete: dict[str, int] = {}
    insert: dict[str, int] = {}
    # LM training texts: the teachers, plus optional callsign-augmented
    # variants (random pattern callsigns substituted into callsign
    # slots) so the LM learns callsign *structure* instead of
    # memorizing the specific training callsigns (slice-117 sweep).
    lm_texts: list[str] = []
    for teacher, _text in pairs:
        lm_texts.append(teacher)
        for variant in _augment_callsign_texts(teacher, augment_callsigns):
            lm_texts.append(variant)
    for lm_text in lm_texts:
        seq = _START + _START + lm_text + _END
        for i in range(2, len(seq)):
            ch = seq[i]
            bump(seq[i - 2 : i], ch)
            bump(seq[i - 1 : i], ch)
            bump(_START, ch)
    for teacher, text in pairs:
        for kind, src, dst in align_ops(teacher, text):
            if kind in ("match", "sub"):
                row = sub.setdefault(src, {})
                row[dst] = row.get(dst, 0) + 1
            elif kind == "del":
                delete[src] = delete.get(src, 0) + 1
            elif kind == "ins":
                insert[dst] = insert.get(dst, 0) + 1
    data: dict[str, Any] = {
        "alphabet": alphabet,
        "lm": lm,
        "sub": sub,
        "delete": delete,
        "insert": insert,
        "edit_penalty": edit_penalty,
        "max_edit_dist": max_edit_dist,
        "snr_gate": snr_gate,
    }
    if lm_w is not None:
        data["lm_w"] = list(lm_w)
    return StudentModel(data)


def load_student_model(path: Path) -> StudentModel | None:
    """Load a trained artifact; None (never raises) if missing/corrupt."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return StudentModel.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def correct_event(event: dict[str, Any], model: StudentModel | None) -> dict[str, Any]:
    """Attach a student correction to a decoder event (slice-119 wiring).

    Acts only on ``kind in ("message", "text")`` events with a short
    ``text`` field (FT8 messages, CW/RTTY snapshots). The original
    ``text`` is never modified; a changed correction adds
    ``student_text``/``student_changed``. Numeric ``snr_db`` at/above
    the model gate leaves the event untouched.
    """
    if model is None:
        return event
    if event.get("kind") not in ("message", "text"):
        return event
    text = event.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 160:
        return event
    snr = event.get("snr_db")
    if (
        isinstance(snr, (int, float))
        and model.snr_gate is not None
        and float(snr) >= model.snr_gate
    ):
        return event
    corrected = model.correct(text)
    if corrected == text:
        return event
    return {**event, "student_text": corrected, "student_changed": True}


__all__ = [
    "StudentModel",
    "align_ops",
    "correct_event",
    "edit_distance",
    "load_student_model",
    "train_student",
]

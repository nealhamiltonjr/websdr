# Teacher corpora

Labeled JSONL corpora in the AI-teacher schema
(`{id, ts, context{decoder, mode, freq_hz, snr_db, synthetic}, instruction, text, teacher, model, latency_ms}`,
see `apps/server/openwebrx_plus/ai_teacher.py`). These feed
`scripts/build_teacher_dataset.py` → `train.jsonl` for a future local
student model (decoder-assist / denoise roadmap, slice-90/94).

## teacher-corpus.jsonl (slice-116, 2026-12-26)

155 records generated deterministically by
`scripts/generate_teacher_dataset.py` (seed 20261226):

- **CW (119):** keyed-tone Morse at 15/20/25 WPM, SNR −12…+20 dB,
  decoded by this app's `CwDecoderPlugin` in production-sized chunks.
- **RTTY (36):** 45.45-baud FSK ITA2, same SNR sweep, decoded by
  `RttyDecoderPlugin`.
- `teacher` = ground-truth transmitted text
  (`model="synthetic-ground-truth"`); 108/155 decodes are exact,
  the rest pair fragments/garbage with the intended text. 3
  noise-only negatives pair garbage with `"(no signal)"`.

Honest limits: synthetic channel (AWGN only, no multipath/fading/
adjacent-channel interference), two modes. Live captures (e.g.
boomerthedog CW/FT8 via `KiwiSource`, slice-113 fork support) can
extend this file with `synthetic: false` context and a
validator/ground-truth teacher — append with the same schema; the
export dedupe keeps them.

Regenerate:

```bash
docker run --rm -v "$PWD/scripts:/bench:ro" -v "$PWD/datasets:/data" \
    websdr-server-test python3 /bench/generate_teacher_dataset.py \
    --out /data/teacher-corpus.jsonl
```

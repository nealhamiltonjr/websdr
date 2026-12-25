# NOTICE — DeepFilterNet3 inference (slice-85)

This crate's denoiser is built on the **`deep-filter-rt`** crate
(version 0.2.0, <https://crates.io/crates/deep-filter-rt>), which
provides pure-Rust (tract) real-time inference for DeepFilterNet3 with
the model weights embedded. The crate is a vendored, maintained copy
of `deep_filter` (`libDF`) from the DeepFilterNet project by
**Hendrik Schröter**, taken at upstream commit
`d375b2d8309e0935d165700c91da9de862a99c31` (2024-10-17). The embedded
DeepFilterNet3 model files are the upstream
`models/DeepFilterNet3_onnx.tar.gz` contents, unpacked and unchanged.

## License

DeepFilterNet and `deep-filter-rt` are licensed under **MIT OR
Apache-2.0** (at your option), like the upstream code and weights:

- MIT License — <https://opensource.org/licenses/MIT>
- Apache License 2.0 — <https://www.apache.org/licenses/LICENSE-2.0>

The full license texts ship with the `deep-filter-rt` crate
(`LICENSE-MIT` / `LICENSE-APACHE` in the crate distribution) and are
incorporated by reference here. This package itself is part of
OpenWebRX+ (AGPL-3.0-or-later); the permissive upstream terms are
compatible with that distribution.

## Changes from upstream `deep_filter`

Per the upstream crate's own NOTICE: renamed to `deep-filter-rt`,
reduced to real-time inference (training/dataset/WASM/binaries
removed), model embedded from unpacked files, updated to tract 0.23 /
ndarray 0.17 / edition 2024, clippy/rustfmt fixes. Our wrapper
(`src/deepfilternet.rs`) adds only the 8 kHz ↔ 48 kHz windowed-sinc
resampling and the C-ABI streaming contract around `DfTract::process`.

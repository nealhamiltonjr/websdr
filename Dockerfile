# OpenWebRX+ — Dockerfile (slice-64)
# Multi-stage build: build libcsdr + pycsdr + frontend, then copy to a slim runtime image.

# --- Stage 1: Build C/C++/Rust dependencies ---
FROM python:3.12-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git pkg-config libfftw3-dev libsamplerate0-dev \
    curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Rust (for packages/ai-rust).
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"

WORKDIR /build

# Clone + build libcsdr.
RUN git clone --depth 1 https://github.com/jketterl/csdr.git && \
    cd csdr && \
    sed -i '/target_link_libraries(csdr/i target_include_directories(csdr PUBLIC ${SAMPLERATE_INCLUDE_DIRS} ${FFTW3_INCLUDE_DIRS})' \
    src/lib/CMakeLists.txt && \
    sed -i '/target_link_libraries(csdr/i target_link_directories(csdr PUBLIC ${SAMPLERATE_LIBRARY_DIRS} ${FFTW3_LIBRARY_DIRS})' \
    src/lib/CMakeLists.txt && \
    mkdir build && cd build && \
    cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local .. && \
    make -j$(nproc) && make install && ldconfig

# Clone + build pycsdr.
RUN git clone --depth 1 https://github.com/jketterl/pycsdr.git && \
    cd pycsdr && \
    python3.12 -m venv /opt/venv && \
    /opt/venv/bin/pip install setuptools wheel && \
    /opt/venv/bin/pip install --no-build-isolation --no-deps . && \
    PKG_CONFIG_PATH=/usr/local/lib/pkgconfig \
    CFLAGS="-I/usr/local/include" \
    LDFLAGS="-L/usr/local/lib -Wl,-rpath,/usr/local/lib" \
    /opt/venv/bin/pip install --no-build-isolation --no-deps .

# Build the Rust AI cdylib (DeepFilterNet3 inference, slice-85).
# The crate's unit tests run here so a broken model wrapper fails the
# image build instead of a user's audio path at runtime.
COPY packages/ai-rust/Cargo.toml packages/ai-rust/Cargo.lock packages/ai-rust/NOTICE.md /build/packages/ai-rust/
COPY packages/ai-rust/src/ /build/packages/ai-rust/src/
ENV CARGO_BUILD_JOBS=2
RUN cargo test --release --locked --manifest-path /build/packages/ai-rust/Cargo.toml && \
    cargo build --release --locked --manifest-path /build/packages/ai-rust/Cargo.toml && \
    strip /build/packages/ai-rust/target/release/libowrx_ai.so

# --- Stage 2: Build frontend ---
FROM node:22-bookworm-slim AS frontend-builder

WORKDIR /build
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY apps/web/package.json apps/web/package.json
COPY packages/shared-types/package.json packages/shared-types/package.json
RUN npm install -g pnpm@9 && pnpm install --frozen-lockfile
COPY apps/web/ apps/web/
COPY packages/shared-types/ packages/shared-types/
RUN mkdir -p /build/apps/web/public/pkg && cd /tmp && npm pack @shiguredo/rnnoise-wasm@2025.1.5 >/dev/null && tar xzf shiguredo-rnnoise-wasm-2025.1.5.tgz && cp package/dist/rnnoise.js /build/apps/web/public/pkg/rnnoise_wasm.js
RUN node --input-type=module -e "globalThis.window = globalThis; const { Rnnoise } = await import('./apps/web/public/pkg/rnnoise_wasm.js'); const rn = await Rnnoise.load(); const st = rn.createDenoiseState(); let vad = 0; for (let f = 0; f < 4; f++) { const x = new Float32Array(480).fill(1000); vad = st.processFrame(x); if (!Number.isFinite(vad)) throw new Error('rnnoise smoke failed'); } st.destroy(); console.log('rnnoise wasm smoke ok');"
RUN pnpm --filter openwebrx-plus-web exec vite build --base=/app/

# --- Stage 3: Runtime image ---
FROM python:3.12-slim-bookworm AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    libfftw3-double3 libfftw3-single3 libsamplerate0 libgomp1 libopus0 \
    && rm -rf /var/lib/apt/lists/*

# Copy the built libcsdr.
COPY --from=builder /usr/local/lib/libcsdr* /usr/local/lib/
COPY --from=builder /usr/local/include/csdr/ /usr/local/include/csdr/
RUN ldconfig

# Copy the venv with pycsdr.
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
ENV LD_LIBRARY_PATH="/usr/local/lib"

# Copy the server source.
COPY apps/server/ /app/server/

# Copy the built frontend (rest.py serves <server-root>/static at /app/).
COPY --from=frontend-builder /build/apps/web/dist/ /app/server/static/
WORKDIR /app/server

# Install Python deps (without pycsdr — already in the venv). The server
# package itself is installed --no-deps (its pycsdr git reference must not
# be rebuilt/evict the prebuilt copy); the remaining declared deps from
# apps/server/pyproject.toml are installed explicitly.
RUN /opt/venv/bin/pip install --no-deps -e . && \
    /opt/venv/bin/pip install \
      "fastapi[standard]>=0.115.0" \
      "uvicorn[standard]>=0.32.0" \
      "websockets>=13.1" \
      "httpx>=0.27.2" \
      "pydantic>=2.9.2" \
      "pydantic-settings>=2.6.0" \
      "tomli_w>=1.0.0" \
      "numpy>=2.1.3" \
      "structlog>=24.4.0" \
      "prometheus-client>=0.21.1" \
      "sgp4>=2.0" \
      "webauthn>=2.0"

# Bake the default HF fixture so the stock image boots to a real
# file-source receiver instead of the simulated fallback (~16 MB).
COPY scripts/generate_iq_fixtures.py /tmp/generate_iq_fixtures.py
RUN python3 /tmp/generate_iq_fixtures.py --out /app/server/fixtures/iq --which hf_20m

# Copy the Rust DeepFilterNet3 cdylib built in the builder stage (slice-85).
# Guarded so a builder that skipped the Rust step still produces an image
# (the server then falls back to the numpy denoiser).
RUN --mount=type=bind,from=builder,target=/mnt/builder,readonly \
    sh -c 'src=/mnt/builder/build/packages/ai-rust/target/release/libowrx_ai.so; if [ -f "$src" ]; then mkdir -p /app/packages/ai-rust/target/release/ && cp "$src" /app/packages/ai-rust/target/release/; fi; true'

EXPOSE 8073

ENV OPENWEBRX_HOST=0.0.0.0
ENV OPENWEBRX_PORT=8073
ENV OPENWEBRX_TIER=prod

CMD ["python", "-m", "openwebrx_plus"]

# --- Stage 4: server tests (docker build --target server-test) ---
# Reuses the runtime image (pycsdr venv + deps + server sources/tests) and
# adds only the test runner. Fixtures are baked in-image (the .cf32 files
# are gitignored). Run: docker build --target server-test -t websdr-server-test . && docker run --rm websdr-server-test
FROM runtime AS server-test
RUN /opt/venv/bin/pip install pytest pytest-asyncio pytest-cov anyio ruff mypy
# Tests expect the dev tier defaults (runtime stage pins prod via ENV).
ENV OPENWEBRX_TIER=dev
# Tests import repo-root scripts via parents[3]/scripts == /scripts here.
COPY scripts/generate_iq_fixtures.py /scripts/generate_iq_fixtures.py
COPY scripts/sbs1_to_ndjson.py /scripts/sbs1_to_ndjson.py
RUN python3 /scripts/generate_iq_fixtures.py --out /app/server/fixtures/iq
WORKDIR /app/server
CMD ["python", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"]

# --- Stage 5: web tests (docker build --target web-test) ---
# Reuses the frontend-builder stage (node_modules installed, sources copied).
# Run: docker build --target web-test -t websdr-web-test . && docker run --rm websdr-web-test
FROM frontend-builder AS web-test
WORKDIR /build
CMD ["sh", "-c", "cd /build/apps/web && pnpm exec vitest run && pnpm exec tsc --noEmit"]

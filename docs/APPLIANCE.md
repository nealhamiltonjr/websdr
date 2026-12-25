# Appliance deployment — Pi / NUC receiver box (slice-88)

Run OpenWebRX+ as a dedicated always-on receiver on a Raspberry Pi
4/5, a small NUC, or any Linux host with SDRs attached. Everything
runs in Docker; the only host-level steps are udev permissions and
(optional) systemd auto-start.

## Resource expectations

Measured on the (4-core x86) sandbox host — see ADR-008 for the full
table and method (`scripts/benchmark_receivers.py`):

- Marginal cost per additional realtime receiver at 250 kSPS:
  **≈0.018 core** (8 receivers ≈ 0.15 core total, ~206 MB RSS).
- A 2.4 MSPS wideband receiver extrapolates to ≈0.17 core marginal.
- Pi 4/5 per-core performance is roughly 2–3× slower than the
  sandbox host: expect comfortable HF multi-receiver use and a
  single wideband RTL-SDR, not many simultaneous 2.4 MSPS chains.
- The DeepFilterNet3 denoiser (opt-in, slice-85) costs roughly
  7% of one core per AI-mode stream; the default numpy denoiser is
  much cheaper.

## Install

Prerequisites: Docker Engine + Compose v2, git.

```bash
git clone <your-fork-or-mirror> openwebrx-plus   # or copy the tree
cd openwebrx-plus

# 1) USB device permissions for your SDRs (adjust VID:PID via lsusb)
sudo cp deploy/udev/99-owrx-sdr.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
# make sure your user is in plugdev (needed for host-side tools):
sudo usermod -aG plugdev $USER   # then re-login

# 2) Build + run (first build takes ~10 min: libcsdr, the Rust AI
#    cdylib with DeepFilterNet3, and the frontend)
docker compose -f docker-compose.yml -f docker-compose.appliance.yml up -d --build
```

Then open `http://<host-ip>:8073/`. The default receiver boots the
baked HF fixture unless `OPENWEBRX_DEFAULT_SOURCE_TYPE` says
otherwise (the appliance overlay defaults to `rtl_sdr`).

Builds are multi-arch by construction (the Dockerfile compiles
libcsdr/pycsdr, the Rust cdylib, and the frontend from source), so
you can either build on the Pi/NUC itself or cross-build:

```bash
docker buildx build --platform linux/arm64 -t openwebrx-plus:arm64 --target runtime --load .
```

## Optional: start on boot

```bash
sudo cp deploy/systemd/openwebrx-plus.service /etc/systemd/system/
# edit WorkingDirectory= to your checkout path if it is not /opt/openwebrx-plus
sudo systemctl daemon-reload
sudo systemctl enable --now openwebrx-plus
```

## Configuration

Server settings come from environment variables (prefix
`OPENWEBRX_`, nested with `__`, e.g.
`OPENWEBRX_DSP__ENABLE_DEEPFILTERNET=1`) or an optional `config.toml`
see `openwebrx_plus/config/__init__.py`. Useful appliance knobs:

| Variable | Meaning |
| --- | --- |
| `OPENWEBRX_DEFAULT_SOURCE_TYPE` | `rtl_sdr` (overlay default), `airspy`, `file`, … |
| `OPENWEBRX_DSP__ENABLE_DEEPFILTERNET` | `1` promotes DeepFilterNet3 over the numpy denoiser |
| `OPENWEBRX_AI_LIB` | explicit path to `libowrx_ai.so` (rarely needed) |
| `OWRX_MEM_LIMIT` / `OWRX_CPUS` | container resource caps (overlay defaults 2g / 2.0) |

Persistent state lives in the `recordings` and `config` Docker
volumes from the base compose file. Back those up to preserve IQ
recordings, user settings, tokens/passkeys.

## First login (auth)

Auth is off until the first token exists. On a trusted LAN, mint the
owner token once and store it safely — it's shown only once:

```bash
curl -s -X POST http://<host-ip>:8073/api/auth/tokens \
  -H 'Content-Type: application/json' \
  -d '{"label":"owner","role":"admin"}'
```

Or use Settings → Access in the web UI (slice-84) to create tokens
and invites later. Passkeys require HTTPS (or localhost): set
`OPENWEBRX_TLS_CERT_FILE` / `OPENWEBRX_TLS_KEY_FILE` (and
`OPENWEBRX_RP_ID` if you use a DNS name) per slice-82 before
enrolling passkeys. Don't expose port 8073 to the internet over
plain HTTP.

## Updating

```bash
cd openwebrx-plus && git pull
docker compose -f docker-compose.yml -f docker-compose.appliance.yml up -d --build
```

## Hardware notes

- Prefer a powered USB hub on Pi-class hosts; RTL-SDRs draw enough
  current to upset marginal 5 V rails under load.
- If the container can't see the SDR, check in order: `lsusb` on the
  host → udev rules reloaded → device replugged → compose `devices:`
  passthrough present (appliance overlay) → container logs
  (`docker compose logs -f openwebrx-plus`).
- Remote receivers (Kiwi, SpyServer, OpenWebRX peers, SDRangel) need
  no USB at all — pick them in Add Receiver instead.

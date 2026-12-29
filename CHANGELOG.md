# Changelog

All notable changes to **Omarchy AI Sentinel** are documented in this file.

## [1.5.1] - 2026-12-29

### Fixed
- **Secret & diagnostics redaction**: Added regex fallback in `sanitize_cmd_str()` for malformed/unquoted command lines, expanded sensitive flag/env coverage, redacted secrets inside `record_event()`, and sanitized `model`, `health_detail`, and `recent_events` (including `/home/<user>` paths) inside `build_diagnostics()`. Also preserved `sampler_error` on collection failures and added `schema_version`, `plugin_version`, `gpu_temp_c`, `gpu_power_w`, and `anon_ram_mib`.
- **State concurrency & pure scanning**: Added `fcntl.flock` serialization around state/event/preset writes to prevent dropped concurrent events, moved `record_health_changes()` out of `scan_ai_processes()` into `collect_snapshot(persist_health=True)`, and passed `persist_health=False` from `build_diagnostics()`.
- **HTTP 5xx degraded status & Ollama accuracy**: `probe_server_health()` now reports `degraded` on HTTP 500–599 responses, unmatched Ollama models report `pid: None` instead of port `11434`, and `get_ollama_base_url()` / `get_ollama_port()` parse schemes, IPv6, paths, and ports via `urllib.parse.urlsplit`.
- **Process detection accuracy**: Narrowed `--type=` skipping to Chromium/Electron subprocess types, added Linux 15-char truncated `xdg-desktop-por` to both `_IGNORE_COMMS` and `PROTECTED_COMMS`, and prioritized custom preset patterns over built-in labels (while preserving built-in health/endpoint behavior).
- **Control script hardening**: Added timeouts and `TimeoutExpired`/`OSError` guards to `systemctl` and `Popen` calls, blocked `FORBIDDEN_SERVICE_KEYWORDS` units across `systemctl` lifecycle commands (regardless of flag ordering or extra unit args), gave surviving direct children a brief graceful shutdown before `SIGKILL` on early parent exit, verified non-owned Ollama unloads against `/api/ps`, and batched systemd status checks in `stop_all()` with fallback when `systemctl show` fails.
- **QML & i18n polish**: Defaulted `gpu_available` to `false` until first poll, validated `JSON.parse()` output in `BarWidget.qml`, sized `STOP`/`UNLOAD` and `+ Pin` buttons dynamically for localized labels (e.g., `pt-BR`), switched server header to `RowLayout`, replaced `parent.parent.isCopied` with an explicit `copyBtn` ID, skipped burst refreshes on clipboard actions, wired `isSamplerRefreshing` opacity feedback, and aligned `i18n` keys.

### Added & Changed
- Added optional validated `STRATA_API_KEY_ENV` override to `scripts/dsh-local-strata` (backward-compatible default preserved).
- Decomposed `scan_ai_processes()` into cohesive helpers, removed dead functions/imports (`is_systemd_service`, `systemd_unit_state`, `_parse_nonnegative`, unused `urllib.error` / `MAX_EVENTS`), and reused shared constants from `scripts/sentinel_state.py`.
- Added `SECURITY.md`, `.gitleaksignore` (single historical test-fixture false positive in `ddfc5da`), hardened `.gitignore`, and expanded `.github/workflows/tests.yml` with `permissions: contents: read`, Python 3.14, `-W error::ResourceWarning`, i18n parity, `bash -n`/`shellcheck`, and `gitleaks` secret scanning.
- Replaced synthetic literal token fixtures in `tests/test_ai_sentinel.py` with dynamically constructed strings and expanded the suite from 27 to 45 tests.

## [1.5.0] - 2026-12-23

### Added
- **Systemd-supervised wrapper detection**: Automatically detects AI servers whose systemd unit matches an allowed AI prefix (such as `llama-server.service` wrapping a custom Python router script), surfacing their port, model, health, and uptime.
- **Reusable `SegmentedMeter` component** in `Panel.qml` for consistent, animated GPU VRAM and System RAM bars.
- **Degraded & memory-pressure status banner states** with theme-aware warning/urgent tones.
- **Server uptime display** and **copy endpoint confirmation feedback** (`✓ Copied`).
- **Markup-neutralized bar tooltip helper** (`neutralizeMarkup`) in `BarWidget.qml`.
- **GitHub brand identity**: Vector logo (`assets/logo.svg`), hero banner (`assets/banner.svg`), architecture diagram (`assets/architecture.svg`), and social preview (`assets/social-preview.png`).
- **GitHub Actions CI workflow**, `CONTRIBUTING.md`, and `CHANGELOG.md`.

### Fixed
- **False positive process detection**: Ignored `systemctl`, `journalctl`, and inspection tools so concurrent unit checks are never misreported as running AI servers.
- **Strata nested process rollup**: Aggregated deeply nested Strata launcher/runtime/server candidates into the top-level engine card and handled `.strata` model paths cleanly.
- **DSH local launcher portability**: Falls back cleanly to `dsh web` when the local Strata preset file is absent.
- **Preset form keyboard navigation**: Fixed `Tab` order and added missing `Esc` handling on GPU budget and context fields.
- **Preset tile layout**: Fixed leading `" · "` when only context size is set, centered titles without subtitles, and added clearance for the custom delete button.
- **Health row overflow**: Converted to `RowLayout` so longer status badges never push details past the card edge.
- **Timer race condition**: Preserved `releasingAll` / `launchingPresetId` / `pendingStops` state while `ctlProcess` is still running.
- **Theme contrast**: Replaced hardcoded white/emerald colors with luminance-based `contrastOn()` and Omarchy theme tokens.
- **QML binding loop**: Removed self-referential width binding in quick-start preset rows.
- **Python 3.14 `ResourceWarning`**: Explicitly closed `HTTPError` responses during health probes.
- **Word-boundary matching** for custom preset active indicators and `LLAMA_ROUTER_PORT` range validation.

### Performance & Code Quality
- **Lazy `RssAnon` reads**: Avoids opening `/proc/<pid>/status` for hundreds of unrelated desktop processes on every poll.
- **Parallelized server health probes** and **batched `systemctl show` queries** across built-in presets.
- **In-process diagnostics**: `build_diagnostics()` now calls `collect_snapshot()` directly instead of spawning a subprocess.
- **Compact JSON output** over stdout (use `--pretty` for human-readable output).
- **Consolidated shared helpers** into `scripts/sentinel_state.py` and kept `i18n` catalogs in sync.
- Expanded unit test suite to 27 tests covering telemetry, safety, i18n parity, manifest validity, and QML `Text.PlainText` enforcement.

## [1.4.0] - 2026-12-07
- Added system RAM usage bar mirroring the 3-tier VRAM breakdown (using `RssAnon` for real memory pressure).
- Updated UI preview screenshot.

## [1.3.0] - 2026-12-07
- Added bounded event history and health-transition persistence (`sentinel_state.py`).
- Added sanitized diagnostics export and GPU/context preset targets.
- Improved sampler null-safety and status banner layout.

## [1.2.0] - 2026-11-25
- Hardened telemetry and process-safety guards.
- Wired Omarchy `i18n` catalogs (`en.json`, `pt-BR.json`).
- Fixed QML keyboard/theme handling and added unit tests.

## [1.1.0] - 2026-11-15
- Performance optimizations, zero-root Ollama integration, and systemd unit awareness.
- Collapsed child worker processes into parent server cards.

## [1.0.0] - 2026-11-15
- Initial public release of Omarchy AI Sentinel.

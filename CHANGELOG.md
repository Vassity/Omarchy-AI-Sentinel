# Changelog

All notable changes to **Omarchy AI Sentinel** are documented in this file.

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

# Contributing to AI Sentinel

Thanks for helping make **Omarchy AI Sentinel** better!

## Quick Setup

```bash
git clone https://github.com/777Business/Omarchy-AI-Sentinel.git
cd Omarchy-AI-Sentinel
python3 -m unittest discover -s tests -v
```

No third-party Python dependencies are required — the backend uses the standard library only.

## Guidelines

1. **Process safety first**: Never use `shell=True` or `os.killpg()`. Keep `PROTECTED_COMMS` and systemd unit allowlists strict.
2. **Omarchy UI safety**: Every plugin-owned `Text` element in QML must explicitly set `textFormat: Text.PlainText`. Pass dynamic tooltip text through `neutralizeMarkup()`.
3. **Theme & i18n**: Use `Commons.Color` / `Style` tokens instead of hardcoded hex colors. Add any new UI string to both `i18n/en.json` and `i18n/pt-BR.json`.
4. **Tests**: Add focused unit tests in `tests/test_ai_sentinel.py` for new engine detectors, parsers, or safety checks. Tests must stay isolated from `~/.config/omarchy-ai-sentinel`.

## Adding a New AI Backend

1. Add the engine pattern to `_BUILTIN_PATTERNS` in `scripts/ai-sampler.py` (prefer boundary-checked patterns for short names ≤ 4 chars).
2. If it runs as a systemd unit, add its prefix to `ALLOWED_AI_SERVICE_PREFIXES` in `scripts/sentinel_state.py`.
3. Add a unit test simulating its process tree and listening port.
4. Run `python3 -m unittest discover -s tests -v` and `omarchy plugin validate .`.

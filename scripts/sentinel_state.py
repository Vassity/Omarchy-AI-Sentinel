#!/usr/bin/env python3
"""Shared configuration, safety helpers, and bounded per-user state store for AI Sentinel."""
import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

CONFIG_DIR = os.path.expanduser("~/.config/omarchy-ai-sentinel")
CUSTOM_PRESETS_FILE = os.path.join(CONFIG_DIR, "custom_presets.json")
EVENTS_FILE = os.path.join(CONFIG_DIR, "events.json")
HEALTH_FILE = os.path.join(CONFIG_DIR, "health-state.json")
MAX_EVENTS = 100
MAX_GPU_BUDGET_MIB = 1024 * 1024
MAX_CONTEXT_SIZE = 16_777_216

FORBIDDEN_SERVICE_KEYWORDS = (
    "wayland", "hyprland", "desktop", "session", "quickshell",
    "user@", "app.slice", "app-", "systemd", "dbus", "xdg",
    "portal", "fcitx", "gnome", "pipewire", "wireplumber",
    "pulseaudio", "polkit", "graphical",
)

ALLOWED_AI_SERVICE_PREFIXES = (
    "llama", "qwen4-server", "ollama", "strata", "voicestudio", "voxtype",
    "vllm", "koboldcpp", "tgi", "text-generation", "lmstudio",
    "localai", "tabbyapi", "aphrodite",
)

_USER_UNIT_RE = re.compile(r"(?:^|/)user@\d+\.service/(?:.*/)?([^/\s]+\.service)")
_SYSTEM_UNIT_RE = re.compile(r"(?:^|/)system\.slice/(?:.*/)?([^/\s]+\.service)")
_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_DEFAULT_OLLAMA_PORT = 11434
_INLINE_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}")
_URL_CREDENTIALS_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_HEADER_KEY_RE = re.compile(r"(?i)(\bx-api-key\s*:\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)")
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk|ghp|gho|ghs|ghu|github_pat|xox[abprs])[-_][A-Za-z0-9_\-]{6,}\b"
    r"|\bhf_(?=[A-Za-z0-9_\-]*[0-9A-Z])[A-Za-z0-9_\-]{8,}\b"
    r"|\bhf_[A-Za-z0-9]{20,}\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)((?:--?(?:api[-_]?key|apikey|hf[-_]?token|auth[-_]?token|access[-_]?token|"
    r"bearer[-_]?token|client[-_]?secret|openai[-_]?api[-_]?key|anthropic[-_]?api[-_]?key|"
    r"private[-_]?key|password|secret|token)|\b(?:token|password|secret|private[-_]?key|"
    r"api[-_]?key|apikey|[A-Z0-9_]*(?:API_KEY|APIKEY|TOKEN|PRIVATE_KEY|SECRET|"
    r"PASSWORD|CREDENTIAL))))"
    r"\s*=\s*(?:\"(?:\\.|[^\"\\])*(?:\"|$)|'(?:\\.|[^'\\])*(?:'|$)|[^\s&;]+)"
)
_HOME_PATH_RE = re.compile(r"/(?:home|Users)/[^/\s\"'<>:,;)\]]+")


def sanitize_text(text, redact_paths=False):
    """Mask inline tokens, credentials, and optionally local home directory paths."""
    cleaned = str(text if text is not None else "")
    cleaned = _INLINE_BEARER_RE.sub(r"\1 ***", cleaned)
    cleaned = _URL_CREDENTIALS_RE.sub(r"\1***@", cleaned)
    cleaned = _HEADER_KEY_RE.sub(r"\1***", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1=***", cleaned)
    cleaned = _SECRET_TOKEN_RE.sub("***", cleaned)
    if redact_paths:
        cleaned = _HOME_PATH_RE.sub("~", cleaned)
    return cleaned


def parse_int(val, default=0):
    try:
        return int(round(float(str(val).strip())))
    except (ValueError, TypeError):
        return default


def parse_nonnegative(val, maximum=MAX_CONTEXT_SIZE):
    try:
        return max(0, min(int(val or 0), maximum))
    except (ValueError, TypeError, OverflowError):
        return 0


def format_mib(mib):
    mib = max(0, parse_int(mib, 0))
    return f"{mib / 1024:.1f} GB" if mib >= 1024 else f"{mib} MB"


def _parse_ollama_url():
    host = os.environ.get("OLLAMA_HOST", "").strip()
    if not host:
        return _DEFAULT_OLLAMA_URL, _DEFAULT_OLLAMA_PORT
    if host.startswith(":"):
        host = f"http://127.0.0.1{host}"
    elif "://" not in host:
        host = f"http://{host}"
    try:
        parsed = urlsplit(host)
        port = parsed.port
    except ValueError:
        return _DEFAULT_OLLAMA_URL, _DEFAULT_OLLAMA_PORT

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return _DEFAULT_OLLAMA_URL, _DEFAULT_OLLAMA_PORT

    hostname = parsed.hostname
    if hostname in ("0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0"):
        hostname = "127.0.0.1"
    host_netloc = f"[{hostname}]" if ":" in hostname else hostname

    path = parsed.path.rstrip("/")
    if port is not None:
        if not (1 <= port <= 65535):
            return _DEFAULT_OLLAMA_URL, _DEFAULT_OLLAMA_PORT
        return f"{scheme}://{host_netloc}:{port}{path}", port

    if scheme == "https":
        return f"{scheme}://{host_netloc}{path}", 443
    if path:
        return f"{scheme}://{host_netloc}{path}", 80
    return f"{scheme}://{host_netloc}:{_DEFAULT_OLLAMA_PORT}", _DEFAULT_OLLAMA_PORT


def get_ollama_base_url():
    return _parse_ollama_url()[0]


def get_ollama_port():
    return _parse_ollama_url()[1]


def get_llama_router_port():
    raw = os.environ.get("LLAMA_ROUTER_PORT", "11435").strip() or "11435"
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    return 11435


def get_systemd_service(pid):
    """Return {'unit': str, 'scope': 'user'|'system'} if pid belongs to an allowed AI unit."""
    if not isinstance(pid, int):
        return None
    try:
        with open(f"/proc/{pid}/cgroup", "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        for line in content.splitlines():
            for regex, scope in ((_USER_UNIT_RE, "user"), (_SYSTEM_UNIT_RE, "system")):
                m = regex.search(line)
                if not m:
                    continue
                unit = m.group(1).lower()
                if any(k in unit for k in FORBIDDEN_SERVICE_KEYWORDS):
                    continue
                if any(unit.startswith(p) for p in ALLOWED_AI_SERVICE_PREFIXES):
                    return {"unit": m.group(1), "scope": scope}
    except OSError:
        pass
    return None


def _read_json(path, fallback):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return fallback


def _target_dir(path, config_dir=None):
    return config_dir or os.path.dirname(os.path.abspath(path)) or CONFIG_DIR


def _write_json(path, data, config_dir=None, indent=None):
    target_dir = _target_dir(path, config_dir)
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".sentinel-", dir=target_dir, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if indent is not None:
                json.dump(data, f, indent=indent, ensure_ascii=False)
            else:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass


@contextmanager
def _state_lock(target_dir):
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    lock_path = os.path.join(target_dir, ".sentinel.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def load_custom_presets(path=None):
    target = path or CUSTOM_PRESETS_FILE
    data = _read_json(target, None)
    if data is None:
        return []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("presets", [])
    else:
        return []
    if not isinstance(items, list):
        return []
    valid = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip()
        cmd = str(item.get("cmd", "")).strip()
        pattern = str(item.get("pattern", "")).strip()
        if pid and name and cmd:
            valid.append({
                "id": pid,
                "name": name,
                "pattern": pattern or pid,
                "cmd": cmd,
                "gpu_budget_mib": parse_nonnegative(item.get("gpu_budget_mib"), MAX_GPU_BUDGET_MIB),
                "context_size": parse_nonnegative(item.get("context_size"), MAX_CONTEXT_SIZE),
            })
    return valid


def save_custom_presets(presets, path=None, config_dir=None):
    target = path or CUSTOM_PRESETS_FILE
    target_dir = _target_dir(target, config_dir)
    with _state_lock(target_dir):
        _write_json(target, {"presets": presets}, config_dir=target_dir, indent=2)


def mutate_custom_presets(mutator, path=None, config_dir=None):
    """Read, transform, and atomically write custom_presets.json under a single lock."""
    target = path or CUSTOM_PRESETS_FILE
    target_dir = _target_dir(target, config_dir)
    with _state_lock(target_dir):
        presets = load_custom_presets(target)
        updated, result = mutator(presets)
        if updated is not None:
            _write_json(target, {"presets": updated}, config_dir=target_dir, indent=2)
        return result


def _append_events_unlocked(entries, target, target_dir):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    events = _read_json(target, [])
    if not isinstance(events, list):
        events = []
    for kind, message, detail in entries:
        events.append({
            "time": now,
            "kind": str(kind)[:24],
            "message": sanitize_text(message)[:180],
            "detail": sanitize_text(detail)[:240],
        })
    _write_json(target, events[-MAX_EVENTS:], config_dir=target_dir)


def _record_events_batch(entries, events_file=None):
    if not entries:
        return
    target = events_file or EVENTS_FILE
    target_dir = _target_dir(target)
    with _state_lock(target_dir):
        _append_events_unlocked(entries, target, target_dir)


def record_event(kind, message, detail="", events_file=None):
    _record_events_batch([(kind, message, detail)], events_file=events_file)


def recent_events(limit=8, events_file=None):
    target = events_file or EVENTS_FILE
    events = _read_json(target, [])
    if not isinstance(events, list):
        return []
    valid = [e for e in events if isinstance(e, dict) and isinstance(e.get("message"), str)]
    return valid[-max(0, min(int(limit), 20)):][::-1]


def record_health_changes(servers, health_file=None, events_file=None):
    target = health_file or HEALTH_FILE
    target_dir = _target_dir(target)
    evt_target = events_file or EVENTS_FILE
    evt_dir = _target_dir(evt_target)
    pending_events = []
    with _state_lock(target_dir):
        previous = _read_json(target, {})
        if not isinstance(previous, dict):
            previous = {}
        current = {}
        for server in servers:
            key = str(server.get("target_id") or server.get("pid") or "")[:120]
            status = str(server.get("health_status") or "unknown")[:24]
            if not key:
                continue
            current[key] = status
            if key in previous and previous[key] != status:
                pending_events.append((
                    "health",
                    f"{server.get('name', 'AI server')}: {status}",
                    server.get("health_detail", ""),
                ))
        if current != previous:
            _write_json(target, current, config_dir=target_dir)
        if pending_events and evt_dir == target_dir:
            _append_events_unlocked(pending_events, evt_target, evt_dir)
            pending_events = []
    if pending_events:
        _record_events_batch(pending_events, events_file=evt_target)

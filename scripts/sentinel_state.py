#!/usr/bin/env python3
"""Shared configuration, safety helpers, and bounded per-user state store for AI Sentinel."""
import json
import os
import re
import tempfile
from datetime import datetime, timezone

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


def get_ollama_base_url():
    host = os.environ.get("OLLAMA_HOST", "").strip()
    if not host:
        return "http://127.0.0.1:11434"
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    host = host.replace("://0.0.0.0", "://127.0.0.1").replace("://[::]", "://127.0.0.1")
    if not re.search(r":\d+$", host.rstrip("/")):
        host = f"{host.rstrip('/')}:11434"
    return host.rstrip("/")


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


def _write_json(path, data, config_dir=None, indent=None):
    target_dir = config_dir or os.path.dirname(path) or CONFIG_DIR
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


def load_custom_presets(path=None):
    target = path or CUSTOM_PRESETS_FILE
    if not os.path.exists(target):
        return []
    data = _read_json(target, None)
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
    _write_json(target, {"presets": presets}, config_dir=config_dir, indent=2)


def record_event(kind, message, detail="", events_file=None):
    target = events_file or EVENTS_FILE
    events = _read_json(target, [])
    if not isinstance(events, list):
        events = []
    events.append({
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": str(kind)[:24],
        "message": str(message)[:180],
        "detail": str(detail)[:240],
    })
    _write_json(target, events[-MAX_EVENTS:])


def recent_events(limit=8, events_file=None):
    target = events_file or EVENTS_FILE
    events = _read_json(target, [])
    if not isinstance(events, list):
        return []
    valid = [e for e in events if isinstance(e, dict) and isinstance(e.get("message"), str)]
    return valid[-max(0, min(int(limit), 20)):][::-1]


def record_health_changes(servers, health_file=None, events_file=None):
    target = health_file or HEALTH_FILE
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
            record_event(
                "health",
                f"{server.get('name', 'AI server')}: {status}",
                server.get("health_detail", ""),
                events_file=events_file,
            )
    if current != previous:
        _write_json(target, current)

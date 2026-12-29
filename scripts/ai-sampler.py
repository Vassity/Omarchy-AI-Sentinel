#!/usr/bin/env python3
import glob
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit


def _load_shared():
    state_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sentinel_state.py")
    spec = importlib.util.spec_from_file_location("sentinel_state", state_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_SHARED_MODULE = _load_shared()
_STATE_MODULE = _SHARED_MODULE
CONFIG_DIR = _SHARED_MODULE.CONFIG_DIR
CUSTOM_PRESETS_FILE = _SHARED_MODULE.CUSTOM_PRESETS_FILE
RAM_WARNING_PCT = 90
VRAM_WARNING_PCT = 85


def state_store():
    return _STATE_MODULE


SENSITIVE_FLAGS = {
    "--api-key", "-api-key", "--api_key", "--apikey",
    "--hf-token", "--hf_token", "--token",
    "--bearer-token", "--bearer", "--auth", "--auth-token",
    "--access-token", "--access_token",
    "--openai-api-key", "--anthropic-api-key",
    "--client-secret", "--client_secret",
    "--password", "--secret",
}

_SENSITIVE_KEY_SUBSTRINGS = (
    "api_key", "api-key", "apikey", "private_key", "private-key",
    "secret", "password", "token", "credential",
)

_RAW_FLAG_SECRET_RE = re.compile(
    r"(?i)(--(?:api[-_]?key|apikey|hf[-_]?token|token|bearer[-_]?token|bearer|"
    r"auth[-_]?token|auth|access[-_]?token|client[-_]?secret|openai[-_]?api[-_]?key|"
    r"anthropic[-_]?api[-_]?key|private[-_]?key|password|secret)|-api-key)"
    r"\s+(?:\"(?:\\.|[^\"\\])*(?:\"|$)|'(?:\\.|[^'\\])*(?:'|$)|[^\s]+)"
)
_OPTIONAL_VALUE_FLAGS = {"--auth", "--bearer"}
_CHROMIUM_TYPE_RE = re.compile(
    r"--type=(?:renderer|gpu-process|utility|zygote|broker|crashpad|ppapi)\b"
)


def load_custom_presets():
    return _SHARED_MODULE.load_custom_presets(CUSTOM_PRESETS_FILE)


def shorten_gpu_name(name):
    if not name:
        return ""
    cleaned = re.sub(r"^(?:NVIDIA\s+GeForce\s+|NVIDIA\s+|AMD\s+Radeon\s+|AMD\s+)", "", name.strip())
    return cleaned or name.strip()


def _parse_int(val, default=0):
    return _SHARED_MODULE.parse_int(val, default)


def _parse_float(val, default=None):
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return default


def fetch_gpu_summary():
    info = {
        "gpu_available": False,
        "gpu_vendor": "none",
        "gpu_name": "",
        "gpu_count": 0,
        "vram_total_mib": 0,
        "vram_used_mib": 0,
        "vram_free_mib": 0,
        "gpu_util_pct": 0,
        "gpu_temp_c": None,
        "gpu_power_w": None,
    }

    # 1. Try NVIDIA SMI (supports single and multi-GPU)
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).decode("utf-8", "replace").strip()

        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if lines:
            names = []
            total_mib = 0
            used_mib = 0
            free_mib = 0
            utils = []
            temps = []
            power_sum = 0.0
            has_power = False

            for line in lines:
                cols = [c.strip() for c in line.split(",")]
                if len(cols) < 5:
                    continue
                names.append(shorten_gpu_name(cols[0]))
                total_mib += _parse_int(cols[1])
                used_mib += _parse_int(cols[2])
                free_mib += _parse_int(cols[3])
                u = _parse_int(cols[4], -1)
                if u >= 0:
                    utils.append(u)
                if len(cols) >= 6:
                    t = _parse_int(cols[5], -1)
                    if t >= 0:
                        temps.append(t)
                if len(cols) >= 7:
                    pw = _parse_float(cols[6])
                    if pw is not None:
                        power_sum += pw
                        has_power = True

            if total_mib > 0:
                info["gpu_available"] = True
                info["gpu_vendor"] = "nvidia"
                info["gpu_count"] = len(lines)
                if len(names) == 1:
                    info["gpu_name"] = names[0]
                elif len(names) > 1:
                    info["gpu_name"] = f"{len(names)}× {names[0]}"
                info["vram_total_mib"] = total_mib
                info["vram_used_mib"] = used_mib
                info["vram_free_mib"] = free_mib if free_mib > 0 or used_mib >= total_mib else max(0, total_mib - used_mib)
                info["gpu_util_pct"] = max(utils) if utils else 0
                info["gpu_temp_c"] = max(temps) if temps else None
                info["gpu_power_w"] = round(power_sum) if has_power else None
                return info
    except Exception:
        pass

    # 2. Fallback: AMD ROCm / DRM sysfs
    try:
        card_totals = sorted(glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"))
        if card_totals:
            total_mib = 0
            used_mib = 0
            utils = []
            temps = []
            gpu_count = 0

            for tot_path in card_totals:
                dev_dir = os.path.dirname(tot_path)
                used_path = os.path.join(dev_dir, "mem_info_vram_used")
                busy_path = os.path.join(dev_dir, "gpu_busy_percent")
                try:
                    with open(tot_path, "r", encoding="utf-8") as f:
                        t_bytes = int(f.read().strip())
                    u_bytes = 0
                    if os.path.exists(used_path):
                        with open(used_path, "r", encoding="utf-8") as f:
                            u_bytes = int(f.read().strip())
                    if t_bytes > 0:
                        gpu_count += 1
                        total_mib += round(t_bytes / (1024 * 1024))
                        used_mib += round(u_bytes / (1024 * 1024))
                    if os.path.exists(busy_path):
                        with open(busy_path, "r", encoding="utf-8") as f:
                            utils.append(int(f.read().strip()))
                    for t_file in glob.glob(os.path.join(dev_dir, "hwmon/hwmon*/temp1_input")):
                        with open(t_file, "r", encoding="utf-8") as f:
                            temps.append(round(int(f.read().strip()) / 1000))
                        break
                except Exception:
                    continue

            if total_mib > 0:
                info["gpu_available"] = True
                info["gpu_vendor"] = "amd"
                info["gpu_name"] = "AMD Radeon GPU" if gpu_count == 1 else f"{gpu_count}× AMD GPU"
                info["gpu_count"] = gpu_count
                info["vram_total_mib"] = total_mib
                info["vram_used_mib"] = used_mib
                info["vram_free_mib"] = max(0, total_mib - used_mib)
                info["gpu_util_pct"] = max(utils) if utils else 0
                info["gpu_temp_c"] = max(temps) if temps else None
                return info
    except Exception:
        pass

    return info


def parse_meminfo(text):
    """Return (total_mib, available_mib) from /proc/meminfo style text."""
    values = {}
    for line in (text or "").splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        if not parts:
            continue
        try:
            values[key.strip()] = int(parts[0])
        except ValueError:
            continue

    total_mib = max(0, round(values.get("MemTotal", 0) / 1024))
    available = values.get("MemAvailable")
    if available is None:
        # Older kernels have no MemAvailable: approximate with free + reclaimable cache.
        available = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
    available_mib = max(0, min(round(available / 1024), total_mib))
    return total_mib, available_mib


def fetch_ram_summary():
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as f:
            total_mib, available_mib = parse_meminfo(f.read())
    except Exception:
        total_mib, available_mib = 0, 0
    return {
        "ram_total_mib": total_mib,
        "ram_available_mib": available_mib,
        "ram_used_mib": max(0, total_mib - available_mib),
    }


def _format_mib(mib):
    return _SHARED_MODULE.format_mib(mib)


def build_ram_metrics(total_mib, available_mib, ai_ram_mib):
    """Split system RAM into AI, other system, and free segments for the UI."""
    total_mib = max(0, _parse_int(total_mib))
    available_mib = max(0, min(_parse_int(available_mib), total_mib)) if total_mib else 0
    used_mib = max(0, total_mib - available_mib)
    ai_ram_mib = max(0, min(_parse_int(ai_ram_mib), used_mib)) if total_mib else 0
    system_ram_mib = max(0, used_mib - ai_ram_mib)
    free_mib = max(0, total_mib - used_mib)

    if total_mib > 0:
        used_pct = min(100, round(used_mib / total_mib * 100))
        ai_pct = min(used_pct, round(ai_ram_mib / total_mib * 100))
        system_pct = max(0, used_pct - ai_pct)
    else:
        used_pct = ai_pct = system_pct = 0

    return {
        "ram_total_mib": total_mib,
        "ram_used_mib": used_mib,
        "ram_available_mib": available_mib,
        "ai_ram_mib": ai_ram_mib,
        "system_ram_mib": system_ram_mib,
        "ram_total_gb": _format_mib(total_mib) if total_mib else "N/A",
        "ram_used_gb": _format_mib(used_mib) if total_mib else "N/A",
        "ram_free_gb": _format_mib(free_mib) if total_mib else "N/A",
        "total_ai_ram_gb": _format_mib(ai_ram_mib),
        "system_ram_gb": _format_mib(system_ram_mib),
        "ram_used_pct": used_pct,
        "ai_ram_pct": ai_pct,
        "system_ram_pct": system_pct,
        "free_ram_pct": max(0, 100 - used_pct),
        "is_ram_warning": total_mib > 0 and used_pct >= RAM_WARNING_PCT,
    }


def fetch_gpu_apps():
    apps = {}
    try:
        app_out = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).decode("utf-8", "replace").strip()
        for line in app_out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit():
                pid = int(parts[0])
                mem = _parse_int(parts[1], 0)
                apps[pid] = apps.get(pid, 0) + mem
    except Exception:
        pass

    if not apps:
        # Check AMD KFD per-process VRAM if available
        try:
            for pid_dir in glob.glob("/sys/class/kfd/kfd/proc/*"):
                pid_str = os.path.basename(pid_dir)
                if not pid_str.isdigit():
                    continue
                pid = int(pid_str)
                vram_total = 0
                for vfile in glob.glob(os.path.join(pid_dir, "vram_*")):
                    try:
                        with open(vfile, "r", encoding="utf-8") as f:
                            vram_total += int(f.read().strip())
                    except Exception:
                        pass
                if vram_total > 0:
                    apps[pid] = round(vram_total / (1024 * 1024))
        except Exception:
            pass

    return apps


def fetch_listening_ports():
    ports = {}
    try:
        out = subprocess.check_output(
            ["ss", "-tlpn"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).decode("utf-8", "replace")
        for line in out.splitlines():
            m_port = re.search(r":(\d+)\s+", line)
            if not m_port:
                continue
            port = int(m_port.group(1))
            for m_pid in re.finditer(r"pid=(\d+)", line):
                pid = int(m_pid.group(1))
                plist = ports.setdefault(pid, [])
                if port not in plist:
                    plist.append(port)
    except Exception:
        pass
    return ports


def pick_primary_port(port_list):
    if not port_list:
        return None
    preferred = (11434, 11435, 8080, 8000, 8001, 5000, 5001, 7860, 3000, 1234)
    for p in preferred:
        if p in port_list:
            return p
    return port_list[0]


def _read_proc_comm(pid, fallback=""):
    try:
        with open(f"/proc/{pid}/comm", "r", encoding="utf-8", errors="replace") as f:
            c = f.read().strip()
            if c:
                return c
    except Exception:
        pass
    return fallback


def _read_proc_anon_rss_kib(pid):
    """Anonymous resident memory: real RAM pressure, unlike mmapped model files."""
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("RssAnon:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return max(0, int(parts[1]))
    except Exception:
        pass
    return None


def fetch_processes():
    procs = {}
    try:
        ps_out = subprocess.check_output(
            ["ps", "-A", "-o", "pid,ppid,%cpu,%mem,rss,etime,user,args", "--no-headers"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).decode("utf-8", "replace")
        for line in ps_out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 7)
            if len(parts) < 8:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
                cpu = float(parts[2])
                mem = float(parts[3])
                rss_kib = int(parts[4])
                etime = parts[5]
                user = parts[6]
                args = parts[7]
                first_tok = args.split(None, 1)[0]
                fallback_comm = os.path.basename(first_tok.strip("[]"))[:15]
                comm = _read_proc_comm(pid, fallback=fallback_comm)
                # RssAnon is loaded lazily for matched AI candidates and their
                # GPU-holding descendants to avoid opening /proc/<pid>/status
                # for hundreds of unrelated desktop processes on every poll.
                procs[pid] = {
                    "pid": pid,
                    "ppid": ppid,
                    "cpu": cpu,
                    "mem": mem,
                    "rss_mib": round(rss_kib / 1024),
                    "anon_rss_mib": None,
                    "uptime": etime,
                    "user": user,
                    "comm": comm,
                    "args": args,
                }
            except ValueError:
                continue
    except Exception:
        pass
    return procs


def _resolve_anon_rss_mib(p_info):
    anon = p_info.get("anon_rss_mib")
    if isinstance(anon, (int, float)):
        return int(anon)
    pid = p_info.get("pid")
    if isinstance(pid, int):
        anon_kib = _read_proc_anon_rss_kib(pid)
        if anon_kib is not None:
            mib = round(anon_kib / 1024)
            p_info["anon_rss_mib"] = mib
            return mib
    return int(p_info.get("rss_mib", 0) or 0)


def get_ollama_base_url():
    return _SHARED_MODULE.get_ollama_base_url()


def get_ollama_port():
    return _SHARED_MODULE.get_ollama_port()


def fetch_ollama_status():
    try:
        req = urllib.request.Request(f"{get_ollama_base_url()}/api/ps")
        with urllib.request.urlopen(req, timeout=0.12) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def fetch_llama_router_status():
    port = _SHARED_MODULE.get_llama_router_port()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health")
        with urllib.request.urlopen(req, timeout=0.08) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def probe_openai_model(port):
    if not isinstance(port, int) or port <= 0:
        return None
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models")
        with urllib.request.urlopen(req, timeout=0.06) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            models = data.get("data")
            if isinstance(models, list) and models:
                mid = models[0].get("id")
                if mid:
                    base = os.path.basename(mid) if "/" in mid and os.path.exists(mid) else mid
                    return re.sub(r"\.(?:gguf|bin|safetensors)$", "", base, flags=re.I)
    except Exception:
        pass
    return None


def _clean_model_token(token):
    if not token:
        return ""
    token = token.strip()
    # Keep HF repo IDs like "Qwen/Qwen2.5-7B-Instruct" intact unless it's a filesystem path
    if "/" in token and (token.startswith(("/", "./", "../", "~")) or re.search(r"\.(?:gguf|bin|safetensors|strata)$", token, re.I)):
        token = os.path.basename(token)
    return re.sub(r"\.(?:gguf|bin|safetensors|strata)$", "", token, flags=re.I)


def extract_model_name(args_str, comm="", port=None, router_status=None):
    if "llama-router" in args_str or "llama-router" in comm:
        if router_status and router_status.get("backend_active") and router_status.get("current_model"):
            return f"{router_status.get('current_model')} (Loaded)"
        return "Multi-Model (Dynamic)"

    try:
        tokens = shlex.split(args_str)
    except ValueError:
        tokens = args_str.split()

    for idx, tok in enumerate(tokens):
        for flag in ("-m", "--model", "--hf-repo", "-hf", "--alias", "--pack", "--native"):
            if tok == flag and idx + 1 < len(tokens):
                # Python's `-m module` selects a module, not a model. The
                # actual Strata model is exposed by its nested engine child.
                if flag == "-m" and comm.lower().startswith("python"):
                    continue
                cleaned = _clean_model_token(tokens[idx + 1])
                if cleaned:
                    return cleaned
            elif tok.startswith(flag + "="):
                cleaned = _clean_model_token(tok.split("=", 1)[1])
                if cleaned:
                    return cleaned

    # vllm serve <model_id>
    for idx, tok in enumerate(tokens):
        if os.path.basename(tok) == "vllm" and idx + 2 < len(tokens) and tokens[idx + 1] == "serve":
            candidate = tokens[idx + 2]
            if not candidate.startswith("-"):
                return _clean_model_token(candidate)

    # Regex fallback for partial/unusual lines
    m = re.search(r"(?:-m|--model|--hf-repo|-hf|--alias)\s+([^\s]+)", args_str)
    if m and not (comm.lower().startswith("python") and m.group(0).startswith("-m ")):
        return _clean_model_token(m.group(1))

    return "Default Model"


def _mask_inline_secrets(token):
    return _SHARED_MODULE.sanitize_text(token, redact_paths=False)


def _sanitize_raw_cmd(cmd_str):
    masked = _RAW_FLAG_SECRET_RE.sub(r"\1 ***", str(cmd_str or ""))
    return _SHARED_MODULE.sanitize_text(masked, redact_paths=False)


def sanitize_cmd_str(cmd_str):
    try:
        tokens = shlex.split(cmd_str)
    except ValueError:
        return _sanitize_raw_cmd(cmd_str)

    sanitized = []
    mask_next = False
    optional_mask = False
    for tok in tokens:
        if mask_next:
            if optional_mask and tok.startswith("-"):
                mask_next = False
                optional_mask = False
            else:
                sanitized.append("***")
                mask_next = False
                optional_mask = False
                continue
        low = tok.lower()
        if low in SENSITIVE_FLAGS:
            sanitized.append(tok)
            mask_next = True
            optional_mask = low in _OPTIONAL_VALUE_FLAGS
            continue
        if "=" in tok:
            k, _ = tok.split("=", 1)
            k_low = k.lower()
            if k_low in SENSITIVE_FLAGS or any(s in k_low for s in _SENSITIVE_KEY_SUBSTRINGS):
                sanitized.append(f"{k}=***")
                continue
        sanitized.append(_mask_inline_secrets(tok))
    return shlex.join(sanitized)


def get_systemd_service(pid):
    return _SHARED_MODULE.get_systemd_service(pid)


def fetch_systemd_unit_states(units_with_scope, strict=False):
    """Fetch ActiveState for multiple (unit, scope) pairs in minimal systemctl calls.

    When strict=True, returns None if any scope query fails or times out.
    """
    states = {}
    by_scope = {}
    for unit, scope in units_with_scope:
        if unit:
            by_scope.setdefault(scope or "user", []).append(unit)

    valid_states = ("active", "inactive", "failed", "activating", "deactivating", "reloading")
    for scope, units in by_scope.items():
        prefix = ["systemctl"] + (["--user"] if scope == "user" else [])
        try:
            result = subprocess.run(
                prefix + ["show"] + units + ["--property=Id,ActiveState"],
                capture_output=True, text=True, timeout=0.6,
            )
            if strict and result.returncode != 0:
                return None
            current_id = None
            current_state = "unknown"
            for line in (result.stdout + "\n").splitlines():
                line = line.strip()
                if not line:
                    if current_id:
                        states[(current_id, scope)] = current_state if current_state in valid_states else "unknown"
                    current_id = None
                    current_state = "unknown"
                    continue
                if line.startswith("Id="):
                    current_id = line.split("=", 1)[1].strip()
                elif line.startswith("ActiveState="):
                    current_state = line.split("=", 1)[1].strip().lower()
        except Exception:
            if strict:
                return None
            continue
    return states


def probe_server_health(port, engine="", base_url=None):
    if base_url:
        probe_urls = [(f"{base_url.rstrip('/')}{p}", p) for p in ("/api/tags", "/health")]
    else:
        if not isinstance(port, int) or port <= 0:
            return "unknown", "No local API port detected"
        paths = ["/health", "/healthz", "/v1/models"]
        if engine == "dsh":
            # DSH's web server protects its root with a browser token, so a 401
            # from `/` is a successful listener/readiness response.
            paths.insert(0, "/")
        if engine == "ollama":
            paths.insert(0, "/api/tags")
        probe_urls = [(f"http://127.0.0.1:{port}{p}", p) for p in paths]

    degraded_detail = None
    for url, path in probe_urls:
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=0.22) as response:
                if 200 <= response.status < 300:
                    return "ready", f"Responding at {path}"
        except urllib.error.HTTPError as error:
            try:
                if error.code in (401, 403):
                    return "ready", f"API responds at {path} (authentication required)"
                if 500 <= error.code <= 599 and degraded_detail is None:
                    degraded_detail = f"HTTP {error.code} from {path}"
            finally:
                error.close()
        except Exception:
            continue
    if degraded_detail:
        return "degraded", degraded_detail
    return "starting", "Process is listening; API has not passed a health check"


def get_process_cmd(pid, fallback=""):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
        if raw:
            parts = [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]
            if parts:
                return sanitize_cmd_str(shlex.join(parts))
    except Exception:
        pass
    return sanitize_cmd_str(fallback)


def calculate_fit_recommendation(free_mib, gpu_available=True):
    if not gpu_available:
        return "ℹ️ No supported GPU telemetry detected"
    if free_mib >= 16000:
        return "⚡ Fits up to ~32B (Q4) / ~14B (Q8)"
    elif free_mib >= 9000:
        return "⚡ Fits up to ~14B (Q4) / ~8B (Q8)"
    elif free_mib >= 5500:
        return "⚡ Fits up to ~8B (Q4) / ~3B (Q8)"
    elif free_mib >= 2800:
        return "⚡ Fits up to ~3B (Q4) / ~1.5B (Q8)"
    elif free_mib >= 1200:
        return "⚡ Fits up to ~1.5B / Embeddings"
    else:
        return "⚠️ Low VRAM Headroom • Free memory"


def matches_pattern(pat, comm_lower, args_lower, argv0_base):
    if not pat:
        return False
    # Require boundary/token match for short patterns like "dsh" or "tgi" to avoid false positives
    if len(pat) <= 4 or pat in ("vllm", "tgi", "dsh"):
        if comm_lower == pat or argv0_base == pat:
            return True
        if re.search(rf"(?:^|[\s/=\-]){re.escape(pat)}(?:$|[\s:])", args_lower):
            return True
        return False
    return pat in comm_lower or pat in args_lower


def derive_pin_info(comm, args, friendly_name):
    comm_low = comm.lower()
    if comm_low.startswith("python"):
        try:
            tokens = shlex.split(args)
        except ValueError:
            tokens = args.split()
        for idx, tok in enumerate(tokens[1:], start=1):
            if tok == "-m" and idx + 1 < len(tokens):
                mod = tokens[idx + 1]
                slug = re.sub(r"[^a-z0-9]+", "-", mod.lower()).strip("-")
                return slug or "python-ai", mod, mod
            if not tok.startswith("-"):
                base = os.path.basename(tok)
                stem = re.sub(r"\.py$", "", base, flags=re.I)
                slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
                return slug or "python-ai", stem or friendly_name, base
    slug = re.sub(r"[^a-z0-9]+", "-", comm_low).strip("-")
    return slug or "custom-ai", friendly_name, comm


_BUILTIN_PATTERNS = (
    ("llama-server", "Llama Server", "llama-server"),
    ("llama-router", "Llama Router", "llama-server"),
    ("llama.cpp", "Llama.cpp", "llama-server"),
    ("llama-cli", "Llama CLI", "llama-server"),
    ("dsh", "DeepSeek Harness", "dsh"),
    ("ollama", "Ollama", "ollama"),
    ("strata", "Strata Engine", "strata"),
    ("voicestudio", "VoiceStudio", "voicestudio"),
    ("voxtype", "Voxtype", "voxtype"),
    ("vllm", "vLLM Server", "vllm"),
    ("koboldcpp", "KoboldCPP", "koboldcpp"),
    ("text-generation-inference", "TGI Server", "tgi"),
    ("lmstudio", "LM Studio", "lmstudio"),
    ("localai", "LocalAI", "localai"),
    ("tabbyapi", "TabbyAPI", "tabbyapi"),
    ("aphrodite", "Aphrodite Engine", "aphrodite"),
)

_IGNORE_COMMS = {
    "hyprland", "xwayland", "quickshell", "nautilus", "chrome", "chromium",
    "firefox", "librewolf", "zen", "zen-bin", "brave", "vivaldi",
    "electron", "filmcraft", "filmcraft-cli", "antigravity", "mpv", "vlc",
    "obs", "steam", "steamwebhelper", "gamescope", "wine", "proton",
    "telegram", "discord", "spotify", "alacritty", "kitty", "ghostty",
    "foot", "wezterm", "chatgpt", "wireplumber", "pipewire", "kwin_wayland",
    "sway", "waybar", "blender", "kdenlive", "resolve", "godot",
    "xdg-desktop-por",
}

_NON_SERVER_COMMS = {
    "grep", "rg", "egrep", "fgrep", "systemctl", "journalctl", "pgrep",
    "pkill", "ps", "top", "htop", "btop", "cat", "less", "tail", "head",
    "watch", "strace", "git", "nano", "vim", "nvim",
}


def _build_detection_patterns(custom_presets):
    patterns = []
    # Custom presets take precedence so user-defined labels override built-ins.
    for cp in custom_presets:
        pat = (cp.get("pattern") or "").strip().lower()
        if pat:
            patterns.append((pat, cp["name"], cp["id"]))
    patterns.extend(_BUILTIN_PATTERNS)
    return patterns


def _format_ollama_endpoint():
    base_url = get_ollama_base_url()
    if base_url == "http://127.0.0.1:11434":
        return "http://localhost:11434/v1"
    parsed = urlsplit(base_url)
    host = parsed.hostname or "localhost"
    if ":" in host:
        host = f"[{host}]"
    port_part = f":{parsed.port}" if parsed.port is not None else ""
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{host}{port_part}{path}/v1"


def _ingest_ollama_candidates(all_procs, gpu_apps, ollama_status):
    candidates = {}
    accounted_pids = set()
    ollama_port = get_ollama_port()

    if ollama_status and isinstance(ollama_status.get("models"), list) and len(ollama_status["models"]) > 0:
        ollama_gpu_pids = [
            p_id for p_id, p in all_procs.items()
            if p_id in gpu_apps and (
                p["user"] == "ollama"
                or "ollama" in p["comm"].lower()
                or "/ollama/" in p["args"]
                or "ollama runner" in p["args"].lower()
            )
        ]

        for idx, om in enumerate(ollama_status["models"]):
            model_tag = om.get("name") or om.get("model") or "Ollama Model"
            vram_mib = round((om.get("size_vram") or 0) / (1024 * 1024))
            details = om.get("details", {}) if isinstance(om.get("details"), dict) else {}
            quant = details.get("quantization_level", "")
            param_size = details.get("parameter_size", "")
            disp_model = model_tag
            if param_size:
                disp_model += f" ({param_size}" + (f", {quant})" if quant else ")")

            matched_pid = None
            for p_id in ollama_gpu_pids:
                if p_id not in accounted_pids:
                    matched_pid = p_id
                    accounted_pids.add(p_id)
                    if vram_mib == 0:
                        vram_mib = gpu_apps[p_id]
                    break

            proc_info = all_procs.get(matched_pid, {}) if matched_pid else {}
            svc = get_systemd_service(matched_pid) if matched_pid else None
            svc_unit = svc.get("unit") if svc else None
            if not svc_unit and proc_info.get("user") == "ollama":
                svc_unit = "ollama.service"

            candidates[f"ollama_{idx}"] = {
                "pid": matched_pid,
                "target_id": f"ollama:{model_tag}",
                "ppid": 1,
                "name": "Ollama",
                "engine": "ollama",
                "model": disp_model,
                "port": ollama_port,
                "vram_mib": vram_mib,
                "rss_mib": proc_info.get("rss_mib", 0),
                "anon_ram_mib": _resolve_anon_rss_mib(proc_info) if proc_info else 0,
                "cpu_pct": proc_info.get("cpu", 0.0),
                "mem_pct": proc_info.get("mem", 0.0),
                "uptime": proc_info.get("uptime", ""),
                "service_unit": svc_unit,
                "service_scope": svc.get("scope", "system") if svc else ("system" if proc_info.get("user") == "ollama" else ""),
                "is_saved": True,
                "cmd": f"ollama run {model_tag}",
                "comm": "ollama",
                "is_ollama_api": True,
                "model_tag": model_tag,
                "can_stop": True,
                "pin_id": "ollama",
                "pin_name": "Ollama",
                "pin_pattern": "ollama",
            }

    if ollama_status is not None and not ollama_status.get("models"):
        candidates["ollama_daemon"] = {
            "pid": None,
            "target_id": "ollama-daemon",
            "ppid": 1,
            "name": "Ollama",
            "engine": "ollama",
            "model": "No model loaded",
            "port": ollama_port,
            "vram_mib": 0,
            "rss_mib": 0,
            "anon_ram_mib": 0,
            "cpu_pct": 0.0,
            "mem_pct": 0.0,
            "uptime": "",
            "service_unit": "ollama.service",
            "service_scope": "system",
            "is_saved": True,
            "cmd": "ollama serve",
            "comm": "ollama",
            "is_ollama_api": True,
            "model_tag": "",
            "can_stop": True,
            "pin_id": "ollama",
            "pin_name": "Ollama",
            "pin_pattern": "ollama",
        }

    return candidates, accounted_pids


def _match_process_candidates(all_procs, gpu_apps, listening_ports, patterns, router_status, accounted_pids):
    candidates = {}
    for pid, p in all_procs.items():
        if pid in accounted_pids:
            continue

        comm = p["comm"]
        comm_lower = comm.lower()
        args = p["args"]
        args_lower = args.lower()
        argv0_base = os.path.basename(args.split(None, 1)[0]).lower() if args else comm_lower

        if (
            "ai-sampler.py" in args
            or "ai-ctl.py" in args
            or comm_lower in _NON_SERVER_COMMS
            or _CHROMIUM_TYPE_RE.search(args_lower)
        ):
            continue

        if any(w in args_lower for w in ("compile_worker", "subproc_pool", "--multiprocessing-fork", "resource_tracker")):
            continue

        matched_engine = None
        friendly_name = None
        probe_engine = None
        is_saved = False

        for pat, fname, eng in patterns:
            if matches_pattern(pat, comm_lower, args_lower, argv0_base):
                if "python" in comm_lower and "llama-router" not in args_lower and "vllm" not in args_lower and pat not in args_lower:
                    continue
                matched_engine = eng
                friendly_name = fname
                is_saved = True
                break

        # Preserve built-in health/endpoint behavior if a custom preset shadows it.
        if matched_engine and matched_engine not in {b[2] for b in _BUILTIN_PATTERNS}:
            for pat, _fname, eng in _BUILTIN_PATTERNS:
                if matches_pattern(pat, comm_lower, args_lower, argv0_base):
                    probe_engine = eng
                    break

        svc = None
        if not matched_engine and (pid in gpu_apps or pid in listening_ports):
            svc = get_systemd_service(pid)
            if svc:
                unit_stem = re.sub(r"\.service$", "", svc["unit"], flags=re.I)
                unit_low = unit_stem.lower()
                if not unit_low.startswith("ollama"):
                    matched_engine = unit_low
                    friendly_name = unit_stem.replace("-", " ").title()
                    is_saved = True

        if not matched_engine and pid in gpu_apps and comm_lower not in _IGNORE_COMMS:
            matched_engine = "detected-gpu"
            friendly_name = comm.capitalize()
            is_saved = False

        if not matched_engine:
            continue

        vram_mib = gpu_apps.get(pid, 0)
        if matched_engine == "ollama" and vram_mib == 0:
            continue

        port = pick_primary_port(listening_ports.get(pid, []))
        model = extract_model_name(args, comm, port, router_status)
        if svc is None:
            svc = get_systemd_service(pid)
        pin_id, pin_name, pin_pattern = derive_pin_info(comm, args, friendly_name)

        candidates[pid] = {
            "pid": pid,
            "target_id": str(pid),
            "ppid": p["ppid"],
            "name": friendly_name,
            "engine": matched_engine,
            "probe_engine": probe_engine or matched_engine,
            "model": model,
            "port": port if port else "-",
            "vram_mib": vram_mib,
            "rss_mib": p.get("rss_mib", 0),
            "anon_ram_mib": _resolve_anon_rss_mib(p),
            "cpu_pct": p["cpu"],
            "mem_pct": p["mem"],
            "uptime": p.get("uptime", ""),
            "service_unit": svc.get("unit") if svc else None,
            "service_scope": svc.get("scope", "") if svc else "",
            "is_saved": is_saved,
            "cmd": get_process_cmd(pid, fallback=args),
            "comm": comm,
            "is_ollama_api": False,
            "can_stop": True,
            "pin_id": pin_id,
            "pin_name": pin_name,
            "pin_pattern": pin_pattern,
        }
    return candidates


def _collapse_candidate_tree(candidates, all_procs):
    def find_candidate_root(p_id):
        if not isinstance(p_id, int):
            return None
        curr = all_procs.get(p_id, {}).get("ppid")
        highest_candidate = None
        seen = set()
        while curr and curr > 1 and curr not in seen:
            seen.add(curr)
            if curr in candidates:
                highest_candidate = curr
            curr = all_procs.get(curr, {}).get("ppid")
        return highest_candidate

    roots = {}
    for key, cand in candidates.items():
        if isinstance(key, str) and key.startswith("ollama_"):
            roots[key] = cand
            continue

        parent_cand = find_candidate_root(cand["pid"])
        if parent_cand:
            parent = candidates[parent_cand]
            parent["vram_mib"] += cand["vram_mib"]
            parent["rss_mib"] += cand["rss_mib"]
            parent["anon_ram_mib"] = parent.get("anon_ram_mib", 0) + cand.get("anon_ram_mib", 0)
            parent["cpu_pct"] = round(parent["cpu_pct"] + cand["cpu_pct"], 1)
            parent["mem_pct"] = round(parent["mem_pct"] + cand["mem_pct"], 1)
            if parent["port"] == "-" and cand["port"] != "-":
                parent["port"] = cand["port"]
            if parent["model"] in ("Default Model", "Multi-Model (Dynamic)") and cand["model"] not in ("Default Model", "Multi-Model (Dynamic)"):
                parent["model"] = cand["model"]
            if not parent["service_unit"] and cand["service_unit"]:
                parent["service_unit"] = cand["service_unit"]
                parent["service_scope"] = cand.get("service_scope", "")
        else:
            roots[cand["pid"]] = cand
    return roots


def _rollup_gpu_workers(roots, candidates, all_procs, gpu_apps, accounted_pids):
    for p_id, p_info in all_procs.items():
        if p_id not in candidates and p_id in gpu_apps and p_id not in accounted_pids:
            curr = p_info.get("ppid")
            seen = set()
            while curr and curr > 1 and curr not in seen:
                seen.add(curr)
                if curr in roots:
                    roots[curr]["vram_mib"] += gpu_apps[p_id]
                    roots[curr]["rss_mib"] += p_info.get("rss_mib", 0)
                    roots[curr]["anon_ram_mib"] = roots[curr].get("anon_ram_mib", 0) + _resolve_anon_rss_mib(p_info)
                    roots[curr]["cpu_pct"] = round(roots[curr]["cpu_pct"] + p_info["cpu"], 1)
                    break
                curr = all_procs.get(curr, {}).get("ppid")


def _probe_and_format_servers(roots, ollama_status):
    probed_ready = set()
    probe_targets = [
        s for s in roots.values()
        if s["model"] == "Default Model" and isinstance(s.get("port"), int)
    ]
    if probe_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(probe_targets))) as probe_pool:
            future_map = {probe_pool.submit(probe_openai_model, s["port"]): s for s in probe_targets}
            for fut, srv in future_map.items():
                try:
                    probed = fut.result()
                    if probed:
                        srv["model"] = probed
                        probed_ready.add(id(srv))
                except Exception:
                    pass

    health_targets = []
    for s in roots.values():
        if id(s) in probed_ready:
            s["health_status"], s["health_detail"] = "ready", "Responding at /v1/models"
        elif s.get("target_id") == "ollama-daemon" and ollama_status is not None:
            s["health_status"], s["health_detail"] = "ready", "Responding at /api/ps"
        else:
            health_targets.append(s)

    ollama_base = get_ollama_base_url()
    if health_targets:
        with ThreadPoolExecutor(max_workers=min(6, len(health_targets))) as health_pool:
            h_futures = {
                health_pool.submit(
                    probe_server_health,
                    s.get("port"),
                    s.get("probe_engine") or s.get("engine", ""),
                    ollama_base if s.get("is_ollama_api") else None,
                ): s
                for s in health_targets
            }
            for fut, srv in h_futures.items():
                try:
                    srv["health_status"], srv["health_detail"] = fut.result()
                except Exception:
                    srv["health_status"], srv["health_detail"] = "unknown", "Health probe failed"

    ollama_endpoint = _format_ollama_endpoint()
    servers = []
    for s in roots.values():
        eff_engine = s.get("probe_engine") or s["engine"]
        s.pop("probe_engine", None)
        s["vram_gb"] = _format_mib(s["vram_mib"])
        s["ram_gb"] = _format_mib(s.get("rss_mib", 0))
        if eff_engine == "ollama":
            s["endpoint_url"] = ollama_endpoint
        elif s.get("port") and s["port"] != "-":
            s["endpoint_url"] = f"http://localhost:{s['port']}/v1"
        else:
            s["endpoint_url"] = ""
        servers.append(s)

    servers.sort(key=lambda x: (-x["vram_mib"], x["name"], str(x["pid"])))
    return servers


def scan_ai_processes(gpu_apps, listening_ports, all_procs, custom_presets, router_status, ollama_status):
    """Discover and aggregate active AI server processes without mutating persisted state."""
    patterns = _build_detection_patterns(custom_presets)
    candidates, accounted_pids = _ingest_ollama_candidates(all_procs, gpu_apps, ollama_status)
    candidates.update(
        _match_process_candidates(all_procs, gpu_apps, listening_ports, patterns, router_status, accounted_pids)
    )
    roots = _collapse_candidate_tree(candidates, all_procs)
    _rollup_gpu_workers(roots, candidates, all_procs, gpu_apps, accounted_pids)
    return _probe_and_format_servers(roots, ollama_status)


def _custom_preset_is_active(pat, servers):
    if not pat:
        return False
    for s in servers:
        comm_low = (s.get("comm") or "").lower()
        cmd_low = (s.get("cmd") or "").lower()
        eng_low = (s.get("engine") or "").lower()
        if pat == eng_low or matches_pattern(pat, comm_low, cmd_low, comm_low):
            return True
    return False


def collect_snapshot(persist_health=True):
    custom_presets = load_custom_presets()
    builtins = [
        {"id": "llama-server", "name": "Llama Server", "engine": "llama-server", "cmd": "systemctl --user start llama-server.service", "unit": "llama-server.service"},
        {"id": "qwen4-server", "name": "Qwen4 Server", "engine": "qwen4-server", "cmd": "systemctl --user start qwen4-server.service", "unit": "qwen4-server.service"},
        {"id": "dsh", "name": "DeepSeek", "engine": "dsh", "cmd": "dsh web"},
        {"id": "ollama", "name": "Ollama", "engine": "ollama", "cmd": "ollama serve", "unit": "ollama.service", "scope": "system"},
        {"id": "strata", "name": "Strata", "engine": "strata", "cmd": "strata launch"},
        {"id": "voicestudio", "name": "VoiceStudio", "engine": "voicestudio", "cmd": "systemctl --user start voicestudio.service", "unit": "voicestudio.service"},
        {"id": "vllm", "name": "vLLM", "engine": "vllm", "cmd": "vllm serve"},
    ]
    unit_queries = [(b["unit"], b.get("scope", "user")) for b in builtins if b.get("unit")]

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_gpu = pool.submit(fetch_gpu_summary)
        f_apps = pool.submit(fetch_gpu_apps)
        f_ports = pool.submit(fetch_listening_ports)
        f_procs = pool.submit(fetch_processes)
        f_router = pool.submit(fetch_llama_router_status)
        f_ollama = pool.submit(fetch_ollama_status)
        f_ram = pool.submit(fetch_ram_summary)
        f_units = pool.submit(fetch_systemd_unit_states, unit_queries)

        gpu_info = f_gpu.result()
        gpu_apps = f_apps.result()
        listening_ports = f_ports.result()
        all_procs = f_procs.result()
        router_status = f_router.result()
        ollama_status = f_ollama.result()
        ram_info = f_ram.result()
        unit_states = f_units.result()

    servers = scan_ai_processes(
        gpu_apps, listening_ports, all_procs, custom_presets, router_status, ollama_status
    )
    if persist_health:
        state_store().record_health_changes(servers)

    total_ai_vram_mib = sum(s["vram_mib"] for s in servers)
    total_ai_gb = _format_mib(total_ai_vram_mib)
    total_ai_ram_mib = sum(s.get("anon_ram_mib", 0) for s in servers)
    ram_metrics = build_ram_metrics(
        ram_info["ram_total_mib"], ram_info["ram_available_mib"], total_ai_ram_mib
    )

    gpu_available = gpu_info["gpu_available"]
    total_gpu_used = max(0, gpu_info["vram_used_mib"])
    total_gpu_cap = max(0, gpu_info["vram_total_mib"])
    gpu_free_mib = max(0, gpu_info["vram_free_mib"])

    if gpu_available and total_gpu_cap > 0:
        system_vram_mib = max(0, total_gpu_used - total_ai_vram_mib)
        used_pct = min(100, round((total_gpu_used / total_gpu_cap) * 100))
        ai_pct = min(100, round((total_ai_vram_mib / total_gpu_cap) * 100))
        system_pct = min(100 - ai_pct, round((system_vram_mib / total_gpu_cap) * 100))
        free_pct = max(0, 100 - ai_pct - system_pct)
    else:
        system_vram_mib = 0
        used_pct = 0
        ai_pct = 0
        system_pct = 0
        free_pct = 0

    is_warning = gpu_available and used_pct >= VRAM_WARNING_PCT
    fit_recommendation = calculate_fit_recommendation(gpu_free_mib, gpu_available=gpu_available)

    if len(servers) > 0:
        badge_text = f"AI ({len(servers)}) • {total_ai_gb}" if total_ai_vram_mib > 0 else f"AI ({len(servers)})"
        badge_status = "warning" if is_warning else "active"
    else:
        badge_text = "AI"
        badge_status = "idle"

    custom_by_id = {cp["id"]: cp for cp in custom_presets}

    presets = []
    for b in builtins:
        if b["id"] in custom_by_id:
            # Allow user custom preset with same ID to override built-in without duplication
            cp = custom_by_id.pop(b["id"])
            cp_dict = dict(cp)
            cp_dict["is_custom"] = True
            cp_dict["service_state"] = "unknown"
            pat = (cp.get("pattern") or "").strip().lower()
            cp_dict["is_active"] = _custom_preset_is_active(pat, servers)
            cp_dict["status"] = "active" if cp_dict["is_active"] else "unknown"
            presets.append(cp_dict)
        else:
            b_dict = dict(b)
            b_dict["is_custom"] = False
            b_dict["service_state"] = unit_states.get((b["unit"], b.get("scope", "user")), "unknown") if b.get("unit") else "unknown"
            b_dict["is_active"] = any(
                (s.get("service_unit") or "").lower() == f"{b['id']}.service"
                or (b["id"] != "qwen4-server" and s["engine"] == b["engine"])
                for s in servers
            ) or b_dict["service_state"] in ("active", "activating")
            b_dict["status"] = "active" if b_dict["is_active"] else b_dict["service_state"]
            presets.append(b_dict)

    for cp in custom_by_id.values():
        cp_dict = dict(cp)
        cp_dict["is_custom"] = True
        cp_dict["service_state"] = "unknown"
        pat = (cp.get("pattern") or "").strip().lower()
        cp_dict["is_active"] = _custom_preset_is_active(pat, servers)
        cp_dict["status"] = "active" if cp_dict["is_active"] else "unknown"
        presets.append(cp_dict)

    return {
        "status": badge_status,
        "badge_text": badge_text,
        "server_count": len(servers),
        "gpu_available": gpu_available,
        "gpu_vendor": gpu_info["gpu_vendor"],
        "gpu_name": gpu_info["gpu_name"],
        "gpu_count": gpu_info["gpu_count"],
        "gpu_temp_c": gpu_info["gpu_temp_c"],
        "gpu_power_w": gpu_info["gpu_power_w"],
        "total_ai_vram_mib": total_ai_vram_mib,
        "total_ai_vram_gb": total_ai_gb,
        "system_vram_mib": system_vram_mib,
        "system_vram_gb": _format_mib(system_vram_mib),
        "gpu_total_mib": total_gpu_cap,
        "gpu_used_mib": total_gpu_used,
        "gpu_free_mib": gpu_free_mib,
        "gpu_used_gb": f"{total_gpu_used / 1024:.1f} GB" if gpu_available else "N/A",
        "gpu_free_gb": f"{gpu_free_mib / 1024:.1f} GB" if gpu_available else "N/A",
        "gpu_total_gb": f"{total_gpu_cap / 1024:.1f} GB" if gpu_available else "N/A",
        "gpu_used_pct": used_pct,
        "ai_vram_pct": ai_pct,
        "system_vram_pct": system_pct,
        "free_vram_pct": free_pct,
        "gpu_compute_pct": gpu_info["gpu_util_pct"],
        "is_warning": is_warning,
        "ram_total_mib": ram_metrics["ram_total_mib"],
        "ram_used_mib": ram_metrics["ram_used_mib"],
        "ram_available_mib": ram_metrics["ram_available_mib"],
        "ai_ram_mib": ram_metrics["ai_ram_mib"],
        "system_ram_mib": ram_metrics["system_ram_mib"],
        "ram_total_gb": ram_metrics["ram_total_gb"],
        "ram_used_gb": ram_metrics["ram_used_gb"],
        "ram_free_gb": ram_metrics["ram_free_gb"],
        "total_ai_ram_gb": ram_metrics["total_ai_ram_gb"],
        "system_ram_gb": ram_metrics["system_ram_gb"],
        "ram_used_pct": ram_metrics["ram_used_pct"],
        "ai_ram_pct": ram_metrics["ai_ram_pct"],
        "system_ram_pct": ram_metrics["system_ram_pct"],
        "free_ram_pct": ram_metrics["free_ram_pct"],
        "is_ram_warning": ram_metrics["is_ram_warning"],
        "fit_recommendation": fit_recommendation,
        "presets": presets,
        "servers": servers,
        "recent_events": state_store().recent_events(6),
    }


def main():
    data = collect_snapshot()
    if "--pretty" in sys.argv[1:]:
        print(json.dumps(data, indent=2))
    else:
        print(json.dumps(data, separators=(",", ":")))


if __name__ == "__main__":
    main()

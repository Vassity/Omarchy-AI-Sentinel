#!/usr/bin/env python3
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_state_module():
    state_path = os.path.join(SCRIPT_DIR, "sentinel_state.py")
    spec = importlib.util.spec_from_file_location("sentinel_state", state_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_STATE_MODULE = _load_state_module()
CONFIG_DIR = _STATE_MODULE.CONFIG_DIR
CUSTOM_PRESETS_FILE = _STATE_MODULE.CUSTOM_PRESETS_FILE
EVENTS_FILE = _STATE_MODULE.EVENTS_FILE

# Core system, window manager, desktop compositor, and user session components
# that must NEVER be killed or signaled under any circumstances.
PROTECTED_COMMS = {
    "systemd", "init", "hyprland", "start-hyprland", "xwayland",
    "quickshell", "omarchy", "bash", "zsh", "sh", "fish",
    "pipewire", "wireplumber", "dbus", "dbus-broker", "dbus-daemon",
    "portal", "xdg-desktop-por", "xdg-desktop-portal",
    "xdg-desktop-portal-hyprland", "xdg-desktop-portal-gtk",
    "fcitx5", "gnome-keyring-d", "polkit",
    "polkitd", "antigravity", "electron", "chrome", "firefox", "chromium",
    "librewolf", "zen", "zen-bin", "brave", "vivaldi",
    "alacritty", "kitty", "foot", "ghostty", "wezterm", "steam",
    "steamwebhelper", "gamescope", "discord", "telegram", "spotify",
    "filmcraft", "obs", "mpv", "vlc", "kdenlive", "blender", "resolve",
    "wayland-session", "uwsm", "owed", "kwin_wayland", "sway", "waybar",
}


def _load_sampler_module():
    sampler_path = os.path.join(SCRIPT_DIR, "ai-sampler.py")
    spec = importlib.util.spec_from_file_location("ai_sampler", sampler_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_custom_presets():
    return _STATE_MODULE.load_custom_presets(CUSTOM_PRESETS_FILE)


def save_custom_presets(presets):
    _STATE_MODULE.save_custom_presets(presets, CUSTOM_PRESETS_FILE, config_dir=CONFIG_DIR)


def _derive_pattern_from_cmd(argv, fallback_id):
    for tok in argv:
        if "=" in tok and not tok.startswith("-"):
            # Skip leading ENV=VAL
            continue
        base = os.path.basename(tok)
        if base in ("env", "bash", "sh", "zsh", "python", "python3"):
            continue
        return base[:64]
    return fallback_id[:64]


def add_preset(preset_id, name, pattern, cmd, gpu_budget_mib=0, context_size=0):
    preset_id = re.sub(r"[^a-zA-Z0-9_\-.]", "", preset_id.strip().lower()).strip("-.")
    if not preset_id:
        print("[AI Sentinel] Invalid preset ID")
        return False

    name = name.strip()[:64]
    if not name:
        print("[AI Sentinel] Preset name cannot be empty")
        return False

    try:
        argv = shlex.split(cmd)
        if not argv:
            print("[AI Sentinel] Command cannot be empty")
            return False
        clean_cmd = shlex.join(argv)
    except ValueError as e:
        print(f"[AI Sentinel] Malformed command syntax: {e}")
        return False

    clean_pattern = pattern.strip()[:64] if pattern and pattern.strip() else _derive_pattern_from_cmd(argv, preset_id)
    try:
        gpu_budget_mib = max(0, min(int(gpu_budget_mib or 0), _STATE_MODULE.MAX_GPU_BUDGET_MIB))
        context_size = max(0, min(int(context_size or 0), _STATE_MODULE.MAX_CONTEXT_SIZE))
    except (ValueError, TypeError):
        print("[AI Sentinel] GPU budget and context must be whole numbers")
        return False

    def _apply(presets):
        for p in presets:
            if p["id"] == preset_id:
                p["name"] = name
                p["pattern"] = clean_pattern
                p["cmd"] = clean_cmd
                p["gpu_budget_mib"] = gpu_budget_mib
                p["context_size"] = context_size
                return presets, f"Updated preset: {name}"
        presets.append({
            "id": preset_id,
            "name": name,
            "pattern": clean_pattern,
            "cmd": clean_cmd,
            "gpu_budget_mib": gpu_budget_mib,
            "context_size": context_size,
        })
        return presets, f"Added preset: {name}"

    msg = _STATE_MODULE.mutate_custom_presets(_apply, CUSTOM_PRESETS_FILE, config_dir=CONFIG_DIR)
    print(msg)
    return True


def remove_preset(preset_id):
    def _apply(presets):
        new_presets = [p for p in presets if p["id"] != preset_id]
        if len(new_presets) == len(presets):
            return None, False
        return new_presets, True

    removed = _STATE_MODULE.mutate_custom_presets(_apply, CUSTOM_PRESETS_FILE, config_dir=CONFIG_DIR)
    print(f"Removed preset: {preset_id}" if removed else f"Preset not found: {preset_id}")
    return removed


def _get_ollama_base_url():
    return _STATE_MODULE.get_ollama_base_url()


def unload_ollama_model(model_tag):
    try:
        req = urllib.request.Request(
            f"{_get_ollama_base_url()}/api/generate",
            data=json.dumps({"model": model_tag, "keep_alive": 0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.5):
            print(f"Unloaded Ollama model: {model_tag}")
            return True
    except Exception as e:
        print(f"Ollama unload error for {model_tag}: {e}")
        return False


def unload_all_ollama_models():
    unloaded = 0
    try:
        req = urllib.request.Request(f"{_get_ollama_base_url()}/api/ps")
        with urllib.request.urlopen(req, timeout=0.4) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            for m in data.get("models", []):
                tag = m.get("name") or m.get("model")
                if tag and unload_ollama_model(tag):
                    unloaded += 1
    except Exception:
        pass
    return unloaded


def unload_llama_router():
    port = _STATE_MODULE.get_llama_router_port()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/unload", data=b"{}")
        with urllib.request.urlopen(req, timeout=1.0):
            print("Unloaded Llama Router model")
            return True
    except Exception:
        return False


def get_systemd_unit(pid):
    return _STATE_MODULE.get_systemd_service(pid)


def is_safe_to_kill(pid):
    """
    Strict safety verification to prevent killing desktop session,
    compositor, shell, or core system processes.
    """
    if not isinstance(pid, int) or pid <= 1:
        return False
    if pid in (os.getpid(), os.getppid()):
        return False

    current_uid = os.getuid()
    try:
        stat_info = os.stat(f"/proc/{pid}")
        if stat_info.st_uid != current_uid:
            return False

        with open(f"/proc/{pid}/comm", "r", encoding="utf-8", errors="replace") as f:
            comm = f.read().strip().lower()
        if comm in PROTECTED_COMMS:
            return False

        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read().lower()

        for kw in (b"hyprland", b"quickshell", b"antigravity", b"electron", b"uwsm", b"systemd"):
            if kw in raw:
                return False

        return True
    except Exception:
        return False


def get_direct_children(parent_pid):
    """Safely retrieves only immediate children of a specific process."""
    children = []
    try:
        out = subprocess.check_output(
            ["pgrep", "-P", str(parent_pid)],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", "replace")
        for line in out.splitlines():
            line = line.strip()
            if line.isdigit():
                c_pid = int(line)
                if is_safe_to_kill(c_pid):
                    children.append(c_pid)
    except Exception:
        pass
    return children


def stop_target(target):
    # Idle Ollama is represented by a synthetic API target because its daemon
    # PID is not a model runner. The packaged Ollama daemon is system managed.
    if str(target) == "ollama-daemon":
        try:
            result = subprocess.run(["systemctl", "stop", "ollama.service"], capture_output=True, text=True, timeout=5)
        except (subprocess.TimeoutExpired, OSError) as exc:
            msg = "Timed out stopping ollama.service" if isinstance(exc, subprocess.TimeoutExpired) else f"Could not invoke systemctl: {exc}"
            print(msg)
            record_event("error", msg)
            return False
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "permission denied").strip().splitlines()
            msg = detail[-1] if detail else "permission denied"
            print(f"Could not stop ollama.service: {msg}")
            record_event("error", "Failed to stop ollama.service", msg)
            return False
        print("Stopped ollama.service")
        record_event("stop", "Stopped ollama.service")
        return True

    # Case 1: Ollama model tag
    if str(target).startswith("ollama:"):
        model_tag = str(target).split("ollama:", 1)[1]
        ok = unload_ollama_model(model_tag)
        record_event("stop" if ok else "error", f"{'Unloaded' if ok else 'Failed to unload'} Ollama model: {model_tag}")
        return ok

    try:
        pid = int(target)
    except ValueError:
        print(f"Invalid target: {target}")
        return False

    current_uid = os.getuid()
    try:
        stat_info = os.stat(f"/proc/{pid}")
        if stat_info.st_uid != current_uid:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmdline = f.read().decode("utf-8", "replace").lower()
                if "ollama" in cmdline:
                    unloaded = unload_all_ollama_models()
                    try:
                        req = urllib.request.Request(f"{_get_ollama_base_url()}/api/ps")
                        with urllib.request.urlopen(req, timeout=0.4) as resp:
                            data = json.loads(resp.read().decode("utf-8", "replace"))
                        remaining = data.get("models") or []
                    except Exception:
                        remaining = None
                    if remaining == []:
                        if unloaded > 0:
                            print(f"Unloaded {unloaded} Ollama model(s)")
                            record_event("stop", f"Unloaded {unloaded} Ollama model(s)")
                        else:
                            print("No loaded Ollama models to unload")
                        return True
                    print("Failed to unload all Ollama models")
                    record_event("error", "Failed to unload all Ollama models")
                    return False
            except Exception:
                pass
            print(f"Permission denied: PID {pid} owned by UID {stat_info.st_uid}")
            return False
    except (FileNotFoundError, ProcessLookupError):
        print(f"PID {pid} already stopped")
        return True
    except Exception as e:
        print(f"Error inspecting PID {pid}: {e}")
        return False

    if not is_safe_to_kill(pid):
        print(f"Safety abort: PID {pid} is a protected process")
        return False

    # Case 2: Systemd managed AI unit
    service = get_systemd_unit(pid)
    if service:
        unit = service["unit"]
        systemctl = ["systemctl"] + (["--user"] if service["scope"] == "user" else [])
        try:
            check = subprocess.run(systemctl + ["is-active", "--quiet", unit], timeout=2)
        except (subprocess.TimeoutExpired, OSError) as exc:
            msg = f"Timed out checking {unit}" if isinstance(exc, subprocess.TimeoutExpired) else f"Could not check {unit}: {exc}"
            print(msg)
            record_event("error", msg)
            return False
        if check.returncode == 0:
            try:
                stopped = subprocess.run(systemctl + ["stop", unit], capture_output=True, text=True, timeout=5)
            except (subprocess.TimeoutExpired, OSError) as exc:
                msg = f"Timed out stopping {unit}" if isinstance(exc, subprocess.TimeoutExpired) else f"Could not stop {unit}: {exc}"
                print(msg)
                record_event("error", msg)
                return False
            if stopped.returncode != 0:
                detail = (stopped.stderr or stopped.stdout or "permission denied").strip().splitlines()
                msg = detail[-1] if detail else "permission denied"
                print(f"Could not stop {unit}: {msg}")
                record_event("error", f"Failed to stop {unit}", msg)
                return False
            for _ in range(10):
                time.sleep(0.1)
                try:
                    chk = subprocess.run(systemctl + ["is-active", "--quiet", unit], timeout=2)
                except (subprocess.TimeoutExpired, OSError):
                    break
                if chk.returncode != 0:
                    print(f"Stopped {unit}")
                    record_event("stop", f"Stopped {unit}")
                    return True
            print(f"Stop requested for {unit}")
            record_event("stop", f"Stop requested for {unit}")
            return True

    # Case 3: Check if PID is llama-router, trigger /unload first
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read().decode("utf-8", "replace")
        if "llama-router" in cmdline:
            unload_llama_router()
    except Exception:
        pass

    # Case 4: Standalone user AI process (NEVER use os.killpg)
    children = get_direct_children(pid)

    try:
        os.kill(pid, signal.SIGTERM)
        for c in children:
            try:
                os.kill(c, signal.SIGTERM)
            except OSError:
                pass

        for _ in range(10):
            time.sleep(0.1)
            try:
                os.kill(pid, 0)
            except OSError:
                alive_children = []
                for c in children:
                    try:
                        os.kill(c, 0)
                        alive_children.append(c)
                    except OSError:
                        pass
                if alive_children:
                    for _ in range(5):
                        time.sleep(0.1)
                        still_alive = []
                        for c in alive_children:
                            try:
                                os.kill(c, 0)
                                still_alive.append(c)
                            except OSError:
                                pass
                        alive_children = still_alive
                        if not alive_children:
                            break
                    for c in alive_children:
                        if is_safe_to_kill(c):
                            try:
                                os.kill(c, signal.SIGKILL)
                            except OSError:
                                pass
                print(f"Stopped PID {pid}")
                record_event("stop", f"Stopped PID {pid}")
                return True

        if is_safe_to_kill(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for c in children:
            if is_safe_to_kill(c):
                try:
                    os.kill(c, signal.SIGKILL)
                except OSError:
                    pass

        print(f"Force stopped PID {pid}")
        record_event("stop", f"Force stopped PID {pid}")
        return True
    except ProcessLookupError:
        return True
    except PermissionError:
        print(f"Permission denied stopping PID {pid}")
        return False
    except Exception as e:
        print(f"Error stopping PID {pid}: {e}")
        return False


def stop_all():
    stopped_count = 0
    stop_errors = []

    # 1. Unload all Ollama models and router models cleanly via API
    stopped_count += unload_all_ollama_models()
    if unload_llama_router():
        stopped_count += 1

    # 2. Stop legitimate active AI systemd services (batched status check)
    allowed_services = [
        "llama-server.service",
        "llama-router.service",
        "qwen4-server.service",
        "voicestudio.service",
        "strata.service",
        "voxtype.service",
        "vllm.service",
        "koboldcpp.service",
        "tabbyapi.service",
        "localai.service",
        "ollama.service",
    ]
    sampler = None
    try:
        sampler = _load_sampler_module()
    except Exception:
        pass

    unit_queries = [(s, scope) for s in allowed_services for scope in ("user", "system")]
    active_units = []
    states = sampler.fetch_systemd_unit_states(unit_queries, strict=True) if sampler is not None else None
    if states is not None:
        active_units = [
            (unit, scope) for (unit, scope), state in states.items()
            if state in ("active", "activating", "reloading")
        ]
    else:
        for s, scope in unit_queries:
            prefix = ["systemctl"] + (["--user"] if scope == "user" else [])
            try:
                if subprocess.run(prefix + ["is-active", "--quiet", s], timeout=2).returncode == 0:
                    active_units.append((s, scope))
            except (subprocess.TimeoutExpired, OSError) as exc:
                stop_errors.append(f"Timed out checking {s}" if isinstance(exc, subprocess.TimeoutExpired) else f"Could not check {s}: {exc}")

    for s, scope in active_units:
        prefix = ["systemctl"] + (["--user"] if scope == "user" else [])
        try:
            result = subprocess.run(prefix + ["stop", s], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                stopped_count += 1
            else:
                lines = (result.stderr or result.stdout or s).strip().splitlines()
                stop_errors.append(lines[-1] if lines else s)
        except (subprocess.TimeoutExpired, OSError) as exc:
            stop_errors.append(f"Timed out stopping {s}" if isinstance(exc, subprocess.TimeoutExpired) else f"Could not stop {s}: {exc}")

    # 3. Discover active AI server PIDs using the same safe scanner logic
    safe_pids = set()
    if sampler is not None:
        try:
            gpu_apps = sampler.fetch_gpu_apps()
            ports = sampler.fetch_listening_ports()
            all_procs = sampler.fetch_processes()
            custom_presets = load_custom_presets()
            servers = sampler.scan_ai_processes(gpu_apps, ports, all_procs, custom_presets, None, None)
            for srv in servers:
                pid = srv.get("pid")
                if isinstance(pid, int) and not srv.get("is_ollama_api"):
                    if is_safe_to_kill(pid):
                        safe_pids.add(pid)
                        safe_pids.update(get_direct_children(pid))
        except Exception:
            pass

    # 4. Also sweep exact known standalone binary names owned by current user
    current_uid = os.getuid()
    target_binaries = [
        "llama-server", "llama-cli", "llama-router",
        "strata-engine", "vllm", "koboldcpp", "tabbyapi", "localai",
    ]
    for tb in target_binaries:
        try:
            out = subprocess.check_output(
                ["pgrep", "-u", str(current_uid), "-x", tb],
                stderr=subprocess.DEVNULL,
            ).decode("utf-8", "replace")
            for line in out.splitlines():
                line = line.strip()
                if line.isdigit():
                    p = int(line)
                    if is_safe_to_kill(p):
                        safe_pids.add(p)
        except Exception:
            pass

    for p in sorted(safe_pids):
        try:
            os.kill(p, signal.SIGTERM)
            stopped_count += 1
        except OSError:
            pass

    if safe_pids:
        time.sleep(0.35)
        for p in sorted(safe_pids):
            try:
                os.kill(p, 0)
                if is_safe_to_kill(p):
                    os.kill(p, signal.SIGKILL)
            except OSError:
                pass

    if stop_errors:
        record_event("stop", "Stop all completed with service errors", "; ".join(stop_errors[:3]))
        print(f"Stopped {stopped_count} target(s); service error: {stop_errors[0]}")
        return False
    record_event("stop", f"Stop all completed: {stopped_count} target(s)")
    print(f"VRAM released ({stopped_count} target(s) stopped)" if stopped_count else "VRAM already clear")
    return True


def _split_env_and_argv(tokens):
    env_overrides = {}
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            k, v = tok.split("=", 1)
            env_overrides[k] = os.path.expanduser(v)
            idx += 1
        else:
            break
    argv = [os.path.expanduser(a) for a in tokens[idx:]]
    return env_overrides, argv


def _resolve_executable(exe):
    if "/" in exe:
        return exe if os.path.isfile(exe) and os.access(exe, os.X_OK) else None
    return shutil.which(exe)


def run_command_safely(cmd_str, label=None):
    display = label or cmd_str
    try:
        tokens = shlex.split(cmd_str)
    except ValueError as e:
        print(f"Invalid command syntax: {e}")
        return False

    env_overrides, argv = _split_env_and_argv(tokens)
    if not argv:
        print("Empty command")
        return False

    # Guard systemctl lifecycle commands regardless of flag ordering or extra unit args.
    if argv and os.path.basename(argv[0]) == "systemctl":
        positionals = [a for a in argv[1:] if not a.startswith("-")]
        action = positionals[0].lower() if positionals else ""
        units = positionals[1:]
        if action in ("start", "restart", "reload", "try-restart", "stop", "kill"):
            for unit in units:
                if any(k in unit.lower() for k in _STATE_MODULE.FORBIDDEN_SERVICE_KEYWORDS):
                    print(f"Safety abort: refusing to {action} protected unit '{unit}'")
                    return False

    # Handle systemctl --user start <single-unit> synchronously for real status reporting
    if (
        len(argv) >= 4
        and os.path.basename(argv[0]) == "systemctl"
        and "--user" in argv[1:]
        and "start" in argv[1:]
        and len([a for a in argv[1:] if not a.startswith("-")]) == 2
    ):
        unit = [a for a in argv[1:] if not a.startswith("-")][1]
        try:
            cat_chk = subprocess.run(
                ["systemctl", "--user", "cat", unit],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            if cat_chk.returncode != 0:
                print(f"Unit '{unit}' not found — add a custom preset")
                return False
            res = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            print(f"Timed out starting {unit}")
            return False
        except OSError as e:
            print(f"Failed to invoke systemctl: {e}")
            return False
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip().splitlines()
            msg = err[-1] if err else f"exit {res.returncode}"
            print(f"Failed to start {unit}: {msg}")
            return False
        print(f"Started {display}")
        return True

    resolved = _resolve_executable(argv[0])
    if not resolved:
        print(f"Command not found: {argv[0]}")
        return False

    run_env = os.environ.copy()
    run_env.update(env_overrides)

    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=run_env,
            start_new_session=True,
        )
    except OSError as e:
        print(f"Failed to start {display}: {e}")
        return False
    time.sleep(0.15)
    rc = proc.poll()
    if rc is not None and rc != 0:
        print(f"{display} exited immediately (code {rc})")
        return False

    print(f"Started {display}")
    return True


def _resolve_dsh_command():
    preset_path = os.environ.get(
        "STRATA_PRESET_PATH",
        os.path.expanduser("~/.config/strata/launch-presets/compact-128k-2.json"),
    )
    wrapper = os.path.join(SCRIPT_DIR, "dsh-local-strata")
    if os.path.isfile(wrapper) and os.access(wrapper, os.X_OK) and os.access(preset_path, os.R_OK):
        return f"{shlex.quote(wrapper)} web"
    return "dsh web"


def start_engine(engine_name, force=False):
    custom_presets = load_custom_presets()
    for cp in custom_presets:
        if cp["id"] == engine_name:
            budget = cp.get("gpu_budget_mib", 0)
            if budget and not force:
                sampler = _load_sampler_module()
                gpu = sampler.fetch_gpu_summary()
                free_mib = gpu.get("vram_free_mib", 0)
                if gpu.get("gpu_available") and budget > free_mib:
                    print(f"GPU budget is {budget} MiB, but only {free_mib} MiB is free. Confirm launch to override.")
                    return False
            ok = run_command_safely(cp["cmd"], label=cp["name"])
            record_event("start" if ok else "error", f"{'Started' if ok else 'Failed to start'} profile: {cp['name']}", f"Budget {budget} MiB; context {cp.get('context_size', 0)}")
            return ok

    builtin_commands = {
        "llama-server": ("Llama Server", "systemctl --user start llama-server.service"),
        "qwen4-server": ("Qwen4 Server", "systemctl --user start qwen4-server.service"),
        "llama-router": ("Llama Router", "systemctl --user start llama-router.service"),
        "dsh": ("DeepSeek", _resolve_dsh_command()),
        "ollama": ("Ollama", "ollama serve"),
        "strata": ("Strata", "strata launch"),
        "voicestudio": ("VoiceStudio", "systemctl --user start voicestudio.service"),
        "voxtype": ("Voxtype", "systemctl --user start voxtype.service"),
        "vllm": ("vLLM", "vllm serve"),
        "koboldcpp": ("KoboldCPP", "koboldcpp"),
    }

    if engine_name in builtin_commands:
        label, cmd = builtin_commands[engine_name]
        ok = run_command_safely(cmd, label=label)
        record_event("start" if ok else "error", f"{'Started' if ok else 'Failed to start'} {label}")
        return ok

    print(f"Unknown engine: {engine_name}")
    return False


def copy_to_clipboard(text):
    candidates = [
        (["wl-copy"], "wl-copy"),
        (["xclip", "-selection", "clipboard"], "xclip"),
        (["xsel", "--clipboard", "--input"], "xsel"),
    ]
    for argv, binary in candidates:
        if shutil.which(binary):
            try:
                p = subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
                p.communicate(input=text.encode("utf-8"), timeout=2)
                if p.returncode == 0:
                    print("Copied to clipboard")
                    return True
            except Exception as e:
                print(f"Clipboard error ({binary}): {e}")
                return False
    print("No clipboard tool found (install wl-clipboard)")
    return False


def record_event(kind, message, detail=""):
    _STATE_MODULE.record_event(kind, message, detail, events_file=EVENTS_FILE)


def _read_plugin_version():
    manifest_path = os.path.join(os.path.dirname(SCRIPT_DIR), "manifest.json")
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            return str(json.load(f).get("version") or "unknown")
    except (OSError, ValueError, TypeError):
        return "unknown"


def _sanitize_model_label(model):
    if not isinstance(model, str):
        return model
    if (
        model.startswith(("/", "~/", "./", "../"))
        or re.match(r"^[A-Za-z]:[\\/]", model)
        or re.search(r"\.(?:gguf|bin|safetensors|strata)$", model, re.I)
    ):
        model = re.split(r"[\\/]", model.rstrip("\\/"))[-1]
    return _STATE_MODULE.sanitize_text(model, redact_paths=True)


def build_diagnostics():
    sampler = _load_sampler_module()
    try:
        snapshot = sampler.collect_snapshot(persist_health=False)
    except Exception:
        snapshot = {"sampler_error": "Could not read sampler output"}
    servers = []
    for server in snapshot.get("servers", []):
        if not isinstance(server, dict):
            continue
        projected = {
            k: server.get(k)
            for k in (
                "name", "engine", "model", "port", "health_status",
                "health_detail", "service_unit", "service_scope",
                "vram_mib", "rss_mib", "anon_ram_mib",
            )
        }
        if isinstance(projected.get("name"), str):
            projected["name"] = _STATE_MODULE.sanitize_text(projected["name"], redact_paths=True)
        projected["model"] = _sanitize_model_label(projected.get("model"))
        if isinstance(projected.get("health_detail"), str):
            projected["health_detail"] = _STATE_MODULE.sanitize_text(projected["health_detail"], redact_paths=True)
        servers.append(projected)
    events = []
    for event in snapshot.get("recent_events", []):
        if not isinstance(event, dict):
            continue
        events.append({
            "time": event.get("time"),
            "kind": event.get("kind"),
            "message": _STATE_MODULE.sanitize_text(event.get("message", ""), redact_paths=True),
            "detail": _STATE_MODULE.sanitize_text(event.get("detail", ""), redact_paths=True),
        })
    gpu_info = {
        k: snapshot.get(k)
        for k in ("gpu_name", "gpu_vendor", "gpu_total_mib", "gpu_used_mib", "gpu_free_mib", "gpu_compute_pct", "gpu_temp_c", "gpu_power_w")
    }
    if isinstance(gpu_info.get("gpu_name"), str):
        gpu_info["gpu_name"] = _STATE_MODULE.sanitize_text(gpu_info["gpu_name"], redact_paths=True)
    presets = []
    for p in snapshot.get("presets", []):
        if not isinstance(p, dict):
            continue
        presets.append({
            "id": _STATE_MODULE.sanitize_text(p.get("id"), redact_paths=True) if isinstance(p.get("id"), str) else p.get("id"),
            "name": _STATE_MODULE.sanitize_text(p.get("name"), redact_paths=True) if isinstance(p.get("name"), str) else p.get("name"),
            "is_active": p.get("is_active"),
            "service_state": p.get("service_state"),
            "gpu_budget_mib": p.get("gpu_budget_mib"),
            "context_size": p.get("context_size"),
        })
    safe = {
        "schema_version": 1,
        "plugin_version": _read_plugin_version(),
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": snapshot.get("status"),
        "gpu_available": snapshot.get("gpu_available"),
        "is_warning": snapshot.get("is_warning"),
        "is_ram_warning": snapshot.get("is_ram_warning"),
        "gpu": gpu_info,
        "ram": {
            k: snapshot.get(k)
            for k in ("ram_total_mib", "ram_used_mib", "ram_available_mib", "ram_used_pct", "ai_ram_mib")
        },
        "servers": servers,
        "presets": presets,
        "recent_events": events,
    }
    if snapshot.get("sampler_error"):
        safe["sampler_error"] = _STATE_MODULE.sanitize_text(snapshot["sampler_error"], redact_paths=True)
    return json.dumps(safe, indent=2, ensure_ascii=False)


def main():
    if len(sys.argv) < 2:
        print("Usage: ai-ctl.py [stop <target> | stop-all | start <engine> [--force] | add-preset <id> <name> <pattern> <cmd> [gpu-budget-mib] [context-size] | remove-preset <id> | copy <text> | copy-diagnostics]")
        sys.exit(1)

    cmd = sys.argv[1].lower()
    ok = False
    if cmd == "stop" and len(sys.argv) >= 3:
        ok = stop_target(sys.argv[2])
    elif cmd in ("stop-all", "free-all", "kill-all", "release-all"):
        ok = stop_all()
    elif cmd == "start" and len(sys.argv) >= 3:
        ok = start_engine(sys.argv[2], force="--force" in sys.argv[3:])
    elif cmd == "add-preset" and len(sys.argv) >= 6:
        ok = add_preset(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], *(sys.argv[6:8]))
    elif cmd == "remove-preset" and len(sys.argv) >= 3:
        ok = remove_preset(sys.argv[2])
    elif cmd == "copy" and len(sys.argv) >= 3:
        ok = copy_to_clipboard(sys.argv[2])
    elif cmd == "copy-diagnostics":
        try:
            ok = copy_to_clipboard(build_diagnostics())
            if ok:
                record_event("diagnostics", "Copied diagnostics snapshot")
        except Exception as exc:
            print(f"Could not build diagnostics: {exc}")
            ok = False
    else:
        print(f"Unknown command or missing arguments: {cmd}")
        sys.exit(1)

    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

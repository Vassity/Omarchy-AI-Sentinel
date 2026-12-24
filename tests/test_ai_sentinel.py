import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module(name, rel_path):
    path = os.path.join(REPO_ROOT, rel_path)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_sampler = load_module("ai_sampler", "scripts/ai-sampler.py")
ai_ctl = load_module("ai_ctl", "scripts/ai-ctl.py")


class _NullState:
    """No-op state store so unit tests never touch the real user config."""

    def record_health_changes(self, servers):
        pass

    def recent_events(self, limit=8):
        return []


class TestAISampler(unittest.TestCase):
    def setUp(self):
        self._state_patcher = mock.patch.object(ai_sampler, "state_store", return_value=_NullState())
        self._state_patcher.start()

    def tearDown(self):
        self._state_patcher.stop()

    def test_extract_model_name_variants(self):
        self.assertEqual(
            ai_sampler.extract_model_name("llama-server -m /models/Qwen2.5-7B-Q4_K_M.gguf --port 8080"),
            "Qwen2.5-7B-Q4_K_M",
        )
        self.assertEqual(
            ai_sampler.extract_model_name('llama-server --model="/mnt/my models/DeepSeek-R1.gguf"'),
            "DeepSeek-R1",
        )
        self.assertEqual(
            ai_sampler.extract_model_name("vllm serve Qwen/Qwen2.5-14B-Instruct --port 8000"),
            "Qwen/Qwen2.5-14B-Instruct",
        )
        self.assertEqual(
            ai_sampler.extract_model_name("llama-server --hf-repo bartowski/Llama-3.2-3B-GGUF"),
            "bartowski/Llama-3.2-3B-GGUF",
        )
        self.assertEqual(
            ai_sampler.extract_model_name("python3 llama-router.py", router_status={"backend_active": True, "current_model": "qwen3-8b"}),
            "qwen3-8b (Loaded)",
        )
        self.assertEqual(
            ai_sampler.extract_model_name("python3.12 -m strata_control.runtime --host compact", comm="python3.12"),
            "Default Model",
        )

    def test_sanitize_cmd_str_masks_secrets(self):
        raw = "vllm serve my-model --api-key sk-123456 --hf-token=hf_secret --port 8000"
        cleaned = ai_sampler.sanitize_cmd_str(raw)
        self.assertNotIn("sk-123456", cleaned)
        self.assertNotIn("hf_secret", cleaned)
        self.assertIn("--api-key '***'", cleaned)
        self.assertIn("--hf-token=***", cleaned)

    def test_sanitize_cmd_str_masks_bearer_and_url_credentials(self):
        raw = 'curl -H "Authorization: Bearer sk-abcdef123456" https://user:pass@example.com/v1'
        cleaned = ai_sampler.sanitize_cmd_str(raw)
        self.assertNotIn("sk-abcdef123456", cleaned)
        self.assertNotIn("user:pass", cleaned)
        self.assertIn("Bearer ***", cleaned)
        self.assertIn("https://***@example.com/v1", cleaned)

    def test_parse_meminfo_and_ram_metrics(self):
        text = (
            "MemTotal:       16384000 kB\n"
            "MemFree:         2000000 kB\n"
            "MemAvailable:    8192000 kB\n"
            "Buffers:          100000 kB\n"
            "Cached:          4000000 kB\n"
        )
        total_mib, available_mib = ai_sampler.parse_meminfo(text)
        self.assertEqual(total_mib, 16000)
        self.assertEqual(available_mib, 8000)

        metrics = ai_sampler.build_ram_metrics(total_mib, available_mib, 2000)
        self.assertEqual(metrics["ram_used_mib"], 8000)
        self.assertEqual(metrics["ai_ram_mib"], 2000)
        self.assertEqual(metrics["system_ram_mib"], 6000)
        self.assertEqual(metrics["ram_used_pct"], 50)
        self.assertEqual(metrics["ai_ram_pct"], 12)
        self.assertEqual(metrics["system_ram_pct"], 38)
        self.assertEqual(metrics["free_ram_pct"], 50)
        self.assertEqual(metrics["ram_used_gb"], "7.8 GB")
        self.assertFalse(metrics["is_ram_warning"])

    def test_build_ram_metrics_clamps_and_handles_missing_total(self):
        metrics = ai_sampler.build_ram_metrics(0, 0, 500)
        self.assertEqual(metrics["ram_total_gb"], "N/A")
        self.assertEqual(metrics["ram_used_pct"], 0)
        self.assertEqual(metrics["ai_ram_mib"], 0)

        metrics = ai_sampler.build_ram_metrics(1000, 200, 5000)
        self.assertEqual(metrics["ai_ram_mib"], 800)
        self.assertEqual(metrics["system_ram_mib"], 0)
        self.assertEqual(metrics["ram_used_pct"], 80)

    def test_ram_warning_threshold(self):
        self.assertFalse(ai_sampler.build_ram_metrics(1000, 120, 0)["is_ram_warning"])
        self.assertTrue(ai_sampler.build_ram_metrics(1000, 50, 0)["is_ram_warning"])

    def test_short_pattern_word_boundary_no_false_positives(self):
        # "dsh" should NOT match unrelated paths or binaries containing "dsh" as substring
        self.assertFalse(ai_sampler.matches_pattern("dsh", "cloudshell", "/usr/bin/cloudshell --serve", "cloudshell"))
        self.assertFalse(ai_sampler.matches_pattern("dsh", "oldsh", "/home/user/oldsh", "oldsh"))
        self.assertTrue(ai_sampler.matches_pattern("dsh", "dsh", "dsh web", "dsh"))
        self.assertTrue(ai_sampler.matches_pattern("dsh", "node", "node /usr/bin/dsh web", "node"))

    def test_dsh_web_root_authentication_counts_as_ready(self):
        error = ai_sampler.urllib.error.HTTPError(
            "http://127.0.0.1:3080/", 401, "Unauthorized", {}, None
        )
        with mock.patch.object(ai_sampler.urllib.request, "urlopen", side_effect=error) as opener:
            status, detail = ai_sampler.probe_server_health(3080, "dsh")
        self.assertEqual(status, "ready")
        self.assertIn("authentication required", detail)
        self.assertTrue(opener.call_args.args[0].full_url.endswith("/"))

    def test_multi_model_ollama_does_not_double_count_pids(self):
        gpu_apps = {101: 2400, 102: 4800}
        all_procs = {
            100: {"pid": 100, "ppid": 1, "cpu": 0.1, "mem": 0.2, "rss_mib": 100, "uptime": "01:00", "user": "ollama", "comm": "ollama", "args": "ollama serve"},
            101: {"pid": 101, "ppid": 100, "cpu": 1.0, "mem": 2.0, "rss_mib": 500, "uptime": "00:30", "user": "ollama", "comm": "ollama", "args": "/usr/bin/ollama runner --model m1"},
            102: {"pid": 102, "ppid": 100, "cpu": 2.0, "mem": 4.0, "rss_mib": 900, "uptime": "00:20", "user": "ollama", "comm": "ollama", "args": "/usr/bin/ollama runner --model m2"},
        }
        ollama_status = {
            "models": [
                {"name": "qwen2.5:3b", "size_vram": 2400 * 1024 * 1024, "details": {"parameter_size": "3.1B", "quantization_level": "Q4_K_M"}},
                {"name": "llama3.1:8b", "size_vram": 4800 * 1024 * 1024, "details": {"parameter_size": "8.0B", "quantization_level": "Q4_K_M"}},
            ]
        }
        servers = ai_sampler.scan_ai_processes(gpu_apps, {}, all_procs, [], None, ollama_status)
        self.assertEqual(len(servers), 2)
        pids = {s["pid"] for s in servers}
        self.assertEqual(pids, {101, 102})
        self.assertEqual(sum(s["vram_mib"] for s in servers), 7200)

    def test_idle_ollama_daemon_is_visible_and_manageable(self):
        servers = ai_sampler.scan_ai_processes(
            {},
            {},
            {100: {"pid": 100, "ppid": 1, "cpu": 0.1, "mem": 0.1, "rss_mib": 32, "uptime": "01:00", "user": "ollama", "comm": "ollama", "args": "ollama serve"}},
            [],
            None,
            {"models": []},
        )
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["target_id"], "ollama-daemon")
        self.assertEqual(servers[0]["port"], 11434)
        self.assertEqual(servers[0]["service_unit"], "ollama.service")

    def test_custom_presets_supports_list_and_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfile = os.path.join(tmp, "custom_presets.json")
            with mock.patch.object(ai_sampler, "CUSTOM_PRESETS_FILE", pfile):
                with open(pfile, "w", encoding="utf-8") as f:
                    json.dump([{"id": "my-llama", "name": "My Llama", "pattern": "llama-server", "cmd": "llama-server -m test.gguf"}], f)
                loaded = ai_sampler.load_custom_presets()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0]["id"], "my-llama")

                with open(pfile, "w", encoding="utf-8") as f:
                    json.dump({"presets": [{"id": "qwen", "name": "Qwen", "cmd": "ollama run qwen2.5"}]}, f)
                loaded2 = ai_sampler.load_custom_presets()
                self.assertEqual(len(loaded2), 1)
                self.assertEqual(loaded2[0]["pattern"], "qwen")

    def test_child_worker_vram_rollup(self):
        gpu_apps = {202: 6000}
        all_procs = {
            200: {"pid": 200, "ppid": 1, "cpu": 2.0, "mem": 1.0, "rss_mib": 400, "anon_rss_mib": 300, "uptime": "05:00", "user": "user", "comm": "vllm", "args": "vllm serve Qwen/Qwen2.5-7B"},
            202: {"pid": 202, "ppid": 200, "cpu": 15.0, "mem": 5.0, "rss_mib": 1200, "anon_rss_mib": 700, "uptime": "04:59", "user": "user", "comm": "VLLM::Worker", "args": "python3 -c compile_worker"},
        }
        servers = ai_sampler.scan_ai_processes(gpu_apps, {200: [8000]}, all_procs, [], None, None)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["pid"], 200)
        self.assertEqual(servers[0]["vram_mib"], 6000)
        self.assertEqual(servers[0]["port"], 8000)
        self.assertEqual(servers[0]["rss_mib"], 1600)
        self.assertEqual(servers[0]["anon_ram_mib"], 1000)

    def test_nested_strata_candidates_roll_up_to_top_level_engine(self):
        all_procs = {
            400: {"pid": 400, "ppid": 1, "cpu": 1.0, "mem": 0.1, "rss_mib": 100, "anon_rss_mib": 80, "uptime": "05:00", "user": "user", "comm": "python3.12", "args": "strata.py launch"},
            401: {"pid": 401, "ppid": 400, "cpu": 0.5, "mem": 0.1, "rss_mib": 40, "anon_rss_mib": 30, "uptime": "04:59", "user": "user", "comm": "python3.12", "args": "python -m strata_control.runtime --host compact"},
            402: {"pid": 402, "ppid": 401, "cpu": 0.8, "mem": 0.2, "rss_mib": 80, "anon_rss_mib": 60, "uptime": "04:58", "user": "user", "comm": "python3.12", "args": "python -m serve.server --engine strata --port 8080"},
            403: {"pid": 403, "ppid": 402, "cpu": 4.0, "mem": 1.0, "rss_mib": 1200, "anon_rss_mib": 900, "uptime": "04:57", "user": "user", "comm": "strata-q4-lite", "args": "strata-q4-lite --serve --model Qwen4-35B-A3B-Compact.strata"},
        }
        servers = ai_sampler.scan_ai_processes({}, {402: [8080]}, all_procs, [], None, None)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["pid"], 400)
        self.assertEqual(servers[0]["port"], 8080)
        self.assertEqual(servers[0]["model"], "Qwen4-35B-A3B-Compact")
        self.assertEqual(servers[0]["rss_mib"], 1420)
        self.assertEqual(servers[0]["anon_ram_mib"], 1070)

    def test_none_pattern_and_service_unit_do_not_crash(self):
        all_procs = {
            300: {"pid": 300, "ppid": 1, "cpu": 1.0, "mem": 1.0, "rss_mib": 200, "uptime": "01:00", "user": "user", "comm": "llama-server", "args": "llama-server --port 8080"},
        }
        servers = ai_sampler.scan_ai_processes({}, {300: [8080]}, all_procs, [{"id": "custom1", "name": "Custom 1", "pattern": None}], None, None)
        self.assertEqual(len(servers), 1)
        self.assertIsNone(servers[0].get("service_unit"))

    def test_systemctl_inspection_is_ignored_and_ai_unit_wrapper_is_detected(self):
        all_procs = {
            500: {"pid": 500, "ppid": 1, "cpu": 0.1, "mem": 0.1, "rss_mib": 20, "anon_rss_mib": 10, "uptime": "01:00", "user": "user", "comm": "python3", "args": "python3 /home/user/.local/bin/model-router.py"},
            501: {"pid": 501, "ppid": 1, "cpu": 0.0, "mem": 0.0, "rss_mib": 6, "anon_rss_mib": 6, "uptime": "00:00", "user": "user", "comm": "systemctl", "args": "systemctl --user show llama-server.service --property=Id,ActiveState"},
        }

        def fake_service(pid):
            if pid == 500:
                return {"unit": "llama-server.service", "scope": "user"}
            return None

        with mock.patch.object(ai_sampler, "get_systemd_service", side_effect=fake_service), \
                mock.patch.object(ai_sampler, "probe_openai_model", return_value="qwen4-agent"):
            servers = ai_sampler.scan_ai_processes({}, {500: [8080]}, all_procs, [], None, None)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["pid"], 500)
        self.assertEqual(servers[0]["model"], "qwen4-agent")
        self.assertEqual(servers[0]["health_status"], "ready")
        self.assertEqual(servers[0]["service_unit"], "llama-server.service")

    def test_custom_preset_is_active_uses_word_boundary(self):
        servers = [{"comm": "cloudshell", "cmd": "/usr/bin/cloudshell --serve", "engine": "detected-gpu"}]
        self.assertFalse(ai_sampler._custom_preset_is_active("dsh", servers))
        servers_dsh = [{"comm": "node", "cmd": "node /usr/bin/dsh web", "engine": "dsh"}]
        self.assertTrue(ai_sampler._custom_preset_is_active("dsh", servers_dsh))

    def test_llama_router_port_validation(self):
        shared = ai_sampler._load_shared()
        with mock.patch.dict(os.environ, {"LLAMA_ROUTER_PORT": "99999"}):
            self.assertEqual(shared.get_llama_router_port(), 11435)
        with mock.patch.dict(os.environ, {"LLAMA_ROUTER_PORT": "notaport"}):
            self.assertEqual(shared.get_llama_router_port(), 11435)
        with mock.patch.dict(os.environ, {"LLAMA_ROUTER_PORT": "12345"}):
            self.assertEqual(shared.get_llama_router_port(), 12345)

    def test_strata_path_token_strips_extension(self):
        self.assertEqual(
            ai_sampler._clean_model_token("/models/Qwen4-35B.strata"),
            "Qwen4-35B",
        )


class TestPluginAssetsAndSafety(unittest.TestCase):
    def test_i18n_catalogs_have_matching_keys(self):
        with open(os.path.join(REPO_ROOT, "i18n", "en.json"), encoding="utf-8") as f:
            en = json.load(f)
        with open(os.path.join(REPO_ROOT, "i18n", "pt-BR.json"), encoding="utf-8") as f:
            pt = json.load(f)
        self.assertEqual(set(en.keys()), set(pt.keys()))

    def test_manifest_is_valid_json_with_required_fields(self):
        with open(os.path.join(REPO_ROOT, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        for key in ("schemaVersion", "id", "name", "version", "description", "entryPoints"):
            self.assertIn(key, manifest)
        self.assertEqual(manifest["id"], "omarchy-ai-sentinel")

    def test_panel_text_elements_explicitly_use_plain_text(self):
        import re
        with open(os.path.join(REPO_ROOT, "Panel.qml"), encoding="utf-8") as f:
            source = f.read()
        blocks = re.findall(r"\bText\s*\{([^}]*)\}", source, flags=re.S)
        self.assertGreater(len(blocks), 10)
        for block in blocks:
            self.assertIn("textFormat: Text.PlainText", block, f"Missing PlainText in Text block: {block[:120]}")

    def test_dsh_command_falls_back_when_strata_preset_absent(self):
        with mock.patch.dict(os.environ, {"STRATA_PRESET_PATH": "/nonexistent/strata/preset.json"}):
            self.assertEqual(ai_ctl._resolve_dsh_command(), "dsh web")


class TestAICtl(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._events_patcher = mock.patch.object(
            ai_ctl, "EVENTS_FILE", os.path.join(self._tmp.name, "events.json")
        )
        self._events_patcher.start()

    def tearDown(self):
        self._events_patcher.stop()
        self._tmp.cleanup()

    def test_add_and_remove_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfile = os.path.join(tmp, "custom_presets.json")
            with mock.patch.object(ai_ctl, "CONFIG_DIR", tmp), mock.patch.object(ai_ctl, "CUSTOM_PRESETS_FILE", pfile):
                self.assertTrue(ai_ctl.add_preset("qwen-9b", "Qwen 9B", "", "CUDA_VISIBLE_DEVICES=0 llama-server -m model.gguf"))
                presets = ai_ctl.load_custom_presets()
                self.assertEqual(len(presets), 1)
                self.assertEqual(presets[0]["pattern"], "llama-server")
                self.assertTrue(ai_ctl.remove_preset("qwen-9b"))
                self.assertEqual(ai_ctl.load_custom_presets(), [])
                self.assertFalse(ai_ctl.remove_preset("nonexistent"))

    def test_is_safe_to_kill_never_allows_init_or_self(self):
        self.assertFalse(ai_ctl.is_safe_to_kill(1))
        self.assertFalse(ai_ctl.is_safe_to_kill(0))
        self.assertFalse(ai_ctl.is_safe_to_kill(-5))
        self.assertFalse(ai_ctl.is_safe_to_kill(os.getpid()))
        self.assertFalse(ai_ctl.is_safe_to_kill(os.getppid()))

    def test_split_env_and_argv(self):
        env, argv = ai_ctl._split_env_and_argv(["CUDA_VISIBLE_DEVICES=0", "OLLAMA_HOST=127.0.0.1:11434", "ollama", "serve"])
        self.assertEqual(env, {"CUDA_VISIBLE_DEVICES": "0", "OLLAMA_HOST": "127.0.0.1:11434"})
        self.assertEqual(argv, ["ollama", "serve"])

    def test_start_engine_missing_binary_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfile = os.path.join(tmp, "custom_presets.json")
            with mock.patch.object(ai_ctl, "CONFIG_DIR", tmp), mock.patch.object(ai_ctl, "CUSTOM_PRESETS_FILE", pfile):
                ai_ctl.add_preset("fake-ai", "Fake AI", "fake-ai", "definitely_not_a_real_binary_xyz123 --serve")
                self.assertFalse(ai_ctl.start_engine("fake-ai"))

    def test_dsh_local_strata_launcher_exports_existing_key(self):
        launcher = os.path.join(REPO_ROOT, "scripts", "dsh-local-strata")
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = os.path.join(tmp, ".config", "strata", "launch-presets")
            os.makedirs(config_dir)
            with open(os.path.join(config_dir, "compact-128k-2.json"), "w", encoding="utf-8") as f:
                json.dump({"api_key": "sk-local-test-key"}, f)
            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)
            marker = os.path.join(tmp, "marker")
            fake_dsh = os.path.join(bin_dir, "dsh")
            with open(fake_dsh, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nprintf '%s|%s' \"$QWEN4_35B_A3B_COMPACT_API_KEY\" \"$1\" > \"$MARKER\"\n")
            os.chmod(fake_dsh, 0o700)
            env = os.environ.copy()
            env.update({"HOME": tmp, "PATH": f"{bin_dir}:{env['PATH']}", "MARKER": marker})
            result = subprocess.run([launcher, "web"], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(marker, encoding="utf-8") as f:
                self.assertEqual(f.read(), "sk-local-test-key|web")


if __name__ == "__main__":
    unittest.main()

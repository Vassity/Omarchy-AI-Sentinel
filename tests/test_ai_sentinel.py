import concurrent.futures
import importlib.util
import json
import os
import re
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


sentinel_state = load_module("sentinel_state", "scripts/sentinel_state.py")
ai_sampler = load_module("ai_sampler", "scripts/ai-sampler.py")
ai_ctl = load_module("ai_ctl", "scripts/ai-ctl.py")


class TestSentinelState(unittest.TestCase):
    def test_ollama_base_url_and_port_parsing(self):
        cases = [
            ("", "http://127.0.0.1:11434", 11434),
            ("https://ollama.example.com", "https://ollama.example.com", 443),
            ("https://ollama.example.com/api/", "https://ollama.example.com/api", 443),
            ("http://proxy.local/ollama/", "http://proxy.local/ollama", 80),
            ("0.0.0.0:11435", "http://127.0.0.1:11435", 11435),
            ("[::]:11436", "http://127.0.0.1:11436", 11436),
            ("[::1]:11437", "http://[::1]:11437", 11437),
            ("[::0]:11436", "http://127.0.0.1:11436", 11436),
            (":11435", "http://127.0.0.1:11435", 11435),
            ("ftp://invalid.example", "http://127.0.0.1:11434", 11434),
            ("http://127.0.0.1:99999", "http://127.0.0.1:11434", 11434),
        ]
        for raw, expected_url, expected_port in cases:
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {"OLLAMA_HOST": raw}, clear=False):
                self.assertEqual(sentinel_state.get_ollama_base_url(), expected_url)
                self.assertEqual(sentinel_state.get_ollama_port(), expected_port)

    def test_sanitize_text_redacts_secrets_and_home_paths(self):
        bearer_tok = "sk-" + "syntheticToken987654"
        url_cred = "alice" + ":" + "hunter2"
        raw = (
            f"Authorization: Bearer {bearer_tok} "
            f"https://{url_cred}@example.com/v1 "
            f"socks5://{url_cred}@proxy.example:1080 "
            "X-API-Key: headersecretvalue "
            "OPENAI_API_KEY=plainsecret "
            "GITHUB_TOKEN=ghplainsecret "
            "PRIVATE_KEY=privplainsecret "
            "query?token=urltokensecret "
            "pip install hf_transfer "
            "path=[/home/someone/.local/share/model.gguf]"
        )
        no_path_redact = sentinel_state.sanitize_text(raw, redact_paths=False)
        for leaked in (bearer_tok, url_cred, "headersecretvalue", "plainsecret", "ghplainsecret", "privplainsecret", "urltokensecret"):
            self.assertNotIn(leaked, no_path_redact)
        self.assertIn("Bearer ***", no_path_redact)
        self.assertIn("https://***@example.com/v1", no_path_redact)
        self.assertIn("socks5://***@proxy.example:1080", no_path_redact)
        self.assertIn("X-API-Key: ***", no_path_redact)
        self.assertIn("OPENAI_API_KEY=***", no_path_redact)
        self.assertIn("GITHUB_TOKEN=***", no_path_redact)
        self.assertIn("PRIVATE_KEY=***", no_path_redact)
        self.assertIn("token=***", no_path_redact)
        self.assertIn("hf_transfer", no_path_redact)
        self.assertIn("/home/someone/", no_path_redact)

        with_path_redact = sentinel_state.sanitize_text(raw, redact_paths=True)
        self.assertNotIn("/home/someone", with_path_redact)
        self.assertIn("[~/.local/share/model.gguf]", with_path_redact)

        unclosed_kv = sentinel_state.sanitize_text('OPENAI_API_KEY="unclosed secret tail')
        self.assertNotIn("secret", unclosed_kv)
        self.assertNotIn("tail", unclosed_kv)
        escaped_kv = sentinel_state.sanitize_text('SECRET="foo\\"bar"')
        self.assertNotIn("bar", escaped_kv)

    def test_record_event_redacts_secrets_and_locks_concurrent_writes(self):
        fake_key = "hf_" + "concurrentTestKey123"
        with tempfile.TemporaryDirectory() as tmp:
            events_file = os.path.join(tmp, "events.json")

            def write_one(idx):
                sentinel_state.record_event(
                    "test",
                    f"event-{idx}",
                    f"Bearer {fake_key}",
                    events_file=events_file,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(write_one, range(24)))

            with open(events_file, encoding="utf-8") as f:
                events = json.load(f)
            self.assertEqual(len(events), 24)
            for evt in events:
                self.assertNotIn(fake_key, evt["detail"])
                self.assertIn("Bearer ***", evt["detail"])


class TestAISampler(unittest.TestCase):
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
        sk_tok = "sk-" + "123456"
        hf_tok = "hf_" + "secret"
        raw = f"vllm serve my-model --api-key {sk_tok} --hf-token={hf_tok} --port 8000"
        cleaned = ai_sampler.sanitize_cmd_str(raw)
        self.assertNotIn(sk_tok, cleaned)
        self.assertNotIn(hf_tok, cleaned)
        self.assertIn("--api-key '***'", cleaned)
        self.assertIn("--hf-token=***", cleaned)

    def test_sanitize_cmd_str_masks_bearer_and_url_credentials(self):
        bearer_tok = "sk-" + "abcdef123456"
        creds = "user" + ":" + "pass"
        raw = f'curl -H "Authorization: Bearer {bearer_tok}" https://{creds}@example.com/v1'
        cleaned = ai_sampler.sanitize_cmd_str(raw)
        self.assertNotIn(bearer_tok, cleaned)
        self.assertNotIn(creds, cleaned)
        self.assertIn("Bearer ***", cleaned)
        self.assertIn("https://***@example.com/v1", cleaned)

    def test_sanitize_cmd_str_handles_unclosed_quote_and_extra_flags(self):
        tok_a = "sk-" + "unquotedLeak999"
        tok_b = "hf_" + "accessToken888"
        tok_c = "my" + "clientsecret777"
        raw_malformed = f'llama-server --api-key "{tok_a} unclosed tail'
        cleaned_malformed = ai_sampler.sanitize_cmd_str(raw_malformed)
        self.assertNotIn(tok_a, cleaned_malformed)
        self.assertNotIn("unclosed", cleaned_malformed)
        self.assertNotIn("tail", cleaned_malformed)
        self.assertIn("--api-key ***", cleaned_malformed)

        raw_bool_auth = "my-server --auth --model foo.gguf"
        cleaned_bool_auth = ai_sampler.sanitize_cmd_str(raw_bool_auth)
        self.assertIn("--model foo.gguf", cleaned_bool_auth)

        raw_extra = (
            f"vllm serve model --openai-api-key {tok_a} "
            f"--access-token={tok_b} --client-secret {tok_c} HF_TOKEN={tok_b} TOKEN={tok_c}"
        )
        cleaned_extra = ai_sampler.sanitize_cmd_str(raw_extra)
        for leaked in (tok_a, tok_b, tok_c):
            self.assertNotIn(leaked, cleaned_extra)

    def test_probe_server_health_returns_degraded_on_5xx(self):
        err503 = ai_sampler.urllib.error.HTTPError(
            "http://127.0.0.1:8080/health", 503, "Service Unavailable", {}, None
        )
        real_close = err503.close
        err503.close = mock.Mock(wraps=real_close)
        try:
            with mock.patch.object(ai_sampler.urllib.request, "urlopen", side_effect=err503):
                status, detail = ai_sampler.probe_server_health(8080, "llama-server")
            self.assertEqual(status, "degraded")
            self.assertIn("503", detail)
            self.assertEqual(err503.close.call_count, 3)
        finally:
            real_close()

    def test_ollama_unmatched_model_uses_none_pid_not_port(self):
        ollama_status = {"models": [{"name": "qwen2.5:3b", "size_vram": None}]}
        with mock.patch.dict(os.environ, {"OLLAMA_HOST": "https://ollama.example.com/api"}, clear=False), \
                mock.patch.object(ai_sampler, "probe_server_health", return_value=("ready", "Responding at /api/tags")) as probe_mock:
            servers = ai_sampler.scan_ai_processes({}, {}, {}, [], None, ollama_status)
        self.assertEqual(len(servers), 1)
        self.assertIsNone(servers[0]["pid"])
        self.assertEqual(servers[0]["port"], 443)
        self.assertEqual(servers[0]["endpoint_url"], "https://ollama.example.com/api/v1")
        self.assertEqual(probe_mock.call_args.args[2], "https://ollama.example.com/api")

    def test_ollama_daemon_and_endpoint_respect_ollama_host(self):
        with mock.patch.dict(os.environ, {"OLLAMA_HOST": "http://127.0.0.1:11439"}, clear=False):
            servers = ai_sampler.scan_ai_processes({}, {}, {}, [], None, {"models": []})
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["port"], 11439)
        self.assertEqual(servers[0]["endpoint_url"], "http://127.0.0.1:11439/v1")

    def test_scan_ai_processes_does_not_mutate_health_state(self):
        mock_store = mock.Mock()
        with mock.patch.object(ai_sampler, "state_store", return_value=mock_store):
            ai_sampler.scan_ai_processes({}, {}, {}, [], None, {"models": []})
            mock_store.record_health_changes.assert_not_called()

            with mock.patch.object(ai_sampler, "fetch_gpu_summary", return_value={
                "gpu_available": False, "gpu_vendor": "none", "gpu_name": "", "gpu_count": 0,
                "vram_total_mib": 0, "vram_used_mib": 0, "vram_free_mib": 0,
                "gpu_util_pct": 0, "gpu_temp_c": None, "gpu_power_w": None,
            }), mock.patch.object(ai_sampler, "fetch_gpu_apps", return_value={}), \
                    mock.patch.object(ai_sampler, "fetch_listening_ports", return_value={}), \
                    mock.patch.object(ai_sampler, "fetch_processes", return_value={}), \
                    mock.patch.object(ai_sampler, "fetch_llama_router_status", return_value=None), \
                    mock.patch.object(ai_sampler, "fetch_ollama_status", return_value=None), \
                    mock.patch.object(ai_sampler, "fetch_ram_summary", return_value={"ram_total_mib": 1000, "ram_available_mib": 500, "ram_used_mib": 500}), \
                    mock.patch.object(ai_sampler, "fetch_systemd_unit_states", return_value={}):
                mock_store.recent_events.return_value = []
                ai_sampler.collect_snapshot(persist_health=False)
                mock_store.record_health_changes.assert_not_called()
                ai_sampler.collect_snapshot(persist_health=True)
                mock_store.record_health_changes.assert_called_once()

    def test_ai_flags_with_type_option_not_ignored(self):
        all_procs = {
            600: {"pid": 600, "ppid": 1, "cpu": 1.0, "mem": 1.0, "rss_mib": 100, "anon_rss_mib": 90, "uptime": "01:00", "user": "user", "comm": "llama-server", "args": "llama-server --type=chat --port 8080"},
            601: {"pid": 601, "ppid": 1, "cpu": 1.0, "mem": 1.0, "rss_mib": 100, "anon_rss_mib": 90, "uptime": "01:00", "user": "user", "comm": "chromium", "args": "chromium --type=renderer llama-server"},
        }
        servers = ai_sampler.scan_ai_processes({}, {600: [8080]}, all_procs, [], None, None)
        self.assertEqual([s["pid"] for s in servers], [600])

    def test_custom_preset_pattern_precedence(self):
        all_procs = {
            700: {"pid": 700, "ppid": 1, "cpu": 1.0, "mem": 1.0, "rss_mib": 200, "anon_rss_mib": 150, "uptime": "02:00", "user": "user", "comm": "llama-server", "args": "llama-server -m qwen-9b.gguf --port 8080"},
        }
        custom = [{"id": "qwen-9b", "name": "Qwen 9B Custom", "pattern": "qwen-9b", "cmd": "llama-server -m qwen-9b.gguf"}]
        servers = ai_sampler.scan_ai_processes({}, {700: [8080]}, all_procs, custom, None, None)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["name"], "Qwen 9B Custom")
        self.assertEqual(servers[0]["engine"], "qwen-9b")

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
        with open(os.path.join(REPO_ROOT, "Panel.qml"), encoding="utf-8") as f:
            source = f.read()
        blocks = re.findall(r"\bText\s*\{([^}]*)\}", source, flags=re.S)
        self.assertGreater(len(blocks), 10)
        for block in blocks:
            self.assertIn("textFormat: Text.PlainText", block, f"Missing PlainText in Text block: {block[:120]}")

    def test_bar_widget_qml_safety_and_json_validation(self):
        with open(os.path.join(REPO_ROOT, "BarWidget.qml"), encoding="utf-8") as f:
            source = f.read()
        for block in re.findall(r"\bText\s*\{([^}]*)\}", source, flags=re.S):
            self.assertIn("textFormat: Text.PlainText", block)
        self.assertIn("Array.isArray(", source)
        self.assertIn('"server_count" in parsed', source)
        self.assertIn('"gpu_available": false', source)

    def test_panel_avoids_parent_parent_and_uses_refreshing_state(self):
        with open(os.path.join(REPO_ROOT, "Panel.qml"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("parent.parent.", source)
        self.assertGreaterEqual(len(re.findall(r"\bisSamplerRefreshing\b", source)), 2)
        self.assertNotIn("width: serverCard.isStopping ? Style.space(82) : Style.space(56)", source)

    def test_dsh_command_falls_back_when_strata_preset_absent(self):
        with mock.patch.dict(os.environ, {"STRATA_PRESET_PATH": "/nonexistent/strata/preset.json"}):
            self.assertEqual(ai_ctl._resolve_dsh_command(), "dsh web")


class TestAICtl(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._events_patcher = mock.patch.object(
            ai_ctl, "EVENTS_FILE", os.path.join(self._tmp.name, "events.json")
        )
        self._presets_patcher = mock.patch.object(
            ai_ctl, "CUSTOM_PRESETS_FILE", os.path.join(self._tmp.name, "custom_presets.json")
        )
        self._events_patcher.start()
        self._presets_patcher.start()

    def tearDown(self):
        self._presets_patcher.stop()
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
                json.dump({"api_key": "sk-" + "local-test-key"}, f)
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
                self.assertEqual(f.read(), "sk-" + "local-test-key|web")

    def test_dsh_local_strata_fails_cleanly_on_missing_empty_or_malformed_preset(self):
        launcher = os.path.join(REPO_ROOT, "scripts", "dsh-local-strata")
        with tempfile.TemporaryDirectory() as tmp:
            missing = subprocess.run(
                [launcher, "web"],
                env={**os.environ, "STRATA_PRESET_PATH": os.path.join(tmp, "missing.json")},
                capture_output=True, text=True,
            )
            self.assertNotEqual(missing.returncode, 0)

            malformed_path = os.path.join(tmp, "bad.json")
            with open(malformed_path, "w", encoding="utf-8") as f:
                f.write("{not valid json")
            malformed = subprocess.run(
                [launcher, "web"],
                env={**os.environ, "STRATA_PRESET_PATH": malformed_path},
                capture_output=True, text=True,
            )
            self.assertNotEqual(malformed.returncode, 0)

            list_path = os.path.join(tmp, "list.json")
            with open(list_path, "w", encoding="utf-8") as f:
                f.write("[]")
            list_json = subprocess.run(
                [launcher, "web"],
                env={**os.environ, "STRATA_PRESET_PATH": list_path},
                capture_output=True, text=True,
            )
            self.assertNotEqual(list_json.returncode, 0)
            self.assertNotIn("Traceback", list_json.stderr)

            empty_path = os.path.join(tmp, "empty.json")
            with open(empty_path, "w", encoding="utf-8") as f:
                json.dump({"api_key": "   "}, f)
            empty = subprocess.run(
                [launcher, "web"],
                env={**os.environ, "STRATA_PRESET_PATH": empty_path},
                capture_output=True, text=True,
            )
            self.assertNotEqual(empty.returncode, 0)

            valid_path = os.path.join(tmp, "valid.json")
            with open(valid_path, "w", encoding="utf-8") as f:
                json.dump({"api_key": "sk-" + "override-key"}, f)
            bad_env = subprocess.run(
                [launcher, "web"],
                env={**os.environ, "STRATA_PRESET_PATH": valid_path, "STRATA_API_KEY_ENV": "BAD;CMD"},
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad_env.returncode, 0)

            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)
            marker = os.path.join(tmp, "marker")
            fake_dsh = os.path.join(bin_dir, "dsh")
            with open(fake_dsh, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nprintf '%s|%s' \"$CUSTOM_DSH_KEY\" \"$1\" > \"$MARKER\"\n")
            os.chmod(fake_dsh, 0o700)
            ok_env = subprocess.run(
                [launcher, "web"],
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "STRATA_PRESET_PATH": valid_path,
                    "STRATA_API_KEY_ENV": "CUSTOM_DSH_KEY",
                    "MARKER": marker,
                },
                capture_output=True, text=True,
            )
            self.assertEqual(ok_env.returncode, 0, ok_env.stderr)
            with open(marker, encoding="utf-8") as f:
                self.assertEqual(f.read(), "sk-" + "override-key|web")

    def test_protected_comms_includes_truncated_portal_comm(self):
        self.assertIn("xdg-desktop-por", ai_ctl.PROTECTED_COMMS)

    def test_run_command_safely_blocks_forbidden_systemd_unit(self):
        with mock.patch.object(ai_ctl.subprocess, "run") as run_mock:
            for cmd in (
                "systemctl --user start hyprland-session.service",
                "systemctl --user --no-block start ok.service hyprland-session.service",
                "systemctl start dbus.service",
            ):
                with self.subTest(cmd=cmd):
                    self.assertFalse(ai_ctl.run_command_safely(cmd))
            run_mock.assert_not_called()

    def test_run_command_safely_handles_timeout_and_oserror(self):
        with mock.patch.object(
            ai_ctl.subprocess, "run", side_effect=subprocess.TimeoutExpired(["systemctl"], 3)
        ):
            self.assertFalse(ai_ctl.run_command_safely("systemctl --user start my-ai.service"))

        with mock.patch.object(ai_ctl, "_resolve_executable", return_value="/bin/fake-ai"), \
                mock.patch.object(ai_ctl.subprocess, "Popen", side_effect=OSError("exec format error")):
            self.assertFalse(ai_ctl.run_command_safely("/bin/fake-ai --serve", label="Fake AI"))

    def test_stop_all_batches_systemd_state_queries(self):
        fake_sampler = mock.Mock()
        fake_sampler.fetch_systemd_unit_states.return_value = {("ollama.service", "system"): "active"}
        fake_sampler.fetch_gpu_apps.return_value = {}
        fake_sampler.fetch_listening_ports.return_value = {}
        fake_sampler.fetch_processes.return_value = {}
        fake_sampler.scan_ai_processes.return_value = []
        with mock.patch.object(ai_ctl, "unload_all_ollama_models", return_value=0), \
                mock.patch.object(ai_ctl, "unload_llama_router", return_value=False), \
                mock.patch.object(ai_ctl, "_load_sampler_module", return_value=fake_sampler), \
                mock.patch.object(ai_ctl.subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "pgrep")), \
                mock.patch.object(ai_ctl.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run_mock:
            self.assertTrue(ai_ctl.stop_all())
        fake_sampler.fetch_systemd_unit_states.assert_called_once()
        # Only the active unit should be passed to `systemctl stop`
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(run_mock.call_args.args[0], ["systemctl", "stop", "ollama.service"])

        # Fallback when strict batch query returns None
        fake_sampler.fetch_systemd_unit_states.return_value = None
        with mock.patch.object(ai_ctl, "unload_all_ollama_models", return_value=0), \
                mock.patch.object(ai_ctl, "unload_llama_router", return_value=False), \
                mock.patch.object(ai_ctl, "_load_sampler_module", return_value=fake_sampler), \
                mock.patch.object(ai_ctl.subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "pgrep")), \
                mock.patch.object(ai_ctl.subprocess, "run", return_value=mock.Mock(returncode=3, stdout="", stderr="")) as fb_mock:
            self.assertTrue(ai_ctl.stop_all())
        self.assertGreater(fb_mock.call_count, 1)

    def test_build_diagnostics_sanitizes_events_and_preserves_sampler_error(self):
        secret = "sk-" + "diagSecretValue123"
        fake_sampler = mock.Mock()
        fake_sampler.collect_snapshot.return_value = {
            "status": "active",
            "gpu_available": True,
            "is_warning": False,
            "is_ram_warning": False,
            "gpu_name": "RTX Test",
            "gpu_vendor": "nvidia",
            "gpu_total_mib": 16000,
            "gpu_used_mib": 4000,
            "gpu_free_mib": 12000,
            "gpu_compute_pct": 10,
            "gpu_temp_c": 52,
            "gpu_power_w": 85,
            "ram_total_mib": 32000,
            "ram_used_mib": 8000,
            "ram_available_mib": 24000,
            "ram_used_pct": 25,
            "ai_ram_mib": 1000,
            "servers": [{
                "name": "Llama Server",
                "engine": "llama-server",
                "model": "./models/Qwen.gguf",
                "port": 8080,
                "health_status": "ready",
                "health_detail": f"token={secret} /home/alice/x",
                "service_unit": "llama-server.service",
                "service_scope": "user",
                "vram_mib": 4000,
                "rss_mib": 1200,
                "anon_ram_mib": 800,
                "cmd": f"llama-server --api-key {secret}",
            }],
            "presets": [],
            "recent_events": [{"time": "2026-12-29T00:00:00+00:00", "kind": "error", "message": f"failed /home/alice", "detail": f"Bearer {secret}"}],
        }
        with mock.patch.object(ai_ctl, "_load_sampler_module", return_value=fake_sampler):
            payload = json.loads(ai_ctl.build_diagnostics())
        fake_sampler.collect_snapshot.assert_called_once_with(persist_health=False)
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["gpu"]["gpu_temp_c"], 52)
        self.assertEqual(payload["servers"][0]["model"], "Qwen.gguf")
        self.assertEqual(ai_ctl._sanitize_model_label(r"C:\Users\alice\models\qwen.gguf"), "qwen.gguf")
        self.assertEqual(payload["servers"][0]["anon_ram_mib"], 800)
        self.assertNotIn("cmd", payload["servers"][0])
        serialized = json.dumps(payload)
        self.assertNotIn(secret, serialized)
        self.assertNotIn("/home/alice", serialized)

        fake_sampler.collect_snapshot.side_effect = RuntimeError("boom")
        with mock.patch.object(ai_ctl, "_load_sampler_module", return_value=fake_sampler):
            err_payload = json.loads(ai_ctl.build_diagnostics())
        self.assertIn("sampler_error", err_payload)


if __name__ == "__main__":
    unittest.main()

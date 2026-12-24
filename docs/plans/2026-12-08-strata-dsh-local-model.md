# Strata Compact + DeepSeek Harness Local Model Implementation Plan

> **For agentic workers:** REQUIRED WORKFLOW: Execute this plan task-by-task — implement each task in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Qwen4 Compact Strata API work from DeepSeek Harness and make AI Sentinel detect its nested server correctly.

**Architecture:** AI Sentinel will aggregate nested candidate processes to the top-level engine root. A local wrapper will read the existing Strata API key only at launch and export it to the DSH process, leaving the DSH profile unchanged.

**Tech Stack:** Python 3, POSIX shell, unittest, YAML profile configuration.

**Spec:** `docs/design/strata-dsh-local-model.md`

## Global Constraints

- Keep the Strata API bound to loopback.
- Do not duplicate the Strata API key in DSH configuration or source.
- Preserve existing launcher behavior and safety checks.
- Do not modify DeepSeek Harness source.

## Review Focus

- Three-level Strata process trees must retain the deepest child’s listening port at the top-level engine.
- Nested workers without ports must still contribute VRAM/RAM/CPU to the displayed root.
- Missing, invalid, or absent Strata key configuration must fail without launching DSH.
- Existing non-Strata process detection and custom presets must remain unchanged.
- Existing DSH web-port behavior must remain unchanged.

### Task 1: Fix nested process aggregation

**Files:**
- Modify: `scripts/ai-sampler.py`
- Test: `tests/test_ai_sentinel.py`

**Interfaces:**
- Consumes: existing `scan_ai_processes()` process and port maps.
- Produces: same server dictionaries, with nested descendants aggregated into the topmost candidate root.

- [x] **Step 1: Write tests** for a Strata parent, intermediate runtime candidate, API server child on port `8080`, and engine worker; assert one displayed server has port `8080`, ready health when mocked, and aggregated metrics.
- [x] **Step 2: Run the focused tests** and verify the new test fails because the current resolver stops at the intermediate candidate.
- [x] **Step 3: Change `find_candidate_root()`** to continue through candidate ancestors and return the highest candidate root, preserving cycle protection.
- [x] **Step 4: Run the focused tests** and verify they pass.
- [x] **Step 5: Run the complete Sentinel test file**.

### Task 2: Add the runtime DSH launcher

**Files:**
- Create: `scripts/dsh-local-strata`
- Modify: `scripts/ai-ctl.py`
- Test: `tests/test_ai_sentinel.py`

**Interfaces:**
- Consumes: `~/.config/strata/launch-presets/compact-128k-2.json` and the installed `dsh` executable.
- Produces: an `exec`-style launcher that exports `QWEN4_35B_A3B_COMPACT_API_KEY` and starts DSH with unchanged arguments.

- [x] **Step 1: Write tests** for launcher command construction with a valid key and for safe failure with missing/invalid key configuration.
- [x] **Step 2: Run the focused tests** and verify they fail because the launcher does not exist.
- [x] **Step 3: Implement `scripts/dsh-local-strata`** using shell-safe JSON extraction via Python, explicit file validation, `export`, and `exec dsh "$@"`.
- [x] **Step 4: Update the built-in `dsh` command** in `scripts/ai-ctl.py` to invoke the repository launcher by absolute path.
- [x] **Step 5: Run launcher and control tests** and verify they pass.

### Task 3: Install and verify the runtime fix

**Files:**
- Modify: `~/.local/bin/dsh-local-strata` or the active installed plugin path, as appropriate.

- [x] **Step 1: Install the launcher** into the active Sentinel plugin location with executable permissions.
- [x] **Step 2: Stop the stale DSH web process** using its known PID and confirm port `3080` is released.
- [x] **Step 3: Start DSH through the patched launcher** and confirm the web UI is listening.
- [x] **Step 4: Run the sampler** and assert Strata is `ready` on port `8080` with the Compact model name.
- [x] **Step 5: Query Strata `/health` and authenticated `/v1/models`** and record the successful local endpoint result.

### Task 4: Make the desktop launcher path authenticate from the DSH credential store

**Files:**
- Modify: `$DSH_HOME/.credentials.yaml` (outside the repository; mode `600`)

**Interfaces:**
- Consumes: `api_key` from `~/.config/strata/launch-presets/compact-128k-2.json`.
- Produces: `refs` values for `QWEN4_35B_A3B_COMPACT_API_KEY` and `LLAMA_CPP_API_KEY` that the `web` profile resolves before the process environment.

- [x] **Step 1: Confirm the launcher path** — `omarchy-agent --agent dsh` runs `dsh web` directly and the `web` profile mounts `dsh-credentials-local`.
- [x] **Step 2: Identify the bad values** — `refs` held placeholders (`local` and the variable name), producing the web UI `401`.
- [x] **Step 3: Store the real Strata key** in both `refs` entries and re-assert mode `600`.
- [x] **Step 4: Verify resolution** — a headless run with the credentials plugin enabled and no environment keys returns `LOCAL_OK`.
- [x] **Step 5: Verify the live instance** — restart `dsh web` from the normal launcher environment; Sentinel reports Strata `8080/ready` and DSH `3080/ready`.

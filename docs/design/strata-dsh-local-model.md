# Strata Compact + DeepSeek Harness Local Model

## Intent

Make the installed Qwen4 Compact Strata server usable from DeepSeek Harness and accurately visible in Omarchy AI Sentinel.

## Goals

- Report the Strata API port, model, VRAM, and health from the top-level Strata process even when the API is owned by a nested child.
- Preserve the existing DSH web profile and local provider configuration.
- Supply the existing Strata API key to DSH through its own credential store and through a runtime wrapper, never through profile YAML or source.
- Verify the detector with a realistic nested Strata process tree and verify the local API contract.

## Non-goals

- Changing the Strata model, context size, quantization, or engine arguments.
- Modifying DeepSeek Harness itself.
- Exposing the local API beyond loopback.

## Approaches

1. Put the Strata key directly in the DSH profile. Rejected because it duplicates a secret in a configuration file and complicates rotation.
2. Keep the DSH profile as-is and authenticate the local provider through DSH’s own credential store, with a thin wrapper for CLIs that bypass that store. Approved because it keeps one source of truth for the key and works from the desktop launcher.

## Design

AI Sentinel’s hierarchy resolver will follow candidate ancestors until it reaches the topmost candidate root, then aggregate all nested candidate and worker metrics into that root. This ensures a server child’s port and health are retained by the displayed engine.

The local provider is configured with `apiKeyEnv`, which DSH resolves through its credential store (`$DSH_HOME/.credentials.yaml`) before the process environment. The store’s `refs` entries therefore hold the Strata key for `QWEN4_35B_A3B_COMPACT_API_KEY` and `LLAMA_CPP_API_KEY`; the file is mode `600` and stays outside every profile and the repository.

The `scripts/dsh-local-strata` wrapper remains for CLI paths: the headless profile disables the credentials plugin, so `dsh headless` reads the key from the wrapper’s exported environment. The wrapper reads `api_key` from `~/.config/strata/launch-presets/compact-128k-2.json` and fails clearly when it is missing or malformed. The Sentinel DSH command invokes this wrapper.

## Findings from live verification

- The desktop entry launches `omarchy-agent --agent dsh`, which runs `dsh web` directly and never passes through the wrapper.
- The `web` profile mounts `dsh-credentials-local`; the `headless` profile disables it.
- The credential store previously held placeholder `refs` values (`local`, and the variable name itself), so the web UI sent an invalid key and returned `401`.
- Writing the real key into `refs` made a headless run with the credentials plugin enabled and no environment keys return `LOCAL_OK`, proving the GUI launch path authenticates from the store alone.

## Success criteria

- Sentinel reports Strata on port `8080`, model `qwen4-35b-a3b-compact`, and `ready` while the current server is running.
- DSH launches without a missing-credential error and uses the configured local Qwen provider.
- Existing tests pass, including new nested-process and launcher tests.

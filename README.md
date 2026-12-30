# Strata Bridge

Run [Strata](https://github.com/Niko1221/Strata) models inside LM Studio, then use them in [Bionic](https://lmstudio.ai/docs/bionic) as local models or share them with another linked device over **LM Link**.

LM Studio's engine protocol can register a separate inference runtime as an ordinary LM Studio model. Strata Bridge adds Strata GGUF models to that runtime, starts the matching Strata server when a model is loaded, and stops only the bridge-owned server when it is unloaded. Bionic uses the LM Studio runtime for local inference and can use models hosted on another linked device through LM Link.

This fork adds a Windows x64 NVIDIA backend while retaining the original Linux CUDA 12 implementation. The Windows port is experimental until exercised with the exact LM Studio runtime and Strata build on a real Windows machine.

## Windows quick start (experimental)

### Requirements

- Windows 10/11 x64 and an NVIDIA GPU supported by the installed Strata build.
- LM Studio's Windows x86_64 NVIDIA CUDA llama.cpp runtime. The installer reuses the selected runtime's manifest and DLLs; it does not bundle CUDA or llama.cpp. The `lms` CLI must be available (it ships with LM Studio; run the app once before using it).
- Strata Terminal installed. The bridge looks for `strata`/`strata.exe` on PATH and also checks the standard Windows Terminal location `%LOCALAPPDATA%\\Strata\\terminal\\current\\bin\\strata.cmd` (or the matching folder under `STRATA_DATA_DIR`).
- Python 3.10+ and [uv](https://docs.astral.sh/uv/). Install uv with `winget install --id astral-sh.uv -e` if needed.
- Strata model storage and LM Studio's model folder on the same volume. The installer uses NTFS hard links to avoid duplicating multi-GB GGUF model files.

### Install

Open PowerShell in a clone of this repository:

```powershell
git clone --branch windows-native https://github.com/marlucool/strata-lmstudio-bridge
cd strata-lmstudio-bridge
uv sync
.\windows\install.ps1
```

The installer asks Strata for `strata models list --installed --output json`, registers only configs whose referenced model components are present, builds a native Windows launcher, and selects the Strata backend for GGUF. It does not rewrite your Strata model configs.

If Strata is installed in a custom location, set `$env:STRATA_EXE` to the full path of `strata.cmd` or `strata.exe`, or pass `-StrataExe` to the installer. The bridge invokes `.cmd` launchers through `cmd.exe`, so a stale PowerShell PATH does not prevent discovery at the standard install location. For a non-default LM Studio folder, use `.\windows\install.ps1 -LmStudioHome 'D:\LMStudioHome'`. Close LM Studio before installing, updating or uninstalling the backend. If `lms` is not on PATH, run `npx lmstudio install-cli`, or pass its full path with `-LmsExe`.

### Use it in Bionic

1. Close and reopen LM Studio and Bionic.
2. Open a Bionic session's model picker and choose a Strata entry under **Local** models.
3. To use a Strata model from another computer, enable model sharing on the host in LM Link; it appears as a **Remote** model on linked devices.

Bionic documents local models, remote models from linked devices, and Secure Cloud models as its supported sources. It does not document arbitrary OpenAI-compatible URLs as entries in the model picker, which is why this project registers an LM Studio engine instead of only exposing an HTTP endpoint.

### Windows management

```powershell
.\windows\status.ps1
.\windows\install.ps1       # re-scan Strata model inventory
.\windows\uninstall.ps1
```

The installer writes below LM Studio's `extensions\backends` and `models\strata` folders, plus a virtual environment inside this repository. Uninstall restores the previous GGUF engine selection and removes bridge-managed hard links. Do not delete or move this clone before uninstalling the backend.

### Windows caveats

- The custom engine uses LM Studio's unofficial engine-protocol manifest; LM Studio may change it without notice.
- The fallback server is resolved from the selected runtime's `engine_protocol_server.executable_relative_path`, rather than assuming it lives in the runtime root. This supports custom runtimes such as Prism, which keeps `llama-server.exe` and its private DLLs in `prism/`.
- LM Studio's model-size guardrail treats Strata models like conventional GGUFs. Adjust it for large models where necessary.
- Model files must support hard links: source and LM Studio model directories must be on the same volume. The installer resolves source symlinks (for example, model-cache snapshots) before hard-linking and fails rather than copying large files.
- Strata models share one bridge-managed serving port. Selecting another Strata model swaps the server; only a server started by this bridge is stopped on unload.
- Reasoning, tool calling, image input, switching, and cleanup need validation in Bionic on the installed model. The proxy forwards streamed chat and tool calls, but no live Windows/Bionic run has been performed yet.

## Linux quick start

The original Linux + NVIDIA CUDA 12 implementation remains supported. It requires LM Studio's Linux CUDA 12 llama.cpp backend, Strata with installed run configs, and uv. From a Linux clone:

```bash
uv sync
./install.sh
```

The original shell installers and the Linux protocol adapter remain available below.

## How it works

LM Studio runs every GGUF model in a separate engine program: it starts the engine's `llama-server` on a random
local port and talks to it over HTTP. The protocol is small:

1. LM Studio starts the program with `--model <file.gguf> --host 127.0.0.1 --port <random> --api-key <random>`,
   plus context, GPU and batch settings.
2. It polls `GET /health` every 0.25 s until it receives `200 {"status":"ok"}`. A `503` means "still loading", and
   LM Studio keeps waiting.
3. It requests `GET /props` once (context size, slots, chat template).
4. It sends every chat as a streamed `POST /v1/chat/completions` with OpenAI-style messages.
5. It stops the program with SIGTERM on unload. If the program exits on its own, LM Studio drops the model.

Whether LM Studio accepts images for a model is decided before the engine starts, from an `mmproj-*.gguf` vision
projector in the model's folder.

Strata's server already answers these requests. The Strata engine is a copy of LM Studio's llama.cpp engine with
`llama-server` replaced by `strata-bridge`:

```
LM Studio ──(engine protocol)──> strata-bridge ──> Strata server (127.0.0.1:8080)   for a Strata model
                                       └─────────> llama.cpp llama-server            for any other GGUF model
```

- **Strata models:** the bridge makes Strata serve the requested model, verifies LM Studio's API key, forwards the
  requests, and reports the loaded file's path in `/props`.
- **Other GGUF models:** LM Studio uses one engine for all GGUF files, so the bridge starts LM Studio's llama.cpp
  `llama-server` with the same arguments. These models behave as before. The bridge runs its own hard-linked copy,
  `llama-server-fallback`, which survives LM Studio deleting that runtime version.

### Starting, swapping and stopping Strata

A Strata server runs one model at a time, on the port from its run config (8080 by default).

| In LM Studio you… | The bridge… |
|---|---|
| load a Strata model and Strata is not running | starts the current Strata CLI with `strata serve --profile <config>` on Windows; uses the legacy `run-<model>.sh` path on Linux |
| load a model that Strata already serves | uses the running server, whoever started it |
| load a Strata model while Strata serves another | stops that server and starts Strata with the new model; LM Studio then drops the previous model |
| unload a Strata model | stops Strata if the bridge started it; a server you started yourself keeps running |

A server started by the bridge logs to `run/strata-<model>.log` in the engine folder, in addition to Strata's own
log. A lock in `run/` serializes concurrent loads. On Windows, the bridge starts the foreground `strata serve`
command and uses the Windows process APIs to detect and stop only the server it owns.

To manage Strata yourself, install with `--no-manage`: loads then use the running server, wait while it starts,
and fail immediately if it serves a different model.

## Installation options

`./install.sh` runs `uv sync` and then:

1. creates the engine at `~/.lmstudio/extensions/backends/strata-linux-x86_64-nvidia-cuda12-0.1.0/` with its
   manifest, the bridge, the bridge's configuration, and hard links to the llama.cpp runtime's libraries and
   `llama-server` (no extra disk space);
2. links each model named in a `strata-*.json` into `~/.lmstudio/models/strata/<model name>/`, including the vision
   projector as `mmproj-….gguf` when the run config enables `--vision`; Strata's files are linked, never copied;
3. applies the [/v1/models patch](#stratas-v1models-patch) to Strata's `serve/server.py`;
4. selects Strata as LM Studio's GGUF engine (`lms runtime select`).

It is idempotent: it changes only what differs and reports each change. Run it again after Strata's setup adds or
changes a model, after moving the Strata folder, or after an LM Studio runtime update.

| Option | Meaning |
|---|---|
| `--strata-dir DIR` | Strata folder (default: `$STRATA_DIR`, else `../Strata`) |
| `--config FILE` | use only this run config (repeatable; default: every `strata-*.json`) |
| `--no-manage` | never start, stop or swap Strata |
| `--keep-strata-running` | leave a bridge-started Strata running when LM Studio unloads the model |
| `--wait-for-strata SECONDS` | how long a load waits for Strata to become ready (default: 600) |
| `--no-patch-strata` | leave Strata's `serve/server.py` unchanged |
| `--fallback NAME` | llama.cpp runtime for other models (default: the one selected in LM Studio, else the newest CUDA 12 runtime) |
| `--lmstudio-home DIR` | LM Studio folder (default: `$LMS_LMSTUDIO_HOME`, else `~/.lmstudio`) |

`./install.sh --help` lists all options.

## Usage notes

- **Model identity is enforced.** Strata answers any model name with the model it is running, so the bridge checks
  which model Strata serves. A chat for a model Strata no longer serves is refused with
  `Strata is serving '…', not '…'`, and that model's engine exits so LM Studio drops it.
- **GPU sharing.** Strata sizes its expert cache to the GPU memory free when it starts. Load other models
  *before* a Strata model; loading one afterwards fails with `CUDA error: out of memory`. For full Strata
  performance, unload other models first.
- **One Strata for all LM Link devices.** Loading a different Strata model from any device or API client switches
  the shared server, drops the previous model, and fails chats in progress on it.
- **Retry before the first token.** If Strata's reply fails before its first token, or Strata returns `503` while
  its engine restarts, the bridge waits until Strata is ready (up to `--wait-for-strata`) and resends the request
  once. Once a token has been sent, errors are passed through unchanged. Retries are logged as `retry:`.
- **Load settings do not apply.** Context length, GPU offload and parallel slots from LM Studio's load dialog are
  ignored; Strata uses its run config. Per-chat settings such as temperature are passed through.
- **Other API formats work.** LM Studio translates its Anthropic-style `/v1/messages` and OpenAI `/v1/responses`
  endpoints into chats, so they work without bridge support.
- **Starting Strata manually** with its run script is still possible, for its web interface or API. LM Studio uses
  that server when it loads the same model and leaves it running on unload.
- **`lms unload --all` affects LM Link peers.** It unloads models on every device in the link; unload by name
  instead.

### Runtime updates

The engine runs non-Strata models from its own hard-linked copy of one llama.cpp runtime (`./status.sh` names it),
so LM Studio's automatic updates and clean-ups are safe:

- if LM Studio deletes that runtime, other models keep running on the copy;
- if a newer runtime is installed, `./status.sh` and `./install.sh` report it; switch with
  `./install.sh --fallback <runtime folder>`, or run `./install.sh` once the old folder is gone;
- if LM Studio selects the new runtime itself, Strata is no longer the GGUF engine; `./install.sh` selects it again.

## LM Studio settings

The bridge never edits LM Studio's settings, which LM Studio rewrites while running. `./install.sh` warns about any
setting below that needs attention; `./status.sh` shows them all.

| Setting | Stored as | Required | Notes |
|---|---|---|---|
| **Model Loading Guardrails** | `modelLoadingGuardrails` in `~/.lmstudio/settings.json` | Custom, limit ≥ largest Strata model | The default guardrail refuses large Strata models |
| Engine protocol runtimes | `useLlamaCppEngineProtocolRuntime3` in `settings.json` | on (default) | When off, LM Studio runs llama.cpp in-process and never starts the bridge. If `./status.sh` reports it off, set it to `true` while LM Studio is closed |
| GGUF runtime selection | `~/.lmstudio/.internal/backend-preferences-v1.json` | Strata | Set by `./install.sh`; choosing another runtime by hand disables the bridge |
| LM Link: **Allow loading models on this machine** | `allowLoadingModelsOnThisMachine` in `.internal/lm-link-config.json` | on, for LM Link | Lets other devices use the Strata models |
| Just-in-Time loading and auto-unload | `justInTimeModelLoading`, `developer.jitModelTTL` | any | A JIT-loaded model is unloaded after its TTL, stopping a bridge-started Strata |
| Auto-update / auto-delete runtime packs | `developer.autoUpdateExtensionPacks`, `developer.autoDeleteExtensionPacks` | any | Safe: the engine keeps its own runtime copy |

## Strata's /v1/models patch

The OpenAI schema requires `created` and `owned_by` on every entry of `/v1/models`. Strata omits them, and strict
OpenAI clients, such as LM Studio's openai-compat-endpoint plugin, then discard Strata's model list. `./install.sh`
adds both fields with `strata_server_patch.py`:

```python
model = {"id": svc.model, "object": "model", "created": int(svc.started_at), "owned_by": "strata",
         "status": {"value": "loaded"},
```

The LM Studio engine does not need this (LM Studio never queries the engine's `/v1/models`); it helps other clients
that list Strata's models. A running Strata picks it up at its next start.

The patch writes only when needed, validates the result as Python before saving, and preserves file permissions.
A `(StrataBridge patch)` marker identifies the change so that `revert` removes exactly it. If Strata already
provides both fields, or the surrounding code has changed, the file is left untouched.

```bash
uv run python strata_server_patch.py status    # or apply / revert; --strata-dir DIR
```

Use `./install.sh --no-patch-strata` to skip it.

## Updating Strata

Strata's `./update.sh` runs `git pull --ff-only`, which refuses to run while `serve/server.py` is modified. Use:

```bash
./update-strata.sh                    # Strata in ../Strata or $STRATA_DIR
./update-strata.sh --strata-dir DIR   # remaining options are passed to Strata's update.sh
```

It reverts the patch, runs Strata's `./update.sh`, then runs `./install.sh` to reapply the patch and pick up changed
run configs. The patch is reapplied even if the update fails, and the exit code is the update's. If Strata's
`./update.sh` already stopped at `git pull`, run `uv run python strata_server_patch.py revert` in this project's
folder, then `./update-strata.sh`.

## Uninstall

```bash
./uninstall.sh            # restore LM Studio; this folder and its .venv remain
./uninstall.sh --purge    # also delete .venv
```

This reselects the llama.cpp runtime for GGUF models, stops a bridge-started Strata, deletes the engine folder,
removes the model links under `~/.lmstudio/models/strata/` (Strata's model files are never touched) and reverts the
`server.py` patch. It is idempotent.

The installed engine runs this folder's `.venv/bin/python`. Before moving or deleting this folder, run
`./uninstall.sh`, or run `./install.sh` again from the new location.

## Limitations

- **Unofficial.** The bridge relies on LM Studio's engine protocol and manifest format, which may change. LM
  Studio requires the manifest's `"engine"` field to be `llama.cpp` and `"runtime_kind"` to be `llama-server`.
  Check that your LM Studio licence permits modifying its files.
- **Not yet verified:** tool calls and images from a remote LM Link device; a real LM Studio runtime update (tested
  only against a simulated LM Studio folder); `./update-strata.sh` against a real Strata update (tested only
  against a simulated Strata).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Load refused with "insufficient system resources" | LM Studio's guardrail: use **Load Anyway** or raise the limit |
| Load fails with `exited before becoming healthy` | See `strata-bridge.log` and LM Studio's developer log: Strata's start command failed, Strata was not ready within `--wait-for-strata` (see `run/strata-<model>.log`), the port is taken, or with `--no-manage` Strata serves another model |
| A loaded Strata model disappears | Another Strata model was loaded, or Strata was restarted with a different model |
| Chat fails with `Strata not reachable` | Strata stopped or crashed while loaded; load the model again |
| First request fails with `verify: instantiate: out of memory` in Strata's log | Strata restarts its engine; the bridge resends the request once it is ready (logged as `retry:`). A second failure is returned |
| `… does not support image inputs` | The vision projector is not linked; run `./install.sh` and reload the model |
| `llama-server … is missing or is not LM Studio's program` | The llama.cpp runtime is damaged; reinstall it with `lms runtime remove <runtime>@<version> -y` and `lms runtime get 'llama.cpp:cuda12@<version>' -y`, then run `./install.sh` |
| `… exists and is not a link: not touching it` | Move your own file out of `~/.lmstudio/models/strata/<model>/` and run `./install.sh` |
| Strata's `./update.sh` fails at `git pull` citing `serve/server.py` | Run `uv run python strata_server_patch.py revert`, then `./update-strata.sh` |
| Strata missing from LM Studio's engine list | Run `./install.sh`, then check `lms runtime ls` |

The bridge logs each load, each start, swap and stop of Strata with its reason, and one line per chat, to
`strata-bridge.log` in the engine folder.

## Development

### Tests

```bash
uv run python -m unittest discover -s tests -v
```

The 35 tests need no LM Studio, GPU or model. They use a simulated LM Studio folder, a stand-in `lms`, placeholder
GGUF files, and a simulated Strata whose `serve/server.py` and `run-*.sh` the bridge starts, swaps and stops. They
cover idempotent install and uninstall, runtime copies and updates, the settings checks, the bridge's protocol
handling (authentication, health, props, streaming, tool calls, retries), vision projector linking, starting,
swapping and stopping Strata, `--no-manage`, port conflicts, the protocol recorder's safeguards, and the
`server.py` patch including `./update-strata.sh`.

### Recording the engine protocol

After an LM Studio update, record what LM Studio sends its engine and compare it with [How it works](#how-it-works):

```bash
uv run python tools/capture_engine_protocol.py install     # wraps the llama.cpp runtime's llama-server
# load a non-Strata model in LM Studio, send a chat, unload it by name
uv run python tools/capture_engine_protocol.py uninstall   # restores the original llama-server
ls captures/                                               # one log per engine start, API keys redacted
```

The recorder passes traffic through unchanged. It only wraps the genuine `llama-server` binary and never wraps
twice, and `uninstall` only restores a genuine binary.

### Files

| File | Purpose |
|---|---|
| `install.sh`, `uninstall.sh`, `status.sh` | Entry points: `uv sync`, then `lmstudio_backend.py` |
| `update-strata.sh` | Updates Strata with the patch temporarily reverted, then runs `install.sh` |
| `lmstudio_backend.py` | Installs, removes and checks the Strata engine |
| `bridge/strata-bridge.py` | The engine program LM Studio starts |
| `strata_server_patch.py` | The `/v1/models` patch (apply, revert, status) |
| `tools/` | The engine protocol recorder |
| `tests/test_strata_bridge.py` | Test suite |
| `pyproject.toml`, `.python-version`, `uv.lock` | uv project: Python 3.12, no dependencies |

## License

[MIT](LICENSE)

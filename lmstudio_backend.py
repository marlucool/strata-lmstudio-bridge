"""lmstudio_backend.py - install, remove or check the "Strata" engine in LM Studio, so LM Studio (and LM Link) can
serve a Strata model.

LM Studio runs a GGUF model by starting its backend's llama-server and sending it GET /health, GET /props and
POST /v1/chat/completions. The Strata backend starts bridge/strata-bridge.py instead: for a Strata model it forwards
those requests to a running Strata server; every other model goes to the llama.cpp backend's own llama-server.

Every command is idempotent: it changes only what differs from the wanted state, says what it did, and a second run
reports "Nothing to change". Nothing outside LM Studio's backend folder and models/strata/ is written, except the
engine selection (through LM Studio's own `lms runtime select`) and a two-field patch to Strata's serve/server.py
(strata_server_patch.py; uninstall takes it out again, --no-patch-strata skips it).

  lmstudio_backend.py install [--select]     # install for every strata-*.json in the Strata folder
  lmstudio_backend.py uninstall              # remove it; selects llama.cpp again if Strata was selected
  lmstudio_backend.py status                 # what is installed, selected and running
"""
from __future__ import annotations

import argparse
import filecmp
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
from pathlib import Path, PurePosixPath

import strata_server_patch

HERE = Path(__file__).resolve().parent
BRIDGE_SRC = HERE / "bridge" / "strata-bridge.py"
WINDOWS = os.name == "nt"
NAME = "strata-win-x86_64-nvidia-cuda12" if WINDOWS else "strata-linux-x86_64-nvidia-cuda12"
VERSION = "0.2.0" if WINDOWS else "0.1.0"
BRIDGE = "strata-bridge.exe" if WINDOWS else "strata-bridge"
BRIDGE_SCRIPT = "strata-bridge.py"
BRIDGE_PYTHON = "strata-bridge.python"
FALLBACK_LLAMA = "llama-server.exe" if WINDOWS else "llama-server"
FALLBACK_EXE = "llama-server-fallback.exe" if WINDOWS else "llama-server-fallback"
OWN_FILES = ("backend-manifest.json", "display-data.json", "engine-protocol-server-artifacts.json", BRIDGE,
             BRIDGE_SCRIPT, BRIDGE_PYTHON, "windows_support.py", "strata-bridge.json", "strata-bridge.log")
changes = 0


def say(what: str, path: Path | str, quiet: bool = False) -> None:
    global changes
    if what != "unchanged":
        changes += 1
    if what != "unchanged" or not quiet:
        print(f"  {what:9} {path}")


# --------------------------------------------------------------------------------------------- idempotent writes

def write(path: Path, data: bytes, mode: int = 0o644) -> None:
    old = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    if old == data and (path.stat().st_mode & 0o777) == mode:
        return say("unchanged", path, True)
    if path.is_symlink():
        path.unlink()
    path.write_bytes(data)
    path.chmod(mode)
    say("written" if old is None else "updated", path)


def link(path: Path, target: Path) -> None:
    """Expose model files without copying them; Windows uses hard links (no Developer Mode required)."""
    if path.exists() or path.is_symlink():
        try:
            if path.is_file() and target.is_file() and os.path.samefile(path, target):
                return say("unchanged", path, True)
        except OSError:
            pass
        if path.is_symlink():
            path.unlink()
        else:
            sys.exit(f"{path} exists and is not the same file as {target}: not touching it")
    if WINDOWS:
        try:
            source = target.resolve(strict=True)
            if not source.is_file():
                sys.exit(f"model source is not a regular file: {target}")
            os.link(source, path)
        except OSError as exc:
            sys.exit(f"cannot hard-link {target} into {path}: Windows requires the Strata model and LM Studio "
                     f"model folders to be on the same volume. Move one folder or use --config with a model "
                     f"stored on the LM Studio volume. Original error: {exc}")
    else:
        path.symlink_to(target)
    say("linked", path)


def share(path: Path, src: Path) -> None:
    """Make path a copy of the fallback llama.cpp's file src that does not depend on that folder: a hard link (no
    extra space, and it stays when LM Studio deletes that llama.cpp version after an update), a real copy across file
    systems, or for a symlink (libfoo.so -> libfoo.so.0.6.0) the same relative symlink."""
    there = path.exists() or path.is_symlink()
    if src.is_symlink() and not WINDOWS:
        if path.is_symlink() and os.readlink(path) == os.readlink(src):
            return say("unchanged", path, True)
        if there:
            path.unlink()
        path.symlink_to(os.readlink(src))
        return say("updated" if there else "linked", path)
    if WINDOWS and src.is_symlink():
        src = src.resolve(strict=True)
    if path.is_file() and not path.is_symlink() and (os.path.samefile(path, src) or filecmp.cmp(path, src, False)):
        return say("unchanged", path, True)
    if there:
        path.unlink()
    try:
        os.link(src, path)
    except OSError:                                         # another file system
        shutil.copy2(src, path)
    say("updated" if there else "linked", path)


def sync_runtime_subdirectory(source_dir: Path, source_backend: Path, destination_backend: Path) -> None:
    """Mirror a runtime-owned server folder, preserving unchanged hard links on repeat installs."""
    source_backend = source_backend.resolve()
    source_dir = source_dir.resolve()
    try:
        relative_root = source_dir.relative_to(source_backend)
    except ValueError:
        sys.exit(f"fallback server folder {source_dir} is outside runtime {source_backend}")
    destination_root = destination_backend / relative_root
    if destination_root.exists() and not destination_root.is_dir():
        sys.exit(f"{destination_root} exists and is not a directory; refusing to replace it")

    sources = sorted(path for path in source_dir.rglob("*") if path.is_file())
    wanted = set()
    for source in sources:
        relative = source.relative_to(source_backend)
        wanted.add(relative.as_posix())
        target = destination_backend / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        share(target, source)

    if destination_root.is_dir():
        for existing in destination_root.rglob("*"):
            if existing.is_file() and existing.relative_to(destination_backend).as_posix() not in wanted:
                existing.unlink()
                say("removed", existing)
        directories = sorted(
            (path for path in destination_root.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        for directory in directories:
            if not any(directory.iterdir()):
                directory.rmdir()
                say("removed", directory)


def remove_tree(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
        say("removed", path)


# --------------------------------------------------------------------------------------------- LM Studio

def lms_home(arg: str | None) -> Path:
    home = Path(arg or os.environ.get("LMS_LMSTUDIO_HOME") or Path.home() / ".lmstudio").expanduser()
    if not (home / "extensions" / "backends").is_dir():
        sys.exit(f"no LM Studio backends folder under {home}: is LM Studio installed? (--lmstudio-home)")
    return home


def backends(home: Path) -> Path:
    return home / "extensions" / "backends"


def dest_dir(home: Path) -> Path:
    return backends(home) / f"{NAME}-{VERSION}"


def our_backends(home: Path) -> list[Path]:
    """Every Strata backend folder (this version and older ones), recognised by the manifest's name."""
    found = []
    for d in backends(home).glob(f"{NAME}-*"):
        try:
            if json.loads((d / "backend-manifest.json").read_text()).get("name") == NAME:
                found.append(d)
        except (OSError, ValueError):
            pass
    return sorted(found)


def selected_gguf(home: Path) -> str | None:
    """The GGUF engine LM Studio has selected, as a backend folder name (name-version)."""
    try:
        prefs = json.loads((home / ".internal" / "backend-preferences-v1.json").read_text())
    except (OSError, ValueError):
        return None
    for p in prefs:
        if p.get("model_format") == "gguf":
            return f"{p['name']}-{p['version']}"
    return None


def version_key(d: Path) -> list[int]:
    return [int(x) for x in d.name.rsplit("-", 1)[-1].split(".") if x.isdigit()]


def backend_server_executable(backend: Path, manifest: dict) -> tuple[str, Path]:
    """Resolve the server executable declared by an LM Studio runtime manifest.

    Custom runtimes can place llama-server in a private subdirectory (for example,
    Prism uses prism/llama-server.exe) so assuming it is at the backend root is unsafe.
    """
    entry = manifest.get("engine_protocol_server") or {}
    raw = entry.get("executable_relative_path") or FALLBACK_LLAMA
    if not isinstance(raw, str) or not raw.strip():
        sys.exit(f"{backend.name} has no valid engine_protocol_server.executable_relative_path")
    normalized = raw.replace("\\", "/")
    relative = PurePosixPath(normalized)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or re.match(r"^[A-Za-z]:", normalized)):
        sys.exit(f"{backend.name} declares an unsafe server executable path: {raw!r}")
    executable = backend.joinpath(*relative.parts)
    try:
        executable.resolve(strict=False).relative_to(backend.resolve())
    except ValueError:
        sys.exit(f"{backend.name} server executable escapes its runtime folder: {raw!r}")
    if not executable.is_file():
        sys.exit(f"{executable} (declared by {backend.name}) is missing; repair or reinstall that LM Studio runtime")
    return relative.as_posix(), executable


def fallback_backend(home: Path, arg: str | None) -> Path:
    """Find the LM Studio llama-server runtime used for non-Strata GGUFs."""
    if arg:
        cand = Path(arg) if os.sep in arg or (WINDOWS and "\\" in arg) else backends(home) / arg
    else:
        sel = selected_gguf(home)
        cand = backends(home) / sel if sel and not sel.startswith(NAME) else None
        if cand is None:
            try:
                cand = Path(json.loads((dest_dir(home) / "strata-bridge.json").read_text())["fallback_backend"])
            except (OSError, ValueError, KeyError):
                cand = None
        if cand is None or not cand.is_dir():
            pattern = ("llama.cpp-win-x86_64-nvidia-*-*" if WINDOWS else
                       "llama.cpp-linux-x86_64-nvidia-cuda12-avx2-*")
            found = sorted(backends(home).glob(pattern), key=version_key)
            cand = found[-1] if found else None
    if cand is None or not (cand / "backend-manifest.json").is_file():
        sys.exit("no matching NVIDIA llama.cpp backend found: install one in LM Studio or pass --fallback")
    manifest = json.loads((cand / "backend-manifest.json").read_text())
    if manifest.get("engine") != "llama.cpp" or manifest.get("engine_protocol_server", {}).get("runtime_kind") != "llama-server":
        sys.exit(f"{cand.name} is not a llama.cpp engine-protocol backend")
    _, server = backend_server_executable(cand, manifest)
    if not WINDOWS and server.stat().st_size < 4096:
        sys.exit(f"{server} is missing or is not LM Studio's llama-server: reinstall that runtime")
    return cand


def newer_llama(home: Path, fb: Path) -> Path | None:
    """A newer copy of the fallback llama.cpp runtime installed by LM Studio."""
    family = fb.name.rsplit("-", 1)[0]
    found = []
    for folder in backends(home).glob(f"{family}-*"):
        if folder.name.rsplit("-", 1)[0] != family:
            continue
        try:
            manifest = json.loads((folder / "backend-manifest.json").read_text())
            if manifest.get("engine") == "llama.cpp" and manifest.get("engine_protocol_server", {}).get("runtime_kind") == "llama-server":
                backend_server_executable(folder, manifest)
                found.append(folder)
        except (OSError, ValueError, SystemExit):
            continue
    best = max(found, key=version_key, default=None)
    return best if best is not None and version_key(best) > version_key(fb) else None


def lms_exe(home: Path, arg: str | None) -> str:
    default = home / "bin" / ("lms.exe" if WINDOWS else "lms")
    return arg or shutil.which("lms") or str(default)


def lms(exe: str, *a: str) -> None:
    if not Path(exe).is_file() and shutil.which(exe) is None:
        sys.exit("LM Studio's 'lms' CLI was not found. Start LM Studio once, then open a new terminal and run "
                 "'lms --help'. If it is still not on PATH, use 'npx lmstudio install-cli' or pass --lms with "
                 "the full path to lms.exe.")
    print(f"  running   lms {' '.join(a)}")
    subprocess.run([exe, *a], check=True)


def as_alias(folder: str) -> str:
    name, version = folder.rsplit("-", 1)                  # backend folder name-version -> lms alias name@version
    return f"{name}@{version}"


# --------------------------------------------------------------------------------------------- Strata

def strata_cli_exe(*, environ=None, windows: bool | None = None) -> str | None:
    """Find the Strata Terminal CLI even when this PowerShell session has a stale PATH.

    The Windows Terminal installer puts its command wrapper at
    %LOCALAPPDATA%\\Strata\\terminal\\current\\bin\\strata.cmd (or under
    STRATA_DATA_DIR when the user chose a custom data root).
    """
    env = os.environ if environ is None else environ
    is_windows = WINDOWS if windows is None else windows
    explicit = env.get("STRATA_EXE")
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(explicit)
        if found:
            return found
        # Preserve the explicit value so the later error identifies the user's requested path.
        return explicit

    for name in ("strata.exe", "strata", "strata.cmd", "strata.bat"):
        found = shutil.which(name)
        if found:
            return found

    if is_windows:
        roots = []
        if env.get("STRATA_DATA_DIR"):
            roots.append(Path(env["STRATA_DATA_DIR"]).expanduser())
        if env.get("LOCALAPPDATA"):
            roots.append(Path(env["LOCALAPPDATA"]) / "Strata")
        if env.get("USERPROFILE"):
            roots.append(Path(env["USERPROFILE"]) / "AppData" / "Local" / "Strata")
        else:
            roots.append(Path.home() / "AppData" / "Local" / "Strata")
        seen = set()
        for root in roots:
            key = os.path.normcase(str(root))
            if key in seen:
                continue
            seen.add(key)
            bin_dir = root / "terminal" / "current" / "bin"
            for name in ("strata.cmd", "strata.exe", "strata.bat", "strata"):
                candidate = bin_dir / name
                if candidate.is_file():
                    return str(candidate)
    return None


def strata_cli_command(executable: str, args: list[str], *, windows: bool | None = None,
                       environ=None) -> list[str]:
    """Build a subprocess argv for Strata, routing Windows .cmd/.bat launchers through cmd.exe."""
    env = os.environ if environ is None else environ
    is_windows = WINDOWS if windows is None else windows
    argv = [str(executable), *(str(arg) for arg in args)]
    if is_windows and Path(executable).suffix.lower() in (".cmd", ".bat"):
        command = subprocess.list2cmdline(argv)
        return [env.get("COMSPEC", "cmd.exe"), "/d", "/c", command]
    return argv


def strata_dir(arg: str | None) -> Path:
    explicit = arg or os.environ.get("STRATA_DIR")
    if explicit:
        d = Path(explicit).expanduser().resolve()
        if not d.is_dir():
            sys.exit(f"Strata folder {d} not found: pass --strata-dir or set STRATA_DIR")
        return d
    d = (HERE.parent / "Strata").resolve()
    if d.is_dir():
        return d
    if WINDOWS:
        return Path.home()  # Current Strata Terminal discovers installed configs through its CLI.
    sys.exit(f"Strata folder {d} not found: pass --strata-dir or set STRATA_DIR")


def start_command(sdir: Path, cfg: Path, port: int) -> dict:
    """Start a current Strata Terminal profile in the foreground, or retain the legacy Linux run-script path."""
    exe = strata_cli_exe()
    if exe:
        command = strata_cli_command(exe, ["serve", "--profile", str(cfg), "--host", "127.0.0.1",
                                           "--port", str(port), "--output", "jsonl"])
        return {"argv": command, "cwd": str(cfg.parent), "from": "strata serve --profile"}
    script = sdir / ("run-" + cfg.stem[len("strata-"):] + ".sh")
    if script.is_file():
        cwd, argv = str(sdir), None
        for line in script.read_text().splitlines():
            w = shlex.split(line)
            if w[:1] == ["cd"] and len(w) == 2:
                cwd = w[1]
            elif w[:1] == ["exec"]:
                argv = [x for x in w[1:] if x != "--open"]
        if argv:
            return {"argv": argv, "cwd": cwd, "from": str(script)}
    if WINDOWS:
        sys.exit("Strata Terminal CLI not found. Ensure strata.exe is on PATH or set STRATA_EXE to its full path.")
    py = sdir / ".venv" / "bin" / "python"
    return {"argv": [str(py), str(sdir / "serve" / "server.py"), "--engine", "strata", "--config", str(cfg),
                     "--port", str(port)], "cwd": str(sdir), "from": "built (no run script)"}


def unavailable_model_diagnostics(rows: list[dict]) -> list[str]:
    """Explain why Strata-listed model configs were not considered loadable."""
    lines = []
    for row in rows:
        if not isinstance(row, dict) or row.get("component_status") == "present":
            continue
        model_id = str(row.get("id") or "(unknown model)")
        status = str(row.get("component_status") or "unknown")
        lines.append(f"  MODEL    {model_id}: Strata status is {status}")
        if row.get("source_config"):
            lines.append(f"           config: {row['source_config']}")
        if row.get("error"):
            lines.append(f"           error: {row['error']}")
        missing = row.get("missing")
        if isinstance(missing, list) and missing:
            for item in missing[:16]:
                if not isinstance(item, dict):
                    continue
                part = str(item.get("part") or "component")
                filename = item.get("file")
                state = str(item.get("status") or "missing")
                lines.append(f"           {part}: {state}" + (f" ({filename})" if filename else ""))
        issue_codes = row.get("issue_codes")
        if isinstance(issue_codes, list) and issue_codes:
            lines.append("           issue codes: " + ", ".join(str(code) for code in issue_codes[:16]))
        if not missing and not row.get("error"):
            lines.append(f"           inspect with: strata models inspect {model_id} --output json")
    return lines


def installed_configs(sdir: Path, paths: list[str]) -> list[Path]:
    if paths:
        return [Path(p).expanduser().resolve() for p in paths]
    local = sorted(sdir.glob("strata-*.json"))
    if local:
        return local
    exe = strata_cli_exe()
    if exe:
        try:
            command = strata_cli_command(exe, ["models", "list", "--installed", "--output", "json"])
            result = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
            if result.returncode == 0:
                data = json.loads(result.stdout)
                rows = data.get("models", []) if isinstance(data, dict) else []
                configs = [Path(row["source_config"]).expanduser().resolve()
                           for row in rows if isinstance(row, dict) and row.get("source_config")
                           and row.get("component_status") == "present"]
                if not configs:
                    statuses = {}
                    for row in rows:
                        if isinstance(row, dict):
                            status = str(row.get("component_status", "unknown"))
                            statuses[status] = statuses.get(status, 0) + 1
                    if rows:
                        print(f"  ERROR    Strata found {len(rows)} model config(s), but none are marked present "
                              f"(statuses={statuses or 'unknown'}). The bridge will not register a model until "
                              "Strata confirms its required files are available.")
                        for line in unavailable_model_diagnostics(rows):
                            print(line)
                    else:
                        print(f"  WARN     Strata CLI was found at {exe}, but it returned no installed model configs.")
                    install_dirs = data.get("install_dirs", []) if isinstance(data, dict) else []
                    if install_dirs:
                        print(f"  INFO     Strata searched: {', '.join(str(p) for p in install_dirs)}")
                return configs
            detail = (result.stderr or result.stdout).strip()[-1200:]
            if detail:
                print(f"  WARN     strata models list failed: {detail}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            print(f"  WARN     could not query Strata's installed model list using {exe}: {exc}")
    else:
        print("  WARN     Strata Terminal CLI was not found on PATH or in its standard Windows install folder. "
              "Set STRATA_EXE to the full path of strata.cmd (or pass -StrataExe to windows\\install.ps1).")
    return []


def run_configs(sdir: Path, paths: list[str], manage: bool = True) -> list[dict]:
    """Discover legacy config files or query the installed Strata Terminal model inventory."""
    files = installed_configs(sdir, paths)
    models = []
    seen_names: set[str] = set()
    for f in files:
        try:
            c = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"  skipped   {f} ({exc})")
            continue
        a = c.get("args", [])
        if not isinstance(a, list) or "--native" not in a or a.index("--native") + 1 >= len(a):
            print(f"  skipped   {f} (no --native model path)")
            continue
        name = c.get("model_name") or f.stem.removeprefix("strata-")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
            print(f"  skipped   {f} (model_name must be a simple 1-128 character filename-safe slug)")
            continue
        name_key = name.casefold()
        if name_key in seen_names:
            print(f"  skipped   {f} (duplicate model_name {name!r}; LM Studio model directories must be unique)")
            continue
        seen_names.add(name_key)
        native_arg = a[a.index("--native") + 1]
        gguf = Path(native_arg).expanduser()
        if not gguf.is_absolute() and isinstance(c.get("cwd"), str):
            gguf = Path(c["cwd"]).expanduser() / gguf
        gguf = Path(os.path.abspath(gguf))  # keep the configured filename when it is a symlink to a content-addressed blob
        if not gguf.is_file():
            print(f"  skipped   {f} (native GGUF is missing: {gguf})")
            continue
        host = c.get("host") or "127.0.0.1"
        vision = c.get("vision") or {}
        mmproj = vision.get("mmproj") if isinstance(vision, dict) and "--vision" in a else None
        if mmproj:
            mmproj_path = Path(mmproj).expanduser()
            if not mmproj_path.is_absolute() and isinstance(c.get("cwd"), str):
                mmproj_path = Path(c["cwd"]).expanduser() / mmproj_path
            mmproj = os.path.abspath(mmproj_path)  # retain the mmproj-*.gguf symlink name for LM Studio's scanner
        port = int(c.get("port", 8080))
        models.append({"gguf": str(gguf), "name": name,
                       "url": f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}",
                       "api_key": c.get("api_key"), "start": start_command(sdir, f, port) if manage else None,
                       "config": str(f), "mmproj": mmproj})
    if not models:
        sys.exit("no loadable Strata model configs found. If the Strata inventory listed a model as missing_or_invalid, "
                 "review the component diagnostics above and run 'strata models inspect MODEL_ID --output json'. "
                 "Repair the missing required model components in Strata before installing the bridge.")
    return models


def shards(gguf: Path) -> list[Path]:
    """A split GGUF's parts (name-00001-of-0000N.gguf), else the file itself."""
    if "-00001-of-" in gguf.name:
        base = gguf.name.split("-00001-of-")[0]
        return sorted(gguf.parent.glob(f"{base}-*-of-*.gguf"))
    return [gguf]


# --------------------------------------------------------------------------------------------- commands

def install(a) -> None:
    home = lms_home(a.lmstudio_home)
    fb = fallback_backend(home, a.fallback)
    sdir = strata_dir(a.strata_dir)
    models = run_configs(sdir, a.config, manage=not a.no_manage)
    python = a.python or str(HERE / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python"))
    if not Path(python).is_file():
        sys.exit(f"{python} not found: run uv sync first (the project virtual environment is required)")
    dest = dest_dir(home)
    print(f"backend {dest}\n  (llama.cpp for other models: {fb.name})")
    if WINDOWS:
        # Remove only model hard links that match source paths recorded by our previous manifests.
        # This refreshes changed GGUF locations and removes models no longer present, without touching
        # unrelated files a user may have placed under LM Studio's model directory.
        for old in our_backends(home):
            try:
                old_cfg = json.loads((old / "strata-bridge.json").read_text())
                remove_owned_model_files(home, old_cfg.get("models", []), keep_models=models)
            except (OSError, ValueError, TypeError):
                pass
    for old in our_backends(home):
        if old != dest:                                     # a Strata backend of another version
            remove_tree(old)
    dest.mkdir(exist_ok=True)

    m = json.loads((fb / "backend-manifest.json").read_text())
    fallback_server_relative, fallback_server = backend_server_executable(fb, m)
    fallback_dest_relative = (
        FALLBACK_EXE if WINDOWS and fallback_server.parent == fb
        else fallback_server_relative if WINDOWS
        else FALLBACK_EXE
    )
    m.update(name=NAME, version=VERSION, domains=["llm"],
             engine_protocol_server={"runtime_kind": "llama-server", "executable_relative_path": BRIDGE})
    write(dest / "backend-manifest.json", (json.dumps(m, indent=2) + "\n").encode())
    write(dest / "display-data.json", (json.dumps([["en", {
        "langKey": "en", "displayName": "Strata",
        "description": f"Runs Strata models on a running Strata server; other GGUF models go to llama.cpp ({fb.name})",
        "releaseNotes": [{"version": VERSION, "releaseNotes": "- First build of the Strata bridge\n"}]}]]) + "\n").encode())

    libs = sorted(p.name for p in fb.iterdir() if p.is_file() and p.name not in OWN_FILES
                  and p != fallback_server and not p.name.startswith(("llama-server.", BRIDGE))
                  and (p.suffix.lower() in ((".dll", ".node") if WINDOWS else (".so", ".node"))
                       or (not WINDOWS and ".so." in p.name)))
    art_files = [{"relative_path": n, "executable": False} for n in libs]
    if WINDOWS:
        art_files += [{"relative_path": BRIDGE_SCRIPT, "executable": False},
                      {"relative_path": BRIDGE_PYTHON, "executable": False},
                      {"relative_path": "windows_support.py", "executable": False},
                      {"relative_path": "strata-bridge.json", "executable": False}]
    art_files += [{"relative_path": BRIDGE, "executable": True}]
    if WINDOWS:
        if fallback_server.parent == fb:
            art_files += [{"relative_path": FALLBACK_EXE, "executable": True}]
        else:
            for source in sorted(p for p in fallback_server.parent.rglob("*") if p.is_file()):
                relative = source.relative_to(fb).as_posix()
                art_files.append({"relative_path": relative, "executable": source == fallback_server})
    art = {"schema_version": 1, "runtime_kind": "llama-server", "executable_relative_path": BRIDGE,
           "files": art_files}
    write(dest / "engine-protocol-server-artifacts.json", (json.dumps(art, indent=2) + "\n").encode())

    if WINDOWS:
        write(dest / BRIDGE_SCRIPT, BRIDGE_SRC.read_bytes())
        write(dest / BRIDGE_PYTHON, (str(Path(python).resolve()) + "\n").encode())
        write(dest / "windows_support.py", (HERE / "bridge" / "windows_support.py").read_bytes())
        build_windows_launcher(dest / BRIDGE)
    else:
        src = BRIDGE_SRC.read_text().split("\n", 1)[1]
        write(dest / BRIDGE, f"#!{python} -I\n{src}".encode(), 0o755)
    cfg = {"fallback_backend": str(fb), "fallback_exe": fallback_dest_relative, "log_dir": str(dest),
           "wait_for_strata_s": a.wait_for_strata, "stop_on_unload": not a.keep_strata_running,
           "models": []}

    for n in libs:
        share(dest / n, fb / n)
    if WINDOWS and fallback_server.parent != fb:
        sync_runtime_subdirectory(fallback_server.parent, fb, dest)
    else:
        share(dest / fallback_dest_relative, fallback_server)
    for p in dest.iterdir():                                # files left from another llama.cpp version
        if not p.is_dir() and p.name not in libs and p.name not in OWN_FILES and p.name != fallback_dest_relative:
            p.unlink()
            say("removed", p)

    wanted = set()
    registered = []
    for x in models:
        folder = home / "models" / "strata" / x["name"]
        owned_files: list[dict] = []
        print(f"model {x['name']} -> {x['url']}\n  ({x['config']}; "
              + (f"started with {x['start']['from']})" if x["start"] else "Strata started by you)"))
        parts = shards(Path(x["gguf"]))
        missing = [p for p in parts if not p.is_file()] or ([] if parts else [Path(x["gguf"])])
        if missing:
            print(f"  skipped   {folder}: {missing[0]} is missing")
            continue
        folder.mkdir(parents=True, exist_ok=True)
        wanted.add(folder)
        for p in parts:
            target = folder / p.name
            link(target, p)
            if WINDOWS:
                stat = target.stat()
                if stat.st_ino:
                    owned_files.append({"name": target.name, "device": int(stat.st_dev), "inode": int(stat.st_ino)})
                else:
                    owned_files.append({"name": target.name})
        if x.get("mmproj"):                # LM Studio takes images for a model with an mmproj-*.gguf next to it
            proj = Path(x["mmproj"])
            if proj.is_file():
                target = folder / (proj.name if proj.name.startswith("mmproj") else "mmproj-" + proj.name)
                link(target, proj)
                if WINDOWS:
                    stat = target.stat()
                    if stat.st_ino:
                        owned_files.append({"name": target.name, "device": int(stat.st_dev), "inode": int(stat.st_ino)})
                    else:
                        owned_files.append({"name": target.name})
            else:
                print(f"  skipped   {proj}: missing, so LM Studio will not send this model images")
        if WINDOWS:
            x["owned_files"] = owned_files
        registered.append(x)
        expected = {q.name for q in parts}
        if x.get("mmproj") and Path(x["mmproj"]).is_file():
            proj_name = Path(x["mmproj"]).name
            expected.add(proj_name if proj_name.startswith("mmproj") else "mmproj-" + proj_name)
        for p in folder.iterdir():
            if p.is_symlink() and p.name not in expected:
                p.unlink()
                say("removed", p)
    prune_models(home, keep=wanted)
    cfg["models"] = [{k: v for k, v in x.items() if k != "config"} for x in registered]
    write(dest / "strata-bridge.json", (json.dumps(cfg, indent=2) + "\n").encode())

    if not a.no_patch_strata and not WINDOWS and (sdir / "serve" / "server.py").is_file():
        patch_strata(sdir)
    elif WINDOWS:
        print("  note     skipped legacy Strata /v1/models source patch; current Terminal exposes the model API")

    if a.select:
        if selected_gguf(home) == dest.name:
            say("unchanged", "engine selection (Strata)", True)
        else:
            lms(lms_exe(home, a.lms), "runtime", "select", as_alias(dest.name))
            say("selected", "engine selection: Strata for GGUF")
    print_settings(home, models, only_problems=True)
    if newer := newer_llama(home, fb):
        print(f"note: LM Studio has a newer llama.cpp ({newer.name}); other models keep running on {fb.name}. "
              f"To move them: ./install.sh --fallback {newer.name}")


def patch_strata(sdir: Path) -> None:
    """Strata's /v1/models gets the two fields strict OpenAI clients need (strata_server_patch.py)."""
    path = sdir / "serve" / "server.py"
    print(f"Strata {path}")
    what = strata_server_patch.apply(path)
    if what in ("patched", "unchanged"):
        say(what, f"{path.name}: /v1/models lists created and owned_by", what == "unchanged")
    else:
        print(f"  {'skipped':9} {strata_server_patch.EXPLAIN[what]}")


def prune_models(home: Path, keep: set[Path]) -> None:
    """Remove obsolete symlinks; Windows hard links are removed only after comparing them to recorded sources."""
    root = home / "models" / "strata"
    if not root.is_dir():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        if folder in keep:
            continue
        for p in folder.iterdir():
            if p.is_symlink():
                p.unlink()
                say("removed", p)
        if not any(folder.iterdir()):
            folder.rmdir()
            say("removed", folder)
    if not any(root.iterdir()):
        root.rmdir()
        say("removed", root)


def remove_owned_model_files(home: Path, models: list[dict], keep_models: list[dict] | None = None) -> None:
    """Remove only bridge-owned model links, preserving files still used by the desired model inventory."""
    keep_sources: dict[tuple[str, str], Path] = {}
    if keep_models is not None:
        for desired in keep_models:
            try:
                name = str(desired["name"])
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
                    continue
                for source in shards(Path(desired["gguf"])):
                    if source.is_file():
                        keep_sources[(name, source.name)] = source
                projector = desired.get("mmproj")
                if projector:
                    source = Path(projector)
                    if source.is_file():
                        filename = source.name if source.name.startswith("mmproj") else "mmproj-" + source.name
                        keep_sources[(name, filename)] = source
            except (KeyError, OSError, TypeError, ValueError):
                continue

    for model in models:
        try:
            model_name = str(model["name"])
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model_name):
                continue
            folder = home / "models" / "strata" / model_name
            old_sources = {p.name: p for p in shards(Path(model["gguf"]))}
            projector = model.get("mmproj")
            if projector:
                source = Path(projector)
                old_name = source.name if source.name.startswith("mmproj") else "mmproj-" + source.name
                old_sources[old_name] = source

            owned = model.get("owned_files") or [
                {"name": name} for name in old_sources
            ]
            for entry in owned:
                filename = entry.get("name") if isinstance(entry, dict) else None
                if not isinstance(filename, str) or not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
                    continue
                target = folder / filename
                try:
                    if not target.is_file():
                        continue
                    # Keep a link if the desired config still references this exact file identity.
                    desired_source = keep_sources.get((model_name, filename))
                    if desired_source is not None and desired_source.is_file() and os.path.samefile(target, desired_source):
                        continue

                    # Prefer the saved NTFS file ID: it also works if the source was moved/deleted.
                    identity_matches = False
                    if "device" in entry and "inode" in entry:
                        stat = target.stat()
                        expected_inode = int(entry["inode"])
                        identity_matches = expected_inode > 0 and (
                            int(stat.st_dev), int(stat.st_ino)
                        ) == (int(entry["device"]), expected_inode)

                    # Legacy manifests did not record file IDs, so remove only while their source still matches.
                    legacy_source = old_sources.get(filename)
                    same_legacy_source = legacy_source is not None and legacy_source.is_file() and os.path.samefile(
                        target, legacy_source
                    )
                    if identity_matches or same_legacy_source:
                        target.unlink()
                        say("removed", target)
                except (OSError, TypeError, ValueError):
                    continue

            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                say("removed", folder)
        except (KeyError, OSError, TypeError, ValueError):
            continue

    root = home / "models" / "strata"
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
        say("removed", root)


def read_json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text())
        return d.get("json", d) if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def gib(n: float) -> str:
    return f"{n / 2 ** 30:.1f}"


def lmstudio_settings(home: Path, models: list[dict]) -> list[tuple[bool, str, str]]:
    """LM Studio's settings that matter for the Strata engine, as (ok, name, explanation). Read only: LM Studio owns
    these files and rewrites them while it runs, so they are changed in LM Studio (see the README's Quick Start)."""
    s = read_json(home / "settings.json")
    out = []

    on = s.get("useLlamaCppEngineProtocolRuntime3", True)    # LM Studio 0.4.26's default is on
    out.append((on is not False, "engine protocol",
                "on: LM Studio starts each engine as its own program, so it starts strata-bridge" if on is not False else
                "OFF (useLlamaCppEngineProtocolRuntime3 in settings.json): LM Studio then runs llama.cpp inside its "
                "own process and never starts strata-bridge. Turn on 'Use engine protocol runtimes' (Developer "
                "settings) or set it to true while LM Studio is closed"))

    sizes = []
    for x in models:
        try:
            proj = [Path(x["mmproj"])] if x.get("mmproj") else []    # LM Studio counts the projector too
            sizes.append((sum(p.stat().st_size for p in shards(Path(x["gguf"])) + proj), x["name"]))
        except OSError:
            pass
    g = s.get("modelLoadingGuardrails") or {}
    mode = g.get("mode", "?")
    if sizes:
        big, name = max(sizes)
        need = f"the biggest Strata model ({name}) is {gib(big)} GB on disk"
        if mode == "off":
            out.append((True, "load guardrail", f"off; {need}"))
        elif mode == "custom":
            limit = int(g.get("customThresholdBytes") or 0)
            ok = limit >= big
            out.append((ok, "load guardrail", f"custom, Memory Limit {gib(limit)} GB; {need}" + (
                "" if ok else f": LM Studio refuses it. Set Model Loading Guardrails > Custom > Memory Limit to at "
                              f"least {int(big / 2 ** 30) + 1} GB")))
        else:
            anyway = g.get("alwaysAllowLoadAnyway")
            out.append((False, "load guardrail", f"{mode}; {need}, and LM Studio refuses a load that big here "
                        f"unless you {'click' if anyway else 'hold Alt and click'} Load Anyway. Set Model Loading "
                        f"Guardrails > Custom > Memory Limit to at least {int(big / 2 ** 30) + 1} GB"))

    link = read_json(home / ".internal" / "lm-link-config.json")
    if link:
        ok = link.get("allowLoadingModelsOnThisMachine") is not False and not link.get("forceDisabled")
        out.append((ok, "LM Link", ("other devices may load models on this PC" if ok else
                                    "'Allow loading models on this machine' is off: other devices cannot use the "
                                    "Strata models") + f" (device name {link.get('deviceName', '?')})"))

    srv = read_json(home / ".internal" / "http-server-config.json")
    ttl = (s.get("developer") or {}).get("jitModelTTL") or {}
    if srv.get("justInTimeModelLoading") and ttl.get("enabled"):
        out.append((True, "JIT unload", f"a model loaded on demand by an API request is unloaded after "
                    f"{ttl.get('ttlSeconds', '?')} s unused, and with it a Strata the bridge started"))
    return out


def print_settings(home: Path, models: list[dict], only_problems: bool) -> None:
    rows = lmstudio_settings(home, models)
    rows = [r for r in rows if not r[0]] if only_problems else rows
    if rows:
        print("LM Studio settings" + (" to change:" if only_problems else ""))
    for ok, name, text in rows:
        print(f"  {'ok  ' if ok else 'WARN'} {name:15} {text}")


def running(pid: int) -> bool:
    """Return whether the recorded process ID is still live, without signalling it."""
    if WINDOWS:
        from bridge.windows_support import is_process_running
        return is_process_running(int(pid))
    try:
        return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, ValueError, IndexError):
        return False


def managed_strata(d: Path) -> dict | None:
    """The Strata server started by the bridge, if its PID still identifies a Strata foreground server."""
    try:
        m = json.loads((d / "run" / "managed.json").read_text())
        if WINDOWS:
            from bridge.windows_support import is_strata_process, process_command_line
            return m if running(m["pid"]) and is_strata_process(process_command_line(m["pid"])) else None
        cmd = Path(f"/proc/{m['pid']}/cmdline").read_bytes()
        return m if b"serve/server.py" in cmd and running(m["pid"]) else None
    except (OSError, ValueError, KeyError):
        return None


def stop_managed(d: Path) -> None:
    m = managed_strata(d)
    if not m:
        return
    if WINDOWS:
        from bridge.windows_support import terminate_process_tree
        terminate_process_tree(m["pid"])
    else:
        try:
            os.killpg(m["pid"], signal.SIGTERM)
        except OSError:
            pass
    for _ in range(600):
        if not running(m["pid"]):
            break
        time.sleep(0.1)
    say("stopped", f"Strata (pid {m['pid']}, {m['model']}) that the bridge started")


def uninstall(a) -> None:
    home = lms_home(a.lmstudio_home)
    sel = selected_gguf(home)
    if sel and sel.startswith(NAME):                         # LM Studio needs a GGUF engine: give llama.cpp back
        try:
            fb = Path(json.loads((backends(home) / sel / "strata-bridge.json").read_text())["fallback_backend"])
        except (OSError, ValueError, KeyError):
            fb = None
        if fb is None or not fb.is_dir():
            fb = fallback_backend(home, a.fallback)
        lms(lms_exe(home, a.lms), "runtime", "select", as_alias(fb.name))
        say("selected", f"engine selection: {fb.name} for GGUF")
    for d in our_backends(home):
        stop_managed(d)                                     # a Strata you started yourself is not touched
        if WINDOWS:
            try:
                old_cfg = json.loads((d / "strata-bridge.json").read_text())
                remove_owned_model_files(home, old_cfg.get("models", []))
            except (OSError, ValueError, TypeError):
                pass
        remove_tree(d)
    prune_models(home, keep=set())
    path = strata_server_patch.server_py(a.strata_dir)       # only this project's own patch is taken out
    if path.is_file() and strata_server_patch.revert(path) == "reverted":
        say("reverted", f"{path}: the /v1/models patch")


def status(a) -> None:
    home = lms_home(a.lmstudio_home)
    print(f"LM Studio home   {home}")
    found = our_backends(home)
    print(f"Strata backend   {', '.join(d.name for d in found) if found else 'not installed'}")
    sel = selected_gguf(home)
    print(f"GGUF engine      {sel or '?'}{'  (Strata)' if sel and sel.startswith(NAME) else ''}")
    for d in found:
        try:
            cfg = json.loads((d / "strata-bridge.json").read_text())
        except (OSError, ValueError):
            print("  strata-bridge.json missing: run ./install.sh")
            continue
        fb = Path(cfg["fallback_backend"])
        own = d / FALLBACK_EXE
        ok = own.is_file() and own.stat().st_size >= 4096
        print(f"fallback         {fb.name} for other GGUF models "
              + ("(own copy ok" + ("" if fb.is_dir() else "; LM Studio has since deleted that folder") + ")"
                 if ok else "(own copy missing: run ./install.sh)"))
        if newer := newer_llama(home, fb):
            print(f"  newer llama.cpp {newer.name}: ./install.sh --fallback {newer.name} moves other models to it")
        broken = [p.name for p in d.iterdir() if p.is_symlink() and not p.exists()]
        if broken:
            print(f"  broken links   {', '.join(broken)}: run ./install.sh")
        if WINDOWS:
            py_file = d / BRIDGE_PYTHON
            py = py_file.read_text().strip() if py_file.is_file() else ""
            print(f"bridge launcher  {BRIDGE} ({'ok' if (d / BRIDGE).is_file() else 'missing: reinstall'})")
            print(f"bridge python    {py or '?'} ({'ok' if py and Path(py).is_file() else 'missing: reinstall'})")
        else:
            exe = (d / BRIDGE).read_text().split("\n", 1)[0][2:].split()[0]
            print(f"bridge python    {exe} ({'ok' if Path(exe).is_file() else 'missing: run ./install.sh'})")
        mode = ("not managed (you start Strata)" if not any(x.get("start") for x in cfg["models"]) else
                "started and swapped by the bridge" + ("" if cfg.get("stop_on_unload", True) else
                                                       ", kept running after unload"))
        m = managed_strata(d)
        print(f"Strata           {mode}"
              + (f"; running: pid {m['pid']} for {m['model']} (started by the bridge)" if m else ""))
        for x in cfg["models"]:
            link_dir = home / "models" / "strata" / x["name"]
            try:
                with urllib.request.urlopen(x["url"] + "/health", timeout=2) as r:
                    h = json.loads(r.read())
                up = (f"serving {h.get('model')}" + ("" if h.get("loaded") else " (loading)")
                      if h.get("model") == x["name"] else f"serving another model ({h.get('model')})")
            except (OSError, ValueError):
                up = "not running"
            print(f"model            {x['name']}: {'linked' if link_dir.is_dir() else 'not linked'}; "
                  f"Strata at {x['url']} {up}")
        print_settings(home, cfg["models"], only_problems=False)
        path = strata_server_patch.server_py(a.strata_dir)
        if path.is_file():
            print(f"server.py        {strata_server_patch.EXPLAIN[strata_server_patch.state(path.read_text())]}")
        log = d / "strata-bridge.log"
        if log.is_file():
            tail = log.read_text().splitlines()[-3:]
            print("bridge log       " + "\n                 ".join(tail))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("install", "uninstall", "status"):
        p = sub.add_parser(name)
        p.add_argument("--lmstudio-home", help="LM Studio's folder (default $LMS_LMSTUDIO_HOME or ~/.lmstudio)")
        p.add_argument("--lms", help="the lms command (default: on PATH, else <LM Studio home>/bin/lms)")
        p.add_argument("--fallback", help="the llama.cpp backend folder for other models (default: the one "
                       "selected in LM Studio, else the newest CUDA 12 llama.cpp)")
        p.add_argument("--strata-dir", help="the Strata folder (default $STRATA_DIR or ../Strata)")
        if name == "install":
            p.add_argument("--config", action="append", default=[],
                           help="a Strata run config (repeatable; default every strata-*.json in the Strata folder)")
            p.add_argument("--python", help="the interpreter the bridge runs with (default: this project's .venv)")
            p.add_argument("--select", action="store_true", help="make Strata the engine LM Studio uses for GGUF")
            p.add_argument("--wait-for-strata", type=int, default=600, metavar="SECONDS",
                           help="how long a load waits for Strata to be ready before it fails (default 600)")
            p.add_argument("--no-manage", action="store_true",
                           help="never start, stop or swap Strata: you start it with the model you want")
            p.add_argument("--no-patch-strata", action="store_true",
                           help="leave Strata's serve/server.py alone (see strata_server_patch.py)")
            p.add_argument("--keep-strata-running", action="store_true",
                           help="leave a Strata the bridge started running when LM Studio unloads the model")
    a = ap.parse_args()
    {"install": install, "uninstall": uninstall, "status": status}[a.cmd](a)
    if a.cmd != "status":
        print(f"{changes} change(s)." if changes else "Nothing to change.")


def build_windows_launcher(output: Path) -> None:
    script = HERE / "windows" / "build-launcher.ps1"
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not script.is_file() or not powershell:
        sys.exit("Windows PowerShell is required to compile the native engine launcher.")
    subprocess.run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                    "-SourcePath", str(HERE / "windows" / "Launcher.cs"), "-OutputPath", str(output)],
                   check=True)
    if not output.is_file() or output.stat().st_size < 4096:
        sys.exit("Windows launcher compilation did not produce a valid executable.")


if __name__ == "__main__":
    main()

"""Small Windows-specific process and netstat helpers for the engine bridge."""
from __future__ import annotations
import ctypes
import os
import signal
import subprocess

def startup_authorized(token: bytes) -> bool:
    """Accept only the one-byte release token sent after launcher job assignment."""
    return token == bytes((1,))


def parse_listener_pid(output: str, port: int) -> int | None:
    """Return the PID listening on a TCP port from netstat -ano output."""
    wanted = int(port)
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0].upper() != "TCP" or fields[-2].upper() != "LISTENING":
            continue
        try:
            local_port = int(fields[1].rsplit(":", 1)[1])
            pid = int(fields[-1])
        except (ValueError, IndexError):
            continue
        if local_port == wanted and pid > 0:
            return pid
    return None

def process_command_line(pid: int) -> str:
    """Inspect a PID through CIM; only the integer PID is interpolated into PowerShell."""
    pid = int(pid)
    if pid <= 0: return ""
    command = ("$p = Get-CimInstance Win32_Process -Filter 'ProcessId = %d' -ErrorAction SilentlyContinue; "
               "if ($p) { [Console]::Out.Write($p.CommandLine) }") % pid
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=6, check=False)
    return result.stdout or ""

def is_strata_process(command_line: str) -> bool:
    """Conservative identity check before terminating a recorded server process."""
    value = str(command_line or "").lower()
    padded = " " + value + " "
    return "strata" in value and (" serve " in padded or "server.py" in value)

def terminate_process_tree(pid: int) -> None:
    """Terminate a bridge-owned process and its children, never a listener found by port alone."""
    pid = int(pid)
    if pid > 0:
        subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True, timeout=15, check=False)


def is_process_running(pid: int) -> bool:
    """Check process liveness without sending a signal that could terminate it on Windows."""
    pid = int(pid)
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    from ctypes import wintypes

    synchronize = 0x00100000
    wait_object_0 = 0x00000000
    wait_timeout = 0x00000102
    invalid_handle_errors = {6, 87, 1168}

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_process.restype = wintypes.HANDLE
    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait_for_single_object.restype = wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    handle = open_process(synchronize, False, pid)
    if not handle:
        # Access denied is treated conservatively as "possibly alive" so callers never kill a
        # process merely because Windows would not grant a query handle.
        return ctypes.get_last_error() not in invalid_handle_errors
    try:
        result = wait_for_single_object(handle, 0)
        if result == wait_object_0:
            return False
        if result == wait_timeout:
            return True
        return True
    finally:
        close_handle(handle)


def same_file_path(left: str, right: str) -> bool:
    """Compare file identity, including NTFS hard links; fall back to canonical path equality."""
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError, TypeError):
        return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


def shutdown_signal_numbers(module=signal) -> tuple[int, ...]:
    """Return only signal constants supported by this Python/OS combination."""
    names = ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK")
    values = []
    for name in names:
        value = getattr(module, name, None)
        if value is not None and value not in values:
            values.append(int(value))
    return tuple(values)

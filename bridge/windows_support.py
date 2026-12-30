"""Small Windows-specific process and netstat helpers for the engine bridge."""
from __future__ import annotations
import subprocess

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

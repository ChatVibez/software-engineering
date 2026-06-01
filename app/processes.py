"""Process manager untuk long-running background processes.

Memungkinkan agent menjalankan dev server, watcher, atau perintah lain yang
tidak segera selesai. Output stdout+stderr di-capture ke ring buffer
sehingga agent (atau UI) bisa membaca log terkini lewat `read_output`.

Kontrak:
    start_process(name, command) -> {id, name, command, started_at}
    list_processes() -> [{...}]
    read_output(pid, lines=100) -> {output, returncode, running}
    stop_process(pid) -> {ok, message}

Setiap proses dijalankan via `subprocess.Popen` dengan cwd=workspace.
Sebuah thread membaca stdout (merged with stderr) dan menyimpan baris ke
deque dengan kapasitas terbatas agar memori terkendali.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from typing import Optional

from . import config

# Maksimal baris log yang disimpan per proses
MAX_LOG_LINES = 2000


class _ManagedProcess:
    def __init__(self, pid: str, name: str, command: str):
        self.id = pid
        self.name = name
        self.command = command
        self.started_at = time.time()
        self.proc: Optional[subprocess.Popen] = None
        self.lines: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self.lock = threading.Lock()
        self.reader_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        # start_new_session=True memastikan kita bisa mematikan seluruh process group
        self.proc = subprocess.Popen(
            self.command,
            shell=True,
            cwd=str(config.WORKSPACE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        self.reader_thread = threading.Thread(
            target=self._read_loop, daemon=True
        )
        self.reader_thread.start()

    def _read_loop(self) -> None:
        assert self.proc is not None
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            with self.lock:
                self.lines.append(line.rstrip("\n"))
        # Setelah pipe ditutup, proses biasanya sudah selesai/akan selesai

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def returncode(self) -> Optional[int]:
        return self.proc.poll() if self.proc else None

    def get_output(self, n: int = 100) -> str:
        with self.lock:
            if n <= 0 or n >= len(self.lines):
                return "\n".join(self.lines)
            return "\n".join(list(self.lines)[-n:])

    def stop(self, timeout: float = 5.0) -> str:
        if not self.proc or self.proc.poll() is not None:
            return "already stopped"
        # Kill seluruh process group agar shell + child mati semua
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self.proc.wait(timeout=timeout)
            return "terminated"
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
            return "killed"


# Registry proses aktif
_PROCESSES: dict[str, _ManagedProcess] = {}
_REG_LOCK = threading.Lock()


def start_process(name: str, command: str) -> dict:
    """Mulai sebuah proses baru di background. Return info proses."""
    pid = uuid.uuid4().hex[:10]
    mp = _ManagedProcess(pid, name, command)
    mp.start()
    with _REG_LOCK:
        _PROCESSES[pid] = mp
    return {
        "id": pid,
        "name": name,
        "command": command,
        "started_at": mp.started_at,
        "running": True,
    }


def list_processes() -> list[dict]:
    out = []
    with _REG_LOCK:
        items = list(_PROCESSES.values())
    for mp in items:
        out.append(
            {
                "id": mp.id,
                "name": mp.name,
                "command": mp.command,
                "started_at": mp.started_at,
                "running": mp.is_running(),
                "returncode": mp.returncode(),
            }
        )
    return out


def get_process(pid: str) -> Optional[_ManagedProcess]:
    with _REG_LOCK:
        return _PROCESSES.get(pid)


def read_output(pid: str, lines: int = 100) -> Optional[dict]:
    mp = get_process(pid)
    if mp is None:
        return None
    return {
        "id": mp.id,
        "name": mp.name,
        "running": mp.is_running(),
        "returncode": mp.returncode(),
        "output": mp.get_output(lines),
    }


def stop_process(pid: str) -> Optional[dict]:
    mp = get_process(pid)
    if mp is None:
        return None
    status = mp.stop()
    return {"id": pid, "status": status, "running": mp.is_running()}


def cleanup_all() -> None:
    """Matikan semua proses (untuk dipanggil saat shutdown server)."""
    with _REG_LOCK:
        items = list(_PROCESSES.values())
    for mp in items:
        try:
            mp.stop()
        except Exception:
            pass

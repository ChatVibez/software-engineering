"""Definisi dan eksekusi tools yang bisa dipanggil agent.

Sprint 4: tools dijalankan sebagai iterator yang menghasilkan event:
  - {"type": "chunk", "content": str}        - output bertahap (mis. run_command)
  - {"type": "result", "text": str, "meta"?} - hasil akhir, mengakhiri stream

Sync tools (yang tidak streaming) cukup yield satu event "result".

Tools sandbox file dibatasi di WORKSPACE_DIR. Tools shell juga di-cwd ke sana.
"""
from __future__ import annotations

import difflib
import html as html_lib
import json
import os
import re
import shlex
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Iterator, Optional

from . import config, processes


class ToolError(Exception):
    """Error yang aman ditampilkan kembali ke model."""


def _safe_path(relative_path: str) -> Path:
    """Pastikan path berada di dalam WORKSPACE_DIR. Cegah path traversal."""
    cleaned = relative_path.lstrip("/")
    target = (config.WORKSPACE_DIR / cleaned).resolve()
    workspace = config.WORKSPACE_DIR.resolve()
    if target != workspace and workspace not in target.parents:
        raise ToolError(
            f"Akses ditolak: '{relative_path}' berada di luar folder workspace."
        )
    return target


def _diff_meta(path: str, before: str, after: str) -> dict:
    diff_lines = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
            n=3,
        )
    )
    truncated = False
    if len(diff_lines) > 800:
        diff_lines = diff_lines[:800] + ["... (diff dipotong)"]
        truncated = True
    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
    return {
        "diff": "\n".join(diff_lines),
        "path": path,
        "added": added,
        "removed": removed,
        "truncated": truncated,
    }


# Pemilik tool perlu bisa membedakan: file ops sync, run_command streaming, dll.
# Konvensi yield:
def _yield_result(text: str, meta: Optional[dict] = None) -> Iterator[dict]:
    yield {"type": "result", "text": text, "meta": meta}


# ===========================================================================
# FILE TOOLS (sync)
# ===========================================================================
def _tool_read_file(path: str) -> Iterator[dict]:
    target = _safe_path(path)
    if not target.exists():
        raise ToolError(f"File tidak ditemukan: {path}")
    if not target.is_file():
        raise ToolError(f"Bukan sebuah file: {path}")
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"File bukan teks (binary): {path}")
    yield from _yield_result(content if content else "(file kosong)")


def _tool_write_file(path: str, content: str) -> Iterator[dict]:
    target = _safe_path(path)
    before = ""
    is_new = not target.exists()
    if not is_new and target.is_file():
        try:
            before = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            before = ""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    lines = content.count("\n") + 1 if content else 0
    msg = (
        f"File baru dibuat: {path} ({len(content)} karakter, {lines} baris)"
        if is_new
        else f"Berhasil menulis {len(content)} karakter ({lines} baris) ke {path}"
    )
    meta = _diff_meta(path, before, content)
    meta["operation"] = "create" if is_new else "overwrite"
    yield from _yield_result(msg, meta)


def _tool_edit_file(path: str, old_str: str, new_str: str) -> Iterator[dict]:
    target = _safe_path(path)
    if not target.exists() or not target.is_file():
        raise ToolError(f"File tidak ditemukan: {path}")
    try:
        original = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"File bukan teks (binary): {path}")
    if old_str == new_str:
        raise ToolError("old_str dan new_str sama; tidak ada yang diubah.")
    occ = original.count(old_str)
    if occ == 0:
        raise ToolError("old_str tidak ditemukan di file.")
    if occ > 1:
        raise ToolError(f"old_str ditemukan {occ} kali; tambahkan konteks agar unik.")
    new_content = original.replace(old_str, new_str, 1)
    target.write_text(new_content, encoding="utf-8")
    delta = len(new_str) - len(old_str)
    sign = "+" if delta >= 0 else ""
    msg = f"Berhasil mengedit {path} ({sign}{delta} karakter)"
    meta = _diff_meta(path, original, new_content)
    meta["operation"] = "edit"
    yield from _yield_result(msg, meta)


def _tool_list_directory(path: str = ".") -> Iterator[dict]:
    target = _safe_path(path)
    if not target.exists():
        raise ToolError(f"Direktori tidak ditemukan: {path}")
    if not target.is_dir():
        raise ToolError(f"Bukan direktori: {path}")
    entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name))
    if not entries:
        yield from _yield_result("(direktori kosong)")
        return
    lines = []
    for entry in entries:
        if entry.is_dir():
            lines.append(f"[dir]  {entry.name}/")
        else:
            size = entry.stat().st_size
            lines.append(f"[file] {entry.name} ({size} bytes)")
    yield from _yield_result("\n".join(lines))


# ===========================================================================
# RUN COMMAND (streaming) — Sprint 4B
# ===========================================================================
def _tool_run_command(command: str) -> Iterator[dict]:
    """Jalankan perintah shell, stream stdout+stderr per-baris secara real-time.

    Perintah dijalankan di workspace dengan timeout COMMAND_TIMEOUT.
    """
    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=str(config.WORKSPACE_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    output_lines: list[str] = []
    deadline = time.monotonic() + config.COMMAND_TIMEOUT
    timed_out = False

    # Reader thread membaca baris ke queue (deque + Event)
    queue: deque[str] = deque()
    done = threading.Event()
    lock = threading.Lock()

    def reader():
        assert proc.stdout is not None
        for line in proc.stdout:
            with lock:
                queue.append(line.rstrip("\n"))
        done.set()

    t = threading.Thread(target=reader, daemon=True)
    t.start()

    while True:
        # Drain antrian dulu
        with lock:
            pending = list(queue)
            queue.clear()
        for line in pending:
            output_lines.append(line)
            yield {"type": "chunk", "content": line + "\n"}
        # Cek selesai atau timeout
        if done.is_set() and not pending:
            break
        if time.monotonic() > deadline:
            timed_out = True
            try:
                os.killpg(os.getpgid(proc.pid), 9)  # SIGKILL
            except (ProcessLookupError, PermissionError):
                pass
            break
        time.sleep(0.05)

    rc = proc.wait()
    summary_parts = []
    if timed_out:
        summary_parts.append(f"[timeout setelah {config.COMMAND_TIMEOUT} detik]")
    summary_parts.append(f"[exit code: {rc}]")
    summary = "\n".join(summary_parts)
    yield {"type": "chunk", "content": summary}
    full = "\n".join(output_lines)
    if full:
        full += "\n"
    full += summary
    yield {"type": "result", "text": full, "meta": None}


# ===========================================================================
# Sprint 4A: GREP_SEARCH
# ===========================================================================
_BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".tar",
                ".gz", ".so", ".dylib", ".dll", ".exe", ".bin", ".pyc", ".class",
                ".db", ".sqlite", ".woff", ".woff2", ".ttf", ".otf"}
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}


def _tool_grep_search(
    pattern: str,
    path: str = ".",
    include: Optional[str] = None,
    case_sensitive: bool = False,
    max_results: int = 100,
) -> Iterator[dict]:
    """Cari regex `pattern` dalam file di dalam workspace.

    `include`: glob sederhana untuk nama file (mis. "*.py"). Default semua file.
    `case_sensitive`: jika False (default) pakai re.IGNORECASE.
    """
    base = _safe_path(path)
    if not base.exists():
        raise ToolError(f"Path tidak ditemukan: {path}")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ToolError(f"Regex tidak valid: {exc}")

    results: list[str] = []
    files_scanned = 0
    workspace = config.WORKSPACE_DIR.resolve()

    def file_filter(name: str) -> bool:
        if include is None:
            return True
        # Wildcard sederhana: hanya dukung * di awal/akhir
        from fnmatch import fnmatch
        return fnmatch(name, include)

    walk_iter = (
        [(base, [], [base.name])] if base.is_file() else os.walk(base)
    )

    for root, dirs, files in walk_iter:
        # Skip dirs noise
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fname in files:
            if not file_filter(fname):
                continue
            fpath = Path(root) / fname if not base.is_file() else base
            ext = fpath.suffix.lower()
            if ext in _BINARY_EXTS:
                continue
            try:
                rel = fpath.resolve().relative_to(workspace)
            except ValueError:
                continue
            try:
                content = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            files_scanned += 1
            for i, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    snippet = line[:300]
                    results.append(f"{rel}:{i}: {snippet}")
                    if len(results) >= max_results:
                        break
            if len(results) >= max_results:
                break
        if len(results) >= max_results:
            break
        if base.is_file():
            break

    if not results:
        yield from _yield_result(f"(tidak ada match untuk '{pattern}' di {files_scanned} file)")
        return
    header = f"Ditemukan {len(results)} match dalam {files_scanned} file:"
    if len(results) >= max_results:
        header += f" (dipotong di {max_results})"
    yield from _yield_result(header + "\n" + "\n".join(results))


# ===========================================================================
# Sprint 4A: WEB_FETCH & WEB_SEARCH
# ===========================================================================
_USER_AGENT = "mini-Kiro/1.0 (compatible; +https://github.com/ChatVibez/software-engineering)"


def _strip_html(html: str) -> str:
    """Strip tag HTML jadi teks polos sederhana."""
    # Hapus script & style
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<style\b[^>]*>.*?</style>", "", html, flags=re.DOTALL | re.IGNORECASE)
    # Tag jadi spasi
    text = re.sub(r"<[^>]+>", " ", html)
    text = html_lib.unescape(text)
    # Rapikan whitespace
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _tool_web_fetch(url: str, max_chars: int = 8000) -> Iterator[dict]:
    """Ambil teks dari sebuah URL HTTP/HTTPS."""
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ToolError("URL harus berawalan http:// atau https://")
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            ctype = resp.headers.get("Content-Type", "")
            data = resp.read(2_000_000)  # max 2MB
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"Gagal fetch: {exc}")
    if "text" not in ctype and "json" not in ctype and "html" not in ctype:
        raise ToolError(f"Content-Type tidak didukung: {ctype}")
    try:
        body = data.decode("utf-8", errors="replace")
    except Exception:
        raise ToolError("Gagal decode response.")
    if "html" in ctype:
        body = _strip_html(body)
    truncated = len(body) > max_chars
    if truncated:
        body = body[:max_chars] + f"\n\n... (dipotong di {max_chars} karakter)"
    header = f"Fetched {url} ({ctype.split(';')[0]}, {len(data)} bytes)"
    yield from _yield_result(header + "\n\n" + body)


def _tool_web_search(query: str, max_results: int = 8) -> Iterator[dict]:
    """Pencarian web sederhana via DuckDuckGo HTML endpoint."""
    if not query.strip():
        raise ToolError("Query tidak boleh kosong.")
    url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"Gagal search: {exc}")
    # Parse hasil: pasangan title + snippet + url
    title_re = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE,
    )
    snippet_re = re.compile(
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE,
    )
    titles = title_re.findall(html)
    snippets = snippet_re.findall(html)
    results = []
    for i, (raw_url, raw_title) in enumerate(titles[:max_results]):
        # DDG bungkus URL di tracking; ekstrak param uddg jika ada
        m = re.search(r"uddg=([^&]+)", raw_url)
        real_url = urllib.parse.unquote(m.group(1)) if m else raw_url
        title = _strip_html(raw_title)
        snip = _strip_html(snippets[i]) if i < len(snippets) else ""
        results.append(f"{i+1}. {title}\n   {real_url}\n   {snip}")
    if not results:
        yield from _yield_result(f"(tidak ada hasil untuk '{query}')")
        return
    yield from _yield_result(
        f"Hasil pencarian untuk '{query}':\n\n" + "\n\n".join(results)
    )


# ===========================================================================
# Sprint 4A: GIT TOOLS
# ===========================================================================
def _git(args: list[str], timeout: int = 15) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(config.WORKSPACE_DIR),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise ToolError("git tidak terinstal di sistem.")
    except subprocess.TimeoutExpired:
        raise ToolError("git melebihi batas waktu.")
    out = res.stdout.rstrip()
    err = res.stderr.rstrip()
    parts = []
    if out:
        parts.append(out)
    if err:
        parts.append(f"[stderr]\n{err}")
    parts.append(f"[exit: {res.returncode}]")
    return "\n".join(parts)


def _tool_git_status() -> Iterator[dict]:
    yield from _yield_result(_git(["status", "--short", "--branch"]))


def _tool_git_diff(path: Optional[str] = None, staged: bool = False) -> Iterator[dict]:
    args = ["diff"]
    if staged:
        args.append("--staged")
    if path:
        # pastikan path aman
        _safe_path(path)
        args.extend(["--", path])
    yield from _yield_result(_git(args))


def _tool_git_log(limit: int = 10) -> Iterator[dict]:
    limit = max(1, min(int(limit), 50))
    yield from _yield_result(
        _git(["log", f"-{limit}", "--oneline", "--decorate"])
    )


# ===========================================================================
# Sprint 4B: PROCESS MANAGEMENT TOOLS
# ===========================================================================
def _tool_start_process(name: str, command: str) -> Iterator[dict]:
    info = processes.start_process(name=name, command=command)
    msg = f"Proses '{name}' dimulai (id: {info['id']}). Pakai read_process_output untuk melihat log."
    yield from _yield_result(msg, meta={"process": info})


def _tool_list_processes() -> Iterator[dict]:
    items = processes.list_processes()
    if not items:
        yield from _yield_result("(tidak ada proses background aktif)")
        return
    lines = ["id          | running | rc   | name | command"]
    for p in items:
        rc = "-" if p["returncode"] is None else str(p["returncode"])
        lines.append(
            f"{p['id']} | {'yes' if p['running'] else 'no '}     | {rc:<4} | {p['name']:<10} | {p['command'][:60]}"
        )
    yield from _yield_result("\n".join(lines))


def _tool_read_process_output(id: str, lines: int = 50) -> Iterator[dict]:
    info = processes.read_output(id, lines=int(lines))
    if info is None:
        raise ToolError(f"Proses tidak ditemukan: {id}")
    state = "RUNNING" if info["running"] else f"EXITED (rc={info['returncode']})"
    body = info["output"] or "(belum ada output)"
    yield from _yield_result(f"[{state}] {info['name']}\n{body}")


def _tool_stop_process(id: str) -> Iterator[dict]:
    res = processes.stop_process(id)
    if res is None:
        raise ToolError(f"Proses tidak ditemukan: {id}")
    yield from _yield_result(f"Proses {id}: {res['status']}")


# ===========================================================================
# Skema OpenAI function-calling
# ===========================================================================
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Baca isi sebuah file teks di dalam workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Path relatif workspace."}
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Tulis/timpa sebuah file teks. Membuat folder induk bila perlu.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": (
            "Ganti potongan teks tertentu di sebuah file. old_str harus muncul tepat "
            "satu kali (sertakan konteks bila perlu)."
        ),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "old_str": {"type": "string"},
            "new_str": {"type": "string"},
        }, "required": ["path", "old_str", "new_str"]},
    }},
    {"type": "function", "function": {
        "name": "list_directory",
        "description": "Daftar isi sebuah direktori di dalam workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Default '.'"},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "run_command",
        "description": "Jalankan perintah shell di workspace dan stream output. Untuk perintah yang harus berjalan terus, pakai start_process.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
        }, "required": ["command"]},
    }},
    {"type": "function", "function": {
        "name": "grep_search",
        "description": "Cari regex pattern di seluruh file workspace. Cepat untuk menelusuri kode.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Regex (Python syntax)."},
            "path": {"type": "string", "description": "Subdir untuk dibatasi. Default '.'"},
            "include": {"type": "string", "description": "Glob nama file, mis. '*.py'."},
            "case_sensitive": {"type": "boolean", "description": "Default false."},
            "max_results": {"type": "integer", "description": "Default 100."},
        }, "required": ["pattern"]},
    }},
    {"type": "function", "function": {
        "name": "web_fetch",
        "description": "Ambil dan ekstrak teks dari sebuah URL HTTP/HTTPS.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"},
            "max_chars": {"type": "integer", "description": "Default 8000."},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "Cari di web (DuckDuckGo). Kembalikan judul, URL, dan snippet.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "description": "Default 8."},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "git_status",
        "description": "Jalankan 'git status -sb' di workspace.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "git_diff",
        "description": "Tampilkan diff. Default unstaged. Bisa dibatasi pada path tertentu.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "staged": {"type": "boolean", "description": "Default false (unstaged)."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "git_log",
        "description": "Tampilkan riwayat commit terakhir.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "Default 10, max 50."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "start_process",
        "description": "Jalankan perintah long-running di background (mis. dev server). Pakai read_process_output untuk melihat log dan stop_process untuk menghentikan.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Label singkat untuk proses, mis. 'dev-server'."},
            "command": {"type": "string"},
        }, "required": ["name", "command"]},
    }},
    {"type": "function", "function": {
        "name": "list_processes",
        "description": "Daftar proses background yang dimulai oleh agent.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "read_process_output",
        "description": "Baca log terakhir dari sebuah proses background.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "lines": {"type": "integer", "description": "Default 50."},
        }, "required": ["id"]},
    }},
    {"type": "function", "function": {
        "name": "stop_process",
        "description": "Hentikan sebuah proses background.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
        }, "required": ["id"]},
    }},
]


# Pemetaan nama tool -> generator function
TOOL_FUNCTIONS = {
    "read_file": _tool_read_file,
    "write_file": _tool_write_file,
    "edit_file": _tool_edit_file,
    "list_directory": _tool_list_directory,
    "run_command": _tool_run_command,
    "grep_search": _tool_grep_search,
    "web_fetch": _tool_web_fetch,
    "web_search": _tool_web_search,
    "git_status": _tool_git_status,
    "git_diff": _tool_git_diff,
    "git_log": _tool_git_log,
    "start_process": _tool_start_process,
    "list_processes": _tool_list_processes,
    "read_process_output": _tool_read_process_output,
    "stop_process": _tool_stop_process,
}

# Tools yang butuh persetujuan saat approval mode aktif
RISKY_TOOLS = {"write_file", "edit_file", "run_command", "start_process", "stop_process"}


def execute_tool(name: str, arguments: dict) -> Iterator[dict]:
    """Jalankan tool dan yield event {chunk|result}. Selalu diakhiri 'result'."""
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        yield {"type": "result", "text": f"Error: tool tidak dikenal '{name}'.", "meta": None}
        return
    try:
        for evt in func(**arguments):
            yield evt
    except ToolError as exc:
        yield {"type": "result", "text": f"Error: {exc}", "meta": None}
    except TypeError as exc:
        yield {"type": "result", "text": f"Error: argumen tidak valid untuk '{name}': {exc}", "meta": None}
    except Exception as exc:  # noqa: BLE001
        yield {"type": "result", "text": f"Error tak terduga di '{name}': {exc}", "meta": None}

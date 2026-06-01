"""Definisi dan eksekusi tools yang bisa dipanggil agent.

Semua operasi file dibatasi (sandboxed) di dalam WORKSPACE_DIR demi keamanan,
sehingga agent tidak bisa membaca/menulis di luar folder kerja.

Tool functions mengembalikan salah satu dari:
- str — hanya teks hasil untuk model
- tuple[str, dict] — teks hasil + metadata untuk UI (mis. diff data)

`execute_tool` selalu mengembalikan tuple (result_str, meta_or_None).
"""
import difflib
import subprocess
from pathlib import Path
from typing import Optional, Tuple, Union

from . import config

ToolReturn = Union[str, Tuple[str, dict]]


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
    """Bangun struktur diff untuk frontend.

    Mengembalikan dict berisi unified diff (string) plus statistik tambahan.
    Maks 800 baris diff dipotong agar payload tidak meledak.
    """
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


# ---------------------------------------------------------------------------
# Implementasi tiap tool
# ---------------------------------------------------------------------------
def read_file(path: str) -> str:
    target = _safe_path(path)
    if not target.exists():
        raise ToolError(f"File tidak ditemukan: {path}")
    if not target.is_file():
        raise ToolError(f"Bukan sebuah file: {path}")
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"File bukan teks (binary): {path}")
    return content if content else "(file kosong)"


def write_file(path: str, content: str) -> Tuple[str, dict]:
    target = _safe_path(path)
    # Tangkap "before" untuk diff. Jika file belum ada, pakai string kosong.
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
    return msg, meta


def edit_file(path: str, old_str: str, new_str: str) -> Tuple[str, dict]:
    """Ganti potongan teks `old_str` dengan `new_str` pada file.

    `old_str` harus muncul tepat satu kali agar pengeditan tidak ambigu.
    """
    target = _safe_path(path)
    if not target.exists() or not target.is_file():
        raise ToolError(f"File tidak ditemukan: {path}")
    try:
        original = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"File bukan teks (binary): {path}")

    if old_str == new_str:
        raise ToolError("old_str dan new_str sama; tidak ada yang diubah.")
    occurrences = original.count(old_str)
    if occurrences == 0:
        raise ToolError(
            "old_str tidak ditemukan di file. Pastikan persis sama (whitespace, baris baru)."
        )
    if occurrences > 1:
        raise ToolError(
            f"old_str ditemukan {occurrences} kali; tambahkan konteks sekitar agar unik."
        )

    new_content = original.replace(old_str, new_str, 1)
    target.write_text(new_content, encoding="utf-8")
    delta = len(new_str) - len(old_str)
    sign = "+" if delta >= 0 else ""
    msg = f"Berhasil mengedit {path} ({sign}{delta} karakter)"
    meta = _diff_meta(path, original, new_content)
    meta["operation"] = "edit"
    return msg, meta


def list_directory(path: str = ".") -> str:
    target = _safe_path(path)
    if not target.exists():
        raise ToolError(f"Direktori tidak ditemukan: {path}")
    if not target.is_dir():
        raise ToolError(f"Bukan direktori: {path}")
    entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name))
    if not entries:
        return "(direktori kosong)"
    lines = []
    for entry in entries:
        if entry.is_dir():
            lines.append(f"[dir]  {entry.name}/")
        else:
            size = entry.stat().st_size
            lines.append(f"[file] {entry.name} ({size} bytes)")
    return "\n".join(lines)


def run_command(command: str) -> str:
    """Jalankan perintah shell di dalam folder workspace."""
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=str(config.WORKSPACE_DIR),
            capture_output=True,
            text=True,
            timeout=config.COMMAND_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(
            f"Perintah melebihi batas waktu {config.COMMAND_TIMEOUT} detik."
        )
    output = []
    if result.stdout:
        output.append(result.stdout.rstrip())
    if result.stderr:
        output.append(f"[stderr]\n{result.stderr.rstrip()}")
    output.append(f"[exit code: {result.returncode}]")
    return "\n".join(output)


# ---------------------------------------------------------------------------
# Skema tool (format OpenAI function-calling) yang dikirim ke model
# ---------------------------------------------------------------------------
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Baca isi sebuah file teks di dalam workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path file relatif terhadap workspace, mis. 'src/main.py'.",
                    }
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Tulis/timpa sebuah file teks di dalam workspace. Membuat folder induk bila perlu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path file relatif terhadap workspace.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Isi lengkap file yang akan ditulis.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Ubah sebagian isi file dengan mengganti potongan teks tertentu. "
                "Lebih efisien daripada write_file untuk perubahan kecil. "
                "old_str harus muncul tepat satu kali di file (sertakan konteks jika perlu)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path file relatif workspace."},
                    "old_str": {"type": "string", "description": "Teks lama yang akan diganti (harus unik)."},
                    "new_str": {"type": "string", "description": "Teks pengganti."},
                },
                "required": ["path", "old_str", "new_str"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "Daftar isi sebuah direktori di dalam workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path direktori relatif terhadap workspace. Default '.' (root workspace).",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Jalankan perintah shell (bash) di dalam folder workspace dan kembalikan output-nya.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Perintah shell yang akan dijalankan, mis. 'python main.py'.",
                    }
                },
                "required": ["command"],
            },
        },
    },
]

# Pemetaan nama tool -> fungsi Python
TOOL_FUNCTIONS = {
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "list_directory": list_directory,
    "run_command": run_command,
}

# Tools yang dianggap "berisiko" — perlu persetujuan saat approval mode aktif
RISKY_TOOLS = {"write_file", "edit_file", "run_command"}


def execute_tool(name: str, arguments: dict) -> Tuple[str, Optional[dict]]:
    """Jalankan tool berdasarkan nama dan argumen.

    Selalu kembalikan tuple (result_string, meta_or_None).
    `result_string` adalah teks yang dikirim ke model;
    `meta` adalah data tambahan untuk UI (mis. diff), tidak dilihat model.
    """
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        return f"Error: tool tidak dikenal '{name}'.", None
    try:
        result = func(**arguments)
    except ToolError as exc:
        return f"Error: {exc}", None
    except TypeError as exc:
        return f"Error: argumen tidak valid untuk '{name}': {exc}", None
    except Exception as exc:  # noqa: BLE001
        return f"Error tak terduga saat menjalankan '{name}': {exc}", None

    if isinstance(result, tuple):
        text, meta = result
        return text, meta
    return result, None

"""Agent loop: inti dari "mini-Kiro".

Persistence: agent menerima session_id dan memuat riwayat dari SQLite.
Setiap pesan baru (user, assistant, tool) disimpan ke DB segera setelah
dihasilkan agar tidak hilang jika klien tiba-tiba terputus.

Pola kerja:
  1. Simpan pesan user, lalu muat seluruh riwayat dari DB.
  2. Kirim ke model + daftar tools, stream teks token-per-token.
  3. Jika model meminta tool, kumpulkan tool_calls, mintai persetujuan
     bila perlu, jalankan, simpan hasil ke DB.
  4. Ulangi sampai model menjawab tanpa meminta tool lagi.

Setiap kejadian penting dikirim sebagai "event" untuk frontend (SSE).
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Generator

from . import config, db, tools
from .do_client import get_client

SYSTEM_PROMPT = """Kamu adalah mini-Kiro, asisten coding AI yang bekerja di dalam sebuah workspace.

Kamu memiliki tools untuk membaca file, menulis file, mengedit sebagian file,
melihat isi direktori, dan menjalankan perintah shell. Semua operasi terbatas
pada folder workspace.

Panduan:
- Saat diminta membuat atau mengubah kode, gunakan tools untuk benar-benar menulis file,
  jangan hanya menampilkan kode di chat.
- Untuk perubahan kecil pada file yang sudah ada, lebih baik pakai edit_file daripada
  menulis ulang seluruh file dengan write_file.
- Periksa hasil pekerjaanmu bila relevan (mis. menjalankan file untuk mengecek error).
- Jelaskan langkah-langkahmu secara singkat dan jelas.
- Jika perintah pengguna ambigu, tanyakan klarifikasi.
- Jawab dalam bahasa yang sama dengan pengguna.
"""

MAX_ITERATIONS = 12
APPROVAL_TIMEOUT_SECONDS = 300


# ---------------------------------------------------------------------------
# State sinkronisasi untuk approval mode
# ---------------------------------------------------------------------------
PENDING_APPROVALS: dict[str, dict] = {}


def submit_approval(request_id: str, decision: str) -> bool:
    """Resolusi approval dari endpoint HTTP. True jika ID dikenal."""
    entry = PENDING_APPROVALS.get(request_id)
    if entry is None:
        return False
    entry["decision"] = decision
    entry["event"].set()
    return True


# ---------------------------------------------------------------------------
# Util
# ---------------------------------------------------------------------------
def _event(event_type: str, **data) -> dict:
    return {"type": event_type, **data}


def _request_approval(name: str, args: dict) -> Generator[dict, None, tuple[str, str]]:
    """Sub-generator: emit event awaiting_approval lalu blokir sampai diputuskan."""
    request_id = uuid.uuid4().hex
    event = threading.Event()
    PENDING_APPROVALS[request_id] = {"event": event, "decision": None}

    yield _event(
        "awaiting_approval",
        request_id=request_id,
        name=name,
        arguments=args,
    )

    finished = event.wait(timeout=APPROVAL_TIMEOUT_SECONDS)
    entry = PENDING_APPROVALS.pop(request_id, {"decision": None})
    if not finished:
        return request_id, "timeout"
    return request_id, entry.get("decision") or "reject"


def run_agent(
    session_id: str,
    model: str | None = None,
    approval_mode: bool = False,
) -> Generator[dict, None, None]:
    """Jalankan agent loop untuk satu giliran percakapan.

    Pesan user diasumsikan sudah disimpan ke DB oleh pemanggil (main.py).
    Agent memuat seluruh riwayat dari DB lalu mulai loop. Setiap pesan baru
    (assistant/tool) disimpan ke DB segera saat dihasilkan.

    Yields event:
      - {type: "text", content}
      - {type: "tool_call", name, arguments}
      - {type: "tool_result", name, result, meta?}
      - {type: "awaiting_approval", request_id, name, arguments}
      - {type: "error", message}
      - {type: "done"}
    """
    history = db.list_messages(session_id)
    convo = [{"role": "system", "content": SYSTEM_PROMPT}] + history

    client = get_client()
    use_model = model or config.DO_MODEL

    for _ in range(MAX_ITERATIONS):
        # --- Panggil model dengan streaming ---
        try:
            stream = client.chat.completions.create(
                model=use_model,
                messages=convo,
                tools=tools.TOOL_SCHEMAS,
                stream=True,
            )
        except Exception as exc:  # noqa: BLE001
            yield _event("error", message=f"Gagal memanggil model: {exc}")
            return

        content_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}

        try:
            for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta

                if getattr(delta, "content", None):
                    content_parts.append(delta.content)
                    yield _event("text", content=delta.content)

                if getattr(delta, "tool_calls", None):
                    for tc in delta.tool_calls:
                        idx = tc.index
                        slot = tool_calls_acc.setdefault(
                            idx,
                            {"id": "", "name": "", "arguments": ""},
                        )
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
        except Exception as exc:  # noqa: BLE001
            yield _event("error", message=f"Error saat streaming: {exc}")
            return

        assistant_text = "".join(content_parts)

        # --- Tidak ada tool yang diminta: simpan & selesai ---
        if not tool_calls_acc:
            db.add_message(session_id, {"role": "assistant", "content": assistant_text})
            yield _event("done")
            return

        # --- Ada tool calls: simpan pesan assistant lengkap ---
        ordered_calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]
        assistant_msg = {
            "role": "assistant",
            "content": assistant_text or None,
            "tool_calls": [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": call["arguments"] or "{}",
                    },
                }
                for call in ordered_calls
            ],
        }
        convo.append(assistant_msg)
        db.add_message(session_id, assistant_msg)

        # --- Jalankan tiap tool ---
        for call in ordered_calls:
            name = call["name"]
            raw_args = call["arguments"] or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}

            yield _event("tool_call", name=name, arguments=args)

            # Approval mode: minta izin untuk tool berisiko
            if approval_mode and name in tools.RISKY_TOOLS:
                _, decision = (yield from _request_approval(name, args))
                if decision != "approve":
                    reason = "ditolak oleh pengguna" if decision == "reject" else "timeout"
                    result_text = f"Aksi {reason}: model tidak akan menjalankan {name}."
                    yield _event("tool_result", name=name, result=result_text)
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": result_text,
                    }
                    convo.append(tool_msg)
                    db.add_message(session_id, tool_msg)
                    continue

            # Eksekusi tool
            result_text, meta = tools.execute_tool(name, args)
            evt = {"name": name, "result": result_text}
            if meta is not None:
                evt["meta"] = meta
            yield _event("tool_result", **evt)

            tool_msg = {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result_text,
            }
            convo.append(tool_msg)
            db.add_message(session_id, tool_msg)
        # Lanjut iterasi: model membaca hasil tool dan menentukan langkah berikut

    yield _event(
        "error",
        message=f"Mencapai batas {MAX_ITERATIONS} langkah tanpa penyelesaian.",
    )

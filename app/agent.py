"""Agent loop: inti dari "mini-Kiro".

Pola kerjanya (seperti Kiro):
  1. Kirim percakapan + daftar tools ke model.
  2. Stream teks jawaban token-per-token.
  3. Jika model meminta pemanggilan tool, kumpulkan tool_calls dari stream,
     mintai persetujuan jika tool berisiko & approval mode aktif,
     jalankan tool-nya, masukkan hasilnya ke percakapan.
  4. Ulangi sampai model menjawab tanpa meminta tool lagi.

Setiap kejadian penting dikirim keluar sebagai "event" agar bisa
ditampilkan secara real-time di frontend (via Server-Sent Events).
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Generator

from . import config, tools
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
# Dipakai bersama oleh agent loop dan endpoint /api/approve di main.py.
# Tiap entri berbentuk: {"event": threading.Event, "decision": "approve"|"reject"|None}
PENDING_APPROVALS: dict[str, dict] = {}


def submit_approval(request_id: str, decision: str) -> bool:
    """Resolusi approval dari endpoint HTTP. Mengembalikan True jika ID dikenal."""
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


def run_agent(
    messages: list[dict],
    model: str | None = None,
    approval_mode: bool = False,
) -> Generator[dict, None, list[dict]]:
    """Jalankan agent loop.

    Args:
        messages: riwayat percakapan (tanpa system prompt; akan ditambahkan di sini).
        model: nama model untuk override default config.
        approval_mode: jika True, tools berisiko (write/edit/run) butuh persetujuan.

    Yields:
        dict event:
          - {type: "text", content}
          - {type: "tool_call", name, arguments}
          - {type: "tool_result", name, result}
          - {type: "awaiting_approval", request_id, name, arguments}
          - {type: "tool_rejected", name}
          - {type: "error", message}
          - {type: "done"}

    Returns:
        Daftar pesan baru yang dihasilkan untuk disimpan ke sesi.
    """
    client = get_client()
    use_model = model or config.DO_MODEL
    convo = [{"role": "system", "content": SYSTEM_PROMPT}] + messages
    new_messages: list[dict] = []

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
            return new_messages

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
            return new_messages

        assistant_text = "".join(content_parts)

        # --- Tidak ada tool yang diminta: selesai ---
        if not tool_calls_acc:
            new_messages.append({"role": "assistant", "content": assistant_text})
            yield _event("done")
            return new_messages

        # --- Ada tool calls: catat pesan assistant lalu jalankan tiap tool ---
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
        new_messages.append(assistant_msg)

        for call in ordered_calls:
            name = call["name"]
            raw_args = call["arguments"] or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}

            yield _event("tool_call", name=name, arguments=args)

            # --- Approval mode: minta izin untuk tool berisiko ---
            if approval_mode and name in tools.RISKY_TOOLS:
                request_id, decision = (yield from _request_approval(name, args))
                if decision != "approve":
                    reason = "ditolak oleh pengguna" if decision == "reject" else "timeout"
                    result = f"Aksi {reason}: model tidak akan menjalankan {name}."
                    yield _event("tool_result", name=name, result=result)
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": result,
                    }
                    convo.append(tool_msg)
                    new_messages.append(tool_msg)
                    continue

            # --- Eksekusi tool ---
            result = tools.execute_tool(name, args)
            yield _event("tool_result", name=name, result=result)
            tool_msg = {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result,
            }
            convo.append(tool_msg)
            new_messages.append(tool_msg)
        # Lanjut iterasi: model membaca hasil tool dan menentukan langkah berikut

    yield _event(
        "error",
        message=f"Mencapai batas {MAX_ITERATIONS} langkah tanpa penyelesaian.",
    )
    return new_messages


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

"""Agent loop: inti dari "mini-Kiro".

Sprint 4:
- execute_tool sekarang generator: emit chunk events real-time (mis. run_command)
  yang di-forward ke frontend sebagai "tool_output_chunk".
- System prompt bisa dikustom per-sesi (kolom DB sessions.system_prompt).
- stream_options={"include_usage": true} agar API mengirim token usage di akhir;
  jika model tidak mendukung, kita tidak gagal (tetap berjalan tanpa angka).
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Generator, Optional

from . import config, db, tools
from .do_client import get_client

DEFAULT_SYSTEM_PROMPT = """Kamu adalah mini-Kiro, asisten coding AI yang bekerja di dalam sebuah workspace.

Kamu memiliki tools untuk:
- File: read_file, write_file, edit_file, list_directory, grep_search.
- Shell: run_command (selesai cepat, output di-stream).
- Background processes: start_process, list_processes, read_process_output,
  stop_process. Pakai untuk hal yang berjalan terus seperti dev server.
- Web: web_search, web_fetch.
- Git: git_status, git_diff, git_log.

Semua operasi dibatasi pada folder workspace. Panduan:
- Saat membuat/mengubah kode, gunakan tools untuk benar-benar menulis file.
- Untuk perubahan kecil pada file yang sudah ada, pakai edit_file (lebih efisien).
- Periksa hasil pekerjaanmu (mis. jalankan file, tampilkan hasil grep).
- Jelaskan langkahmu singkat dan jelas.
- Jika perintah pengguna ambigu, tanyakan klarifikasi.
- Jawab dalam bahasa yang sama dengan pengguna.
"""

MAX_ITERATIONS = 12
APPROVAL_TIMEOUT_SECONDS = 300


# ---------------------------------------------------------------------------
# Approval state shared dengan endpoint /api/approve
# ---------------------------------------------------------------------------
PENDING_APPROVALS: dict[str, dict] = {}


def submit_approval(request_id: str, decision: str) -> bool:
    entry = PENDING_APPROVALS.get(request_id)
    if entry is None:
        return False
    entry["decision"] = decision
    entry["event"].set()
    return True


def get_default_system_prompt() -> str:
    return DEFAULT_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Util
# ---------------------------------------------------------------------------
def _event(event_type: str, **data) -> dict:
    return {"type": event_type, **data}


def _request_approval(name: str, args: dict) -> Generator[dict, None, tuple[str, str]]:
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


def _resolve_system_prompt(session_id: str) -> str:
    """Pakai system_prompt khusus sesi jika ada; fallback ke default."""
    s = db.get_session(session_id)
    if s and s.get("system_prompt"):
        return s["system_prompt"]
    return DEFAULT_SYSTEM_PROMPT


def run_agent(
    session_id: str,
    model: Optional[str] = None,
    approval_mode: bool = False,
) -> Generator[dict, None, None]:
    """Jalankan agent loop untuk satu giliran percakapan.

    Pesan user diasumsikan sudah disimpan oleh pemanggil. Agent memuat
    seluruh riwayat dari DB, mulai loop, dan menyimpan setiap pesan baru
    (assistant/tool) saat dihasilkan.

    Yields event:
      - {type: "text", content}
      - {type: "tool_call", name, arguments}
      - {type: "tool_output_chunk", content}     (real-time output, mis. run_command)
      - {type: "tool_result", name, result, meta?}
      - {type: "awaiting_approval", request_id, name, arguments}
      - {type: "usage", prompt_tokens, completion_tokens, total_tokens}
      - {type: "error", message}
      - {type: "done"}
    """
    history = db.list_messages(session_id)
    system_prompt = _resolve_system_prompt(session_id)
    convo = [{"role": "system", "content": system_prompt}] + history

    client = get_client()
    use_model = model or config.DO_MODEL

    # Akumulasi token usage lintas iterasi (agent loop bisa multi-call)
    cum = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    for _ in range(MAX_ITERATIONS):
        try:
            stream = client.chat.completions.create(
                model=use_model,
                messages=convo,
                tools=tools.TOOL_SCHEMAS,
                stream=True,
                stream_options={"include_usage": True},
            )
        except TypeError:
            # SDK lama / model tidak mendukung stream_options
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
        except Exception as exc:  # noqa: BLE001
            yield _event("error", message=f"Gagal memanggil model: {exc}")
            return

        content_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}

        try:
            for chunk in stream:
                # Token usage (chunk terakhir di stream OpenAI v2)
                if getattr(chunk, "usage", None) is not None:
                    u = chunk.usage
                    cum["prompt_tokens"] += getattr(u, "prompt_tokens", 0) or 0
                    cum["completion_tokens"] += getattr(u, "completion_tokens", 0) or 0
                    cum["total_tokens"] += getattr(u, "total_tokens", 0) or 0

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
                            idx, {"id": "", "name": "", "arguments": ""}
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

        # Tidak ada tool call: simpan, kirim usage (jika ada), selesai
        if not tool_calls_acc:
            db.add_message(session_id, {"role": "assistant", "content": assistant_text})
            if cum["total_tokens"] > 0:
                yield _event("usage", **cum)
            yield _event("done")
            return

        # Simpan pesan assistant lengkap (dengan tool_calls)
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

        # Jalankan setiap tool yang diminta
        for call in ordered_calls:
            name = call["name"]
            raw_args = call["arguments"] or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}

            yield _event("tool_call", name=name, arguments=args)

            # Approval mode untuk tools berisiko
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

            # Eksekusi tool — sekarang generator yang yield chunks + final result
            result_text = ""
            meta: Optional[dict] = None
            try:
                for evt in tools.execute_tool(name, args):
                    if evt["type"] == "chunk":
                        yield _event(
                            "tool_output_chunk",
                            name=name,
                            content=evt["content"],
                        )
                    elif evt["type"] == "result":
                        result_text = evt["text"]
                        meta = evt.get("meta")
            except Exception as exc:  # noqa: BLE001
                result_text = f"Error tak terduga di '{name}': {exc}"

            tool_result_evt = {"name": name, "result": result_text}
            if meta is not None:
                tool_result_evt["meta"] = meta
            yield _event("tool_result", **tool_result_evt)

            tool_msg = {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result_text,
            }
            convo.append(tool_msg)
            db.add_message(session_id, tool_msg)
        # Lanjut iterasi: model membaca hasil tool

    # Kirim usage yang sudah terakumulasi sebelum error
    if cum["total_tokens"] > 0:
        yield _event("usage", **cum)
    yield _event(
        "error",
        message=f"Mencapai batas {MAX_ITERATIONS} langkah tanpa penyelesaian.",
    )

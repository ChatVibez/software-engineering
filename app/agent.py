"""Agent loop: inti dari "mini-Kiro".

Pola kerjanya (seperti Kiro):
  1. Kirim percakapan + daftar tools ke model.
  2. Stream teks jawaban token-per-token.
  3. Jika model meminta pemanggilan tool, kumpulkan tool_calls dari stream,
     jalankan tool-nya, masukkan hasilnya ke percakapan.
  4. Ulangi sampai model menjawab tanpa meminta tool lagi.

Setiap kejadian penting dikirim keluar sebagai "event" agar bisa
ditampilkan secara real-time di frontend (via Server-Sent Events).
"""
import json
from typing import Generator

from . import config, tools
from .do_client import get_client

SYSTEM_PROMPT = """Kamu adalah mini-Kiro, asisten coding AI yang bekerja di dalam sebuah workspace.

Kamu memiliki tools untuk membaca file, menulis file, melihat isi direktori, dan
menjalankan perintah shell. Semua operasi terbatas pada folder workspace.

Panduan:
- Saat diminta membuat atau mengubah kode, gunakan tools untuk benar-benar menulis file,
  jangan hanya menampilkan kode di chat.
- Periksa hasil pekerjaanmu bila relevan (mis. menjalankan file untuk mengecek error).
- Jelaskan langkah-langkahmu secara singkat dan jelas.
- Jika perintah pengguna ambigu, tanyakan klarifikasi.
- Jawab dalam bahasa yang sama dengan pengguna.
"""

MAX_ITERATIONS = 10


def _event(event_type: str, **data) -> dict:
    """Bentuk struktur event standar."""
    return {"type": event_type, **data}


def run_agent(messages: list[dict]) -> Generator[dict, None, list[dict]]:
    """Jalankan agent loop.

    Args:
        messages: riwayat percakapan (tanpa system prompt; akan ditambahkan di sini).

    Yields:
        dict event: {type: "text"|"tool_call"|"tool_result"|"error"|"done", ...}

    Returns:
        Daftar pesan baru yang dihasilkan (assistant + tool) untuk disimpan ke sesi.
    """
    client = get_client()
    # Bangun percakapan lengkap dengan system prompt di depan
    convo = [{"role": "system", "content": SYSTEM_PROMPT}] + messages
    new_messages: list[dict] = []

    for _ in range(MAX_ITERATIONS):
        # --- Panggil model dengan streaming ---
        try:
            stream = client.chat.completions.create(
                model=config.DO_MODEL,
                messages=convo,
                tools=tools.TOOL_SCHEMAS,
                stream=True,
            )
        except Exception as exc:  # noqa: BLE001
            yield _event("error", message=f"Gagal memanggil model: {exc}")
            return new_messages

        content_parts: list[str] = []
        # Akumulasi tool_calls berdasarkan index karena datang sebagai potongan
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = None

        try:
            for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta

                if choice.finish_reason:
                    finish_reason = choice.finish_reason

                # Token teks biasa
                if getattr(delta, "content", None):
                    content_parts.append(delta.content)
                    yield _event("text", content=delta.content)

                # Potongan pemanggilan tool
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

            result = tools.execute_tool(name, args)

            yield _event("tool_result", name=name, result=result)

            tool_msg = {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result,
            }
            convo.append(tool_msg)
            new_messages.append(tool_msg)
        # Lanjut ke iterasi berikutnya agar model membaca hasil tool

    # Jika mencapai batas iterasi
    yield _event(
        "error",
        message=f"Mencapai batas {MAX_ITERATIONS} langkah tanpa penyelesaian.",
    )
    return new_messages

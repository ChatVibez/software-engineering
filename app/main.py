"""Aplikasi web FastAPI untuk mini-Kiro."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional

from . import agent, config

app = FastAPI(title="mini-Kiro", description="AI coding agent web app (DigitalOcean)")

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Penyimpanan sesi sederhana di memori: {session_id: [messages]}
SESSIONS: dict[str, list[dict]] = {}


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str


@app.get("/api/health")
def health():
    """Status konfigurasi untuk ditampilkan di UI."""
    return {
        "configured": config.is_configured(),
        "model": config.DO_MODEL,
        "workspace": str(config.WORKSPACE_DIR),
    }


@app.post("/api/chat")
def chat(req: ChatRequest):
    """Terima pesan pengguna, jalankan agent, dan stream event sebagai SSE."""
    session_id = req.session_id or str(uuid.uuid4())
    history = SESSIONS.setdefault(session_id, [])
    history.append({"role": "user", "content": req.message})

    def event_stream():
        # Kirim session_id lebih dulu agar frontend bisa menyimpannya
        yield _sse({"type": "session", "session_id": session_id})

        if not config.is_configured():
            yield _sse(
                {
                    "type": "error",
                    "message": "MODEL_ACCESS_KEY belum diatur. Salin .env.example ke .env lalu isi API key.",
                }
            )
            yield _sse({"type": "done"})
            return

        generator = agent.run_agent(history)
        try:
            while True:
                event = next(generator)
                yield _sse(event)
        except StopIteration as stop:
            # Nilai return generator = pesan-pesan baru untuk disimpan
            new_messages = stop.value or []
            history.extend(new_messages)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/reset")
def reset(req: ChatRequest):
    """Hapus riwayat percakapan sebuah sesi."""
    if req.session_id and req.session_id in SESSIONS:
        SESSIONS[req.session_id] = []
    return {"ok": True}


def _sse(data: dict) -> str:
    """Format sebuah event menjadi baris Server-Sent Events."""
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


# Sajikan aset statis (css, js)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

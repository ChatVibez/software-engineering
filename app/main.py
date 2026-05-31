"""Aplikasi web FastAPI untuk mini-Kiro."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, config

app = FastAPI(title="mini-Kiro", description="AI coding agent web app (DigitalOcean)")

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Penyimpanan sesi sederhana di memori: {session_id: [messages]}
SESSIONS: dict[str, list[dict]] = {}

# Daftar model fallback (jika endpoint /v1/models tidak tersedia / belum dikonfigurasi).
# Kamu bisa menambah/mengubah daftar ini sesuai katalog model di DigitalOcean.
DEFAULT_MODEL_LIST = [
    "openai-gpt-4o",
    "openai-gpt-4o-mini",
    "openai-gpt-4.1",
    "openai-gpt-4.1-mini",
    "anthropic-claude-3.5-sonnet",
    "anthropic-claude-3.5-haiku",
    "llama3.3-70b-instruct",
    "deepseek-r1-distill-llama-70b",
]


# ---------------------------------------------------------------------------
# Skema request
# ---------------------------------------------------------------------------
class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    model: Optional[str] = None
    approval_mode: bool = False


class ResetRequest(BaseModel):
    session_id: Optional[str] = None


class ApprovalRequest(BaseModel):
    request_id: str
    decision: str  # "approve" atau "reject"


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    """Status konfigurasi untuk ditampilkan di UI."""
    return {
        "configured": config.is_configured(),
        "model": config.DO_MODEL,
        "workspace": str(config.WORKSPACE_DIR),
    }


@app.get("/api/models")
def list_models():
    """Daftar model yang tersedia.

    Coba ambil dari endpoint /v1/models DigitalOcean (OpenAI-compatible),
    fallback ke daftar default jika gagal atau belum dikonfigurasi.
    """
    default = config.DO_MODEL
    if not config.is_configured():
        return {"default": default, "models": DEFAULT_MODEL_LIST}

    try:
        from .do_client import get_client
        result = get_client().models.list()
        ids = sorted({m.id for m in result.data}) if result.data else []
        if ids:
            return {"default": default, "models": ids}
    except Exception:
        # Diam-diam jatuh kembali ke daftar default
        pass
    return {"default": default, "models": DEFAULT_MODEL_LIST}


@app.post("/api/chat")
def chat(req: ChatRequest):
    """Terima pesan pengguna, jalankan agent, dan stream event sebagai SSE."""
    session_id = req.session_id or str(uuid.uuid4())
    history = SESSIONS.setdefault(session_id, [])
    history.append({"role": "user", "content": req.message})

    model = req.model
    approval_mode = req.approval_mode

    def event_stream():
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

        generator = agent.run_agent(
            history,
            model=model,
            approval_mode=approval_mode,
        )
        try:
            while True:
                event = next(generator)
                yield _sse(event)
        except StopIteration as stop:
            new_messages = stop.value or []
            history.extend(new_messages)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/approve")
def approve(req: ApprovalRequest):
    """Resolusi permintaan approval dari UI.

    `decision` harus salah satu dari "approve" atau "reject".
    """
    if req.decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision harus 'approve' atau 'reject'")
    ok = agent.submit_approval(req.request_id, req.decision)
    if not ok:
        raise HTTPException(
            status_code=404,
            detail="request_id tidak ditemukan atau sudah diputuskan/timeout",
        )
    return {"ok": True}


@app.post("/api/reset")
def reset(req: ResetRequest):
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

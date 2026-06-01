"""Aplikasi web FastAPI untuk mini-Kiro."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, config, db, tools
from .processes import cleanup_all as _cleanup_processes, list_processes as _list_processes

app = FastAPI(title="mini-Kiro", description="AI coding agent web app (DigitalOcean)")

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Daftar model fallback (jika endpoint /v1/models tidak tersedia)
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
    session_id: str
    message: str
    model: Optional[str] = None
    approval_mode: bool = False


class CreateSessionRequest(BaseModel):
    title: Optional[str] = None


class RenameSessionRequest(BaseModel):
    title: str


class ApprovalRequest(BaseModel):
    request_id: str
    decision: str  # "approve" atau "reject"


# ---------------------------------------------------------------------------
# Util: auto-title
# ---------------------------------------------------------------------------
def _auto_title(text: str, max_len: int = 50) -> str:
    """Buat judul singkat dari pesan pertama pengguna."""
    first_line = text.strip().splitlines()[0] if text.strip() else "Chat baru"
    if len(first_line) > max_len:
        first_line = first_line[: max_len - 1].rstrip() + "…"
    return first_line or "Chat baru"


# ---------------------------------------------------------------------------
# Status & model endpoints
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {
        "configured": config.is_configured(),
        "model": config.DO_MODEL,
        "workspace": str(config.WORKSPACE_DIR),
    }


@app.get("/api/models")
def list_models():
    """Daftar model yang tersedia."""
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
        pass
    return {"default": default, "models": DEFAULT_MODEL_LIST}


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------
@app.get("/api/sessions")
def list_sessions():
    return {"sessions": db.list_sessions()}


@app.post("/api/sessions")
def create_session(req: CreateSessionRequest):
    title = (req.title or "").strip() or "Chat baru"
    return db.create_session(title)


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str):
    s = db.get_session(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    return s


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str):
    if not db.delete_session(session_id):
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    return {"ok": True}


@app.patch("/api/sessions/{session_id}")
def rename_session(session_id: str, req: RenameSessionRequest):
    title = req.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title tidak boleh kosong")
    if not db.rename_session(session_id, title):
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    return {"ok": True, "title": title}


@app.get("/api/sessions/{session_id}/messages")
def get_session_messages(session_id: str):
    """Riwayat pesan untuk dirender ulang di UI saat user pindah sesi."""
    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    return {"messages": db.list_messages(session_id)}


# ---------------------------------------------------------------------------
# System prompt per-session
# ---------------------------------------------------------------------------
class SystemPromptRequest(BaseModel):
    prompt: Optional[str] = None  # None / "" -> reset ke default


@app.get("/api/sessions/{session_id}/system_prompt")
def get_session_system_prompt(session_id: str):
    s = db.get_session(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    return {
        "session_id": session_id,
        "custom_prompt": s.get("system_prompt"),
        "default_prompt": agent.get_default_system_prompt(),
        "is_custom": bool(s.get("system_prompt")),
    }


@app.put("/api/sessions/{session_id}/system_prompt")
def set_session_system_prompt(session_id: str, req: SystemPromptRequest):
    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")
    # Empty string atau None -> reset ke default
    prompt = (req.prompt or "").strip() or None
    db.set_system_prompt(session_id, prompt)
    return {"ok": True, "is_custom": prompt is not None}


# ---------------------------------------------------------------------------
# Chat (SSE)
# ---------------------------------------------------------------------------
@app.post("/api/chat")
def chat(req: ChatRequest):
    """Terima pesan pengguna, jalankan agent, stream event sebagai SSE."""
    session = db.get_session(req.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesi tidak ditemukan")

    # Auto-title: jika sesi masih kosong (belum ada pesan), pakai pesan pertama
    if db.message_count(req.session_id) == 0:
        new_title = _auto_title(req.message)
        db.rename_session(req.session_id, new_title)

    # Simpan pesan user lebih dulu agar tidak hilang walau API key belum diatur
    db.add_message(req.session_id, {"role": "user", "content": req.message})

    def event_stream():
        if not config.is_configured():
            yield _sse(
                {
                    "type": "error",
                    "message": "MODEL_ACCESS_KEY belum diatur. Salin .env.example ke .env lalu isi API key.",
                }
            )
            yield _sse({"type": "done"})
            return

        for evt in agent.run_agent(
            session_id=req.session_id,
            model=req.model,
            approval_mode=req.approval_mode,
        ):
            yield _sse(evt)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/approve")
def approve(req: ApprovalRequest):
    """Resolusi permintaan approval dari UI."""
    if req.decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision harus 'approve' atau 'reject'")
    ok = agent.submit_approval(req.request_id, req.decision)
    if not ok:
        raise HTTPException(
            status_code=404,
            detail="request_id tidak ditemukan atau sudah diputuskan/timeout",
        )
    return {"ok": True}


# ---------------------------------------------------------------------------
# File browser (read-only) — terbatas pada folder workspace
# ---------------------------------------------------------------------------
@app.get("/api/files")
def list_files(path: str = Query(default=".")):
    """Daftar isi sebuah direktori dalam workspace, untuk file browser di UI."""
    try:
        target = tools._safe_path(path)
    except tools.ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not target.exists():
        raise HTTPException(status_code=404, detail="Direktori tidak ditemukan")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Path bukan direktori")

    workspace = config.WORKSPACE_DIR.resolve()
    entries = []
    for entry in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        rel = entry.resolve().relative_to(workspace)
        is_dir = entry.is_dir()
        item = {
            "name": entry.name,
            "path": str(rel).replace("\\", "/"),
            "is_dir": is_dir,
        }
        if not is_dir:
            try:
                item["size"] = entry.stat().st_size
            except OSError:
                item["size"] = 0
        entries.append(item)
    rel_path = str(target.resolve().relative_to(workspace)).replace("\\", "/")
    if rel_path == ".":
        rel_path = ""
    return {"path": rel_path, "entries": entries}


@app.get("/api/files/content")
def read_file_content(path: str = Query(...)):
    """Baca isi sebuah file (teks) dari workspace untuk preview di UI."""
    try:
        target = tools._safe_path(path)
    except tools.ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File tidak ditemukan")

    # Batas ukuran untuk preview UI
    max_bytes = 200_000
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="File bukan teks (binary)")

    return {
        "path": path,
        "content": content,
        "truncated": truncated,
        "size": target.stat().st_size,
    }


# ---------------------------------------------------------------------------
# Background processes (read-only listing untuk UI)
# ---------------------------------------------------------------------------
@app.get("/api/processes")
def list_bg_processes():
    return {"processes": _list_processes()}


@app.on_event("shutdown")
def _shutdown():
    _cleanup_processes()


# ---------------------------------------------------------------------------
# Static & root
# ---------------------------------------------------------------------------
def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

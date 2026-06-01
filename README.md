# mini-Kiro

Versi mini dari [Kiro](https://kiro.dev): aplikasi web AI coding agent yang
ditenagai oleh **DigitalOcean Serverless Inference API**.

Agent dapat **membaca file, menulis file, mengedit file, melihat isi direktori,
dan menjalankan perintah shell** — semua dibatasi (sandboxed) di dalam folder
`workspace/`.

## Fitur

### Agent
- 🧠 **Agent loop** dengan tool calling (format OpenAI-compatible).
- ⚡ **Streaming** jawaban token demi token via Server-Sent Events.
- 🔧 **5 tools**: `read_file`, `write_file`, `edit_file`, `list_directory`, `run_command`.
- 🛡️ **Mode aman**: minta persetujuan sebelum tool berisiko (write/edit/run).
- 🛑 **Tombol Stop**: hentikan agent yang sedang berjalan kapan saja.
- 🔀 **Pilih model dari UI**: dropdown daftar model DigitalOcean.
- 🔒 **Sandbox**: semua operasi file dibatasi di dalam `workspace/`.

### UI
- 💬 **Multi-sesi** dengan sidebar — buat, ganti, ganti nama, hapus percakapan.
- 💾 **Persistence SQLite** — sesi & pesan tidak hilang saat server restart.
- 🏷️ **Auto-title** — sesi baru otomatis diberi judul dari pesan pertama.
- 📁 **File browser** — telusuri & buka file di workspace dari sidebar (preview di modal).
- 🔍 **Diff viewer** — lihat perubahan file (`+`/`−` berwarna) tiap kali agent menulis/mengedit.
- 🎨 **Markdown lengkap** + syntax highlighting (highlight.js, tema atom-one-dark).

## Arsitektur

```
                     ┌──────────────┐
   Browser  ◄──SSE──►│   FastAPI    │◄──HTTPS──► DigitalOcean
  (sidebar+chat)     │  Agent Loop  │           inference.do-ai.run
                     └──────┬───────┘
                            │  tools
                     ┌──────▼───────┐  ┌──────────────┐
                     │  workspace/  │  │ data/        │
                     └──────────────┘  │ minikiro.db  │
                                       └──────────────┘
```

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env          # isi MODEL_ACCESS_KEY
uvicorn app.main:app --reload
```

Buka `http://127.0.0.1:8000` di browser.

Dapatkan API key dari **DigitalOcean Console → GenAI / Inference → Model Access Keys**.

## Konfigurasi `.env`

| Variable | Default | Deskripsi |
|----------|---------|-----------|
| `MODEL_ACCESS_KEY` | (wajib) | API key DigitalOcean inference |
| `DO_BASE_URL` | `https://inference.do-ai.run/v1` | Endpoint inference |
| `DO_MODEL` | `openai-gpt-4o` | Nama model default. Pilih yang mendukung tool calling. |
| `WORKSPACE_DIR` | `workspace` | Folder kerja agent |
| `COMMAND_TIMEOUT` | `30` | Batas waktu eksekusi perintah shell (detik) |

> Daftar model lengkap di
> [Available Foundation Models](https://docs.digitalocean.com/products/inference-hub/details/foundation-models/).

## Struktur

```
software-engineering/
├── app/
│   ├── config.py        # Konfigurasi env
│   ├── db.py            # SQLite: sesi & pesan
│   ├── tools.py         # 5 tools + skema OpenAI + sandbox + diff generator
│   ├── do_client.py     # Klien OpenAI -> DigitalOcean
│   ├── agent.py         # Agent loop streaming + tool calling + approval
│   ├── main.py          # FastAPI endpoints
│   └── static/          # Frontend (HTML, CSS, JS)
├── workspace/           # Tempat agent menulis file (gitignored)
├── data/                # SQLite database (gitignored)
├── requirements.txt
└── .env.example
```

## Contoh perintah

- "Buat file `hello.py` yang mencetak 'Halo dunia' lalu jalankan."
- "Tampilkan isi folder workspace."
- "Buat skrip Python untuk menghitung 100 bilangan prima pertama."
- "Edit `hello.py` agar mencetak 'Halo Indonesia' (pakai edit_file)."

Setiap kali agent menulis/mengedit file, kamu akan melihat **diff berwarna**
di kartu hasil tool — hijau untuk baris baru, merah untuk yang dihapus.

## Mode aman (approval)

Saat toggle **Mode aman** aktif (default), setiap pemanggilan
`write_file`, `edit_file`, atau `run_command` akan menampilkan kartu
permintaan persetujuan. Klik **Izinkan** untuk lanjut atau **Tolak**;
agent akan menerima feedback dan bisa memilih pendekatan lain.

## API endpoints

| Method | Path | Keterangan |
|--------|------|------------|
| GET | `/api/health` | Status konfigurasi |
| GET | `/api/models` | Daftar model (DigitalOcean atau fallback) |
| GET | `/api/sessions` | Daftar semua sesi |
| POST | `/api/sessions` | Buat sesi baru `{title?}` |
| GET | `/api/sessions/{id}` | Detail sesi |
| PATCH | `/api/sessions/{id}` | Ganti judul `{title}` |
| DELETE | `/api/sessions/{id}` | Hapus sesi (cascade ke pesan) |
| GET | `/api/sessions/{id}/messages` | Riwayat pesan |
| POST | `/api/chat` | Stream SSE: `{session_id, message, model?, approval_mode?}` |
| POST | `/api/approve` | Resolusi approval: `{request_id, decision}` |
| GET | `/api/files?path=` | List direktori (workspace) |
| GET | `/api/files/content?path=` | Baca file teks (workspace) |

## Catatan keamanan

- Tools dibatasi pada folder `workspace/` (path traversal diblokir).
- File browser & content reader memakai pembatasan path yang sama.
- Perintah shell tetap dijalankan di mesin host — gunakan dengan hati-hati,
  hanya berikan API key dan jalankan di lingkungan tepercaya.

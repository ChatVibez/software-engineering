# mini-Kiro

Versi mini dari [Kiro](https://kiro.dev): aplikasi web AI coding agent yang
ditenagai oleh **DigitalOcean Serverless Inference API**.

Agent dapat **membaca file, menulis file, mengedit sebagian file, melihat
direktori, dan menjalankan perintah shell** — semua dibatasi (sandboxed)
di dalam folder `workspace/`. Percakapan tersimpan di SQLite agar tidak
hilang saat server restart.

## Fitur

- 🧠 **Agent loop** dengan tool calling (format OpenAI-compatible).
- ⚡ **Streaming** jawaban token demi token via Server-Sent Events.
- 📊 **Token counter** real-time di topbar (prompt + completion + total).
- 🎨 **Markdown lengkap** + syntax highlighting (highlight.js).
- 🔧 **15 tools**:
  - File: `read_file`, `write_file`, `edit_file`, `list_directory`, `grep_search`
  - Shell: `run_command` (output di-stream live)
  - Background: `start_process`, `list_processes`, `read_process_output`, `stop_process`
  - Web: `web_search`, `web_fetch`
  - Git: `git_status`, `git_diff`, `git_log`
- 🛡️ **Mode aman**: minta persetujuan sebelum tool berisiko (write/edit/run/start/stop process).
- 🛑 **Tombol Stop**: hentikan agent kapan saja.
- 🔀 **Pilih model dari UI**: dropdown daftar model DigitalOcean.
- ⚙️ **System prompt editor**: kustomisasi prompt per-sesi.
- 🔒 **Sandbox**: semua operasi file dibatasi di dalam `workspace/`.
- 💾 **Persistence SQLite**: percakapan tersimpan & bertahan saat restart.
- 📑 **Sidebar multi-sesi**: daftar percakapan + tombol "Chat baru", rename & delete.
- 📁 **File browser**: jelajahi & preview file workspace dari UI.
- 🎯 **Diff viewer**: setiap `write_file`/`edit_file` menampilkan unified diff berwarna.
- 🏷️ **Auto-title**: judul sesi diambil otomatis dari pesan pertama.

## Arsitektur

```
                     ┌──────────────┐
   Browser  ◄──SSE──►│   FastAPI    │◄──HTTPS──► DigitalOcean
  (chat UI)          │  Agent Loop  │           inference.do-ai.run
                     └──┬────────┬──┘
                tools   │        │   persistence
                  ┌─────▼──┐   ┌─▼────────────┐
                  │workspace│  │ SQLite (data/)│
                  └────────┘   └───────────────┘
```

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Konfigurasi API key
```bash
cp .env.example .env
# Edit .env dan isi MODEL_ACCESS_KEY dengan key dari DigitalOcean
```

Dapatkan API key dari **DigitalOcean Console → GenAI / Inference → Model Access Keys**.

### 3. Jalankan
```bash
uvicorn app.main:app --reload
```

Buka `http://127.0.0.1:8000` di browser.

## Konfigurasi `.env`

| Variable | Default | Deskripsi |
|----------|---------|-----------|
| `MODEL_ACCESS_KEY` | (wajib) | API key DigitalOcean inference |
| `DO_BASE_URL` | `https://inference.do-ai.run/v1` | Endpoint inference |
| `DO_MODEL` | `openai-gpt-4o` | Nama model default. Pilih yang mendukung tool calling. |
| `WORKSPACE_DIR` | `workspace` | Folder kerja agent (relatif terhadap root proyek) |
| `COMMAND_TIMEOUT` | `30` | Batas waktu eksekusi perintah shell (detik) |

> Daftar model tersedia: lihat [Available Foundation Models](https://docs.digitalocean.com/products/inference-hub/details/foundation-models/).

## Struktur

```
software-engineering/
├── app/
│   ├── config.py        # Variabel environment & path workspace
│   ├── db.py            # Persistence SQLite (sessions + messages + system_prompt)
│   ├── tools.py         # 15 tools (iterator) + skema OpenAI + sandbox + diff
│   ├── processes.py     # Manager untuk long-running background processes
│   ├── do_client.py     # Klien OpenAI yang mengarah ke DigitalOcean
│   ├── agent.py         # Agent loop streaming + tool calling + approval + usage
│   ├── main.py          # FastAPI endpoints
│   └── static/          # Frontend (HTML, CSS, JS)
├── data/                # SQLite DB (auto-created, gitignored)
├── workspace/           # Tempat agent menulis file
├── requirements.txt
└── .env.example
```

## API endpoints

| Method | Path | Keterangan |
|--------|------|------------|
| GET | `/api/health` | Status konfigurasi & nama model default |
| GET | `/api/models` | Daftar model (DigitalOcean atau fallback) |
| GET | `/api/sessions` | Daftar semua sesi |
| POST | `/api/sessions` | Buat sesi baru `{title?}` |
| GET | `/api/sessions/{id}` | Detail sesi |
| PATCH | `/api/sessions/{id}` | Rename `{title}` |
| DELETE | `/api/sessions/{id}` | Hapus sesi (cascade pesan) |
| GET | `/api/sessions/{id}/messages` | Riwayat pesan (untuk re-render UI) |
| GET | `/api/sessions/{id}/system_prompt` | Custom + default prompt sesi |
| PUT | `/api/sessions/{id}/system_prompt` | Set/reset custom prompt: `{prompt: string\|null}` |
| POST | `/api/chat` | Stream SSE: `{session_id, message, model?, approval_mode?}` |
| POST | `/api/approve` | Resolusi approval: `{request_id, decision}` |
| GET | `/api/processes` | Daftar background processes aktif |
| GET | `/api/files?path=` | Daftar isi direktori workspace |
| GET | `/api/files/content?path=` | Baca isi sebuah file (preview, max 200KB) |

## Mode aman & approval

Saat toggle **Mode aman** aktif (default), setiap kali agent ingin memanggil
`write_file`, `edit_file`, atau `run_command`, UI menampilkan kartu permintaan
persetujuan. Klik **Izinkan** atau **Tolak** — model akan menerima feedback
keputusanmu.

## Contoh perintah

- "Buat file `hello.py` yang mencetak 'Halo dunia' lalu jalankan."
- "Tampilkan isi folder workspace."
- "Buat skrip Python untuk menghitung 100 bilangan prima pertama."
- "Edit `hello.py` agar mencetak 'Halo Indonesia' (pakai edit_file)."
- "Cari semua TODO di kode (pakai grep_search)."
- "Cari di web tentang FastAPI dependency injection lalu rangkum."
- "Jalankan server Python http.server di background, lalu cek log-nya."
- "Tampilkan git log 5 commit terakhir."

## Catatan keamanan

- Tools dibatasi pada folder `workspace/` (path traversal diblokir di tingkat
  filesystem dan API endpoints).
- Perintah shell tetap dijalankan di mesin host — gunakan dengan hati-hati,
  hanya berikan API key dan jalankan di lingkungan tepercaya.
- Database SQLite menyimpan riwayat percakapan termasuk tool outputs;
  jangan commit folder `data/` (sudah di `.gitignore`).

# mini-Kiro

Versi mini dari [Kiro](https://kiro.dev): aplikasi web AI coding agent yang
ditenagai oleh **DigitalOcean Serverless Inference API**.

Agent dapat **membaca file, menulis file, melihat isi direktori, dan menjalankan
perintah shell** — semua dibatasi (sandboxed) di dalam folder `workspace/`.

## Fitur

- 🧠 **Agent loop** dengan tool calling (format OpenAI-compatible).
- ⚡ **Streaming** jawaban token demi token via Server-Sent Events.
- 🔧 4 tools: `read_file`, `write_file`, `list_directory`, `run_command`.
- 🛡️ **Sandbox**: semua operasi file dibatasi di dalam `workspace/`.
- 🎨 UI chat ala Kiro: tampilan tool yang dipanggil + bisa diperluas.

## Arsitektur

```
                     ┌──────────────┐
   Browser  ◄──SSE──►│   FastAPI    │◄──HTTPS──► DigitalOcean
  (chat UI)          │  Agent Loop  │           inference.do-ai.run
                     └──────┬───────┘
                            │  tools
                     ┌──────▼───────┐
                     │  workspace/  │
                     └──────────────┘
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
| `DO_MODEL` | `openai-gpt-4o` | Nama model. Pilih model yang mendukung tool calling. |
| `WORKSPACE_DIR` | `workspace` | Folder kerja agent (relatif terhadap root proyek) |
| `COMMAND_TIMEOUT` | `30` | Batas waktu eksekusi perintah shell (detik) |

> Untuk daftar model yang tersedia, lihat dokumentasi
> [Available Foundation Models](https://docs.digitalocean.com/products/inference-hub/details/foundation-models/).

## Struktur

```
software-engineering/
├── app/
│   ├── config.py        # Variabel environment & path workspace
│   ├── tools.py         # 4 tools + skema OpenAI + sandbox
│   ├── do_client.py     # Klien OpenAI yang mengarah ke DigitalOcean
│   ├── agent.py         # Agent loop streaming + tool calling
│   ├── main.py          # FastAPI: /api/health, /api/chat, /api/reset
│   └── static/          # Frontend (HTML, CSS, JS)
├── workspace/           # Tempat agent menulis file
├── requirements.txt
└── .env.example
```

## Contoh perintah

- "Buat file `hello.py` yang mencetak 'Halo dunia' lalu jalankan."
- "Tampilkan isi folder workspace."
- "Buat skrip Python untuk menghitung 100 bilangan prima pertama."

## Catatan keamanan

- Tools dibatasi pada folder `workspace/` (path traversal diblokir).
- Perintah shell tetap dijalankan di mesin host — gunakan dengan hati-hati,
  hanya berikan API key dan jalankan di lingkungan tepercaya.

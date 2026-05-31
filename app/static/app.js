// mini-Kiro frontend: chat UI + Server-Sent Events streaming

const chatEl = document.getElementById("chat");
const inputEl = document.getElementById("input");
const sendBtn = document.getElementById("send");
const resetBtn = document.getElementById("reset");
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const welcomeEl = document.getElementById("welcome");

let sessionId = localStorage.getItem("mk_session") || null;
let busy = false;

// ---------- Util ----------
function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Render markdown sederhana: blok kode ```, inline code `, dan baris baru.
function renderMarkdown(text) {
  let html = escapeHtml(text);
  // blok kode ```lang\n...\n```
  html = html.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    return `<pre><code>${code.replace(/\n$/, "")}</code></pre>`;
  });
  // inline `code`
  html = html.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  // bold **text**
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return html;
}

function scrollDown() {
  chatEl.scrollTop = chatEl.scrollHeight;
}

function clearWelcome() {
  if (welcomeEl) welcomeEl.remove();
}

// ---------- Pembuat elemen pesan ----------
function addMessage(role) {
  clearWelcome();
  const msg = document.createElement("div");
  msg.className = `msg ${role}`;
  const avatar = role === "user" ? "Kamu" : "K";
  const name = role === "user" ? "Kamu" : "mini-Kiro";
  msg.innerHTML = `
    <div class="avatar">${avatar === "Kamu" ? "U" : "K"}</div>
    <div class="bubble">
      <div class="role-name">${name}</div>
    </div>`;
  chatEl.appendChild(msg);
  scrollDown();
  return msg.querySelector(".bubble");
}

function addTextBlock(bubble) {
  const div = document.createElement("div");
  div.className = "content cursor-blink";
  bubble.appendChild(div);
  return div;
}

function addToolCard(bubble, name, args) {
  const card = document.createElement("div");
  card.className = "tool";
  const argStr = JSON.stringify(args);
  card.innerHTML = `
    <div class="tool-head">
      <span class="tool-icon">⚙</span>
      <span class="tool-name">${escapeHtml(name)}</span>
      <span class="tool-args">${escapeHtml(argStr.length > 80 ? argStr.slice(0, 80) + "…" : argStr)}</span>
    </div>
    <div class="tool-body hidden"></div>`;
  bubble.appendChild(card);
  card.querySelector(".tool-head").addEventListener("click", () => {
    card.querySelector(".tool-body").classList.toggle("hidden");
  });
  scrollDown();
  return card;
}

// ---------- Kirim pesan ----------
async function sendMessage(text) {
  if (!text.trim() || busy) return;
  busy = true;
  sendBtn.disabled = true;

  // Pesan pengguna
  const userBubble = addMessage("user");
  const userContent = addTextBlock(userBubble);
  userContent.classList.remove("cursor-blink");
  userContent.textContent = text;

  inputEl.value = "";
  inputEl.style.height = "auto";

  // Bubble assistant
  const bubble = addMessage("assistant");
  let textBlock = null; // blok teks aktif saat ini
  let accumulated = "";

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message: text }),
    });

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // Pisah per event SSE (dipisah baris kosong)
      const parts = buffer.split("\n\n");
      buffer = parts.pop(); // sisa yang belum lengkap

      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        const json = line.slice(5).trim();
        if (!json) continue;
        let evt;
        try { evt = JSON.parse(json); } catch { continue; }
        handleEvent(evt);
      }
    }
  } catch (err) {
    const errBlock = addTextBlock(bubble);
    errBlock.classList.remove("cursor-blink");
    errBlock.style.color = "var(--red)";
    errBlock.textContent = "Koneksi gagal: " + err.message;
  }

  function handleEvent(evt) {
    switch (evt.type) {
      case "session":
        sessionId = evt.session_id;
        localStorage.setItem("mk_session", sessionId);
        break;

      case "text":
        if (!textBlock) {
          textBlock = addTextBlock(bubble);
          accumulated = "";
        }
        accumulated += evt.content;
        textBlock.innerHTML = renderMarkdown(accumulated);
        scrollDown();
        break;

      case "tool_call": {
        // Selesaikan blok teks sebelum tool
        if (textBlock) {
          textBlock.classList.remove("cursor-blink");
          textBlock = null;
        }
        const card = addToolCard(bubble, evt.name, evt.arguments);
        bubble._lastTool = card;
        break;
      }

      case "tool_result": {
        const card = bubble._lastTool;
        if (card) {
          card.classList.add("done");
          card.querySelector(".tool-icon").textContent = "✓";
          const body = card.querySelector(".tool-body");
          body.textContent = evt.result;
        }
        break;
      }

      case "error": {
        if (textBlock) { textBlock.classList.remove("cursor-blink"); textBlock = null; }
        const errBlock = addTextBlock(bubble);
        errBlock.classList.remove("cursor-blink");
        errBlock.style.color = "var(--red)";
        errBlock.textContent = "⚠ " + evt.message;
        break;
      }

      case "done":
        if (textBlock) textBlock.classList.remove("cursor-blink");
        break;
    }
  }

  busy = false;
  sendBtn.disabled = false;
  inputEl.focus();
}

// ---------- Event listeners ----------
sendBtn.addEventListener("click", () => sendMessage(inputEl.value));

inputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessage(inputEl.value);
  }
});

// Auto-resize textarea
inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 160) + "px";
});

// Tombol contoh
document.querySelectorAll(".example").forEach((btn) => {
  btn.addEventListener("click", () => sendMessage(btn.textContent));
});

// Reset
resetBtn.addEventListener("click", async () => {
  if (sessionId) {
    await fetch("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message: "" }),
    });
  }
  chatEl.innerHTML = "";
  location.reload();
});

// ---------- Cek status konfigurasi ----------
async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (data.configured) {
      statusDot.className = "dot ok";
      statusText.textContent = data.model;
    } else {
      statusDot.className = "dot bad";
      statusText.textContent = "API key belum diatur";
    }
  } catch {
    statusDot.className = "dot bad";
    statusText.textContent = "server tidak terhubung";
  }
}
checkHealth();

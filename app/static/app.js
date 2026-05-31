// mini-Kiro frontend: chat UI + Server-Sent Events streaming + approval flow

const chatEl = document.getElementById("chat");
const inputEl = document.getElementById("input");
const sendBtn = document.getElementById("send");
const stopBtn = document.getElementById("stop");
const resetBtn = document.getElementById("reset");
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const welcomeEl = document.getElementById("welcome");
const modelSelect = document.getElementById("model-select");
const approvalToggle = document.getElementById("approval-toggle");

let sessionId = localStorage.getItem("mk_session") || null;
let busy = false;
let currentController = null;

// ---------- Markdown setup ----------
marked.setOptions({
  breaks: true,
  gfm: true,
  highlight: (code, lang) => {
    if (lang && hljs.getLanguage(lang)) {
      try { return hljs.highlight(code, { language: lang }).value; }
      catch { /* fallthrough */ }
    }
    try { return hljs.highlightAuto(code).value; }
    catch { return code; }
  },
});

function renderMarkdown(text) {
  return marked.parse(text || "");
}

function highlightCodeBlocks(root) {
  root.querySelectorAll("pre code:not(.hljs)").forEach((block) => {
    try { hljs.highlightElement(block); } catch { /* ignore */ }
  });
}

// ---------- Util ----------
function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function scrollDown() { chatEl.scrollTop = chatEl.scrollHeight; }
function clearWelcome() { if (welcomeEl) welcomeEl.remove(); }

// ---------- Pembuat elemen pesan ----------
function addMessage(role) {
  clearWelcome();
  const msg = document.createElement("div");
  msg.className = `msg ${role}`;
  const name = role === "user" ? "Kamu" : "mini-Kiro";
  msg.innerHTML = `
    <div class="avatar">${role === "user" ? "U" : "K"}</div>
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

function addApprovalCard(bubble, requestId, name, args) {
  const card = document.createElement("div");
  card.className = "approval";
  card.dataset.requestId = requestId;
  card.innerHTML = `
    <div class="approval-head">
      <span>⚠ Persetujuan dibutuhkan</span>
      <span>—</span>
      <span class="approval-tool">${escapeHtml(name)}</span>
    </div>
    <div class="approval-args"></div>
    <div class="approval-actions">
      <button class="btn-approve">Izinkan</button>
      <button class="btn-reject">Tolak</button>
    </div>`;
  card.querySelector(".approval-args").textContent = JSON.stringify(args, null, 2);
  bubble.appendChild(card);

  card.querySelector(".btn-approve").addEventListener("click", () => decide(card, "approve"));
  card.querySelector(".btn-reject").addEventListener("click", () => decide(card, "reject"));
  scrollDown();
  return card;
}

async function decide(card, decision) {
  const requestId = card.dataset.requestId;
  card.classList.add("resolved");
  const status = document.createElement("div");
  status.className = "approval-status";
  status.textContent = decision === "approve" ? "Diizinkan, menjalankan…" : "Ditolak.";
  card.appendChild(status);
  try {
    await fetch("/api/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: requestId, decision }),
    });
  } catch (e) {
    status.textContent = "Gagal mengirim keputusan: " + e.message;
  }
}

// ---------- Kirim pesan ----------
async function sendMessage(text) {
  if (!text.trim() || busy) return;
  busy = true;
  sendBtn.disabled = true;
  stopBtn.classList.remove("hidden");

  // Pesan pengguna
  const userBubble = addMessage("user");
  const userContent = addTextBlock(userBubble);
  userContent.classList.remove("cursor-blink");
  userContent.textContent = text;
  inputEl.value = "";
  inputEl.style.height = "auto";

  // Bubble assistant
  const bubble = addMessage("assistant");
  let textBlock = null;
  let accumulated = "";

  currentController = new AbortController();
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sessionId,
        message: text,
        model: modelSelect.value || null,
        approval_mode: approvalToggle.checked,
      }),
      signal: currentController.signal,
    });

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const parts = buffer.split("\n\n");
      buffer = parts.pop();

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
    if (err.name === "AbortError") {
      const stopMsg = addTextBlock(bubble);
      stopMsg.classList.remove("cursor-blink");
      stopMsg.style.color = "var(--text-dim)";
      stopMsg.textContent = "⏹ Dihentikan oleh pengguna.";
    } else {
      const errBlock = addTextBlock(bubble);
      errBlock.classList.remove("cursor-blink");
      errBlock.style.color = "var(--red)";
      errBlock.textContent = "Koneksi gagal: " + err.message;
    }
  } finally {
    if (textBlock) textBlock.classList.remove("cursor-blink");
    busy = false;
    sendBtn.disabled = false;
    stopBtn.classList.add("hidden");
    currentController = null;
    inputEl.focus();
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
        if (textBlock) {
          textBlock.classList.remove("cursor-blink");
          textBlock.innerHTML = renderMarkdown(accumulated);
          highlightCodeBlocks(textBlock);
          textBlock = null;
        }
        const card = addToolCard(bubble, evt.name, evt.arguments);
        bubble._lastTool = card;
        break;
      }

      case "awaiting_approval": {
        if (textBlock) {
          textBlock.classList.remove("cursor-blink");
          highlightCodeBlocks(textBlock);
          textBlock = null;
        }
        addApprovalCard(bubble, evt.request_id, evt.name, evt.arguments);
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
        // Kalau ada approval card belum resolved untuk tool ini, tandai
        const pending = bubble.querySelector(".approval:not(.resolved)");
        if (pending) {
          pending.classList.add("resolved");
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
        if (textBlock) {
          textBlock.classList.remove("cursor-blink");
          textBlock.innerHTML = renderMarkdown(accumulated);
          highlightCodeBlocks(textBlock);
        }
        break;
    }
  }
}

// ---------- Event listeners ----------
sendBtn.addEventListener("click", () => sendMessage(inputEl.value));
stopBtn.addEventListener("click", () => {
  if (currentController) currentController.abort();
});

inputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessage(inputEl.value);
  }
});

inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 160) + "px";
});

document.querySelectorAll(".example").forEach((btn) => {
  btn.addEventListener("click", () => sendMessage(btn.textContent));
});

resetBtn.addEventListener("click", async () => {
  if (sessionId) {
    await fetch("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId }),
    });
  }
  chatEl.innerHTML = "";
  location.reload();
});

// Simpan preferensi toggle approval & model
approvalToggle.checked = localStorage.getItem("mk_approval") !== "false";
approvalToggle.addEventListener("change", () => {
  localStorage.setItem("mk_approval", approvalToggle.checked);
});
modelSelect.addEventListener("change", () => {
  localStorage.setItem("mk_model", modelSelect.value);
});

// ---------- Cek status & isi dropdown model ----------
async function loadModels() {
  try {
    const res = await fetch("/api/models");
    const data = await res.json();
    const saved = localStorage.getItem("mk_model");
    const initial = saved && data.models.includes(saved) ? saved : data.default;
    modelSelect.innerHTML = "";
    for (const m of data.models) {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m;
      if (m === initial) opt.selected = true;
      modelSelect.appendChild(opt);
    }
  } catch {
    modelSelect.innerHTML = '<option value="">(gagal memuat)</option>';
  }
}

async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (data.configured) {
      statusDot.className = "dot ok";
      statusText.textContent = "siap";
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
loadModels();

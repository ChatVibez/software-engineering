// mini-Kiro frontend: sidebar (sessions + files) + chat + SSE + approval + diff

// ---------- Element refs ----------
const chatEl = document.getElementById("chat");
const inputEl = document.getElementById("input");
const sendBtn = document.getElementById("send");
const stopBtn = document.getElementById("stop");
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const modelSelect = document.getElementById("model-select");
const approvalToggle = document.getElementById("approval-toggle");
const sessionListEl = document.getElementById("session-list");
const newChatBtn = document.getElementById("new-chat");
const sidebarEl = document.getElementById("sidebar");
const sidebarToggleBtn = document.getElementById("sidebar-toggle");
const sessionTitleEl = document.getElementById("session-title");
const fileListEl = document.getElementById("file-list");
const fileBreadcrumbEl = document.getElementById("file-breadcrumb");
const refreshFilesBtn = document.getElementById("refresh-files");
const fileModal = document.getElementById("file-modal");
const fileModalTitle = document.getElementById("file-modal-title");
const fileModalBody = document.getElementById("file-modal-body");
const fileModalClose = document.getElementById("file-modal-close");

// Sprint 4 elements
const settingsBtn = document.getElementById("settings-btn");
const promptModal = document.getElementById("prompt-modal");
const promptModalClose = document.getElementById("prompt-modal-close");
const promptTextarea = document.getElementById("prompt-textarea");
const promptDefaultText = document.getElementById("prompt-default-text");
const promptResetBtn = document.getElementById("prompt-reset");
const promptSaveBtn = document.getElementById("prompt-save");
const usageBadge = document.getElementById("usage");
const usageText = document.getElementById("usage-text");

// ---------- State ----------
let currentSessionId = localStorage.getItem("mk_session") || null;
let currentFilePath = "";
let busy = false;
let currentController = null;

// ---------- Markdown setup ----------
marked.setOptions({
  breaks: true,
  gfm: true,
  highlight: (code, lang) => {
    if (lang && hljs.getLanguage(lang)) {
      try { return hljs.highlight(code, { language: lang }).value; }
      catch {}
    }
    try { return hljs.highlightAuto(code).value; }
    catch { return code; }
  },
});
function renderMarkdown(text) { return marked.parse(text || ""); }
function highlightCodeBlocks(root) {
  root.querySelectorAll("pre code:not(.hljs)").forEach((b) => {
    try { hljs.highlightElement(b); } catch {}
  });
}

// ---------- Util ----------
function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function scrollChatDown() { chatEl.scrollTop = chatEl.scrollHeight; }

// =============================================================
// SESSIONS
// =============================================================
async function loadSessions() {
  try {
    const r = await fetch("/api/sessions");
    const data = await r.json();
    renderSessionList(data.sessions);
  } catch {
    sessionListEl.innerHTML = '<div class="session-list-empty">gagal memuat</div>';
  }
}

function renderSessionList(sessions) {
  if (!sessions || sessions.length === 0) {
    sessionListEl.innerHTML = '<div class="session-list-empty">Belum ada percakapan.<br>Klik + untuk mulai.</div>';
    return;
  }
  sessionListEl.innerHTML = "";
  for (const s of sessions) {
    const item = document.createElement("div");
    item.className = "session-item" + (s.id === currentSessionId ? " active" : "");
    item.dataset.id = s.id;
    item.innerHTML = `
      <span class="session-item-title">${escapeHtml(s.title)}</span>
      <div class="session-actions">
        <button class="btn-rename" title="Rename">✎</button>
        <button class="btn-del" title="Hapus">🗑</button>
      </div>`;
    item.addEventListener("click", (e) => {
      if (e.target.closest(".session-actions")) return;
      switchToSession(s.id);
    });
    item.querySelector(".btn-rename").addEventListener("click", (e) => {
      e.stopPropagation();
      renameSession(s);
    });
    item.querySelector(".btn-del").addEventListener("click", (e) => {
      e.stopPropagation();
      deleteSession(s);
    });
    sessionListEl.appendChild(item);
  }
}

async function createNewSession() {
  const r = await fetch("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const s = await r.json();
  currentSessionId = s.id;
  localStorage.setItem("mk_session", s.id);
  await loadSessions();
  await loadMessagesForCurrent();
  inputEl.focus();
}

async function switchToSession(id) {
  currentSessionId = id;
  localStorage.setItem("mk_session", id);
  await loadSessions();
  await loadMessagesForCurrent();
}

async function renameSession(s) {
  const newTitle = prompt("Nama baru:", s.title);
  if (!newTitle || newTitle.trim() === s.title) return;
  await fetch(`/api/sessions/${s.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: newTitle.trim() }),
  });
  await loadSessions();
  if (s.id === currentSessionId) sessionTitleEl.textContent = newTitle.trim();
}

async function deleteSession(s) {
  if (!confirm(`Hapus percakapan "${s.title}"?`)) return;
  await fetch(`/api/sessions/${s.id}`, { method: "DELETE" });
  if (s.id === currentSessionId) {
    currentSessionId = null;
    localStorage.removeItem("mk_session");
    chatEl.innerHTML = "";
    sessionTitleEl.textContent = "mini-Kiro";
  }
  await loadSessions();
}

// =============================================================
// LOAD MESSAGES (re-render history when switching sessions)
// =============================================================
async function loadMessagesForCurrent() {
  chatEl.innerHTML = "";
  if (!currentSessionId) {
    showWelcome();
    sessionTitleEl.textContent = "mini-Kiro";
    return;
  }
  try {
    const [sessionR, msgsR] = await Promise.all([
      fetch(`/api/sessions/${currentSessionId}`),
      fetch(`/api/sessions/${currentSessionId}/messages`),
    ]);
    if (!sessionR.ok) {
      // sesi sudah dihapus di server
      currentSessionId = null;
      localStorage.removeItem("mk_session");
      showWelcome();
      sessionTitleEl.textContent = "mini-Kiro";
      return;
    }
    const session = await sessionR.json();
    sessionTitleEl.textContent = session.title;
    const { messages } = await msgsR.json();
    if (!messages || messages.length === 0) {
      showWelcome();
      return;
    }
    renderHistoricalMessages(messages);
  } catch (e) {
    console.error(e);
    showWelcome();
  }
}

function showWelcome() {
  chatEl.innerHTML = `
    <div class="welcome">
      <h2>Selamat datang di mini-Kiro 👋</h2>
      <p>Asisten coding yang bisa membaca, menulis file, dan menjalankan perintah di workspace.</p>
      <div class="examples">
        <button class="example">Buat file hello.py yang mencetak "Halo dunia"</button>
        <button class="example">Tampilkan isi folder workspace</button>
        <button class="example">Buat skrip Python untuk menghitung bilangan prima lalu jalankan</button>
      </div>
    </div>`;
  chatEl.querySelectorAll(".example").forEach((btn) => {
    btn.addEventListener("click", () => sendMessage(btn.textContent));
  });
}

function renderHistoricalMessages(messages) {
  // Pasangkan tool_calls dengan tool results agar bisa di-render sebagai kartu
  const toolResultById = {};
  for (const m of messages) {
    if (m.role === "tool" && m.tool_call_id) toolResultById[m.tool_call_id] = m.content;
  }

  let activeBubble = null;
  for (const m of messages) {
    if (m.role === "user") {
      const b = addMessage("user");
      const c = addTextBlock(b);
      c.classList.remove("cursor-blink");
      c.textContent = m.content || "";
      activeBubble = null;
    } else if (m.role === "assistant") {
      const b = addMessage("assistant");
      activeBubble = b;
      if (m.content) {
        const c = addTextBlock(b);
        c.classList.remove("cursor-blink");
        c.innerHTML = renderMarkdown(m.content);
        highlightCodeBlocks(c);
      }
      if (m.tool_calls) {
        for (const tc of m.tool_calls) {
          let args = {};
          try { args = JSON.parse(tc.function.arguments || "{}"); } catch {}
          const card = addToolCard(b, tc.function.name, args);
          card.classList.add("done");
          card.querySelector(".tool-icon").textContent = "✓";
          const result = toolResultById[tc.id];
          if (result !== undefined) {
            card.querySelector(".tool-body").textContent = result;
          }
        }
      }
    }
    // role=tool sudah di-pair di atas, skip
  }
}

// =============================================================
// MESSAGE BUILDERS
// =============================================================
function clearWelcome() {
  const w = chatEl.querySelector(".welcome");
  if (w) w.remove();
}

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
  scrollChatDown();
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
    const diff = card.querySelector(".tool-diff");
    if (diff) diff.classList.toggle("hidden");
  });
  scrollChatDown();
  return card;
}

function addDiffToCard(card, meta) {
  if (!meta || !meta.diff) return;
  const wrap = document.createElement("div");
  wrap.className = "tool-diff";
  const stat = document.createElement("div");
  stat.className = "diff-stat";
  const op = meta.operation === "create" ? "Dibuat" : meta.operation === "edit" ? "Diedit" : "Ditimpa";
  stat.innerHTML = `
    <span><strong>${op}</strong></span>
    <span class="added">+${meta.added}</span>
    <span class="removed">−${meta.removed}</span>
    <span class="filepath">${escapeHtml(meta.path)}${meta.truncated ? " (truncated)" : ""}</span>`;
  wrap.appendChild(stat);

  for (const line of meta.diff.split("\n")) {
    const div = document.createElement("div");
    div.className = "diff-line";
    if (line.startsWith("+++") || line.startsWith("---")) {
      div.classList.add("meta");
    } else if (line.startsWith("@@")) {
      div.classList.add("hunk");
    } else if (line.startsWith("+")) {
      div.classList.add("add");
    } else if (line.startsWith("-")) {
      div.classList.add("del");
    } else {
      div.classList.add("ctx");
    }
    div.textContent = line || " ";
    wrap.appendChild(div);
  }
  // Sembunyikan jika tool body sedang hidden
  if (card.querySelector(".tool-body").classList.contains("hidden")) {
    wrap.classList.add("hidden");
  }
  card.appendChild(wrap);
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
  scrollChatDown();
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

// =============================================================
// SEND MESSAGE
// =============================================================
async function sendMessage(text) {
  if (!text.trim() || busy) return;

  // Pastikan ada session aktif
  if (!currentSessionId) {
    await createNewSession();
  }

  busy = true;
  sendBtn.disabled = true;
  stopBtn.classList.remove("hidden");

  const userBubble = addMessage("user");
  const userContent = addTextBlock(userBubble);
  userContent.classList.remove("cursor-blink");
  userContent.textContent = text;
  inputEl.value = "";
  inputEl.style.height = "auto";

  const bubble = addMessage("assistant");
  let textBlock = null;
  let accumulated = "";

  currentController = new AbortController();
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: currentSessionId,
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
    // Refresh sidebar (judul mungkin di-auto-set, daftar berubah urutan)
    loadSessions();
    loadFiles(currentFilePath);
  }

  function handleEvent(evt) {
    switch (evt.type) {
      case "text":
        if (!textBlock) {
          textBlock = addTextBlock(bubble);
          accumulated = "";
        }
        accumulated += evt.content;
        textBlock.innerHTML = renderMarkdown(accumulated);
        scrollChatDown();
        break;
      case "tool_call": {
        if (textBlock) {
          textBlock.classList.remove("cursor-blink");
          textBlock.innerHTML = renderMarkdown(accumulated);
          highlightCodeBlocks(textBlock);
          textBlock = null;
        }
        const card = addToolCard(bubble, evt.name, evt.arguments);
        card.classList.add("running");
        bubble._lastTool = card;
        // Untuk run_command (yang biasanya streaming), buka body langsung
        if (evt.name === "run_command") {
          card.querySelector(".tool-body").classList.remove("hidden");
        }
        break;
      }
      case "tool_output_chunk": {
        const card = bubble._lastTool;
        if (!card) break;
        // Pastikan body terbuka
        card.querySelector(".tool-body").classList.remove("hidden");
        let live = card.querySelector(".tool-live");
        if (!live) {
          live = document.createElement("div");
          live.className = "tool-live";
          // Sisipkan setelah head
          card.appendChild(live);
        }
        live.textContent += evt.content;
        live.scrollTop = live.scrollHeight;
        scrollChatDown();
        break;
      }
      case "awaiting_approval":
        if (textBlock) { textBlock.classList.remove("cursor-blink"); highlightCodeBlocks(textBlock); textBlock = null; }
        addApprovalCard(bubble, evt.request_id, evt.name, evt.arguments);
        break;
      case "tool_result": {
        const card = bubble._lastTool;
        if (card) {
          card.classList.remove("running");
          card.classList.add("done");
          card.querySelector(".tool-icon").textContent = "✓";
          // Hilangkan live block (digantikan ringkasan akhir)
          const live = card.querySelector(".tool-live");
          if (live) live.remove();
          card.querySelector(".tool-body").textContent = evt.result;
          if (evt.meta) addDiffToCard(card, evt.meta);
        }
        const pending = bubble.querySelector(".approval:not(.resolved)");
        if (pending) pending.classList.add("resolved");
        break;
      }
      case "usage": {
        showUsage(evt);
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

// =============================================================
// FILE BROWSER
// =============================================================
async function loadFiles(path = "") {
  currentFilePath = path;
  try {
    const r = await fetch(`/api/files?path=${encodeURIComponent(path || ".")}`);
    if (!r.ok) {
      fileListEl.innerHTML = '<div class="file-list-empty">gagal memuat</div>';
      return;
    }
    const data = await r.json();
    renderBreadcrumb(data.path);
    renderFileList(data.entries, data.path);
  } catch {
    fileListEl.innerHTML = '<div class="file-list-empty">gagal memuat</div>';
  }
}

function renderBreadcrumb(path) {
  fileBreadcrumbEl.innerHTML = "";
  const root = document.createElement("span");
  root.className = "crumb";
  root.textContent = "workspace";
  root.addEventListener("click", () => loadFiles(""));
  fileBreadcrumbEl.appendChild(root);
  if (!path) return;
  const parts = path.split("/").filter(Boolean);
  let acc = "";
  for (const part of parts) {
    acc = acc ? acc + "/" + part : part;
    const sep = document.createElement("span");
    sep.className = "sep";
    sep.textContent = "/";
    fileBreadcrumbEl.appendChild(sep);
    const c = document.createElement("span");
    c.className = "crumb";
    c.textContent = part;
    const target = acc;
    c.addEventListener("click", () => loadFiles(target));
    fileBreadcrumbEl.appendChild(c);
  }
}

function renderFileList(entries, currentPath) {
  fileListEl.innerHTML = "";
  if (currentPath) {
    const up = document.createElement("div");
    up.className = "file-item dir";
    up.innerHTML = '<span class="file-icon">↰</span><span class="file-name">..</span>';
    up.addEventListener("click", () => {
      const parent = currentPath.split("/").slice(0, -1).join("/");
      loadFiles(parent);
    });
    fileListEl.appendChild(up);
  }
  if (!entries.length) {
    const e = document.createElement("div");
    e.className = "file-list-empty";
    e.textContent = "(folder kosong)";
    fileListEl.appendChild(e);
    return;
  }
  for (const entry of entries) {
    const item = document.createElement("div");
    item.className = "file-item" + (entry.is_dir ? " dir" : "");
    const icon = entry.is_dir ? "▸" : "≡";
    const size = entry.is_dir ? "" : `<span class="file-size">${humanSize(entry.size)}</span>`;
    item.innerHTML = `
      <span class="file-icon">${icon}</span>
      <span class="file-name">${escapeHtml(entry.name)}</span>
      ${size}`;
    item.addEventListener("click", () => {
      if (entry.is_dir) loadFiles(entry.path);
      else openFilePreview(entry.path);
    });
    fileListEl.appendChild(item);
  }
}

function humanSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}

async function openFilePreview(path) {
  fileModalTitle.textContent = path;
  fileModalBody.textContent = "memuat…";
  fileModal.classList.remove("hidden");
  try {
    const r = await fetch(`/api/files/content?path=${encodeURIComponent(path)}`);
    if (!r.ok) {
      const err = await r.json();
      fileModalBody.textContent = "Error: " + (err.detail || r.statusText);
      return;
    }
    const data = await r.json();
    fileModalBody.textContent = data.content + (data.truncated ? "\n\n... (file terlalu besar, dipotong)" : "");
    fileModalBody.className = "";
    try { hljs.highlightElement(fileModalBody); } catch {}
  } catch (e) {
    fileModalBody.textContent = "Gagal memuat: " + e.message;
  }
}

fileModalClose.addEventListener("click", () => fileModal.classList.add("hidden"));
fileModal.querySelector(".modal-backdrop").addEventListener("click", () => fileModal.classList.add("hidden"));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !fileModal.classList.contains("hidden")) {
    fileModal.classList.add("hidden");
  }
});

// =============================================================
// EVENT LISTENERS
// =============================================================
sendBtn.addEventListener("click", () => sendMessage(inputEl.value));
stopBtn.addEventListener("click", () => currentController && currentController.abort());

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

newChatBtn.addEventListener("click", createNewSession);
refreshFilesBtn.addEventListener("click", () => loadFiles(currentFilePath));
sidebarToggleBtn.addEventListener("click", () => {
  sidebarEl.classList.toggle("collapsed");
  localStorage.setItem("mk_sidebar_collapsed", sidebarEl.classList.contains("collapsed"));
});

// Preferensi tersimpan
approvalToggle.checked = localStorage.getItem("mk_approval") !== "false";
approvalToggle.addEventListener("change", () => {
  localStorage.setItem("mk_approval", approvalToggle.checked);
});
modelSelect.addEventListener("change", () => {
  localStorage.setItem("mk_model", modelSelect.value);
});
if (localStorage.getItem("mk_sidebar_collapsed") === "true") {
  sidebarEl.classList.add("collapsed");
}

// Welcome examples (initial render)
document.querySelectorAll(".example").forEach((btn) => {
  btn.addEventListener("click", () => sendMessage(btn.textContent));
});

// =============================================================
// USAGE BADGE (token counter)
// =============================================================
function showUsage(evt) {
  const total = evt.total_tokens || 0;
  const prompt = evt.prompt_tokens || 0;
  const completion = evt.completion_tokens || 0;
  usageText.textContent = `${total} tok (${prompt}p · ${completion}c)`;
  usageBadge.classList.remove("hidden");
  usageBadge.classList.add("fresh");
  setTimeout(() => usageBadge.classList.remove("fresh"), 1500);
}

// =============================================================
// SYSTEM PROMPT EDITOR
// =============================================================
async function openPromptModal() {
  if (!currentSessionId) {
    // Buat sesi dulu agar prompt punya tempat disimpan
    await createNewSession();
  }
  try {
    const r = await fetch(`/api/sessions/${currentSessionId}/system_prompt`);
    if (!r.ok) throw new Error("not found");
    const data = await r.json();
    promptTextarea.value = data.custom_prompt || "";
    promptDefaultText.textContent = data.default_prompt;
    promptModal.classList.remove("hidden");
    promptTextarea.focus();
  } catch (e) {
    alert("Gagal memuat system prompt: " + e.message);
  }
}

async function savePrompt() {
  if (!currentSessionId) return;
  const value = promptTextarea.value.trim();
  await fetch(`/api/sessions/${currentSessionId}/system_prompt`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt: value || null }),
  });
  promptModal.classList.add("hidden");
}

async function resetPrompt() {
  if (!currentSessionId) return;
  if (!confirm("Reset system prompt ke default?")) return;
  await fetch(`/api/sessions/${currentSessionId}/system_prompt`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt: null }),
  });
  promptTextarea.value = "";
}

settingsBtn.addEventListener("click", openPromptModal);
promptModalClose.addEventListener("click", () => promptModal.classList.add("hidden"));
promptModal.querySelector(".modal-backdrop").addEventListener("click", () => promptModal.classList.add("hidden"));
promptSaveBtn.addEventListener("click", savePrompt);
promptResetBtn.addEventListener("click", resetPrompt);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !promptModal.classList.contains("hidden")) {
    promptModal.classList.add("hidden");
  }
});

// =============================================================
// HEALTH & MODELS
// =============================================================
async function loadModels() {
  try {
    const r = await fetch("/api/models");
    const data = await r.json();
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
    const r = await fetch("/api/health");
    const data = await r.json();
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

// =============================================================
// INIT
// =============================================================
checkHealth();
loadModels();
loadSessions().then(loadMessagesForCurrent);
loadFiles("");

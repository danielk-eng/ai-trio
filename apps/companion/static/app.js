/* Живой собеседник — фронтенд без сборки. */

const $ = (sel) => document.querySelector(sel);
const api = {
  get: (p) => fetch(p).then((r) => r.json()),
  post: (p, body) => fetch(p, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  }).then((r) => r.json()),
  put: (p, body) => fetch(p, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => r.json()),
};

const state = { traitLabels: {}, sending: false };

/* ---------- Тема ---------- */
const themeBtn = $("#theme-toggle");
themeBtn.addEventListener("click", () => {
  const el = document.documentElement;
  const next = el.dataset.theme === "dark" ? "light" : "dark";
  el.dataset.theme = next;
  localStorage.setItem("theme", next);
});
document.documentElement.dataset.theme =
  localStorage.getItem("theme") || "dark";

/* ---------- Вкладки ---------- */
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-page").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $("#tab-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "memory") loadMemory();
    if (btn.dataset.tab === "adaptation") loadAdaptation();
    if (btn.dataset.tab === "persona") loadPersona();
  });
});

/* ---------- Утилиты ---------- */
const fmtTime = (ts) =>
  new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
const fmtDateTime = (ts) =>
  new Date(ts * 1000).toLocaleString("ru-RU", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
const TYPE_LABELS = {
  dialog: "диалог", fact: "факт", life: "жизнь",
  reflection: "рефлексия", observation: "наблюдение",
};

function addMessage(role, text, ts) {
  const feed = $("#chat-feed");
  const div = document.createElement("div");
  div.className = "msg " + role;
  const content = document.createElement("span");
  content.className = "msg-text";
  content.textContent = text;
  div.appendChild(content);
  const time = document.createElement("span");
  time.className = "msg-time";
  time.textContent = fmtTime(ts || Date.now() / 1000);
  div.appendChild(time);
  feed.appendChild(div);
  feed.scrollTop = feed.scrollHeight;
  return div;
}

function setTyping(on) {
  $("#typing").classList.toggle("hidden", !on);
}

/* ---------- Состояние ---------- */
function renderState(s) {
  $("#persona-name").textContent = s.persona.name;
  $("#persona-activity").textContent = "Сейчас: " + s.activity.label;
  $("#avatar").textContent = s.persona.name.charAt(0).toUpperCase();
  $("#emotion-label").textContent = s.emotion.label;
  const dot = $("#emotion-dot");
  // валентность -1..1 → вертикаль, возбуждение 0..1 → горизонталь
  dot.style.left = 15 + s.emotion.arousal * 70 + "%";
  dot.style.bottom = 15 + ((s.emotion.valence + 1) / 2) * 70 + "%";
  $("#rel-fill").style.width = Math.round(s.relationship * 100) + "%";
  const badge = $("#llm-badge");
  badge.textContent = s.llm_offline ? "LLM: офлайн" : "LLM: облако";
  badge.className = "badge " + (s.llm_offline ? "offline" : "online");
  $("#demo-badge").classList.toggle("hidden", !s.demo);
  state.traitLabels = s.trait_labels || {};
}

async function refreshState() {
  try {
    const s = await api.get("/api/state");
    renderState(s);
    const pending = await api.get("/api/messages/pending");
    for (const m of pending.messages) addMessage("character", m.text, m.ts);
  } catch (e) { /* сервер может перезапускаться */ }
}

/* ---------- История и чат ---------- */
async function loadHistory() {
  const { messages } = await api.get("/api/messages");
  const feed = $("#chat-feed");
  feed.innerHTML = "";
  for (const m of messages) addMessage(m.role, m.text, m.ts);
}

async function sendMessage(text) {
  if (state.sending) return;
  state.sending = true;
  $("#send-btn").disabled = true;
  addMessage("user", text);
  setTyping(true);

  // Пузырь ответа, в который стримятся дельты
  const bubble = addMessage("character", "");
  let acc = "";
  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const frames = buf.split("\n\n");
      buf = frames.pop();
      for (const frame of frames) {
        const line = frame.trim();
        if (!line.startsWith("data:")) continue;
        const data = JSON.parse(line.slice(5));
        if (data.type === "delta") {
          acc += data.text;
          bubble.querySelector(".msg-text").textContent = acc;
          $("#chat-feed").scrollTop = $("#chat-feed").scrollHeight;
        } else if (data.type === "done") {
          bubble.querySelector(".msg-text").textContent = data.reply;
          if (data.reflection) {
            addMessage("character", "Заметка про себя: " + data.reflection);
          }
          const dot = $("#emotion-dot");
          $("#emotion-label").textContent = data.emotion.label;
          dot.style.left = 15 + data.emotion.arousal * 70 + "%";
          dot.style.bottom = 15 + ((data.emotion.valence + 1) / 2) * 70 + "%";
        }
      }
    }
  } catch (e) {
    bubble.querySelector(".msg-text").textContent =
      "Не удалось получить ответ. Попробуй ещё раз.";
  }
  setTyping(false);
  state.sending = false;
  $("#send-btn").disabled = false;
  $("#chat-text").focus();
  refreshState();
}

$("#chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#chat-text");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendMessage(text);
});

/* ---------- Память ---------- */
async function loadMemory() {
  const { memory } = await api.get("/api/memory");
  const box = $("#memory-list");
  box.innerHTML = "";
  for (const m of memory) {
    const div = document.createElement("div");
    div.className = "memory-item";
    div.innerHTML =
      `<div class="mem-head"><span class="mem-type">${TYPE_LABELS[m.type] || m.type}</span>` +
      `<span>${fmtDateTime(m.ts)}</span><span class="mem-imp">важность ${m.importance}</span></div>` +
      `<div></div>`;
    div.lastElementChild.textContent = m.text;
    box.appendChild(div);
  }
}
$("#refresh-memory").addEventListener("click", loadMemory);

/* ---------- Персонаж ---------- */
async function loadPersona() {
  const { persona, trait_labels } = await api.get("/api/persona");
  $("#p-name").value = persona.name;
  $("#p-style").value = persona.speech_style;
  $("#p-bio").value = persona.bio;
  const box = $("#traits-box");
  box.innerHTML = "";
  for (const [key, value] of Object.entries(persona.traits)) {
    const row = document.createElement("div");
    row.className = "trait-row";
    row.innerHTML =
      `<span>${trait_labels[key] || key}</span>` +
      `<input type="range" min="0" max="1" step="0.05" value="${value}" data-trait="${key}">` +
      `<span class="trait-val">${Number(value).toFixed(2)}</span>`;
    row.querySelector("input").addEventListener("input", (e) => {
      row.querySelector(".trait-val").textContent = Number(e.target.value).toFixed(2);
    });
    box.appendChild(row);
  }
}

$("#save-persona").addEventListener("click", async () => {
  const traits = {};
  document.querySelectorAll("#traits-box input").forEach((i) => {
    traits[i.dataset.trait] = Number(i.value);
  });
  await api.put("/api/persona", {
    name: $("#p-name").value,
    traits,
    speech_style: $("#p-style").value,
    bio: $("#p-bio").value,
  });
  const note = $("#persona-saved");
  note.classList.remove("hidden");
  setTimeout(() => note.classList.add("hidden"), 2000);
  refreshState();
});

/* ---------- Адаптация ---------- */
const PARAM_LABELS = {
  relationship_level: "Уровень отношений",
  emotional_reactivity: "Эмоциональная реактивность",
  verbosity: "Развёрнутость ответов",
  initiative: "Инициативность",
};

async function loadAdaptation() {
  const data = await api.get("/api/adaptation");
  const tbody = $("#adapt-table tbody");
  tbody.innerHTML = "";
  for (const [name, cur] of Object.entries(data.current)) {
    const init = data.initial[name];
    const [lo, hi] = data.bounds[name] || [0, 1];
    const pct = Math.round(((cur - lo) / (hi - lo)) * 100);
    const tr = document.createElement("tr");
    tr.innerHTML =
      `<td>${PARAM_LABELS[name] || name}</td>` +
      `<td>${init !== undefined ? Number(init).toFixed(2) : "—"}</td>` +
      `<td>${Number(cur).toFixed(2)}</td>` +
      `<td><div class="adapt-bar"><div style="width:${pct}%"></div></div></td>`;
    tbody.appendChild(tr);
  }
  const j = $("#journal");
  j.innerHTML = "";
  for (const e of data.journal) {
    const div = document.createElement("div");
    div.className = "journal-item";
    div.innerHTML =
      `<span class="j-signal">${fmtDateTime(e.ts)} · ${e.signal}</span><br>` +
      `<span>${PARAM_LABELS[e.name] || e.name}: ` +
      `<span class="j-val">${e.old_value === null ? "—" : e.old_value.toFixed(2)} → ${e.new_value.toFixed(2)}</span></span>`;
    j.appendChild(div);
  }
}

$("#reset-adaptation").addEventListener("click", async () => {
  await api.post("/api/adaptation/reset");
  loadAdaptation();
  refreshState();
});

$("#reset-all").addEventListener("click", async () => {
  if (!confirm("Полностью сбросить память, диалог и адаптацию?")) return;
  await api.post("/api/reset");
  location.reload();
});

/* ---------- Старт ---------- */
(async () => {
  await refreshState();
  await loadHistory();
  setInterval(refreshState, 15000); // персонаж живёт сам — подтягиваем статус
  // глубокая ссылка: ?tab=memory|persona|adaptation|chat
  const tab = new URLSearchParams(location.search).get("tab");
  if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
})();

/* Живая комната — фронтенд без сборки. */

const $ = (sel) => document.querySelector(sel);
const api = {
  get: (p) => fetch(p).then((r) => r.json()),
  post: (p, body) => fetch(p, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  }).then((r) => r.json()),
  put: (p, body) => fetch(p, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => r.json()),
};

const state = { traitLabels: {}, sending: false };

/* ---------- Тема ---------- */
$("#theme-toggle").addEventListener("click", () => {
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
    document.querySelectorAll(".page").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $("#tab-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "memory") loadMemory();
    if (btn.dataset.tab === "diary") loadDiary();
    if (btn.dataset.tab === "adaptation") loadAdaptation();
    if (btn.dataset.tab === "persona") { loadPersona(); loadGallery(); }
    if (btn.dataset.tab === "usercard") loadUserCard();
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
  dialog: "диалог", fact: "факт", life: "жизнь", demo: "демо",
  reflection: "рефлексия", observation: "наблюдение",
};
const KIND_LABELS = {
  life: "делится своим днём", followup: "скучает без тебя",
  milestone: "веха отношений", night: "утренний итог", sleepy: "сонная реплика",
};

function addMessage(role, text, ts, opts = {}) {
  const feed = $("#chat-feed");
  const div = document.createElement("div");
  div.className = "msg " + role;
  if (opts.kind && KIND_LABELS[opts.kind]) {
    const k = document.createElement("span");
    k.className = "msg-kind";
    k.textContent = "· " + KIND_LABELS[opts.kind] + " ·";
    div.appendChild(k);
  }
  const content = document.createElement("span");
  content.className = "msg-text";
  if (role === "character" && opts.mood) {
    const mark = document.createElement("span");
    mark.className = "mood-mark " + opts.mood;
    content.appendChild(mark);
  }
  content.appendChild(document.createTextNode(text));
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
  $("#status-dot").className = "status-dot" + (on ? " typing" : statusClass());
}

let lastSleeping = false;
const statusClass = () => (lastSleeping ? " sleeping" : "");

/* ---------- Освещение сцены: время суток + настроение ---------- */
function paintScene(emotion, sleeping) {
  const h = new Date().getHours();
  const timeGlow =
    h >= 6 && h < 12 ? "rgba(232, 163, 77, .42)" :    // тёплое утро
    h >= 12 && h < 18 ? "rgba(120, 140, 220, .26)" :  // день
    h >= 18 && h < 23 ? "rgba(190, 110, 140, .30)" :  // вечер
    "rgba(58, 74, 150, .30)";                        // холодная ночь
  const v = emotion ? emotion.valence : 0;
  const moodGlow =
    v > 0.35 ? "rgba(232, 120, 150, .45)" :   // розовое свечение радости
    v < -0.25 ? "rgba(105, 110, 122, .38)" :  // серое при грусти
    timeGlow;
  const scene = $("#scene");
  scene.style.setProperty("--glow-a", sleeping ? "rgba(58, 74, 150, .35)" : moodGlow);
  scene.style.setProperty("--glow-b", sleeping ? "rgba(30, 36, 80, .5)" : timeGlow);
}

/* ---------- Состояние ---------- */
function renderState(s) {
  lastSleeping = !!s.sleeping;
  $("#persona-name").textContent = s.persona.name;
  $("#persona-activity").textContent = "Сейчас: " + s.activity.label;
  $("#avatar").textContent = s.persona.name.charAt(0).toUpperCase();
  $("#emotion-label").textContent = s.emotion.label;
  $("#mood-fill").style.left =
    Math.round(((s.emotion.valence + 1) / 2) * 100) + "%";
  $("#rel-fill").style.width = Math.round(s.relationship * 100) + "%";
  const st = $("#status-text");
  st.textContent = s.sleeping ? "спит" : "на связи";
  $("#status-dot").className = "status-dot" + statusClass();
  paintScene(s.emotion, s.sleeping);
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
    for (const m of pending.messages)
      addMessage("character", m.text, m.ts, { kind: m.kind, mood: m.mood });
  } catch (e) { /* сервер может перезапускаться */ }
}

/* ---------- История и чат ---------- */
async function loadHistory() {
  const { messages } = await api.get("/api/messages");
  $("#chat-feed").innerHTML = "";
  for (const m of messages)
    addMessage(m.role, m.text, m.ts, { kind: m.kind, mood: m.mood });
}

async function sendMessage(text) {
  if (state.sending) return;
  state.sending = true;
  $("#send-btn").disabled = true;
  addMessage("user", text);
  setTyping(true);

  let preview = addMessage("character", "");
  let acc = "";
  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) {
      let detail = "";
      try {
        const err = await resp.json();
        if (err.detail) detail = String(err.detail);
      } catch (_) {}
      const e = new Error(detail ||
        "Не удалось получить ответ. Попробуй ещё раз.");
      e.userText = true;
      throw e;
    }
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
          preview.querySelector(".msg-text").textContent = acc;
          $("#chat-feed").scrollTop = $("#chat-feed").scrollHeight;
        } else if (data.type === "typing") {
          setTyping(true);
        } else if (data.type === "bubble") {
          // новый финальный бабл; первый заменяет превью из дельт
          if (preview) {
            preview.querySelector(".msg-text").textContent = data.text;
            preview = null;
          } else {
            addMessage("character", data.text);
          }
          setTyping(false);
        } else if (data.type === "done") {
          if (preview) {
            preview.querySelector(".msg-text").textContent =
              data.reply || acc;
            preview = null;
          }
          setTyping(false);
          if (data.reflection)
            addMessage("character", "Заметка про себя: " + data.reflection);
          $("#emotion-label").textContent = data.emotion.label;
          $("#mood-fill").style.left =
            Math.round(((data.emotion.valence + 1) / 2) * 100) + "%";
          paintScene(data.emotion, false);
        }
      }
    }
  } catch (e) {
    if (preview)
      preview.querySelector(".msg-text").textContent =
        (e && e.userText && e.message) ||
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
    div.className = "memory-item" + (m.pinned ? " pinned" : "");
    const head = document.createElement("div");
    head.className = "mem-head";
    head.innerHTML =
      `<span class="mem-type">${TYPE_LABELS[m.type] || m.type}</span>` +
      `<span>${fmtDateTime(m.ts)}</span><span class="mem-imp">важность ${m.importance}</span>`;
    const pin = document.createElement("button");
    pin.className = "pin-btn" + (m.pinned ? " on" : "");
    pin.textContent = "📌";
    pin.title = m.pinned ? "Открепить" : "Помнить всегда";
    pin.addEventListener("click", async () => {
      await api.post(`/api/memory/${m.id}/pin`, { pinned: !m.pinned });
      loadMemory();
    });
    head.appendChild(pin);
    const body = document.createElement("div");
    body.textContent = m.text;
    div.appendChild(head);
    div.appendChild(body);
    box.appendChild(div);
  }
}
$("#refresh-memory").addEventListener("click", loadMemory);

/* ---------- Дневник ---------- */
async function loadDiary() {
  const { diary } = await api.get("/api/diary");
  const box = $("#diary-list");
  box.innerHTML = "";
  if (!diary.length) {
    box.innerHTML = '<p class="hint">Записей пока нет — первая появится ' +
      "на смене даты.</p>";
    return;
  }
  for (const d of diary) {
    const div = document.createElement("div");
    div.className = "diary-entry";
    const day = document.createElement("div");
    day.className = "diary-day";
    day.textContent = d.day;
    const text = document.createElement("div");
    text.className = "diary-text";
    text.textContent = d.text;
    div.appendChild(day);
    div.appendChild(text);
    box.appendChild(div);
  }
}
$("#refresh-diary").addEventListener("click", loadDiary);

/* ---------- Персонаж + галерея ---------- */
async function loadGallery() {
  const { presets, current } = await api.get("/api/persona/gallery");
  const box = $("#gallery");
  box.innerHTML = "";
  for (const p of presets) {
    const card = document.createElement("div");
    card.className = "gallery-card" + (p.name === current ? " current" : "");
    const name = document.createElement("div");
    name.className = "gallery-name";
    name.textContent = p.name;
    const tag = document.createElement("div");
    tag.className = "gallery-tag";
    tag.textContent = p.tagline;
    const btn = document.createElement("button");
    btn.className = "btn";
    btn.textContent = p.name === current ? "Выбран" : "Выбрать";
    btn.addEventListener("click", async () => {
      if (p.name === current) return;
      if (!confirm(`Сменить персонажа на ${p.name}?`)) return;
      const keep = confirm(
        "Сохранить память диалогов?\nOK — память остаётся, " +
        "Отмена — начать с чистого листа.");
      const r = await api.post("/api/persona/select",
        { id: p.id, keep_memory: keep });
      if (r.ok) { loadPersona(); loadGallery(); refreshState(); loadHistory(); }
    });
    card.appendChild(name);
    card.appendChild(tag);
    card.appendChild(btn);
    box.appendChild(card);
  }
}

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

/* ---------- Карточка пользователя ---------- */
async function loadUserCard() {
  const { user_card } = await api.get("/api/user-card");
  $("#uc-name").value = user_card.name || "";
  $("#uc-city").value = user_card.city || "";
  $("#uc-job").value = user_card.job || "";
  $("#uc-likes").value = (user_card.likes || []).join("\n");
  $("#uc-facts").value = (user_card.facts || []).join("\n");
  $("#uc-notes").value = user_card.notes || "";
}

$("#save-usercard").addEventListener("click", async () => {
  const lines = (sel) => $(sel).value.split("\n")
    .map((s) => s.trim()).filter(Boolean);
  await api.put("/api/user-card", {
    name: $("#uc-name").value,
    city: $("#uc-city").value,
    job: $("#uc-job").value,
    likes: lines("#uc-likes"),
    facts: lines("#uc-facts"),
    notes: $("#uc-notes").value,
  });
  const note = $("#usercard-saved");
  note.classList.remove("hidden");
  setTimeout(() => note.classList.add("hidden"), 2000);
});

/* ---------- Адаптация + вехи ---------- */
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
  const ms = $("#milestones");
  ms.innerHTML = "";
  const achieved = {};
  for (const m of data.milestones || []) achieved[m.threshold] = m;
  for (const t of data.milestone_thresholds || []) {
    const m = achieved[t];
    const div = document.createElement("div");
    div.className = "milestone-item " + (m ? "done" : "todo");
    const th = document.createElement("span");
    th.className = "milestone-th";
    th.textContent = t.toFixed(1);
    const tx = document.createElement("span");
    tx.className = "milestone-text";
    tx.textContent = m ? m.text : "…ещё впереди";
    const ts = document.createElement("span");
    ts.className = "milestone-ts";
    ts.textContent = m ? fmtDateTime(m.ts) : "";
    div.appendChild(th); div.appendChild(tx); div.appendChild(ts);
    ms.appendChild(div);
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

/* ---------- Экспорт / импорт / сброс ---------- */
$("#export-btn").addEventListener("click", async () => {
  const data = await api.get("/api/export");
  const blob = new Blob([JSON.stringify(data, null, 2)],
    { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "companion-state.json";
  a.click();
  URL.revokeObjectURL(a.href);
});

$("#import-btn").addEventListener("click", () => $("#import-file").click());
$("#import-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const r = await fetch("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    if (!r.ok) {
      const err = await r.json();
      alert("Не удалось импортировать: " + (err.detail || r.status));
      return;
    }
    await refreshState();
    await loadHistory();
    alert("Состояние восстановлено.");
  } catch (err) {
    alert("Файл не читается: " + err.message);
  }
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
  setInterval(refreshState, 15000);
  const tab = new URLSearchParams(location.search).get("tab");
  if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
})();

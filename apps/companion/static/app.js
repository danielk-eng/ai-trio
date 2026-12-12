/* Живая комната — фронтенд без сборки.
   Современный мессенджер + голосовой режим (Web Speech API)
   + эволюционирующий профиль собеседника. */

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

const state = {
  traitLabels: {},
  sending: false,
  personaInitial: "?",
  tts: localStorage.getItem("tts") === "1",
  handsFree: false,
  listening: false,
};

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
    if (btn.dataset.tab === "news") loadNews();
    if (btn.dataset.tab === "memory") loadMemory();
    if (btn.dataset.tab === "diary") loadDiary();
    if (btn.dataset.tab === "adaptation") loadAdaptation();
    if (btn.dataset.tab === "persona") { loadPersona(); loadGallery(); }
    if (btn.dataset.tab === "usercard") loadUserCard();
    if (btn.dataset.tab === "profile") loadProfile();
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
  news: "новость", story: "история",
};

/* ---------- Скролл: автоскролл только у нижнего края ---------- */
let stickBottom = true;
function scrollState() {
  const el = $("#chat-scroll");
  stickBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 90;
  $("#scroll-down").classList.toggle("hidden", stickBottom);
}
function maybeScroll() {
  const el = $("#chat-scroll");
  if (stickBottom) el.scrollTop = el.scrollHeight;
  scrollState();
}
$("#chat-scroll").addEventListener("scroll", scrollState);
$("#scroll-down").addEventListener("click", () => {
  stickBottom = true;
  $("#chat-scroll").scrollTop = $("#chat-scroll").scrollHeight;
  scrollState();
});

/* ---------- Новости: карточки в чате и вкладка «Новости» ---------- */
function newsItems(v) {
  if (!v) return [];
  if (typeof v === "string") {
    try { v = JSON.parse(v); } catch (e) { return []; }
  }
  return Array.isArray(v) ? v : [];
}
function newsCard(item) {
  const div = document.createElement("div");
  div.className = "news-card";
  const head = document.createElement("div");
  head.className = "news-head";
  const badge = document.createElement("span");
  badge.className = "news-badge";
  badge.textContent = "новость";
  head.appendChild(badge);
  if (item.source) {
    const src = document.createElement("span");
    src.className = "news-source";
    src.textContent = item.source;
    head.appendChild(src);
  }
  const title = document.createElement("div");
  title.className = "news-title";
  if (item.link) {
    const a = document.createElement("a");
    a.href = item.link;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = item.title;
    title.appendChild(a);
  } else {
    title.textContent = item.title;
  }
  div.appendChild(head);
  div.appendChild(title);
  if (item.summary) {
    const sum = document.createElement("div");
    sum.className = "news-summary";
    sum.textContent = item.summary;
    div.appendChild(sum);
  }
  return div;
}
function appendNewsCards(items) {
  const wrap = document.createElement("div");
  wrap.className = "news-cards";
  for (const it of items) wrap.appendChild(newsCard(it));
  $("#chat-feed").appendChild(wrap);
  maybeScroll();
}

/* ---------- Сообщения ---------- */
function addMessage(role, text, ts, opts = {}) {
  const feed = $("#chat-feed");
  const div = document.createElement("div");
  div.className = "msg " + role;

  const avatar = document.createElement("div");
  avatar.className = "msg-avatar";
  avatar.textContent = role === "character" ? state.personaInitial : "Вы";

  const body = document.createElement("div");
  body.className = "msg-body";

  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  if (role === "character" && opts.mood) {
    const mark = document.createElement("span");
    mark.className = "mood-mark " + opts.mood;
    bubble.appendChild(mark);
  }
  const content = document.createElement("span");
  content.className = "msg-content";
  content.textContent = text;
  bubble.appendChild(content);

  const meta = document.createElement("div");
  meta.className = "msg-meta";
  if (opts.kind && KIND_LABELS[opts.kind]) {
    const k = document.createElement("span");
    k.className = "msg-kind";
    k.textContent = KIND_LABELS[opts.kind];
    meta.appendChild(k);
  }
  const time = document.createElement("span");
  time.className = "msg-time";
  time.textContent = fmtTime(ts || Date.now() / 1000);
  meta.appendChild(time);

  body.appendChild(bubble);
  body.appendChild(meta);
  const nItems = newsItems(opts.news);
  if (nItems.length) {
    const wrap = document.createElement("div");
    wrap.className = "news-cards";
    for (const it of nItems) wrap.appendChild(newsCard(it));
    body.appendChild(wrap);
  }
  div.appendChild(avatar);
  div.appendChild(body);
  feed.appendChild(div);
  maybeScroll();
  return { div, bubble, content };
}

function setTyping(on) {
  $("#typing").classList.toggle("hidden", !on);
  $("#status-dot").className = "status-dot" + (on ? " typing" : statusClass());
}

let lastSleeping = false;
const statusClass = () => (lastSleeping ? " sleeping" : "");

/* ---------- Освещение сцены ---------- */
function paintScene(emotion, sleeping) {
  const h = new Date().getHours();
  const timeGlow =
    h >= 6 && h < 12 ? "rgba(232, 163, 77, .42)" :
    h >= 12 && h < 18 ? "rgba(120, 140, 220, .26)" :
    h >= 18 && h < 23 ? "rgba(190, 110, 140, .30)" :
    "rgba(58, 74, 150, .30)";
  const v = emotion ? emotion.valence : 0;
  const moodGlow =
    v > 0.35 ? "rgba(232, 120, 150, .45)" :
    v < -0.25 ? "rgba(105, 110, 122, .38)" :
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
  state.personaInitial = s.persona.name.charAt(0).toUpperCase();
  $("#avatar").textContent = state.personaInitial;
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
    const s = await api.get("api/state");
    renderState(s);
    const pending = await api.get("api/messages/pending");
    for (const m of pending.messages)
      addMessage("character", m.text, m.ts,
                 { kind: m.kind, mood: m.mood, news: m.news });
  } catch (e) { /* сервер может перезапускаться */ }
}

/* ---------- История и чат ---------- */
async function loadHistory() {
  const { messages } = await api.get("api/messages");
  $("#chat-feed").innerHTML = "";
  for (const m of messages)
    addMessage(m.role, m.text, m.ts,
               { kind: m.kind, mood: m.mood, news: m.news });
  stickBottom = true;
  $("#chat-scroll").scrollTop = $("#chat-scroll").scrollHeight;
  scrollState();
}

/* ---------- Озвучка: cloud.ru SaluteSpeech → фолбэк speechSynthesis ----------
   Голоса выбираются в «Персонаже»: значения select — "cloud:<id>" или
   "browser:<voiceURI|name>". Серверная озвучка идёт через
   POST /api/voice/speak (WAV), браузерная — через speechSynthesis. */
const Voice = {
  cloud: false,        // /api/voice/voices сказал, что cloud.ru настроен
  queue: [],           // ожидающие озвучки тексты
  playing: false,      // идёт fetch/воспроизведение одного элемента
  audio: null,
  abort: null,
};
let speaking = 0;      // всего неозвученных элементов (для hands-free)
let hfTimer = null;

function speechRate() {
  return parseFloat(localStorage.getItem("tts_rate") || "1") || 1;
}
function selectedVoice() {
  return localStorage.getItem("tts_voice") || "";
}

function speakBrowser(text) {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window) || !text) return resolve();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "ru-RU";
    const saved = selectedVoice();
    if (saved.startsWith("browser:")) {
      const want = saved.slice(8);
      const v = speechSynthesis.getVoices()
        .find((x) => (x.voiceURI || x.name) === want);
      if (v) u.voice = v;
    } else {
      const v = speechSynthesis.getVoices()
        .find((x) => x.lang && x.lang.toLowerCase().startsWith("ru"));
      if (v) u.voice = v;
    }
    u.rate = speechRate();
    u.onend = resolve;
    u.onerror = resolve;
    speechSynthesis.speak(u);
  });
}

async function speakCloud(text) {
  const ctrl = new AbortController();
  Voice.abort = ctrl;
  const sel = selectedVoice();
  const voice = sel.startsWith("cloud:") ? sel.slice(6) : null;
  const resp = await fetch("api/voice/speak", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, voice, speed: speechRate() }),
    signal: ctrl.signal,
  });
  if (!resp.ok) throw new Error("speak " + resp.status);
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const audio = new Audio(url);
  Voice.audio = audio;
  try {
    await new Promise((resolve) => {
      const done = () => resolve();
      audio.onended = done;
      audio.onerror = done;
      audio._stop = done;   // зовётся из stopSpeaking()
      audio.play().catch(done);
    });
  } finally {
    URL.revokeObjectURL(url);
    if (Voice.audio === audio) Voice.audio = null;
  }
}

async function speakOne(text) {
  const sel = selectedVoice();
  if (Voice.cloud && sel.startsWith("cloud:")) {
    try {
      await speakCloud(text);
      return;
    } catch (e) {
      if (e && e.name === "AbortError") throw e;  // остановлено пользователем
      /* серверная озвучка отвалилась — говорим браузером */
    }
  }
  await speakBrowser(text);
}

async function pumpSpeak() {
  if (Voice.playing || !Voice.queue.length) {
    if (!Voice.playing && !Voice.queue.length && !speaking) {
      maybeHandsFreeListen();
    }
    return;
  }
  Voice.playing = true;
  const text = Voice.queue.shift();
  speaking--;
  try {
    await speakOne(text);
  } catch (e) { /* молча пропускаем реплику */ }
  Voice.playing = false;
  if (!Voice.queue.length && !speaking) maybeHandsFreeListen();
  pumpSpeak();
}

function speakText(text) {
  if (!state.tts || !text) return;
  speaking++;
  Voice.queue.push(text);
  pumpSpeak();
}

function stopSpeaking() {
  Voice.queue = [];
  if (Voice.abort) { Voice.abort.abort(); Voice.abort = null; }
  if (Voice.audio) {
    if (Voice.audio._stop) Voice.audio._stop();
    Voice.audio.pause();
    Voice.audio = null;
  }
  if ("speechSynthesis" in window) speechSynthesis.cancel();
  speaking = 0;
}

/* После окончания озвучки в hands-free — снова слушаем. */
function maybeHandsFreeListen() {
  if (!state.handsFree || !state.tts || state.sending || state.listening)
    return;
  if (hfTimer) return;
  hfTimer = setTimeout(() => {
    hfTimer = null;
    if (state.handsFree && !state.sending && !state.listening)
      startListening();
  }, 700);
}

/* ---------- Голосовой ввод ----------
   Основной путь: MediaRecorder → POST /api/voice/transcribe (GigaASR/
   Whisper на cloud.ru). Если сервер недоступен — браузерный
   SpeechRecognition. */
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
const hasMediaRecorder = !!(navigator.mediaDevices &&
                            window.MediaRecorder);
let rec = null;               // браузерный SpeechRecognition (фолбэк)
let recFinal = "";
let recAbort = false;
let mediaRec = null;
let recStream = null;
let recChunks = [];
let recTimerInt = null;
let recSeconds = 0;
const MAX_REC_MS = 55000;     // ~4 МБ webm/opus — под лимит Vercel ~4.5 МБ

if (!hasMediaRecorder && !SpeechRec) {
  $("#mic-btn").style.display = "none";
  $("#hf-btn").style.display = "none";
}

function pickRecorderMime() {
  if (!window.MediaRecorder) return "";
  for (const m of ["audio/webm;codecs=opus", "audio/webm",
                   "audio/mp4", "audio/ogg;codecs=opus"])
    if (MediaRecorder.isTypeSupported(m)) return m;
  return "";
}

function setRecHint(text) {
  $("#rec-hint").textContent = text;
  $("#rec-hint").classList.remove("hidden");
}
function hideRecHint() {
  $("#rec-hint").classList.add("hidden");
}
function clearRecTimer() {
  if (recTimerInt) { clearInterval(recTimerInt); recTimerInt = null; }
}

function startRecTimer() {
  recSeconds = 0;
  clearRecTimer();
  recTimerInt = setInterval(() => {
    recSeconds++;
    setRecHint(`Слушаю… говорите (${recSeconds}с)`);
    if (recSeconds * 1000 >= MAX_REC_MS) stopListening(false);
  }, 1000);
}

async function transcribeBlob(blob) {
  const fd = new FormData();
  fd.append("file", blob, "voice.webm");
  const resp = await fetch("api/voice/transcribe", { method: "POST", body: fd });
  if (!resp.ok) {
    let detail = "";
    try { detail = (await resp.json()).detail || ""; } catch (_) {}
    throw new Error(detail || "transcribe " + resp.status);
  }
  return (await resp.json()).text || "";
}

function acceptRecognized(text) {
  if (!text) {
    hideRecHint();
    maybeHandsFreeListen();
    return;
  }
  $("#chat-text").value = text;
  setRecHint(`Распознано: ${text}`);
  // Короткая пауза: текст виден в поле, можно поправить до отправки.
  setTimeout(() => {
    if ($("#chat-text").value.trim() === text) {
      $("#chat-text").value = "";
      sendMessage(text);
    }
    hideRecHint();
  }, 1200);
}

function cleanupRecorder() {
  clearRecTimer();
  if (recStream) {
    recStream.getTracks().forEach((t) => t.stop());
    recStream = null;
  }
  state.listening = false;
  $("#mic-btn").classList.remove("recording");
}

function startServerListening() {
  return navigator.mediaDevices.getUserMedia({ audio: true })
    .then((stream) => {
      recStream = stream;
      const mime = pickRecorderMime();
      mediaRec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      recChunks = [];
      mediaRec.ondataavailable = (e) => {
        if (e.data && e.data.size) recChunks.push(e.data);
      };
      mediaRec.onstop = async () => {
        const type = mediaRec.mimeType || "audio/webm";
        const blob = new Blob(recChunks, { type });
        recChunks = [];
        mediaRec = null;
        cleanupRecorder();
        if (recAbort || !blob.size) {
          recAbort = false;
          hideRecHint();
          maybeHandsFreeListen();
          return;
        }
        recAbort = false;
        setRecHint("Распознаю…");
        try {
          const text = await transcribeBlob(blob);
          acceptRecognized(text);
        } catch (e) {
          setRecHint("Сервер недоступен — пробую браузерное распознавание");
          startBrowserListening();
        }
      };
      mediaRec.start(500);
      state.listening = true;
      $("#mic-btn").classList.add("recording");
      startRecTimer();
      setRecHint("Слушаю… говорите (макс ~60с)");
      $("#chat-text").focus();
    });
}

/* Фолбэк: браузерный SpeechRecognition (Chrome/Edge). */
function startBrowserListening() {
  if (!SpeechRec || state.listening || state.sending) return;
  if (!rec) {
    rec = new SpeechRec();
    rec.lang = "ru-RU";
    rec.interimResults = true;
    rec.continuous = false;
    rec.onresult = (ev) => {
      let interim = "";
      for (const res of ev.results) {
        const t = res[0].transcript;
        if (res.isFinal) recFinal = t;
        else interim += t;
      }
      const shown = (recFinal + " " + interim).trim();
      $("#chat-text").value = shown;
    };
    rec.onend = () => {
      state.listening = false;
      $("#mic-btn").classList.remove("recording");
      hideRecHint();
      const text = (recFinal || $("#chat-text").value).trim();
      recFinal = "";
      if (text && !recAbort) {
        $("#chat-text").value = "";
        sendMessage(text);
      }
      recAbort = false;
      if (state.handsFree && !state.sending)
        maybeHandsFreeListen();
    };
    rec.onerror = (ev) => {
      const fatal = ["not-allowed", "service-not-allowed"].includes(ev.error);
      if (fatal) {
        state.handsFree = false;
        $("#hf-btn").classList.remove("on");
        setRecHint("Нет доступа к микрофону — разрешите его в браузере");
        setTimeout(hideRecHint, 4000);
      }
      // no-speech / aborted — onend всё равно вызовется и перезапустит hf
    };
  }
  try {
    rec.start();
    state.listening = true;
    recAbort = false;
    $("#mic-btn").classList.add("recording");
    setRecHint("Слушаю… говорите");
    $("#chat-text").focus();
  } catch (e) { /* уже запущен */ }
}

function startListening() {
  if (state.listening || state.sending) return;
  if (hasMediaRecorder) {
    startServerListening().catch((e) => {
      const fatal = e && (e.name === "NotAllowedError" ||
                          e.name === "SecurityError");
      setRecHint(fatal
        ? "Нет доступа к микрофону — разрешите его в браузере"
        : "Не удалось записать аудио");
      setTimeout(hideRecHint, 4000);
      if (!fatal && SpeechRec) startBrowserListening();
    });
  } else {
    startBrowserListening();
  }
}

function stopListening(userInitiated) {
  if (mediaRec && mediaRec.state !== "inactive") {
    recAbort = !!userInitiated;
    try { mediaRec.stop(); } catch (e) { /* ignore */ }
    return;
  }
  stopBrowserListening(userInitiated);
}

function stopBrowserListening(userInitiated) {
  if (!rec || !state.listening) return;
  recAbort = !!userInitiated;
  try { rec.stop(); } catch (e) { /* ignore */ }
}

$("#mic-btn").addEventListener("click", () => {
  if (state.listening) stopListening(true);
  else startListening();
});

/* ---------- Переключатели озвучки / hands-free ---------- */
function renderVoiceButtons() {
  $("#tts-btn").classList.toggle("on", state.tts);
  $("#hf-btn").classList.toggle("on", state.handsFree);
}
$("#tts-btn").addEventListener("click", () => {
  state.tts = !state.tts;
  localStorage.setItem("tts", state.tts ? "1" : "0");
  if (!state.tts) {
    stopSpeaking();
    if (state.handsFree) {
      state.handsFree = false;
      stopListening(true);
    }
  }
  renderVoiceButtons();
});
$("#hf-btn").addEventListener("click", () => {
  state.handsFree = !state.handsFree;
  if (state.handsFree && !state.tts) {
    state.tts = true;
    localStorage.setItem("tts", "1");
  }
  if (!state.handsFree) {
    stopListening(true);
    if (hfTimer) { clearTimeout(hfTimer); hfTimer = null; }
  } else if (!state.sending) {
    startListening();
  }
  renderVoiceButtons();
});
renderVoiceButtons();

/* Выбор голоса и скорость — на вкладке «Персонаж».
   Два источника: cloud.ru SaluteSpeech (9 голосов, сервер) и голоса
   браузера (Web Speech API). Значения: "cloud:<id>" / "browser:<uri>". */
let voiceMeta = { default_voice: "Bab-Freespeech", voices: [] };

async function populateVoices() {
  const sel = $("#voice-select");
  sel.innerHTML = "";
  try {
    const v = await api.get("api/voice/voices");
    voiceMeta = v;
    Voice.cloud = !!(v.available && v.voices && v.voices.length);
  } catch (e) {
    Voice.cloud = false;
    voiceMeta = { default_voice: "Bab-Freespeech", voices: [] };
  }
  if (Voice.cloud) {
    const g = document.createElement("optgroup");
    g.label = `cloud.ru · ${voiceMeta.tts_model || "SaluteSpeech"}`;
    for (const vc of voiceMeta.voices) {
      const o = document.createElement("option");
      o.value = "cloud:" + vc.id;
      o.textContent = vc.label;
      g.appendChild(o);
    }
    sel.appendChild(g);
  }
  if ("speechSynthesis" in window) {
    const voices = speechSynthesis.getVoices();
    const g = document.createElement("optgroup");
    g.label = "Браузер (Web Speech)";
    if (!voices.length) {
      const o = document.createElement("option");
      o.textContent = "нет голосов браузера";
      o.disabled = true;
      g.appendChild(o);
    }
    for (const v of voices) {
      const o = document.createElement("option");
      o.value = "browser:" + (v.voiceURI || v.name);
      o.textContent = `${v.name} (${v.lang})`;
      g.appendChild(o);
    }
    sel.appendChild(g);
  }
  sel.disabled = !sel.options.length;
  const saved = localStorage.getItem("tts_voice");
  const known = saved && [...sel.options].some((o) => o.value === saved);
  if (known) {
    sel.value = saved;
  } else if (Voice.cloud) {
    sel.value = "cloud:" + voiceMeta.default_voice;
  } else if (sel.options.length) {
    sel.selectedIndex = 0;
  }
  if (sel.value) localStorage.setItem("tts_voice", sel.value);
}
populateVoices();
if ("speechSynthesis" in window)
  speechSynthesis.onvoiceschanged = populateVoices;
$("#voice-select").addEventListener("change", (e) => {
  localStorage.setItem("tts_voice", e.target.value);
});
$("#voice-rate").value = localStorage.getItem("tts_rate") || "1";
$("#voice-rate-val").textContent =
  parseFloat($("#voice-rate").value).toFixed(1) + "×";
$("#voice-rate").addEventListener("input", (e) => {
  localStorage.setItem("tts_rate", e.target.value);
  $("#voice-rate-val").textContent =
    parseFloat(e.target.value).toFixed(1) + "×";
});

/* ---------- Отправка сообщения ---------- */
let turnSpoken = 0;

async function sendMessage(text) {
  if (state.sending) return;
  state.sending = true;
  turnSpoken = 0;
  stopSpeaking();
  stopListening(true);
  $("#send-btn").disabled = true;
  addMessage("user", text);
  setTyping(true);

  let preview = addMessage("character", "");
  let acc = "";
  try {
    const resp = await fetch("api/chat/stream", {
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
          preview.content.textContent = acc;
          maybeScroll();
        } else if (data.type === "typing") {
          setTyping(true);
        } else if (data.type === "bubble") {
          // финальный бабл; первый заменяет превью из дельт
          if (preview) {
            preview.content.textContent = data.text;
            preview = null;
          } else {
            addMessage("character", data.text);
          }
          setTyping(false);
          if (data.index >= turnSpoken) {
            turnSpoken = data.index + 1;
            speakText(data.text);
          }
        } else if (data.type === "done") {
          if (preview) {
            preview.content.textContent = data.reply || acc;
            preview = null;
          }
          setTyping(false);
          // баблы, которые не озвучились потоком (например, sleepy-путь)
          const bubbles = data.bubbles || [];
          for (let i = turnSpoken; i < bubbles.length; i++)
            speakText(bubbles[i]);
          if (!bubbles.length && data.reply && !turnSpoken)
            speakText(data.reply);
          if (data.reflection)
            addMessage("character", "Заметка про себя: " + data.reflection);
          $("#emotion-label").textContent = data.emotion.label;
          $("#mood-fill").style.left =
            Math.round(((data.emotion.valence + 1) / 2) * 100) + "%";
          paintScene(data.emotion, false);
          loadProfile();           // профиль мог пополниться
          if (data.news && data.news.length) appendNewsCards(data.news);
        }
      }
    }
  } catch (e) {
    if (preview)
      preview.content.textContent =
        (e && e.userText && e.message) ||
        "Не удалось получить ответ. Попробуй ещё раз.";
  }
  setTyping(false);
  state.sending = false;
  $("#send-btn").disabled = false;
  $("#chat-text").focus();
  refreshState();
  maybeHandsFreeListen();
}

$("#chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#chat-text");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendMessage(text);
});

/* ---------- Профиль собеседника ---------- */
function profileChips(style, messages) {
  const chips = [];
  if (!style) return chips;
  if (style.short_rate > 0.55) chips.push("пишет коротко");
  if (style.chars > 0 && style.chars < 60 && messages >= 5)
    chips.push("лаконичен");
  if (style.chars > 220) chips.push("пишет развёрнуто");
  if (style.emoji_rate > 0.4) chips.push("любит эмодзи");
  if (style.emoji_rate < 0.08 && messages >= 5)
    chips.push("без эмодзи");
  if (style.laughter_rate > 0.2) chips.push("шутит");
  if (style.question_rate > 0.5) chips.push("много вопросов");
  if (style.vy_rate > 0.25 && style.vy_rate > style.ty_rate)
    chips.push("на «вы»");
  else if (style.ty_rate > 0.35) chips.push("на «ты»");
  return chips;
}

async function loadProfile() {
  try {
    const { profile: prof, summary } = await api.get("api/profile");
    const box = $("#profile-learned");
    box.innerHTML = "";
    if (!summary.messages) {
      box.innerHTML = '<p class="hint">Пока пусто — пообщайтесь ' +
        "немного, и профиль начнёт заполняться.</p>";
    } else {
      const stat = document.createElement("div");
      stat.className = "profile-stat";
      stat.textContent =
        `Проанализировано сообщений: ${summary.messages}` +
        (summary.first_seen ? ` · с ${fmtDateTime(summary.first_seen)}` : "");
      box.appendChild(stat);

      if (summary.topics.length) {
        const h = document.createElement("div");
        h.className = "profile-stat";
        h.textContent = "Любимые темы:";
        h.style.marginTop = "8px";
        box.appendChild(h);
        const list = document.createElement("div");
        list.className = "profile-topics";
        for (const t of summary.topics) {
          const row = document.createElement("div");
          row.className = "profile-topic";
          row.innerHTML =
            `<span class="topic-name">${t.topic}</span>` +
            `<span class="topic-bar"><div style="width:${Math.round(t.confidence * 100)}%"></div></span>` +
            `<span class="topic-conf">${t.count}×</span>`;
          list.appendChild(row);
        }
        box.appendChild(list);
      }

      const chips = profileChips(summary.style, summary.messages);
      if (chips.length) {
        const h = document.createElement("div");
        h.className = "profile-stat";
        h.textContent = "Стиль переписки:";
        h.style.marginTop = "8px";
        box.appendChild(h);
        const wrap = document.createElement("div");
        wrap.className = "profile-chips";
        for (const c of chips) {
          const chip = document.createElement("span");
          chip.className = "profile-chip";
          chip.textContent = c;
          wrap.appendChild(chip);
        }
        box.appendChild(wrap);
      }

      if (summary.active_hours.length) {
        const h = document.createElement("div");
        h.className = "profile-stat profile-hours";
        h.style.marginTop = "8px";
        h.textContent = "Активнее всего: " +
          summary.active_hours
            .map((a) => `${String(a.hour).padStart(2, "0")}:00 (${a.count})`)
            .join(", ");
        box.appendChild(h);
      }
    }
    // ручная часть
    $("#pf-topics").value = (prof.manual.topics || []).join("\n");
    $("#pf-style").value = prof.manual.style_hint || "";
    $("#pf-notes").value = prof.manual.notes || "";
  } catch (e) { /* ignore */ }
}

$("#save-profile").addEventListener("click", async () => {
  const r = await api.put("api/profile", {
    topics: $("#pf-topics").value.split("\n").map((s) => s.trim())
      .filter(Boolean),
    style_hint: $("#pf-style").value,
    notes: $("#pf-notes").value,
  });
  const note = $("#profile-saved");
  note.classList.remove("hidden");
  setTimeout(() => note.classList.add("hidden"), 2000);
});

$("#reset-profile").addEventListener("click", async () => {
  if (!confirm("Сбросить выученную статистику профиля? " +
               "Ручные правки сохранятся.")) return;
  await api.post("api/profile/reset-learned");
  loadProfile();
});

/* ---------- Новости города ---------- */
async function loadNews(force) {
  const box = $("#news-list");
  if (!force) box.innerHTML = '<p class="hint">Загружаю…</p>';
  try {
    const data = await api.get("api/city-news" + (force ? "?refresh=1" : ""));
    const place = [data.city, data.country].filter(Boolean).join(", ");
    $("#news-place").textContent =
      (place ? `Новости: ${place}. ` : "Новости. ") +
      "Источник — Google News RSS; обновление по таймеру, «демо» — " +
      "офлайн-новости без сети.";
    box.innerHTML = "";
    if (!data.items || !data.items.length) {
      box.innerHTML = '<p class="hint">Лента пуста — попробуйте ' +
        "обновить или задайте город персонажу.</p>";
      return;
    }
    for (const it of data.items) {
      const card = newsCard(it);
      card.classList.add("news-item");
      if (it.ts) {
        const d = document.createElement("div");
        d.className = "news-date";
        d.textContent = fmtDateTime(it.ts);
        card.appendChild(d);
      }
      if (it.demo) {
        const dm = document.createElement("span");
        dm.className = "news-badge demo";
        dm.textContent = "демо";
        card.querySelector(".news-head").appendChild(dm);
      }
      box.appendChild(card);
    }
  } catch (e) {
    box.innerHTML = '<p class="hint">Не удалось загрузить ленту.</p>';
  }
}
$("#refresh-news").addEventListener("click", () => loadNews(true));

/* ---------- Память ---------- */
async function loadMemory() {
  const { memory } = await api.get("api/memory");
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
      await api.post(`api/memory/${m.id}/pin`, { pinned: !m.pinned });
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
  const { diary } = await api.get("api/diary");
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
  const { presets, current } = await api.get("api/persona/gallery");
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
    tag.textContent = p.tagline + (p.city ? ` · ${p.city}` : "");
    const btn = document.createElement("button");
    btn.className = "btn";
    btn.textContent = p.name === current ? "Выбран" : "Выбрать";
    btn.addEventListener("click", async () => {
      if (p.name === current) return;
      if (!confirm(`Сменить персонажа на ${p.name}?`)) return;
      const keep = confirm(
        "Сохранить память диалогов?\nOK — память остаётся, " +
        "Отмена — начать с чистого листа.");
      const r = await api.post("api/persona/select",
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
  const { persona, trait_labels } = await api.get("api/persona");
  $("#p-name").value = persona.name;
  $("#p-style").value = persona.speech_style;
  $("#p-bio").value = persona.bio;
  $("#p-city").value = persona.city || "";
  $("#p-country").value = persona.country || "";
  $("#p-friends").value = (persona.friends || [])
    .map((f) => [f.name, f.role, f.relation].filter(Boolean).join(" — "))
    .join("\n");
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
  const friends = $("#p-friends").value.split("\n")
    .map((s) => s.trim()).filter(Boolean)
    .map((line) => {
      const parts = line.split(/\s+[—–-]\s+/);
      return { name: parts[0] || "", role: parts[1] || "",
               relation: parts[2] || "" };
    })
    .filter((f) => f.name);
  await api.put("api/persona", {
    name: $("#p-name").value,
    traits,
    speech_style: $("#p-style").value,
    bio: $("#p-bio").value,
    city: $("#p-city").value,
    country: $("#p-country").value,
    friends,
  });
  const note = $("#persona-saved");
  note.classList.remove("hidden");
  setTimeout(() => note.classList.add("hidden"), 2000);
  refreshState();
});

/* ---------- Карточка пользователя ---------- */
async function loadUserCard() {
  const { user_card } = await api.get("api/user-card");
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
  await api.put("api/user-card", {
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
  "style:brevity": "Стиль: краткость ответов",
  "style:emoji": "Стиль: эмодзи",
  "style:humor": "Стиль: юмор",
};
const signalName = (name) =>
  name.startsWith("topic:") ? "Тема: " + name.slice(6) : (PARAM_LABELS[name] || name);

async function loadAdaptation() {
  const data = await api.get("api/adaptation");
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
    const oldV = e.old_value === null || e.old_value === undefined
      ? "—" : Number(e.old_value).toFixed(2);
    div.innerHTML =
      `<span class="j-signal">${fmtDateTime(e.ts)} · ${e.signal}</span><br>` +
      `<span>${signalName(e.name)}: ` +
      `<span class="j-val">${oldV} → ${Number(e.new_value).toFixed(2)}</span></span>`;
    j.appendChild(div);
  }
}

$("#reset-adaptation").addEventListener("click", async () => {
  await api.post("api/adaptation/reset");
  loadAdaptation();
  refreshState();
});

/* ---------- Экспорт / импорт / сброс ---------- */
$("#export-btn").addEventListener("click", async () => {
  const data = await api.get("api/export");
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
    const r = await fetch("api/import", {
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
    loadProfile();
    alert("Состояние восстановлено.");
  } catch (err) {
    alert("Файл не читается: " + err.message);
  }
});

$("#reset-all").addEventListener("click", async () => {
  if (!confirm("Полностью сбросить память, диалог, профиль и адаптацию?")) return;
  await api.post("api/reset");
  location.reload();
});

/* ---------- Старт ---------- */
(async () => {
  await refreshState();
  await loadHistory();
  loadProfile();
  setInterval(refreshState, 15000);
  const tab = new URLSearchParams(location.search).get("tab");
  if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
})();

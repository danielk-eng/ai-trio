/* Командная консоль дня: новости (LinUCB), таймлайн дня, привычки (XP). */
"use strict";

const $ = (sel) => document.querySelector(sel);
const api = async (path, opts) => {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = `${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
};
const post = (path, body) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body || {}) });
const fmtTime = (ts) =>
  new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
const fmtDay = (ts) =>
  new Date(ts * 1000).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
const fmtDT = (ts) =>
  new Date(ts * 1000).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const fmtMin = (m) => m >= 60 ? `${Math.floor(m / 60)}ч ${m % 60 ? (m % 60) + "м" : ""}`.trim()
                              : `${m}м`;
const ageStr = (ts) => {
  const h = (Date.now() / 1000 - ts) / 3600;
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} мин назад`;
  if (h < 24) return `${Math.round(h)} ч назад`;
  return `${Math.round(h / 24)} дн назад`;
};
const DOWS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

/* ---------- tabs & theme ---------- */
document.querySelectorAll(".tab").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".tab-page").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    $("#tab-" + b.dataset.tab).classList.add("active");
    if (b.dataset.tab === "adaptation") loadAdaptation();
    if (b.dataset.tab === "digest") loadDigest();
    if (b.dataset.tab === "settings") loadSettings();
    if (b.dataset.tab === "profile") loadProfile();
    if (b.dataset.tab === "fun") loadFun();
    if (b.dataset.tab === "console") loadAll();
  }));

$("#theme-toggle").addEventListener("click", () => {
  const el = document.documentElement;
  const next = el.dataset.theme === "dark" ? "light" : "dark";
  el.dataset.theme = next;
  localStorage.setItem("planner-theme", next);
});
document.documentElement.dataset.theme =
  localStorage.getItem("planner-theme") || "dark";

/* ---------- часы ---------- */
const tickClock = () => {
  $("#clock").textContent =
    new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
};
setInterval(tickClock, 1000); tickClock();

/* ---------- health ---------- */
async function loadHealth() {
  try {
    const h = await api("api/health");
    const b = $("#llm-badge");
    if (h.llm.offline) { b.textContent = "LLM: офлайн"; b.className = "badge offline"; }
    else { b.textContent = "LLM: " + h.llm.model; b.className = "badge online"; }
  } catch {}
}

/* ---------- sparkline ---------- */
function sparkline(svg, values, stroke) {
  const w = 100, h = 30, pad = 2;
  if (!values.length) { svg.innerHTML = ""; return; }
  const max = Math.max(...values, 0.001), min = Math.min(...values, 0);
  const span = Math.max(max - min, 0.001);
  const pts = values.map((v, i) => {
    const x = pad + (i / Math.max(values.length - 1, 1)) * (w - 2 * pad);
    const y = h - pad - ((v - min) / span) * (h - 2 * pad);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.innerHTML =
    `<polyline points="${pts.join(" ")}" fill="none" stroke="${stroke}"
       stroke-width="1.4" stroke-linejoin="round"/>
     <circle cx="${pts[pts.length - 1].split(",")[0]}"
       cy="${pts[pts.length - 1].split(",")[1]}" r="1.8" fill="${stroke}"/>`;
}

/* ==================== НОВОСТИ ==================== */
let newsQ = "", newsSaved = false;

/* Человеческие формулировки вместо весов бандита. */
function whyPhrase(w) {
  const f = w.feature, neg = w.contrib < 0;
  if (f === "profile") return w.label;   // готовая фраза от сервера
  let base;
  if (f.startsWith("topic:"))
    base = `тема «${f.slice(6)}» вам ${neg ? "не близка" : "интересна"}`;
  else if (f === "source:custom")
    base = "ваш личный источник";
  else if (f.startsWith("source:"))
    base = `источник «${f.slice(7)}» ${neg ? "вас разочаровал" : "вам подходит"}`;
  else if (f === "fav")
    base = "есть ваши любимые слова";
  else if (f === "freshness")
    base = "новость свежая";
  else if (f === "length")
    base = "подробная аннотация";
  else base = FEATURE_WORDS[f] || f;
  return base;
}
const FEATURE_WORDS = { bias: "общий фон ваших интересов",
                        cold_start: "вы ещё не ставили оценок — порядок разведочный" };

function avatarLetter(name) {
  const ch = (name || "?").trim().charAt(0).toUpperCase();
  return /[A-Za-zА-Яа-яЁё0-9]/.test(ch) ? ch : "•";
}
const readMinutes = (a) => {
  const words = ((a.summary || "") + " " + a.title).split(/\s+/).length;
  return words ? Math.max(1, Math.round(words / 180)) : 0;
};

function newsStatus(msg) {
  const el = $("#news-status");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 4000);
}

async function loadNews() {
  const list = $("#news-list");
  const params = new URLSearchParams();
  if (newsQ) params.set("q", newsQ);
  if (newsSaved) params.set("saved", "1");
  let data;
  try {
    data = await api("api/news" + (params.size ? "?" + params : ""));
  } catch (e) {
    list.innerHTML = `<div class="news-empty">
      <p>Не удалось загрузить ленту: ${esc(e.message)}</p>
      <button class="btn small" id="news-retry">Обновить</button></div>`;
    $("#news-retry")?.addEventListener("click", loadNews);
    return;
  }
  $("#demo-notice").classList.toggle("hidden", !data.demo);
  const errs = Object.keys(data.errors || {});
  $("#news-errors").innerHTML = errs.length
    ? `<p class="hint">Часть источников не ответила: ${errs.map(esc).join(", ")}</p>` : "";
  sparkline($("#news-spark"), data.articles.slice(0, 24).map((a) => a.score),
            getComputedStyle(document.documentElement)
              .getPropertyValue("--cyan").trim() || "#4fd8e8");
  list.innerHTML = "";
  if (!data.articles.length) {
    list.innerHTML = `<div class="news-empty">
      <p>${newsSaved ? "В закладках пока пусто — сохраняйте новости кнопкой «В закладки»."
                     : newsQ ? `По запросу «${esc(newsQ)}» ничего не нашлось.`
                             : "Лента пока пуста — источники ещё не ответили."}</p>
      <button class="btn small" id="news-empty-refresh">Обновить ленту</button></div>`;
    $("#news-empty-refresh")?.addEventListener("click", refreshNews);
    return;
  }
  for (const a of data.articles) {
    const card = document.createElement("div");
    card.className = "news-card" + (a.feedback ? ` fb-${a.feedback}` : "");
    const srcs = (a.sources || [a.source])
      .map((s) => `<span class="tag src">${esc(s)}</span>`).join("");
    const mins = readMinutes(a);
    const whyItems = (a.why || [])
      .map((w) => `<li>${esc(whyPhrase(w))}</li>`).join("");
    const whyHtml = whyItems
      ? `<details class="news-details"><summary>Почему эта новость выше в ленте</summary>
           <ul class="why-list">${whyItems}</ul>
           <div class="hint">оценка ${a.score} · подробности на вкладке «Адаптация»</div>
         </details>` : "";
    const variants = (a.variants || []).map((v) =>
      `<div>· <a href="${v.link}" target="_blank" rel="noopener">${esc(v.source)}</a>: ${esc(v.title.slice(0, 80))}</div>`).join("");
    const summary = a.summary || "";
    const clamped = summary.length > 220;
    card.innerHTML = `
      <div class="news-meta">
        <span class="src-avatar" title="${esc(a.source)}">${avatarLetter(a.source)}</span>
        ${srcs}
        ${a.dups ? `<span class="tag dup" title="Та же новость у других источников">ещё у ${a.dups} источников</span>` : ""}
        <span class="tag">${esc(a.topic)}</span>
        <span>${ageStr(a.published)}${mins ? ` · ~${mins} мин` : ""}</span>
      </div>
      <div class="news-title"><a href="${a.link}" target="_blank" rel="noopener">${esc(a.title)}</a></div>
      ${summary ? `<p class="news-summary${clamped ? " clamp" : ""}">${esc(summary)}</p>` : ""}
      ${clamped ? `<button class="sum-toggle" data-act="more">ещё</button>` : ""}
      ${whyHtml}
      ${variants ? `<div class="variants">та же новость у других источников:${variants}</div>` : ""}
      <div class="llm-summary hidden" id="sum-${a.id}"></div>
      <div class="news-actions">
        <button class="act act-like ${a.feedback === "like" ? "on" : ""}" data-act="like"
                title="Больше таких новостей">👍 Нравится</button>
        <button class="act act-dislike ${a.feedback === "dislike" ? "on" : ""}" data-act="dislike"
                title="Меньше таких новостей">👎 Не нравится</button>
        <button class="act ${a.feedback === "read" ? "on" : ""}" data-act="read"
                title="Отметить прочитанной">✓ Прочитано</button>
        <button class="act ${a.saved ? "on saved" : ""}" data-act="save"
                title="Сохранить и вернуться позже">🔖 ${a.saved ? "В закладках" : "В закладки"}</button>
        <button class="act" data-act="summary"
                title="Короткое резюме статьи">✎ Кратко</button>
        <button class="act act-hide" data-act="hide"
                title="Больше не показывать такое">✕ Скрыть</button>
        <span class="news-feedback-mark">${a.feedback === "like" ? "вам нравится"
          : a.feedback === "dislike" ? "не нравится" : a.feedback === "read" ? "прочитано" : ""}</span>
      </div>`;
    card.querySelectorAll("[data-act]").forEach((b) =>
      b.addEventListener("click", async () => {
        const act = b.dataset.act;
        if (act === "more") {
          const p = card.querySelector(".news-summary");
          const open = p.classList.toggle("open");
          b.textContent = open ? "свернуть" : "ещё";
          return;
        }
        if (act === "summary") {
          const box = $("#sum-" + a.id);
          box.classList.remove("hidden");
          box.textContent = "…";
          try {
            const r = await post(`api/news/${a.id}/summary`);
            box.textContent = r.summary + (r.offline ? "  (офлайн-резюме)" : "");
          } catch (e) { box.textContent = "Не удалось: " + e.message; }
          return;
        }
        if (act === "save") {
          await post(`api/news/${a.id}/save`);
          newsStatus(a.saved ? "Убрано из закладок" : "Сохранено — найдёте по кнопке ★");
          loadNews();
          return;
        }
        // фидбек распространяется на всю дубль-группу
        await post(`api/news/${a.id}/feedback`,
                   { action: act, ids: a.ids });
        newsStatus(FEEDBACK_WORDS[act] || "Принято");
        loadNews();
      }));
    list.appendChild(card);
  }
}
const FEEDBACK_WORDS = {
  like: "👍 Учтено — таких новостей будет больше",
  dislike: "👎 Учтено — таких новостей будет меньше",
  read: "✓ Отмечено как прочитанное",
  hide: "Новость скрыта",
};

let newsTimer = null;
$("#news-q").addEventListener("input", (e) => {
  clearTimeout(newsTimer);
  newsTimer = setTimeout(() => { newsQ = e.target.value.trim(); loadNews(); }, 300);
});
$("#news-saved").addEventListener("click", () => {
  newsSaved = !newsSaved;
  $("#news-saved").classList.toggle("toggled", newsSaved);
  loadNews();
});
async function refreshNews() {
  $("#news-list").innerHTML = "<p class='hint'>Обновление ленты…</p>";
  try {
    await post("api/news/refresh");
  } catch (e) {
    newsStatus("Не удалось обновить: " + e.message);
  }
  loadNews();
}
$("#refresh-news").addEventListener("click", refreshNews);

/* ==================== ДЕНЬ / ТАЙМЛАЙН ==================== */
let tlWindow = null;   // [t0, t1] окна таймлайна для now-line

async function loadDay() {
  const [fs, upc, stats] = await Promise.all([
    api("api/calendar/freeslots"),
    api("api/events/upcoming?hours=72"),
    api("api/calendar/stats?days=7"),
  ]);
  tlWindow = fs.window;
  const [t0, t1] = fs.window;
  const span = t1 - t0;
  const pos = (ts) => Math.max(0, Math.min(100, (ts - t0) / span * 100));

  // свободные окна
  $("#tl-gaps").innerHTML = fs.free.map((g) =>
    `<div class="tl-gap" style="top:${pos(g.start_ts)}%;height:${pos(g.end_ts) - pos(g.start_ts)}%"
          title="свободно ${fmtTime(g.start_ts)}–${fmtTime(g.end_ts)}">
       ${g.minutes >= 45 ? `свободно ${fmtMin(g.minutes)}` : ""}</div>`).join("");
  // события
  $("#tl-events").innerHTML = "";
  for (const e of fs.busy) {
    const el = document.createElement("div");
    el.className = "tl-ev";
    el.style.top = pos(e.start_ts) + "%";
    el.style.height = Math.max(3, pos(e.end_ts) - pos(e.start_ts)) + "%";
    el.innerHTML = `<span class="t">${fmtTime(e.start_ts)}</span>${esc(e.title)}`;
    el.title = `${e.title} ${fmtTime(e.start_ts)}–${fmtTime(e.end_ts)} — клик: удалить`;
    el.addEventListener("click", async () => {
      if (confirm(`Удалить «${e.title}»?`)) {
        await fetch(`api/events/${e.id}`, { method: "DELETE" });
        loadDay();
      }
    });
    $("#tl-events").appendChild(el);
  }
  // часовые метки и ось
  const h0 = new Date(t0 * 1000).getHours(), h1 = new Date(t1 * 1000).getHours();
  $("#tl-hours").innerHTML = Array.from({ length: h1 - h0 + 1 }, (_, i) => {
    const h = h0 + i;
    return `<div class="tl-h" style="top:${(i / (h1 - h0)) * 100}%">${String(h).padStart(2, "0")}</div>`;
  }).join("");
  $("#tl-axis").innerHTML = `${fmtTime(t0)} — ${fmtTime(t1)}`;

  // статус «сейчас свободно»
  const fn = fs.free_now;
  $("#free-now").innerHTML = fn
    ? (fn.starts
       ? `<span class="dim">сейчас занято ·</span> свободно ${fmtMin(fn.minutes)} с ${fmtTime(fn.starts)}`
       : `свободно ${fmtMin(fn.minutes)} до ${fmtTime(fn.until)}`)
      + ` <span class="dim">· всего свободно ${fmtMin(fs.total_free_min)}</span>`
    : `<span class="dim">окна дня закрыты · всего свободно ${fmtMin(fs.total_free_min)}</span>`;

  moveNowLine();
  sparkline($("#cal-spark"), stats.days.map((d) => d.hours),
            getComputedStyle(document.documentElement)
              .getPropertyValue("--amber").trim() || "#e8b04f");
  $("#cal-spark-label").textContent =
    `занято часов: ${stats.days.map((d) => `${d.dow} ${d.hours}`).join("  ")}`;

  $("#upcoming-list").innerHTML = upc.events.length
    ? upc.events.slice(0, 6).map((e) =>
        `<div class="event-row"><span class="time">${fmtTime(e.start_ts)}</span>
         <span class="grow">${fmtDay(e.start_ts)} — ${esc(e.title)}${e.repeat ? " ↻" : ""}</span></div>`).join("")
    : "<p class='hint'>Ничего не запланировано на 72 часа.</p>";
}

function moveNowLine() {
  const line = $("#now-line");
  if (!tlWindow) return;
  const now = Date.now() / 1000;
  const [t0, t1] = tlWindow;
  if (now < t0 || now > t1) { line.classList.add("hidden"); return; }
  line.classList.remove("hidden");
  line.style.top = ((now - t0) / (t1 - t0) * 100) + "%";
  $("#now-label").textContent = fmtTime(now);
}
setInterval(moveNowLine, 30000);

/* формы календаря */
$("#ev-dows").innerHTML = DOWS.map((d, i) =>
  `<label><input type="checkbox" value="${i}"> ${d}</label>`).join("");
$("#ev-date").valueAsDate = new Date();

$("#ev-create").addEventListener("click", async () => {
  const title = $("#ev-title").value.trim();
  const dateV = $("#ev-date").value;
  const timeV = $("#ev-time").value || "10:00";
  if (!title || !dateV) { alert("Нужны название и дата"); return; }
  const start = new Date(`${dateV}T${timeV}`).getTime() / 1000;
  const dows = [...document.querySelectorAll("#ev-dows input:checked")]
    .map((c) => +c.value);
  await post("api/events", {
    title, start_ts: start,
    end_ts: start + (+$("#ev-dur").value || 60) * 60,
    repeat_weekdays: dows.length ? dows : null,
  });
  $("#ev-title").value = "";
  loadDay();
});

$("#quick-add").addEventListener("click", async () => {
  const text = $("#quick-text").value.trim();
  if (!text) return;
  try {
    const r = await post("api/events/quick", { text });
    const e = r.event;
    $("#quick-status").textContent =
      `Добавлено (${{ llm: "LLM", offline: "офлайн", regex: "regex" }[r.parsed_by] || r.parsed_by}): «${e.title}» — ${fmtDT(e.start_ts)}` +
      (e.repeat_weekdays?.length ? `, повтор: ${e.repeat_weekdays.map((d) => DOWS[d]).join(", ")}` : "");
    $("#quick-text").value = "";
    loadDay();
  } catch (e) {
    $("#quick-status").textContent = "Не разобрал: " + e.message;
  }
});

/* ==================== ПРИВЫЧКИ ==================== */
$("#habit-dows").innerHTML = DOWS.map((d, i) =>
  `<label><input type="checkbox" value="${i}"> ${d}</label>`).join("");
$("#habit-sched").addEventListener("change", (e) => {
  $("#habit-times").classList.toggle("hidden", e.target.value !== "per_week");
  $("#habit-dows").classList.toggle("hidden", e.target.value !== "weekdays");
});

async function loadHabits() {
  const data = await api("api/habits");
  $("#demo-habits").classList.toggle("hidden", !data.demo);
  const xp = data.xp;
  $("#xp-level").textContent = "LVL " + xp.level;
  $("#xp-fill").style.width = Math.round(xp.progress * 100) + "%";
  $("#xp-text").textContent = `${xp.total} XP · ${xp.into}/${xp.span}`;
  $("#habit-hints").innerHTML = data.hints.length
    ? `<div class="notice">По расписанию сегодня: ${data.hints.map((h) => `«${esc(h.name)}»`).join(", ")}</div>`
    : "";
  const list = $("#habit-list");
  list.innerHTML = "";
  const todayDow = (new Date().getDay() + 6) % 7;
  for (const h of data.habits) {
    const card = document.createElement("div");
    card.className = "habit-card";
    const heat = h.heatmap.map((c) =>
      `<i class="${c.future ? "future" : c.done ? "done" : c.marked ? "miss" : ""}${c.day === new Date().toISOString().slice(0, 10) ? " today" : ""}"
          title="${c.day}${c.done ? " ✓" : c.marked ? " пропуск" : ""}"></i>`).join("");
    const bars = h.weekday.map((w) =>
      `<div class="dow-bar-col ${w.dow === todayDow ? "today" : ""}">
         <div class="dow-bar" title="${DOWS[w.dow]}: ${Math.round(w.p * 100)}%"><i style="height:${Math.round(w.p * 100)}%"></i></div>
         <span>${DOWS[w.dow]}</span></div>`).join("");
    card.innerHTML = `
      <div class="habit-top">
        <button class="mark-btn ${h.today_done ? "done" : ""}">${h.today_done ? "✓" : "сделать"}</button>
        <div class="habit-main">
          <div class="habit-name">${esc(h.name)}
            <span class="streak">${h.streak > 1 ? "⌁ " + h.streak : ""}</span></div>
          <div class="habit-sub"><span class="sched">${esc(h.schedule_label)}</span>
            · сегодня ${Math.round(h.weekday[todayDow].p * 100)}%
            ${h.due_today ? "· <b>надо сегодня</b>" : ""}</div>
          <div class="strength-row">
            <div class="strength-bar"><div class="strength-fill" style="width:${Math.round(h.strength * 100)}%"></div></div>
            <span class="strength-val">${Math.round(h.strength * 100)}%</span>
          </div>
        </div>
        <button class="btn small danger" title="Удалить">✕</button>
      </div>
      <div class="heat">${heat}</div>
      <details class="ev-details"><summary>вероятности по дням</summary>
        <div class="dow-bars">${bars}</div></details>`;
    card.querySelector(".mark-btn").addEventListener("click", async () => {
      const r = await post(`api/habits/${h.id}/mark`, { done: !h.today_done });
      if (r.xp_gain > 0) {
        const panel = $("#xp-panel");
        panel.classList.remove("xp-pop");
        void panel.offsetWidth;
        panel.classList.add("xp-pop");
      }
      loadHabits();
    });
    card.querySelector(".danger").addEventListener("click", async () => {
      if (confirm(`Удалить привычку «${h.name}»?`)) {
        await fetch(`api/habits/${h.id}`, { method: "DELETE" });
        loadHabits();
      }
    });
    list.appendChild(card);
  }
  if (!data.habits.length)
    list.innerHTML = "<p class='hint'>Пока нет привычек — добавьте первую.</p>";
}

$("#habit-add").addEventListener("click", async () => {
  const name = $("#habit-name").value.trim();
  if (!name) return;
  const t = $("#habit-sched").value;
  let schedule = { type: "daily" };
  if (t === "weekdays") {
    const days = [...document.querySelectorAll("#habit-dows input:checked")]
      .map((c) => +c.value);
    if (!days.length) { alert("Отметьте дни недели"); return; }
    schedule = { type: "weekdays", days };
  } else if (t === "per_week") {
    schedule = { type: "per_week", times: +$("#habit-times").value || 3 };
  }
  try {
    await post("api/habits", { name, schedule });
    $("#habit-name").value = "";
    loadHabits();
  } catch (e) { alert(e.message); }
});

async function resetDemo() {
  await post("api/demo/reset");
  loadHabits(); loadDay();
}
$("#demo-reset-hab")?.addEventListener("click", resetDemo);
$("#demo-reset")?.addEventListener("click", resetDemo);

/* ==================== ДАЙДЖЕСТ ==================== */
async function loadDigest() {
  const [news, fs, hab, stats] = await Promise.all([
    api("api/news"), api("api/calendar/freeslots"),
    api("api/habits"), api("api/calendar/stats?days=7")]);
  $("#digest-date").textContent =
    new Date().toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" });
  const due = hab.habits.filter((h) => h.due_today);
  $("#digest-grid").innerHTML = `
    <div class="panel c-cyan">
      <h3>Топ новостей</h3>
      ${news.articles.slice(0, 6).map((a) =>
        `<div class="d-line"><b class="mono" style="color:var(--cyan)">${a.score.toFixed(2)}</b>
          <a href="${a.link}" target="_blank" rel="noopener" style="color:var(--text)"> ${esc(a.title.slice(0, 80))}</a>
          <div class="hint" style="margin:2px 0 0">${(a.sources || [a.source]).map(esc).join(" · ")} — ${ageStr(a.published)}</div></div>`).join("")
        || "<p class='hint'>Лента пуста.</p>"}
    </div>
    <div class="panel c-amber">
      <h3>Время сегодня</h3>
      <div class="kv"><span>Событий</span><b>${fs.busy.length}</b></div>
      <div class="kv"><span>Занято</span><b>${fmtMin(Math.round(fs.busy.reduce((s, e) => s + (e.end_ts - e.start_ts) / 60, 0)))}</b></div>
      <div class="kv"><span>Свободно в окне 07–22</span><b>${fmtMin(fs.total_free_min)}</b></div>
      <div class="kv"><span>Сейчас</span><b>${fs.free_now
          ? (fs.free_now.starts ? "занято до " + fmtTime(fs.free_now.starts)
                                : "свободно до " + fmtTime(fs.free_now.until))
          : "—"}</b></div>
      <div class="subhead">Неделя</div>
      ${stats.days.map((d) =>
        `<div class="kv"><span>${d.dow} ${d.date.slice(5)}</span><b>${d.hours} ч · ${d.count} соб.</b></div>`).join("")}
    </div>
    <div class="panel c-green">
      <h3>Привычки и XP</h3>
      <div class="kv"><span>Уровень</span><b>LVL ${hab.xp.level} (${hab.xp.total} XP)</b></div>
      <div class="kv"><span>До следующего</span><b>${hab.xp.into}/${hab.xp.span}</b></div>
      <div class="subhead">К выполнению сегодня (${due.length})</div>
      ${due.map((h) =>
        `<div class="d-line">${esc(h.name)} <span class="hint">— сила ${Math.round(h.strength * 100)}%, серия ${h.streak}</span></div>`).join("")
        || "<p class='hint'>Всё отмечено или нет расписания на сегодня.</p>"}
    </div>`;
}

/* ==================== АДАПТАЦИЯ ==================== */
const DOW_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
function paramLabel(name, labels) {
  if (name.startsWith("bandit:")) {
    const f = name.slice(7);
    return `вес «${(labels && labels[f]) || f}»`;
  }
  if (name.startsWith("habit_p:")) {
    const p = name.split(":");
    const dow = DOW_SHORT[+p[2]] || p[2];
    return `привычка «${p[1]}» в ${dow}`;
  }
  return {
    bandit_theta_norm: "норма весов бандита",
    habit_remind_threshold: "порог напоминаний о привычках",
    habit_xp_total: "суммарный XP привычек",
  }[name] || name;
}

async function loadAdaptation() {
  const d = await api("api/adaptation");
  const weights = [...d.bandit.weights].sort((a, b) => Math.abs(b.theta) - Math.abs(a.theta));
  $("#bandit-table").innerHTML =
    "<tr><th>Признак</th><th>θ</th><th>начало</th></tr>" +
    weights.map((w) => {
      const init = d.initial["bandit:" + w.feature];
      const cls = w.theta > 0.001 ? "w-pos" : w.theta < -0.001 ? "w-neg" : "";
      return `<tr><td>${w.label}</td><td class="num ${cls}">${w.theta.toFixed(3)}</td><td class="num">${(init ?? 0).toFixed(3)}</td></tr>`;
    }).join("");
  const scalar = Object.keys(d.current).filter((k) => !k.startsWith("bandit:"));
  $("#params-table").innerHTML =
    "<tr><th>Параметр</th><th>начальное</th><th>текущее</th></tr>" +
    scalar.map((k) =>
      `<tr><td>${esc(paramLabel(k, d.bandit.labels))}</td><td class="num">${(d.initial[k] ?? "—").toString().slice(0, 8)}</td><td class="num">${d.current[k].toFixed(3)}</td></tr>`).join("");
  $("#habit-probs").innerHTML = d.habits.length
    ? d.habits.map((h) => {
        const todayDow = (new Date().getDay() + 6) % 7;
        return `<div>«${esc(h.name)}» [${esc(h.schedule_label)}]: сегодня (${DOWS[todayDow]}) p=${h.weekday[todayDow].p.toFixed(2)}, сила ${Math.round(h.strength * 100)}%, серия ${h.streak}</div>`;
      }).join("")
    : "Привычек пока нет.";
  $("#journal").innerHTML = d.journal.length
    ? d.journal.map((e) =>
        `<div class="j-row"><span class="j-val">${esc(paramLabel(e.name, d.bandit.labels))}: ${e.old_value === null ? "—" : (+e.old_value).toFixed(3)} → ${(+e.new_value).toFixed(3)}</span> · <span class="j-sig">${esc(e.signal)}</span> · <span class="j-sig">${fmtDT(e.ts)}</span></div>`).join("")
    : "<p class='hint'>Журнал пуст — действия пользователя заполнят его.</p>";
}

$("#ad-reset").addEventListener("click", async () => {
  if (!confirm("Сбросить веса бандита и параметры адаптации к начальным?")) return;
  await post("api/adaptation/reset");
  loadAdaptation();
  loadNews();
});

/* ==================== НАСТРОЙКИ ==================== */
async function loadSettings() {
  const [feedsData, kw] = await Promise.all([
    api("api/feeds"), api("api/keywords")]);
  $("#feed-list").innerHTML = feedsData.feeds.map((f) =>
    `<div class="feed-row ${f.active ? "" : "off"}">
       <span class="tag">${f.builtin ? "built-in" : "custom"}</span>
       <b>${esc(f.name)}</b><span class="url">${esc(f.url)}</span>
       <button class="btn small danger" data-fid="${f.id}">${f.active ? "отключить" : "удалён"}</button>
     </div>`).join("");
  $("#feed-list").querySelectorAll("[data-fid]").forEach((b) =>
    b.addEventListener("click", async () => {
      await fetch(`api/feeds/${b.dataset.fid}`, { method: "DELETE" });
      loadSettings();
    }));
  const chips = (kind, sel) => {
    $("#" + sel).innerHTML = kw.keywords.filter((k) => k.kind === kind).map((k) =>
      `<span class="kw-chip ${kind}">${esc(k.word)}
         <button data-kid="${k.id}">✕</button></span>`).join("")
      || `<span class="hint">пусто</span>`;
    $("#" + sel).querySelectorAll("[data-kid]").forEach((b) =>
      b.addEventListener("click", async () => {
        await fetch(`api/keywords/${b.dataset.kid}`, { method: "DELETE" });
        loadSettings(); loadNews();
      }));
  };
  chips("mute", "kw-mute-list");
  chips("fav", "kw-fav-list");
}

$("#feed-add").addEventListener("click", async () => {
  const url = $("#feed-url").value.trim();
  if (!url) return;
  $("#feed-status").textContent = "Проверяю ленту…";
  try {
    const r = await post("api/feeds",
      { url, name: $("#feed-name").value.trim() || null });
    $("#feed-status").textContent =
      `Подключён «${r.name}» — ${r.items ?? "?"} статей в выдаче.`;
    $("#feed-url").value = ""; $("#feed-name").value = "";
    loadSettings(); loadNews();
  } catch (e) { $("#feed-status").textContent = "Ошибка: " + e.message; }
});

let opmlText = null;
$("#opml-pick").addEventListener("click", () => $("#opml-file").click());
$("#opml-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (!f) return;
  f.text().then((t) => {
    opmlText = t;
    $("#opml-import").disabled = false;
    $("#opml-status").textContent = `Файл «${f.name}» готов к импорту.`;
  });
});
$("#opml-import").addEventListener("click", async () => {
  if (!opmlText) return;
  try {
    const r = await post("api/feeds/opml", { opml: opmlText });
    $("#opml-status").textContent =
      `Импортировано: +${r.added} источников (пропущено ${r.skipped} из ${r.total}).`;
    loadSettings(); loadNews();
  } catch (e) { $("#opml-status").textContent = "Ошибка: " + e.message; }
});

$("#state-export").addEventListener("click", async () => {
  const data = await api("api/export");
  const blob = new Blob([JSON.stringify(data, null, 2)],
    { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "planner-state.json";
  a.click();
  URL.revokeObjectURL(a.href);
  $("#state-status").textContent = "Состояние выгружено в JSON.";
});
$("#state-pick").addEventListener("click", () => $("#state-file").click());
$("#state-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  let data;
  try {
    data = JSON.parse(await f.text());
  } catch (err) {
    $("#state-status").textContent = "Файл не читается: " + err.message;
    return;
  }
  if (!confirm(`Импортировать состояние из «${f.name}»? ` +
               "Текущие данные будут заменены.")) return;
  try {
    const r = await post("api/import", data);
    const total = Object.values(r.imported || {})
      .reduce((a, b) => a + b, 0);
    $("#state-status").textContent =
      `Состояние восстановлено: ${total} записей.`;
    loadSettings(); loadAll(); loadAdaptation();
  } catch (err) {
    $("#state-status").textContent = "Не удалось импортировать: " + err.message;
  }
});

const addKw = async (kind, sel) => {
  const inp = $("#" + sel);
  const word = inp.value.trim();
  if (!word) return;
  try {
    await post("api/keywords", { word, kind });
    inp.value = "";
    loadSettings(); loadNews();
  } catch (e) { alert(e.message); }
};
$("#kw-mute-add").addEventListener("click", () => addKw("mute", "kw-mute-in"));
$("#kw-fav-add").addEventListener("click", () => addKw("fav", "kw-fav-in"));

/* ==================== ПРОФИЛЬ ==================== */
let pfInterests = [];

async function loadProfile() {
  const p = await api("api/profile");
  $("#pf-birth").value = p.birthdate || "";
  pfInterests = p.interests || [];
  renderPfInfo(p);
  renderPfInterests();
}

function renderPfInfo(p) {
  const el = $("#pf-info");
  if (p.set) {
    el.innerHTML = `<div class="kv"><span>Возраст</span><b>${p.age} лет</b></div>
      <div class="kv"><span>Знак зодиака</span><b>${esc(p.zodiac.sign)} (${esc(p.zodiac.period)})</b></div>`;
  } else {
    el.innerHTML = `<p class="hint">Профиль не заполнен — укажите дату
      рождения, чтобы видеть возраст, знак зодиака и гороскоп.</p>`;
  }
}

function renderPfInterests() {
  $("#pf-interests").innerHTML = pfInterests.map((w, i) =>
    `<span class="kw-chip fav">${esc(w)}
       <button data-i="${i}">✕</button></span>`).join("")
    || `<span class="hint">пока пусто</span>`;
  $("#pf-interests").querySelectorAll("[data-i]").forEach((b) =>
    b.addEventListener("click", () => {
      pfInterests.splice(+b.dataset.i, 1);
      renderPfInterests();
    }));
}

$("#pf-interest-add").addEventListener("click", () => {
  const inp = $("#pf-interest-in");
  const w = inp.value.trim();
  if (w && pfInterests.length < 30 &&
      !pfInterests.some((x) => x.toLowerCase() === w.toLowerCase())) {
    pfInterests.push(w.slice(0, 60));
    inp.value = "";
    renderPfInterests();
  }
});
$("#pf-interest-in").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); $("#pf-interest-add").click(); }
});

$("#pf-save").addEventListener("click", async () => {
  const birth = $("#pf-birth").value;
  if (!birth) { $("#pf-status").textContent = "Укажите дату рождения"; return; }
  try {
    const p = await api("api/profile", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ birthdate: birth, interests: pfInterests }) });
    $("#pf-status").textContent = "Сохранено.";
    renderPfInfo(p);
    loadNews();          // лента пересчитывается с новыми интересами
  } catch (e) {
    $("#pf-status").textContent = "Ошибка: " + e.message;
  }
});

/* ==================== РАЗВЛЕЧЕНИЯ ==================== */
let funData = null;

async function loadFun() {
  const [f] = await Promise.all([api("api/fun")]);
  funData = f;
  $("#fun-day").textContent = f.day;
  $("#fun-disclaimer").textContent = f.disclaimer;
  $("#fun-quote").textContent = "«" + f.quote.text + "»";
  $("#fun-quote-author").textContent = "— " + f.quote.author;
  renderHoro(f.horoscope);
  renderTarot(f);
  renderDice(f);
  loadHoroDay();
}

function renderHoro(h) {
  const body = $("#fun-horo-body");
  if (h.available) {
    $("#fun-horo-sign").textContent = "";
    body.innerHTML = `<p style="font-size:14px;line-height:1.6">${esc(h.text)}</p>`;
  } else {
    body.innerHTML = `<p class="hint">Гороскоп строится по знаку зодиака
      из профиля. <a href="#" id="horo-to-profile">Заполнить профиль</a></p>`;
    $("#horo-to-profile")?.addEventListener("click", (e) => {
      e.preventDefault();
      document.querySelector('.tab[data-tab="profile"]').click();
    });
  }
}

async function loadHoroDay() {
  const day = $("#fun-horo-day").value || (funData && funData.day) || "";
  if (!day) return;
  $("#fun-horo-day").value = day;
  try {
    const h = await api("api/fun/horoscope?day=" + day);
    if (h.available) {
      const sign = await api("api/profile");
      $("#fun-horo-sign").textContent = sign.set
        ? `знак: ${sign.zodiac.sign} · ${day}` : "";
      $("#fun-horo-body").innerHTML =
        `<p style="font-size:14px;line-height:1.6">${esc(h.text)}</p>`;
    } else {
      renderHoro(h);
    }
  } catch (e) {
    $("#fun-horo-body").innerHTML = `<p class="hint">Ошибка: ${esc(e.message)}</p>`;
  }
}
$("#fun-horo-day").addEventListener("change", loadHoroDay);

function renderTarot(f) {
  const t = f.tarot;
  $("#tarot-rule").textContent = t.rule;
  $("#tarot-left").textContent = `осталось раскладов сегодня: ${t.remaining}/${t.limit}`;
  $("#tarot-deck-n").textContent = t.deck_size;
  $("#tarot-random").disabled = t.remaining <= 0;
  // колода — выбирается кликом
  $("#tarot-deck").innerHTML = "";
  fetch("api/fun/deck").then((r) => r.json()).then((d) => {
    for (const c of d.cards) {
      const b = document.createElement("button");
      b.className = "deck-card";
      b.textContent = c.name;
      b.title = c.arcana === "major" ? "Старший аркан" : c.suit;
      b.disabled = t.remaining <= 0;
      b.addEventListener("click", () => tarotPick(c.id));
      $("#tarot-deck").appendChild(b);
    }
  }).catch(() => {});
  // история раскладов дня
  const hist = t.draws || [];
  $("#tarot-history").innerHTML = hist.length
    ? hist.map((d, i) =>
        `<div>№${i + 1}: ${d.card ? esc(d.card.name) : "#" + d.card_id}</div>`).join("")
    : "раскладов сегодня ещё не было";
}

async function tarotPick(cardId) {
  try {
    const r = await post("api/fun/tarot", cardId == null
      ? { random: true } : { card_id: cardId });
    if (!r.ok) {
      newsStatus(r.rule || "Лимит исчерпан");
      loadFun();
      return;
    }
    const c = r.card;
    const box = $("#tarot-result");
    box.classList.remove("hidden");
    box.innerHTML = `<div class="tarot-card">
        <div class="tarot-name">${esc(c.name)}</div>
        <div class="tarot-sub">${c.arcana === "major" ? "Старший аркан" : esc(c.suit)}</div>
        <div class="tarot-meaning">${esc(c.meaning)}</div>
      </div>
      <div class="hint">осталось раскладов: ${r.remaining} · ${esc(r.rule)}</div>`;
    loadFun();
  } catch (e) { alert("Таро: " + e.message); }
}
$("#tarot-random").addEventListener("click", () => tarotPick(null));

function renderDice(f) {
  const d = f.dice;
  $("#dice-rule").textContent = d.rule;
  $("#dice-left").textContent = `осталось бросков: ${d.remaining}/${d.limit}`;
  $("#dice-roll").disabled = d.remaining <= 0;
  const sel = $("#dice-sides");
  if (!sel.options.length) {
    for (const s of d.sides_options)
      sel.add(new Option("d" + s, s));
    sel.value = d.default_sides;
  }
  $("#dice-history").innerHTML = d.history.length
    ? d.history.map((h) =>
        `<div>d${h.sides} → <b>${h.value}</b> · ${fmtTime(h.ts)}</div>`).join("")
    : "бросков сегодня ещё не было";
}

$("#dice-roll").addEventListener("click", async () => {
  try {
    const r = await post("api/fun/dice",
                         { sides: +$("#dice-sides").value });
    if (!r.ok) { newsStatus(r.rule || "Лимит исчерпан"); loadFun(); return; }
    const el = $("#dice-result");
    el.textContent = r.value;
    el.classList.remove("dice-pop");
    void el.offsetWidth;
    el.classList.add("dice-pop");
    loadFun();
  } catch (e) { alert("Кубик: " + e.message); }
});

/* ==================== init ==================== */
function loadAll() { loadNews(); loadDay(); loadHabits(); }
loadHealth();
loadAll();
setInterval(loadDay, 60000);   // таймлайн + now-line живут
{
  const tab = new URLSearchParams(location.search).get("tab");
  if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
}

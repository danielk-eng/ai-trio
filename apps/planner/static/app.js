/* Личный дашборд: новости (LinUCB), календарь, привычки, адаптация. */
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
const ageStr = (ts) => {
  const h = (Date.now() / 1000 - ts) / 3600;
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} мин назад`;
  if (h < 24) return `${Math.round(h)} ч назад`;
  return `${Math.round(h / 24)} дн назад`;
};
const DOWS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];

/* ---------- tabs & theme ---------- */
document.querySelectorAll(".tab").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".tab-page").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    $("#tab-" + b.dataset.tab).classList.add("active");
    if (b.dataset.tab === "adaptation") loadAdaptation();
    if (b.dataset.tab === "calendar") loadCalendar();
    if (b.dataset.tab === "habits") loadHabits();
  }));

$("#theme-toggle").addEventListener("click", () => {
  const el = document.documentElement;
  const next = el.dataset.theme === "dark" ? "light" : "dark";
  el.dataset.theme = next;
  localStorage.setItem("planner-theme", next);
});
document.documentElement.dataset.theme =
  localStorage.getItem("planner-theme") || "dark";

/* ---------- health ---------- */
async function loadHealth() {
  const h = await api("/api/health");
  const b = $("#llm-badge");
  if (h.llm.offline) {
    b.textContent = "LLM: офлайн";
    b.className = "badge offline";
  } else {
    b.textContent = "LLM: " + h.llm.model;
    b.className = "badge online";
  }
}

/* ---------- новости ---------- */
async function loadNews() {
  const list = $("#news-list");
  list.innerHTML = "<p class='hint'>Загрузка лент…</p>";
  const data = await api("/api/news");
  $("#demo-notice").classList.toggle("hidden", !data.demo);
  const errs = Object.keys(data.errors || {});
  $("#news-errors").innerHTML = errs.length
    ? `<p class="hint">Не загрузились: ${errs.join(", ")}</p>` : "";
  list.innerHTML = "";
  if (!data.articles.length) {
    list.innerHTML = "<p class='hint'>Лента пуста.</p>";
  }
  const maxScore = Math.max(...data.articles.map((a) => Math.abs(a.score)), 0.001);
  for (const a of data.articles) {
    const card = document.createElement("div");
    card.className = "news-card";
    const chips = a.why.map((w) =>
      `<span class="why-chip ${w.contrib < 0 ? "neg" : ""}" title="${w.feature}: ${w.contrib}">
         ${w.label} ${w.contrib > 0 ? "+" : ""}${w.contrib}</span>`).join("");
    card.innerHTML = `
      <div class="news-meta">
        <span class="tag">${a.source}</span>
        <span class="tag">${a.topic}</span>
        <span>${ageStr(a.published)}</span>
        <span>score ${a.score} (интерес ${a.mean} + разведка ${a.bonus})</span>
      </div>
      <div class="news-title"><a href="${a.link}" target="_blank" rel="noopener">${a.title}</a></div>
      ${a.summary ? `<p class="news-summary">${a.summary}</p>` : ""}
      ${chips ? `<div class="news-why">почему высоко: ${chips}</div>` : ""}
      <div class="llm-summary hidden" id="sum-${a.id}"></div>
      <div class="news-actions">
        <button class="btn small" data-act="like">👍 нравится</button>
        <button class="btn small" data-act="dislike">👎</button>
        <button class="btn small" data-act="read">✓ прочитано</button>
        <button class="btn small" data-act="hide">скрыть</button>
        <button class="btn small" data-act="summary">резюме</button>
        <span class="news-feedback-mark">${a.feedback ? "оценено: " + a.feedback : ""}</span>
      </div>
      <div class="score-bar"><div class="score-fill" style="width:${Math.round(50 + (a.score / (2 * maxScore)) * 100) / 2}%"></div></div>`;
    card.querySelectorAll("[data-act]").forEach((b) =>
      b.addEventListener("click", async () => {
        const act = b.dataset.act;
        if (act === "summary") {
          const box = $("#sum-" + a.id);
          box.classList.remove("hidden");
          box.textContent = "…";
          const r = await post(`/api/news/${a.id}/summary`);
          box.textContent = r.summary + (r.offline ? "  (офлайн)" : "");
          return;
        }
        await post(`/api/news/${a.id}/feedback`, { action: act });
        loadNews(); // порядок пересчитывается после фидбека
      }));
    list.appendChild(card);
  }
}
$("#refresh-news").addEventListener("click", async () => {
  $("#news-list").innerHTML = "<p class='hint'>Обновление лент…</p>";
  await post("/api/news/refresh");
  loadNews();
});

/* ---------- календарь ---------- */
function weekBounds() {
  const now = new Date();
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  const t0 = d.getTime() / 1000;
  return [t0, t0 + 7 * 86400];
}

async function loadCalendar() {
  const [t0, t1] = weekBounds();
  const [evData, upc, stats] = await Promise.all([
    api(`/api/events?t0=${t0}&t1=${t1}`),
    api("/api/events/upcoming?hours=72"),
    api("/api/calendar/stats?days=7"),
  ]);
  const events = evData.events;
  $("#demo-calendar").classList.toggle("hidden", !evData.demo);
  const grid = $("#cal-grid");
  grid.innerHTML = "";
  const todayStr = new Date().toDateString();
  for (let i = 0; i < 7; i++) {
    const dayT = t0 + i * 86400;
    const dayDt = new Date(dayT * 1000);
    const col = document.createElement("div");
    col.className = "cal-day" + (dayDt.toDateString() === todayStr ? " today" : "");
    const evs = events.filter((e) => e.start_ts >= dayT && e.start_ts < dayT + 86400);
    col.innerHTML = `<div class="cal-day-head"><span class="dow">${DOWS[i]}</span><span>${dayDt.getDate()}</span></div>`;
    for (const e of evs) {
      const el = document.createElement("div");
      el.className = "cal-ev";
      el.title = `${e.title} — клик: удалить`;
      el.innerHTML = `<span class="t">${fmtTime(e.start_ts)}</span>${e.title}${e.repeat ? ' <span class="rep">↻</span>' : ""}`;
      el.addEventListener("click", async () => {
        if (confirm(`Удалить «${e.title}»?`)) {
          await fetch(`/api/events/${e.id}`, { method: "DELETE" });
          loadCalendar();
        }
      });
      col.appendChild(el);
    }
    grid.appendChild(col);
  }
  $("#upcoming-list").innerHTML = upc.events.length
    ? upc.events.map((e) =>
        `<div class="event-row"><span class="time">${fmtTime(e.start_ts)}</span>
         <span class="grow">${fmtDay(e.start_ts)} — ${e.title}${e.repeat ? " ↻" : ""}</span></div>`).join("")
    : "<p class='hint'>Ничего не запланировано на ближайшие 72 часа.</p>";
  const maxH = Math.max(...stats.days.map((d) => d.hours), 1);
  $("#stat-bars").innerHTML = stats.days.map((d) =>
    `<div class="stat-col"><div class="stat-bar" style="height:${Math.round((d.hours / maxH) * 80)}px" title="${d.hours} ч"></div><span>${d.dow}</span><span>${d.count}</span></div>`).join("");
  const totalH = stats.days.reduce((s, d) => s + d.hours, 0);
  $("#stat-text").textContent =
    `Событий на неделе: ${stats.days.reduce((s, d) => s + d.count, 0)}, занято ≈ ${totalH.toFixed(1)} ч.`;
}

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
  await post("/api/events", {
    title, start_ts: start,
    end_ts: start + (+$("#ev-dur").value || 60) * 60,
    repeat_weekdays: dows.length ? dows : null,
  });
  $("#ev-title").value = "";
  loadCalendar();
});

$("#quick-add").addEventListener("click", async () => {
  const text = $("#quick-text").value.trim();
  if (!text) return;
  try {
    const r = await post("/api/events/quick", { text });
    const e = r.event;
    $("#quick-status").textContent =
      `Добавлено (${{ llm: "LLM", offline: "офлайн", regex: "regex" }[r.parsed_by] || r.parsed_by}): «${e.title}» — ${fmtDT(e.start_ts)}` +
      (e.repeat_weekdays?.length ? `, повтор: ${e.repeat_weekdays.map((d) => DOWS[d]).join(", ")}` : "");
    $("#quick-text").value = "";
    loadCalendar();
  } catch (e) {
    $("#quick-status").textContent = "Не разобрал: " + e.message;
  }
});

/* ---------- привычки ---------- */
async function loadHabits() {
  const data = await api("/api/habits");
  $("#demo-habits").classList.toggle("hidden", !data.demo);
  $("#habit-hints").innerHTML = data.hints.length
    ? `<div class="notice">Сегодня обычно выполняете: ${data.hints.map((h) => `«${h.name}» (${Math.round(h.p * 100)}%)`).join(", ")} — стоит отметить.</div>`
    : "";
  const list = $("#habit-list");
  list.innerHTML = "";
  const todayDow = (new Date().getDay() + 6) % 7;
  for (const h of data.habits) {
    const card = document.createElement("div");
    card.className = "habit-card";
    const bars = h.weekday.map((w) =>
      `<div class="dow-bar-col ${w.dow === todayDow ? "today" : ""}">
         <div class="dow-bar" title="${DOWS[w.dow]}: ${Math.round(w.p * 100)}% (${w.n} отм.)"><i style="height:${Math.round(w.p * 100)}%"></i></div>
         <span>${DOWS[w.dow]}</span></div>`).join("");
    card.innerHTML = `
      <button class="btn mark-btn ${h.today_done ? "done" : ""}">${h.today_done ? "✓ сделано" : "сделано"}</button>
      <div class="habit-main">
        <div class="habit-name">${h.name} <span class="streak">${h.streak > 1 ? "· серия " + h.streak + " дн" : ""}</span></div>
        <div class="habit-sub">вероятность сегодня: ${Math.round(h.weekday[todayDow].p * 100)}% · всего по истории: ${Math.round(h.overall_p * 100)}%</div>
        <div class="dow-bars">${bars}</div>
      </div>
      <button class="btn small danger" title="Удалить">✕</button>`;
    card.querySelector(".mark-btn").addEventListener("click", async () => {
      await post(`/api/habits/${h.id}/mark`, { done: !h.today_done });
      loadHabits();
    });
    card.querySelector(".danger").addEventListener("click", async () => {
      if (confirm(`Удалить привычку «${h.name}»?`)) {
        await fetch(`/api/habits/${h.id}`, { method: "DELETE" });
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
  await post("/api/habits", { name });
  $("#habit-name").value = "";
  loadHabits();
});

async function resetDemo() {
  await post("/api/demo/reset");
  loadHabits();
  loadCalendar();
}
$("#demo-reset-cal")?.addEventListener("click", resetDemo);
$("#demo-reset-hab")?.addEventListener("click", resetDemo);

/* ---------- адаптация ---------- */
async function loadAdaptation() {
  const d = await api("/api/adaptation");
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
      `<tr><td>${k}</td><td class="num">${(d.initial[k] ?? "—").toString().slice(0, 8)}</td><td class="num">${d.current[k].toFixed(3)}</td></tr>`).join("");
  $("#habit-probs").innerHTML = d.habits.length
    ? d.habits.map((h) => {
        const todayDow = (new Date().getDay() + 6) % 7;
        return `<div>«${h.name}»: сегодня (${DOWS[todayDow]}) p=${h.weekday[todayDow].p.toFixed(2)}, всего p=${h.overall_p.toFixed(2)}, серия ${h.streak} дн</div>`;
      }).join("")
    : "Привычек пока нет.";
  $("#journal").innerHTML = d.journal.length
    ? d.journal.map((e) =>
        `<div class="j-row"><span class="j-val">${e.name}: ${e.old_value === null ? "—" : (+e.old_value).toFixed(3)} → ${(+e.new_value).toFixed(3)}</span> · <span class="j-sig">${e.signal}</span> · <span class="j-sig">${fmtDT(e.ts)}</span></div>`).join("")
    : "<p class='hint'>Журнал пуст — действия пользователя заполнят его.</p>";
}

$("#ad-reset").addEventListener("click", async () => {
  if (!confirm("Сбросить веса бандита и параметры адаптации к начальным?")) return;
  await post("/api/adaptation/reset");
  loadAdaptation();
  loadNews();
});

/* ---------- сайдбар-виджет ---------- */
async function loadSidebar() {
  try {
    const [upc, hab] = await Promise.all([
      api("/api/events/upcoming?hours=24"), api("/api/habits")]);
    $("#sb-upcoming").innerHTML = upc.events.length
      ? upc.events.slice(0, 3).map((e) => `<div class="widget-line">◷ ${fmtDT(e.start_ts)} — ${e.title}</div>`).join("")
      : "<div class='widget-line dim'>событий на 24 ч нет</div>";
    $("#sb-habits").innerHTML = hab.hints.length
      ? hab.hints.map((h) => `<div class="widget-line">☑ «${h.name}» — сегодня обычно да (${Math.round(h.p * 100)}%)</div>`).join("")
      : "<div class='widget-line dim'>подсказок по привычкам нет</div>";
  } catch {}
}

/* ---------- init ---------- */
loadHealth();
loadNews();
loadSidebar();
setInterval(loadSidebar, 60000);
// глубокая ссылка: ?tab=news|calendar|habits|adaptation
{
  const tab = new URLSearchParams(location.search).get("tab");
  if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
}

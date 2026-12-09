/* Фабрика опросников: темы Wikipedia → викторина → адаптация. */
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
const fmtDT = (ts) =>
  new Date(ts * 1000).toLocaleString("ru-RU",
    { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const GEN_LABEL = { llm: "LLM", offline: "офлайн", "offline-fallback": "офлайн*" };
const DIFF_LABEL = (d) => d < 0.35 ? "лёгкая" : d > 0.65 ? "сложная" : "средняя";

/* ---------- tabs & theme ---------- */
function showTab(name) {
  document.querySelectorAll(".tab").forEach((x) =>
    x.classList.toggle("active", x.dataset.tab === name));
  document.querySelectorAll(".tab-page").forEach((x) =>
    x.classList.toggle("active", x.id === "tab-" + name));
}
document.querySelectorAll(".tab").forEach((b) =>
  b.addEventListener("click", () => {
    showTab(b.dataset.tab);
    if (b.dataset.tab === "adaptation") loadAdaptation();
    if (b.dataset.tab === "history") loadHistory();
  }));

$("#theme-toggle").addEventListener("click", () => {
  const el = document.documentElement;
  const next = el.dataset.theme === "dark" ? "light" : "dark";
  el.dataset.theme = next;
  localStorage.setItem("quiz-theme", next);
});
document.documentElement.dataset.theme =
  localStorage.getItem("quiz-theme") || "dark";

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
  $("#sb-llm").textContent = h.llm.offline
    ? "Генерация: офлайн-шаблоны" : "Генерация: " + h.llm.model;
  $("#sb-trends").textContent = h.trends.demo
    ? "Темы: демо-набор" : `Темы: Wikipedia ${h.trends.day}`;
}

/* ---------- темы ---------- */
async function loadTopics() {
  const list = $("#topics-list");
  list.innerHTML = "<p class='hint'>Загрузка тем…</p>";
  const data = await api("/api/topics");
  $("#demo-notice").classList.toggle("hidden", !data.demo);
  $("#trend-day").textContent = data.day || "—";
  $("#sb-trends").textContent = data.demo
    ? "Темы: демо-набор" : `Темы: Wikipedia ${data.day}`;
  if (data.error) $("#demo-notice").textContent =
    "Wikipedia недоступна — показан демо-набор тем из фикстур.";
  const grid = document.createElement("div");
  grid.className = "topics-grid";
  for (const t of data.topics) {
    const card = document.createElement("div");
    card.className = "topic-card";
    card.innerHTML = `
      <div class="topic-title">${t.title}</div>
      <div class="topic-meta">#${t.rank} · ${t.views.toLocaleString("ru-RU")} просмотров</div>
      <div class="interest-bar"><div class="interest-fill" style="width:${Math.round(t.interest * 100)}%"></div></div>
      <div class="interest-label">интерес: ${Math.round(t.interest * 100)}%</div>
      <button class="btn primary small">Создать викторину</button>`;
    card.querySelector("button").addEventListener("click", (e) =>
      startQuiz(t.article, e.target));
    grid.appendChild(card);
  }
  list.innerHTML = "";
  list.appendChild(grid);
}
$("#refresh-topics").addEventListener("click", async () => {
  $("#topics-list").innerHTML = "<p class='hint'>Обновление трендов…</p>";
  await post("/api/topics/refresh");
  loadTopics();
});
$("#custom-create").addEventListener("click", (e) => {
  const topic = $("#custom-topic").value.trim();
  if (topic) startQuiz(topic, e.target);
});
$("#custom-topic").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#custom-create").click();
});

/* ---------- викторина ---------- */
let quiz = null, qIndex = 0, answers = [], answered = false;

async function startQuiz(topic, btn) {
  btn.disabled = true;
  btn.textContent = "Генерация…";
  try {
    quiz = await post("/api/quizzes", { topic });
  } catch (e) {
    alert("Не удалось создать викторину: " + e.message);
    return;
  } finally {
    btn.disabled = false;
    btn.textContent = "Создать викторину";
  }
  $("#custom-topic").value = "";
  qIndex = 0;
  answers = new Array(quiz.questions.length).fill(null);
  $("#quiz-empty").classList.add("hidden");
  $("#quiz-result").classList.add("hidden");
  $("#quiz-play").classList.remove("hidden");
  $("#quiz-title").textContent = "«" + quiz.title + "»";
  $("#quiz-gen").textContent = GEN_LABEL[quiz.generator] || quiz.generator;
  showTab("quiz");
  renderQuestion();
}

function renderQuestion() {
  const q = quiz.questions[qIndex];
  answered = false;
  $("#q-bar").style.width = `${(qIndex / quiz.questions.length) * 100}%`;
  $("#q-counter").textContent =
    `Вопрос ${qIndex + 1} из ${quiz.questions.length} · сложность «${DIFF_LABEL(quiz.difficulty)}»`;
  const box = $("#question-box");
  const card = document.createElement("div");
  card.className = "question-card";
  card.innerHTML = `
    <div class="q-tags">
      <span class="q-tag">${q.qtype}</span>
      <span class="q-tag">сложность ${"★".repeat(q.difficulty)}</span>
    </div>
    <div class="q-text">${q.question}</div>
    <div class="opts"></div>
    <div class="q-explain hidden"></div>
    <div class="q-nav"><button class="btn primary" id="q-next" disabled>
      ${qIndex + 1 === quiz.questions.length ? "Завершить" : "Далее"}</button></div>`;
  const opts = card.querySelector(".opts");
  q.options.forEach((opt) => {
    const b = document.createElement("button");
    b.className = "opt-btn";
    b.textContent = opt;
    b.addEventListener("click", async () => {
      if (answered) return;
      answered = true;
      answers[qIndex] = opt;
      const r = await post(`/api/quizzes/${quiz.id}/check`,
                           { index: qIndex, chosen: opt });
      opts.querySelectorAll(".opt-btn").forEach((x) => {
        x.disabled = true;
        if (x.textContent === r.answer) x.classList.add("correct");
      });
      if (!r.correct) b.classList.add("wrong");
      const ex = card.querySelector(".q-explain");
      ex.classList.remove("hidden");
      ex.innerHTML =
        `<div class="verdict ${r.correct ? "ok" : "no"}">${r.correct ? "Верно!" : "Неверно — правильный ответ: «" + r.answer + "»"}</div>` +
        (r.explanation ? `<div>${r.explanation}</div>` : "");
      card.querySelector("#q-next").disabled = false;
    });
    opts.appendChild(b);
  });
  card.querySelector("#q-next").addEventListener("click", () => {
    if (qIndex + 1 === quiz.questions.length) finishQuiz();
    else { qIndex += 1; renderQuestion(); }
  });
  box.innerHTML = "";
  box.appendChild(card);
}

async function finishQuiz() {
  const res = await post(`/api/quizzes/${quiz.id}/submit`, { answers });
  $("#quiz-play").classList.add("hidden");
  const box = $("#quiz-result");
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="result-head">
      <div class="result-score">${res.score}/${res.total}</div>
      <div>
        <div>Результат: ${Math.round(res.accuracy * 100)}% верных</div>
        <div class="result-sub">Сложность следующих викторин: ${res.difficulty_level}</div>
      </div>
      <button class="btn" id="res-back" style="margin-left:auto">К темам</button>
    </div>
    <h3 style="margin:0 0 10px">Разбор</h3>
    <div id="review"></div>`;
  $("#review").innerHTML = res.results.map((r) => `
    <div class="review-item">
      <div class="rq">${r.i + 1}. ${r.question} <span class="q-tag">${r.qtype}</span></div>
      <div class="ra ${r.correct ? "ok" : "no"}">${r.correct ? "✓" : "✗"} ваш ответ: ${r.chosen ?? "—"}</div>
      ${r.correct ? "" : `<div class="ra ok">правильно: ${r.answer}</div>`}
      ${r.explanation ? `<div class="exp">${r.explanation}</div>` : ""}
    </div>`).join("");
  $("#res-back").addEventListener("click", () => {
    showTab("topics");
    loadTopics();
  });
  quiz = null;
}

/* ---------- история ---------- */
async function showReview(id, title = "") {
  const r = await api(`/api/quizzes/${id}/result`);
  $("#history-detail").innerHTML = `
    <h3 style="margin:14px 0 10px">Разбор «${title}» — ${r.score}/${r.total}</h3>` +
    r.results.map((x) => `
      <div class="review-item">
        <div class="rq">${x.i + 1}. ${x.question}</div>
        <div class="ra ${x.correct ? "ok" : "no"}">${x.correct ? "✓" : "✗"} ваш ответ: ${x.chosen ?? "—"}</div>
        ${x.correct ? "" : `<div class="ra ok">правильно: ${x.answer}</div>`}
        ${x.explanation ? `<div class="exp">${x.explanation}</div>` : ""}
      </div>`).join("");
  $("#history-detail").scrollIntoView({ behavior: "smooth" });
}

async function loadHistory() {
  const data = await api("/api/history");
  const list = $("#history-list");
  $("#history-detail").innerHTML = "";
  if (!data.quizzes.length) {
    list.innerHTML = "<p class='hint'>Викторин пока нет.</p>";
    return;
  }
  list.innerHTML = "";
  for (const q of data.quizzes) {
    const row = document.createElement("div");
    row.className = "hist-card";
    const score = q.last === null ? "—"
      : `${Math.round(q.last * 100)}%`;
    const cls = q.last === null ? "" : q.last >= 0.6 ? "good" : "bad";
    row.innerHTML = `
      <div class="hist-title">${q.title}</div>
      <span class="gen-tag">${GEN_LABEL[q.generator] || q.generator}</span>
      <span class="hist-meta">${q.questions} вопр. · ${fmtDT(q.created_ts)} · попыток: ${q.attempts}</span>
      <span class="hist-score ${cls}">${score}</span>
      <button class="btn small" data-act="again">ещё раз</button>
      ${q.attempts ? '<button class="btn small" data-act="review">разбор</button>' : ""}`;
    row.querySelector('[data-act="again"]').addEventListener("click", async (e) => {
      e.target.disabled = true;
      quiz = await api(`/api/quizzes/${q.id}`);
      qIndex = 0;
      answers = new Array(quiz.questions.length).fill(null);
      $("#quiz-empty").classList.add("hidden");
      $("#quiz-result").classList.add("hidden");
      $("#quiz-play").classList.remove("hidden");
      $("#quiz-title").textContent = "«" + quiz.title + "»";
      $("#quiz-gen").textContent = GEN_LABEL[quiz.generator] || quiz.generator;
      showTab("quiz");
      renderQuestion();
    });
    const rv = row.querySelector('[data-act="review"]');
    if (rv) rv.addEventListener("click", () => showReview(q.id, q.title));
    list.appendChild(row);
  }
}

/* ---------- адаптация ---------- */
async function loadAdaptation() {
  const d = await api("/api/adaptation");
  $("#sb-diff").textContent =
    `Сложность: ${d.difficulty_level} · викторин: ${d.stats.quizzes}`;
  $("#types-table").innerHTML =
    "<tr><th>Параметр</th><th>начальное</th><th>текущее</th><th>точность</th></tr>" +
    `<tr><td>difficulty_level</td><td class="num">${d.initial.difficulty_level}</td>` +
    `<td class="num w-pos">${d.difficulty_level}</td><td class="num">—</td></tr>` +
    d.types.map((t) => {
      const acc = t.n ? `${Math.round(100 * t.ok / t.n)}% (${t.ok}/${t.n})` : "—";
      const cls = t.weight > 1.01 ? "w-pos" : t.weight < 0.99 ? "w-neg" : "";
      return `<tr><td>тип «${t.type}»</td><td class="num">${d.initial["qtype:" + t.type]}</td>` +
             `<td class="num ${cls}">${t.weight}</td><td class="num">${acc}</td></tr>`;
    }).join("");
  if (d.topics.length) {
    $("#topics-empty").textContent = "";
    $("#topics-table").innerHTML =
      "<tr><th>Тема</th><th>интерес</th></tr>" +
      d.topics.map((t) =>
        `<tr><td>${t.topic}</td><td class="num ${t.interest > 0.5 ? "w-pos" : t.interest < 0.5 ? "w-neg" : ""}">${t.interest}</td></tr>`).join("");
  } else {
    $("#topics-table").innerHTML = "";
    $("#topics-empty").textContent =
      "Интересы к темам появятся после первой викторины.";
  }
  $("#journal").innerHTML = d.journal.length
    ? d.journal.map((e) =>
        `<div class="j-row"><span class="j-val">${e.name}: ${e.old_value === null ? "—" : (+e.old_value).toFixed(3)} → ${(+e.new_value).toFixed(3)}</span> · <span class="j-sig">${e.signal}</span> · <span class="j-sig">${fmtDT(e.ts)}</span></div>`).join("")
    : "<p class='hint'>Журнал пуст — ответы на вопросы заполнят его.</p>";
  $("#memory-log").innerHTML = d.memory.length
    ? d.memory.map((m) =>
        `<div class="j-row"><span class="j-sig">${m.text}</span> · <span class="j-sig">${fmtDT(m.ts)}</span></div>`).join("")
    : "<p class='hint'>Пока пусто.</p>";
}

$("#ad-reset").addEventListener("click", async () => {
  if (!confirm("Сбросить сложность, веса типов и интересы к темам?")) return;
  await post("/api/adaptation/reset");
  loadAdaptation();
  loadTopics();
});

/* ---------- init ---------- */
loadHealth();
loadTopics();
// глубокие ссылки: ?tab=topics|quiz|history|adaptation,
// ?quiz=<id>&i=<n>&choose=<вариант> — прохождение вопроса,
// ?review=<id> — разбор завершённой викторины в истории.
{
  const qp = new URLSearchParams(location.search);
  const tab = qp.get("tab");
  const reviewId = +(qp.get("review") || 0);
  if (reviewId) {
    // разбор: сначала догружаем историю (она чистит #history-detail),
    // потом показываем разбор — иначе loadHistory затрёт его
    showTab("history");
    loadHistory().then(() => showReview(reviewId));
  } else if (tab) {
    document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
  }
  const qid = +(qp.get("quiz") || 0);
  if (qid) {
    api(`/api/quizzes/${qid}`).then(async (q) => {
      quiz = q;
      qIndex = +(qp.get("i") || 0);
      answers = new Array(q.questions.length).fill(null);
      $("#quiz-empty").classList.add("hidden");
      $("#quiz-result").classList.add("hidden");
      $("#quiz-play").classList.remove("hidden");
      $("#quiz-title").textContent = "«" + q.title + "»";
      $("#quiz-gen").textContent = GEN_LABEL[q.generator] || q.generator;
      showTab("quiz");
      renderQuestion();
      const choose = qp.get("choose");
      if (choose) {
        const btns = [...document.querySelectorAll(".opt-btn")];
        (btns.find((b) => b.textContent === choose) || btns[0])?.click();
      }
    }).catch(() => {});
  }
}

"use strict";

const get = id => document.getElementById(id);
const form = get("import");
const filters = get("filters");
const stages = {LEAD_REVIEW: "У руководителя", FINANCE_REVIEW: "Финансовое согласование"};
const states = {...stages, APPROVED: "Согласована", REJECTED: "Отклонена", NEEDS_WORK: "На доработке"};
const decisions = {SUBMIT: "Отправлена", APPROVE: "Согласовано", RETURN: "Возвращена",
  REJECT: "Отклонено", RESUBMIT: "Отправлена повторно"};
const actors = {author: "Автор", lead: "Руководитель", finance: "Финансовый согласующий"};
const numbers = new Intl.NumberFormat("ru", {maximumFractionDigits: 2});
const dates = new Intl.DateTimeFormat("ru", {dateStyle: "short", timeStyle: "short", timeZone: "UTC"});
let imports = [];
let active;
let responseNumber = 0;
let traceNumber = 0;
let scope = new URLSearchParams();
let page = 1;

function item(tag, value = "", css = "") {
  const node = document.createElement(tag);
  node.textContent = value;
  if (css) node.className = css;
  return node;
}

function notify(message, error = false) {
  get("status").textContent = message;
  get("status").classList.toggle("error", error);
}

async function api(path, data) {
  const response = await fetch(path, data === undefined ? undefined : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  const result = response.headers.get("content-type")?.includes("json") ? await response.json() : {};
  if (!response.ok) throw new Error(result.message || "Не удалось выполнить запрос.");
  return result;
}

function number(value, suffix = "") {
  return value === null ? "—" : numbers.format(value) + suffix;
}

function date(value) {
  return value ? dates.format(new Date(value)) : "—";
}

function renderHistory() {
  const history = get("history");
  history.replaceChildren();
  if (!imports.length) history.append(item("p", "Загрузок пока нет.", "muted"));
  for (const entry of imports) {
    const button = item("button", entry.name, "secondary history-entry");
    button.type = "button";
    if (entry.id === active) button.setAttribute("aria-current", "true");
    button.append(item("small", "Срез " + date(entry.as_of) + " UTC"));
    button.addEventListener("click", () => select(entry.id));
    history.append(button);
  }
}

async function loadHistory() {
  imports = await api("/api/imports");
  renderHistory();
}

async function select(id) {
  active = id;
  scope = new URLSearchParams();
  filters.reset();
  page = 1;
  notify("");
  renderHistory();
  return show();
}

async function show() {
  const number = ++responseNumber;
  const trace = ++traceNumber;
  get("timeline").hidden = true;
  const params = new URLSearchParams(scope);
  params.set("page", page);
  try {
    const result = await api("/api/imports/" + active + "?" + params);
    if (number !== responseNumber) return false;
    render(result);
    return true;
  } catch (error) {
    if (number === responseNumber && trace === traceNumber) notify(error.message, true);
    return false;
  }
}

function render(result) {
  const stats = result.total;
  get("report-name").textContent = result.import.name;
  get("snapshot").textContent = "Срез " + date(result.import.as_of) + " UTC";
  get("export").href = "/api/imports/" + active + "/export?" + scope;
  const rate = stats.closed ? stats.closed_late * 100 / stats.closed : null;
  get("metrics").replaceChildren(...[
    ["Закрытые этапы", number(stats.closed)], ["Медиана", number(stats.median_hours, " ч")],
    ["P90", number(stats.p90_hours, " ч")], ["Доля просрочек", number(rate, "%")],
    ["Открытые с просрочкой", number(stats.waiting_late) + " из " + number(stats.waiting)],
    ["Самое долгое открытое ожидание", number(stats.oldest_hours, " ч")],
  ].map(([label, value]) => {
    const tile = item("div", "", "metric");
    tile.append(item("strong", value), item("span", label));
    return tile;
  }));
  get("breakdown").replaceChildren();
  for (const group of result.stages) {
    const card = item("div", "", "chart");
    const count = group.closed ? group.closed_late + " из " + group.closed : "Закрытых этапов нет";
    card.append(item("strong", stages[group.stage]));
    if (group.closed) {
      const meter = item("meter");
      meter.max = group.closed;
      meter.value = group.closed_late;
      meter.setAttribute("aria-label", stages[group.stage] + " · закрыто с просрочкой " + count);
      card.append(meter);
    }
    card.append(item("p", group.closed ? "Закрыто с просрочкой " + count : count),
      item("small", "Открыто с просрочкой " + group.waiting_late + " из " + group.waiting));
    get("breakdown").append(card);
  }
  if (!result.stages.length) get("breakdown").append(item("p", "Этапов по выбранным условиям нет.", "muted"));
  renderQuality(result.import.quality);
  renderRows(result.rows, stats.closed + stats.waiting);
  get("report").hidden = false;
  get("empty").hidden = true;
}

function renderQuality(quality) {
  get("counts").textContent = [
    "Строк в файле · " + quality.rows, "Принято · " + quality.accepted,
    "Точных дублей · " + quality.duplicates, "Исключено · " + quality.excluded,
    "Заявок принято · " + quality.requests, "Заявок исключено · " + quality.excluded_requests,
  ].join("   |   ");
  const issues = get("issues");
  issues.replaceChildren(...quality.issues.map(issue =>
    item("li", [issue.request_id, issue.line && ("строка " + issue.line), issue.message].filter(Boolean).join(" · "))));
  if (quality.issue_count > quality.issues.length) issues.append(item("li",
    "Показано " + quality.issues.length + " из " + quality.issue_count + " замечаний."));
}

function renderRows(rows, total) {
  const body = get("rows");
  body.replaceChildren();
  for (const row of rows) {
    const tr = body.insertRow();
    const button = item("button", row.request_id, "secondary");
    button.type = "button";
    button.addEventListener("click", () => timeline(row.request_id));
    tr.insertCell().append(button, item("small", " · версия " + row.revision));
    for (const value of [
      stages[row.stage], date(row.entered_at), number(row.hours),
      (row.exited_at ? "Закрыт" : "Открыт") + (row.breached ? " · просрочка" : " · в срок"),
    ]) tr.insertCell().textContent = value;
  }
  const pages = Math.ceil(total / 50);
  get("rows-empty").hidden = rows.length > 0;
  get("rows-wrap").hidden = rows.length === 0;
  get("pager").hidden = pages <= 1;
  get("prev").disabled = page <= 1;
  get("next").disabled = page >= pages;
  get("page-info").textContent = "Страница " + page + " из " + pages;
}

async function timeline(id) {
  const attempt = ++traceNumber;
  try {
    const events = await api("/api/imports/" + active + "/requests/" + encodeURIComponent(id));
    if (attempt !== traceNumber) return;
    get("timeline-title").textContent = "История заявки " + id;
    const list = get("timeline-events");
    list.replaceChildren();
    for (const event of events) {
      const row = item("li");
      const time = item("time", date(event.occurred_at) + " UTC");
      time.dateTime = event.occurred_at;
      row.append(item("strong", decisions[event.decision] + " · " + states[event.state]),
        time, item("span", actors[event.actor]));
      if (event.deadline) row.append(item("small", " · срок " + date(event.deadline) + " UTC"));
      list.append(row);
    }
    get("timeline").hidden = false;
    get("timeline").focus();
  } catch (error) {
    if (attempt === traceNumber) notify(error.message, true);
  }
}

function useData(name, text, asOf = "") {
  get("name").value = name.slice(0, 160);
  get("text").value = text;
  get("as-of").value = asOf.replace(/Z$/, "");
  get("file-status").textContent = "Журнал загружен. Сформируйте отчёт.";
}

get("file").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.size > 2_000_000) throw new Error("Выберите CSV размером до 2 МБ.");
    const text = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
    useData(file.name, text);
  } catch (error) {
    notify(error instanceof TypeError ? "Сохраните файл в UTF-8." : error.message, true);
  } finally { event.target.value = ""; }
});

get("demo").addEventListener("click", async () => {
  try {
    const example = await api("/api/example");
    useData(example.name, example.text, example.as_of);
    get("name").focus();
  } catch (error) { notify(error.message, true); }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  const text = get("text").value;
  if (!text.trim()) { notify("Выберите файл или вставьте содержимое CSV.", true); return; }
  let timestamp = get("as-of").value;
  if (timestamp.length === 16) timestamp += ":00";
  get("load").disabled = true;
  notify("Проверяем журнал и строим витрину…");
  try {
    const result = await api("/api/imports", {name: get("name").value, text, as_of: timestamp ? timestamp + "Z" : null});
    await loadHistory();
    if (await select(result.id)) notify("Отчёт сохранён.");
  } catch (error) { notify(error.message, true); }
  finally { get("load").disabled = false; }
});

filters.addEventListener("submit", event => {
  event.preventDefault();
  const candidate = new URLSearchParams(Array.from(new FormData(filters)).filter(([, value]) => value));
  const start = candidate.get("start");
  const end = candidate.get("end");
  if (start && end && start > end) { notify("Проверьте границы периода.", true); return; }
  scope = candidate;
  page = 1;
  notify("");
  show();
});
get("reset-filters").addEventListener("click", () => { filters.reset(); filters.requestSubmit(); });
get("prev").addEventListener("click", () => { page--; show(); });
get("next").addEventListener("click", () => { page++; show(); });
loadHistory().catch(error => notify(error.message, true));

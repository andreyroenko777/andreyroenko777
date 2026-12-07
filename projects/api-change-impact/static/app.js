"use strict";

const get = id => document.getElementById(id);
const form = get("input");
const LABELS = {breaking:"Несовместимо", review:"Нужна проверка", compatible:"Совместимо"};
const formatter = new Intl.DateTimeFormat("ru", {dateStyle:"short", timeStyle:"short"});
let history = [];
let active;
let loaded;
let operation = 0;

function node(tag, content = "", className = "") {
  const result = document.createElement(tag);
  result.textContent = content;
  result.className = className;
  return result;
}

function notify(message, error = false) {
  get("status").textContent = message;
  get("status").classList.toggle("error", error);
}

async function request(path, data) {
  const response = await fetch(path, data === undefined ? undefined : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data),
  });
  const result = response.headers.get("content-type")?.includes("json") ? await response.json() : {};
  if (!response.ok) throw new Error(result.message || "Не удалось выполнить запрос.");
  return result;
}

function renderHistory() {
  const container = get("history");
  container.replaceChildren();
  if (!history.length) container.append(node("p", "Отчётов пока нет.", "muted"));
  for (const item of history) {
    const button = node("button", item.name, "secondary history-entry");
    button.type = "button";
    if (item.id === active) button.setAttribute("aria-current", "true");
    button.append(node("small", formatter.format(new Date(item.created))));
    button.addEventListener("click", async () => {
      notify("");
      if (await open(item.id)) get("report").focus();
    });
    container.append(button);
  }
}

async function refreshHistory() {
  history = await request("/api/reports");
  renderHistory();
}

async function open(id) {
  const sequence = ++operation;
  try {
    const result = await request("/api/reports/" + id);
    if (sequence !== operation) return false;
    active = id;
    loaded = result;
    get("level").value = "";
    get("search").value = "";
    render();
    renderHistory();
    return true;
  } catch (error) {
    if (sequence === operation) notify(error.message, true);
    return false;
  }
}

function render() {
  const report = loaded.result;
  get("report-name").textContent = loaded.name;
  get("info").textContent = "OpenAPI " + report.versions.join(" → ") + " · операций " + report.operations.join(" → ");
  get("download").href = "/api/reports/" + active + "/export";
  const tiles = Object.entries(LABELS).map(([key, label]) => {
    const tile = node("div", "", "metric");
    tile.append(node("strong", report.counts[key] ?? 0), node("small", label));
    return tile;
  });
  get("metrics").replaceChildren(...tiles);

  const affected = new Map();
  let unassigned = 0;
  for (const change of report.changes) {
    if (change.level === "compatible") continue;
    if (!change.consumers.length) unassigned++;
    for (const consumer of change.consumers) {
      const counts = affected.get(consumer) ?? {breaking:0, review:0};
      counts[change.level]++;
      affected.set(consumer, counts);
    }
  }
  const matrix = get("matrix");
  matrix.replaceChildren(node("h3", "Влияние на потребителей"));
  const summary = node("ul");
  for (const [consumer, counts] of [...affected].sort(([a],[b]) => a.localeCompare(b,"ru"))) {
    summary.append(node("li", consumer + " · несовместимо " + counts.breaking + " · нужна проверка " + counts.review));
  }
  if (affected.size) matrix.append(summary);
  if (!affected.size) matrix.append(node("p", "Для указанных потребителей изменений к проверке нет.", "muted"));
  if (unassigned) matrix.append(node("p", "Без указанного потребителя · " + unassigned, "muted"));

  get("unmatched").hidden = !report.unmatched.length;
  get("unmatched-list").replaceChildren(...report.unmatched.map(item =>
    node("li", item.method + " " + item.path + " · " + item.consumers.join(", "))));
  renderChanges();
  get("empty").hidden = true;
  get("report").hidden = false;
}

function renderChanges() {
  if (!loaded) return;
  const level = get("level").value;
  const term = get("search").value.trim().toLocaleLowerCase("ru");
  const matches = loaded.result.changes.filter(change =>
    (!level || change.level === level) &&
    (!term || [change.method, change.path, ...change.consumers].join(" ").toLocaleLowerCase("ru").includes(term))
  );
  get("count").textContent = "Изменений по фильтрам · " + matches.length;
  const body = get("changes");
  body.replaceChildren();
  if (!matches.length) body.append(node("p", "По выбранным условиям изменений нет.", "muted"));
  for (const change of matches) {
    const entry = node("details", "", "change " + change.level);
    entry.append(node("summary", [LABELS[change.level], change.method + " " + change.path, change.message].join(" · ")),
      node("p", change.area, "muted"),
      node("p", "Потребители · " + (change.consumers.join(", ") || "не указаны")),
      node("p", "Перед релизом · " + change.acceptance));
    body.append(entry);
  }
}

for (const input of document.querySelectorAll("input[type=file]")) {
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      const limit = input.dataset.target === "consumers" ? 350000 : 900000;
      if (file.size > limit) throw new Error("Выберите файл меньшего размера.");
      get(input.dataset.target).value = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
      notify("Файл загружен.");
    } catch (error) {
      notify(error instanceof TypeError ? "Сохраните файл в UTF-8." : error.message, true);
    } finally { input.value = ""; }
  });
}

get("demo").addEventListener("click", async () => {
  try {
    const sample = await request("/api/example");
    for (const [key, value] of Object.entries(sample)) get(key).value = value;
    get("registry").open = true;
    notify("Пример загружен. Сравните версии.");
  } catch (error) { notify(error.message, true); }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  get("analyze").disabled = true;
  notify("Сравниваем версии…");
  try {
    const {id} = await request("/api/reports", Object.fromEntries(new FormData(form)));
    await refreshHistory();
    if (await open(id)) {
      notify("Отчёт сохранён.");
      get("report").focus();
    }
  } catch (error) { notify(error.message, true); }
  finally { get("analyze").disabled = false; }
});
get("level").addEventListener("change", renderChanges);
get("search").addEventListener("input", renderChanges);
refreshHistory().catch(error => notify(error.message, true));

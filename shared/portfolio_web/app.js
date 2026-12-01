"use strict";

const get = (id) => document.getElementById(id);
const form = get("form");
const status = get("status");
let config;
let activeReport;
const numbers = new Intl.NumberFormat("ru", { maximumFractionDigits: 4 });

function node(tag, value, cssClass) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (cssClass) element.className = cssClass;
  return element;
}

function announce(message, error = false) {
  status.textContent = message;
  status.classList.toggle("error", error);
}

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Запрос завершился ошибкой.");
  return data;
}

function addDrawing(wrap, input) {
  const size = 8;
  const canvas = node("canvas");
  canvas.width = canvas.height = 240;
  canvas.className = "drawing";
  canvas.setAttribute("aria-label", "Поле для рисования цифры. Для ввода с клавиатуры используйте матрицу ниже.");
  const brush = canvas.getContext("2d");
  let values = Array(size * size).fill(0);
  let pointer = null;
  let previous = null;
  const cell = canvas.width / size;

  function redraw() {
    for (const [index, value] of values.entries()) {
      brush.fillStyle = "rgb(" + [15 + value * 14, 25 + value * 14, 45 + value * 13].join(",") + ")";
      brush.fillRect(index % size * cell, Math.floor(index / size) * cell, cell - 1, cell - 1);
    }
  }

  function sync() {
    const rows = input.value.trim().split(/\r?\n/).map(row => row.split(","));
    if (rows.length === size && rows.every(row => row.length === size)) {
      values = rows.flat().map(value => Math.min(16, Math.max(0, Number(value) || 0)));
    } else {
      values = Array(size * size).fill(0);
    }
    redraw();
  }

  function update(event) {
    const area = canvas.getBoundingClientRect();
    const x = Math.floor((event.clientX - area.left) / area.width * size);
    const y = Math.floor((event.clientY - area.top) / area.height * size);
    if (x < 0 || y < 0 || x >= size || y >= size) {
      previous = null;
      return;
    }
    const [startX, startY] = previous ?? [x, y];
    const steps = Math.max(1, Math.abs(x - startX), Math.abs(y - startY));
    for (let step = 0; step <= steps; step++) {
      const col = Math.round(startX + (x - startX) * step / steps);
      const row = Math.round(startY + (y - startY) * step / steps);
      values[row * size + col] = 16;
    }
    previous = [x, y];
    input.value = Array.from({length: size}, (_, row) => values.slice(row * size, (row + 1) * size).join(",")).join("\n");
    redraw();
  }

  canvas.addEventListener("pointerdown", event => {
    if (pointer !== null || event.button !== 0) return;
    pointer = event.pointerId;
    canvas.setPointerCapture(pointer);
    update(event);
  });
  canvas.addEventListener("pointermove", event => {
    if (event.pointerId === pointer) update(event);
  });
  canvas.addEventListener("lostpointercapture", () => { pointer = previous = null; });
  input.addEventListener("input", sync);
  const clear = node("button", "Очистить рисунок", "secondary");
  clear.type = "button";
  clear.addEventListener("click", () => { input.value = ""; sync(); });
  const matrix = node("details");
  matrix.append(node("summary", "Ввести или проверить матрицу CSV"));
  const label = node("label", "Матрица яркости");
  label.htmlFor = "pixels";
  matrix.append(label, input);
  wrap.append(canvas, clear, matrix);
  redraw();
  return matrix;
}

function inputFor(field) {
  const wrap = node("div");
  const label = node("label", field.label);
  label.htmlFor = field.id;
  wrap.append(label);
  let input;
  if (field.type === "file" || field.type === "pixels") {
    const file = node("input");
    file.type = "file";
    file.accept = field.accept;
    file.setAttribute("aria-label", "Выбрать файл · " + field.label);
    input = node("textarea");
    input.spellcheck = false;
    file.addEventListener("change", async () => {
      const selected = file.files[0];
      if (!selected) return;
      try {
        if (selected.size > 2_000_000) throw new Error("Выберите файл меньше 2 МБ.");
        input.value = new TextDecoder("utf-8", { fatal: true }).decode(await selected.arrayBuffer());
        input.dispatchEvent(new Event("input"));
        if (!get("name").value) get("name").value = selected.name.slice(0, 160);
        announce("Файл загружен.");
      } catch (error) {
        announce(error instanceof TypeError ? "Сохраните файл в кодировке UTF-8." : error.message, true);
      } finally {
        file.value = "";
      }
    });
    wrap.append(file);
  } else if (field.type === "select") {
    input = node("select");
    for (const [value, text] of field.options) {
      const option = node("option", text);
      option.value = value;
      input.append(option);
    }
  } else {
    input = node("input");
    input.type = field.type || "text";
  }
  input.id = input.name = field.id;
  input.required = field.required !== false;
  if (field.default !== undefined) input.value = field.default;
  const target = field.type === "pixels" ? addDrawing(wrap, input) : wrap;
  if (field.type === "pixels") input.required = false;
  if (field.hint) {
    const hint = node("small", field.hint);
    hint.id = field.id + "-hint";
    input.setAttribute("aria-describedby", hint.id);
    target.append(input, hint);
  } else {
    target.append(input);
  }
  return wrap;
}

function formatted(value) {
  return typeof value === "number" ? numbers.format(value) : value ?? "—";
}

function tableFor(section) {
  const wrapper = node("div", undefined, "table-wrap");
  wrapper.tabIndex = 0;
  wrapper.setAttribute("aria-label", section.title);
  const table = node("table");
  const row = table.createTHead().insertRow();
  for (const caption of section.columns) {
    const label = node("th", caption);
    label.scope = "col";
    row.append(label);
  }
  const body = table.createTBody();
  for (const values of section.rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = formatted(value);
  }
  wrapper.append(table);
  return wrapper;
}

function diffFor(change) {
  const details = node("details", undefined, "diff");
  details.append(node("summary", change.title));
  for (const pair of change.edits) {
    const group = node("div", undefined, "diff-content");
    for (const [index, lines] of pair.entries()) {
      const side = node("div", undefined, "diff-side");
      side.append(node("strong", index ? "После" : "До"));
      side.append(node("pre", lines.join("\n") || "—"));
      group.append(side);
    }
    details.append(group);
  }
  return details;
}

function showReport(report) {
  activeReport = report;
  get("result-title").textContent = report.name;
  get("summary").replaceChildren(...report.metrics.map(([label, value]) => {
    const tile = node("div", undefined, "metric");
    tile.append(node("strong", formatted(value)), node("span", label));
    return tile;
  }));
  const sections = get("sections");
  sections.replaceChildren();
  for (const section of report.sections) {
    sections.append(node("h3", section.title));
    if (section.note) sections.append(node("p", section.note, "muted"));
    if (section.columns && section.rows.length) sections.append(tableFor(section));
    if (section.diffs) sections.append(...section.diffs.map(diffFor));
  }
  get("result").hidden = false;
  get("result").focus();
}

async function updateHistory() {
  const entries = await request("/api/history");
  const history = get("history");
  history.replaceChildren();
  if (!entries.length) history.append(node("p", "Здесь появятся сохранённые отчёты.", "muted"));
  for (const entry of entries) {
    const row = node("div", undefined, "history-row");
    const open = node("button", entry.name, "secondary");
    const time = node("time", new Date(entry.created).toLocaleString("ru-RU"));
    time.dateTime = entry.created;
    open.append(time);
    open.addEventListener("click", async () => {
      try { showReport(await request("/api/history/" + entry.id)); }
      catch (error) { announce(error.message, true); }
    });
    const remove = node("button", "×", "secondary");
    remove.setAttribute("aria-label", "Удалить отчёт «" + entry.name + "»");
    remove.addEventListener("click", async () => {
      if (!confirm("Удалить отчёт «" + entry.name + "»?")) return;
      try {
        await request("/api/history/" + entry.id, { method: "DELETE" });
        await updateHistory();
      } catch (error) { announce(error.message, true); }
    });
    row.append(open, remove);
    history.append(row);
  }
}

get("export").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(activeReport, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = node("a");
  link.href = url;
  link.download = config.slug + "-report.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

get("demo").addEventListener("click", async () => {
  try {
    const data = await request("/api/demo");
    for (const field of config.fields) {
      const input = form.elements.namedItem(field.id);
      input.value = data[field.id] ?? field.default ?? "";
      input.dispatchEvent(new Event("input"));
    }
    get("name").value = "Пример на демонстрационных данных";
    announce("Пример загружен. Теперь можно сформировать отчёт.");
  } catch (error) { announce(error.message, true); }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const run = get("run");
  run.disabled = true;
  announce("Выполняется расчёт…");
  try {
    const report = await request("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    showReport(report);
    announce("Отчёт сохранён.");
    await updateHistory();
  } catch (error) { announce(error.message, true); }
  finally { run.disabled = false; }
});

async function initialize() {
  try {
    config = await request("/api/config");
    document.title = get("title").textContent = config.title;
    get("description").textContent = config.description;
    get("fields").replaceChildren(...config.fields.map(inputFor));
    if (config.action) get("run").textContent = config.action;
    get("demo").disabled = get("run").disabled = false;
    await updateHistory();
  } catch (error) { announce(error.message, true); }
}
initialize();

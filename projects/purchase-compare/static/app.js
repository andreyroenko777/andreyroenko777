"use strict";

const $ = (selector) => document.querySelector(selector);
const editor = $("#editor");
const options = $("#options");
const palette = ["#096955", "#b25525", "#415ab2", "#89549c", "#136d87", "#867120", "#b4436a", "#39444d"];
const currency = new Intl.NumberFormat("ru-RU", {style: "currency", currency: "RUB"});
const axisNumber = new Intl.NumberFormat("ru-RU", {notation: "compact", maximumFractionDigits: 1});
let active = null;
let dirty = false;
let busy = false;
let currentResult = null;

async function api(path, method = "GET", payload) {
  const init = payload === undefined ? {method} : {
    method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  };
  const response = await fetch(path, init);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function status(message, error = false) {
  $("#status").textContent = message;
  $("#status").classList.toggle("error", error);
}

function syncButtons() {
  $("#add").disabled = busy || options.children.length >= 8;
  for (const button of options.querySelectorAll(".remove")) {
    button.disabled = busy || options.children.length <= 1;
  }
  $("#delete").hidden = active === null;
}

function setBusy(value) {
  busy = value;
  for (const element of document.querySelectorAll("button, input")) element.disabled = value;
  syncButtons();
}

async function perform(action) {
  if (busy) return;
  setBusy(true);
  try {
    await action();
  } catch (error) {
    status(error.message, true);
  } finally {
    setBusy(false);
  }
}

function blankOption() {
  return {name: "", price: "0", delivery: "0", recurring: "0", every: 1, url: ""};
}

function addOption(value = blankOption(), focus = false) {
  const fieldset = $("#option-template").content.firstElementChild.cloneNode(true);
  for (const [key, field] of Object.entries(value)) {
    fieldset.querySelector('[name="' + key + '"]').value = field;
  }
  fieldset.querySelector(".remove").addEventListener("click", () => {
    fieldset.remove();
    labelOptions();
    onEdit();
  });
  options.append(fieldset);
  labelOptions();
  if (focus) fieldset.querySelector('[name="name"]').focus();
}

function labelOptions() {
  Array.from(options.children).forEach((fieldset, index) => {
    fieldset.querySelector("legend").textContent = "Вариант " + (index + 1);
  });
  syncButtons();
}

function loadEditor(comparison) {
  $("#title").value = comparison.title;
  $("#months").value = comparison.months;
  options.replaceChildren();
  comparison.options.forEach((option) => addOption(option));
  dirty = false;
  hideResult();
  syncButtons();
}

function collect() {
  return {
    title: $("#title").value,
    months: $("#months").valueAsNumber,
    options: Array.from(options.children, (fieldset) => {
      const value = {};
      for (const input of fieldset.querySelectorAll("input")) {
        value[input.name] = input.name === "every" ? input.valueAsNumber : input.value;
      }
      return value;
    }),
  };
}

function hideResult() {
  $("#results").hidden = true;
  currentResult = null;
}

function onEdit() {
  dirty = true;
  hideResult();
  status("Нажмите «Сравнить», чтобы увидеть итог.");
}

function allowDiscard() {
  return !dirty || window.confirm("Открыть другое сравнение? Несохранённые правки будут потеряны.");
}

async function listSaved() {
  const records = await api("/api/comparisons");
  const list = $("#saved");
  list.replaceChildren();
  if (!records.length) {
    const item = document.createElement("li");
    item.className = "saved-empty";
    item.textContent = "Пока ничего не сохранено.";
    list.append(item);
  }
  for (const record of records) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.textContent = record.title;
    button.type = "button";
    if (active !== null && active.id === record.id) button.setAttribute("aria-current", "true");
    button.addEventListener("click", () => {
      if (!allowDiscard()) return;
      perform(async () => {
        const saved = await api("/api/comparisons/" + record.id);
        active = {id: saved.id, revision: saved.revision};
        loadEditor(saved.comparison);
        status("Сравнение открыто.");
        await calculate();
        await listSaved();
      });
    });
    item.append(button);
    list.append(item);
  }
}

function showResult(comparison, result) {
  currentResult = {comparison, result};
  const names = (indices) => indices.map((index) => comparison.options[index].name).join(", ");
  $("#winner").textContent = result.options.length === 1 ? "Указан один вариант." :
    (result.leaders.length > 1 ? "Одинаковая минимальная стоимость: " : "Дешевле за этот срок: ") +
    names(result.leaders);

  const rows = $("#result-rows");
  rows.replaceChildren();
  const order = result.options.map((_, index) => index)
    .sort((a, b) => Number(result.options[a].total) - Number(result.options[b].total));
  for (const index of order) {
    const row = document.createElement("tr");
    row.classList.toggle("best", result.options.length > 1 && result.leaders.includes(index));
    const option = comparison.options[index];
    const amounts = result.options[index];
    const title = row.insertCell();
    const swatch = document.createElement("span");
    swatch.className = "swatch color-" + index;
    swatch.setAttribute("aria-hidden", "true");
    title.append(swatch, document.createTextNode(option.name));
    if (option.url) {
      const link = document.createElement("a");
      link.href = option.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Источник";
      title.append(link);
    }
    row.insertCell().textContent = currency.format(amounts.purchase);
    row.insertCell().textContent = currency.format(amounts.recurring) +
      (amounts.payments ? " · " + amounts.payments + " × " + currency.format(option.recurring) : "");
    row.insertCell().textContent = currency.format(amounts.total);
    rows.append(row);
  }
  const change = result.switch;
  const note = $("#switch");
  note.textContent = result.options.length === 1 ? "Добавьте ещё вариант для сравнения." :
    change ? "Первое изменение лидера на " + change.month + "-м месяце: " +
      names(change.before) + " → " + names(change.after) +
      (change.month > comparison.months ? " (за пределами выбранного срока)." : ".") :
      "До 120-го месяца состав лидеров не меняется.";
  $("#results").hidden = false;
  drawChart();
}

function drawChart() {
  if (currentResult === null) return;
  const {comparison, result} = currentResult;
  const canvas = $("#chart");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (width < 140) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const left = 53, top = 12, right = width - 20, bottom = height - 31;
  const maximum = Math.max(1, ...result.options.map((item) => Number(item.total)));
  const x = (month) => left + month * (right - left) / comparison.months;
  const y = (amount) => bottom - amount / maximum * (bottom - top);
  ctx.font = "11px system-ui";
  ctx.fillStyle = "#536863";
  ctx.strokeStyle = "#d7e4df";
  ctx.textAlign = "right";
  for (const tick of [0, 0.5, 1]) {
    const value = maximum * tick;
    ctx.beginPath();
    ctx.moveTo(left, y(value));
    ctx.lineTo(right, y(value));
    ctx.stroke();
    ctx.fillText(axisNumber.format(value), left - 6, y(value) + 4);
  }
  ctx.textAlign = "center";
  ctx.fillText("0", x(0), bottom + 20);
  ctx.fillText(comparison.months + " мес.", x(comparison.months), bottom + 20);
  for (const [index, option] of result.options.entries()) {
    const points = option.points.map(Number);
    ctx.strokeStyle = palette[index];
    ctx.lineWidth = 2.3;
    ctx.beginPath();
    ctx.moveTo(x(0), y(points[0]));
    for (let month = 1; month < points.length; month++) {
      ctx.lineTo(x(month), y(points[month - 1]));
      ctx.lineTo(x(month), y(points[month]));
    }
    ctx.stroke();
    ctx.fillStyle = palette[index];
    ctx.beginPath();
    ctx.arc(x(comparison.months), y(points.at(-1)), 3, 0, 2 * Math.PI);
    ctx.fill();
  }
  canvas.setAttribute("aria-label", comparison.options.map((option, index) =>
    option.name + ", " + currency.format(result.options[index].total)).join("; "));
}

async function calculate() {
  const comparison = collect();
  const result = await api("/api/calculate", "POST", comparison);
  showResult(comparison, result);
}

editor.addEventListener("input", onEdit);
editor.addEventListener("submit", (event) => {
  event.preventDefault();
  perform(async () => { await calculate(); status("Расчёт готов."); });
});
$("#add").addEventListener("click", () => { addOption(blankOption(), true); onEdit(); });
$("#save").addEventListener("click", () => {
  if (!editor.reportValidity()) return;
  perform(async () => {
    const comparison = collect();
    const record = active ? "/" + active.id : "";
    const payload = active ? {...comparison, revision: active.revision} : comparison;
    const saved = await api("/api/comparisons" + record, active ? "PUT" : "POST", payload);
    active = {id: saved.id, revision: saved.revision};
    dirty = false;
    showResult(saved.comparison, saved.result);
    await listSaved();
    status("Сравнение сохранено.");
  });
});
$("#delete").addEventListener("click", () => {
  if (!active || !window.confirm("Удалить это сохранённое сравнение?")) return;
  perform(async () => {
    await api("/api/comparisons/" + active.id, "DELETE", {revision: active.revision});
    startNew();
    await listSaved();
    status("Сравнение удалено.");
  });
});

function startNew() {
  active = null;
  loadEditor({title: "Новая покупка", months: 12, options: [blankOption(), blankOption()]});
  status("Введите название и стоимость вариантов.");
}

$("#new").addEventListener("click", () => {
  if (!allowDiscard()) return;
  perform(async () => { startNew(); await listSaved(); });
});
$("#demo").addEventListener("click", () => {
  if (!allowDiscard()) return;
  perform(async () => {
    active = null;
    loadEditor(await api("/api/demo"));
    await calculate();
    await listSaved();
    status("Открыт вымышленный пример. Можно изменить цены и срок.");
  });
});

function csvText(value) {
  const text = String(value);
  const safe = /^[\s]*[=+@-]/.test(text) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

$("#export").addEventListener("click", () => {
  if (!currentResult || $("#results").hidden) return;
  const {comparison, result} = currentResult;
  const header = ["Сравнение", "Срок, мес.", "Вариант", "Покупка и доставка, ₽", "Регулярные расходы, ₽", "Итого, ₽", "Источник"];
  const rows = result.options.map((amounts, index) => {
    const option = comparison.options[index];
    return [comparison.title, comparison.months, option.name, amounts.purchase, amounts.recurring, amounts.total, option.url];
  });
  const csv = [header, ...rows].map(row => row.map(csvText).join(";")).join("\r\n");
  const url = URL.createObjectURL(new Blob(["\ufeff", csv, "\r\n"], {type: "text/csv;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "purchase-comparison.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

window.addEventListener("resize", drawChart);
startNew();
perform(listSaved);

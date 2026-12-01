"use strict";

const get = id => document.getElementById(id);
const form = document.querySelector("form");
let current;

get("sample").addEventListener("click", () => {
  get("trace").value = ["time_ms,client", ...Array.from({ length: 14 }, (_, index) =>
    (index < 10 ? index * 75 : 2000 + (index - 10) * 400) + "," + (index % 2 ? "client-2" : "client-1")
  )].join("\n");
});
get("upload").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.size > 7000) throw new Error("Выберите журнал до 7 КБ.");
    get("trace").value = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    get("status").textContent = "Журнал загружен.";
  } catch (error) {
    get("status").textContent = error instanceof TypeError ? "Сохраните файл в UTF-8." : error.message;
  } finally { event.target.value = ""; }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    const response = await fetch("/api/compare", {method: "POST", body: new URLSearchParams(new FormData(form))});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    current = result;
    get("status").textContent = "Сценарии рассчитаны.";
    get("results").hidden = false;
    const metrics = get("metrics");
    metrics.replaceChildren();
    for (const [label, value, max] of [
      ["Общий лимит", result.shared, result.events],
      ["Лимиты для " + result.clients + " клиентов", result.individual, result.events],
    ]) {
      const item = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = label;
      const meter = document.createElement("meter");
      meter.max = max;
      meter.value = value;
      meter.setAttribute("aria-label", label);
      const text = document.createElement("p");
      text.textContent = "Пропущено " + value + " из " + max + " · отклонено " + (max - value);
      item.append(title, meter, text);
      metrics.append(item);
    }
    const body = document.querySelector("tbody");
    body.replaceChildren();
    for (const [time, client, shared, sharedWait, personal, personalWait] of result.rows) {
      const row = body.insertRow();
      for (const value of [time, client, shared ? "Пропущен" : "Отклонён", sharedWait,
                           personal ? "Пропущен" : "Отклонён", personalWait]) row.insertCell().textContent = value;
    }
  } catch (error) {
    get("status").textContent = error.message || "Не удалось рассчитать лимиты.";
  } finally { button.disabled = false; }
});

get("export").addEventListener("click", () => {
  const header = "time_ms,client,shared_allowed,shared_retry_seconds,client_allowed,client_retry_seconds";
  const content = [header, ...current.rows.map(row => row.join(","))].join("\r\n");
  const url = URL.createObjectURL(new Blob([content], {type: "text/csv"}));
  const link = document.createElement("a");
  link.download = "rate-limit-comparison.csv";
  link.href = url;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

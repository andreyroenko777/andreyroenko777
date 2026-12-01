"use strict";

const form = document.querySelector("form");
const status = document.getElementById("status");
const results = document.getElementById("results");

form.addEventListener("submit", async event => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  status.textContent = "Ищем по заметкам…";
  try {
    const response = await fetch("/api/search", {method: "POST", body: new URLSearchParams(new FormData(form))});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    results.replaceChildren();
    status.textContent = result.matches.length ? "Совпадения · " + result.matches.length : "Совпадений нет.";
    status.textContent += " Обновлено · " + result.indexed + ". Из индекса · " + result.reused + ". Удалено · " + result.removed + ".";
    for (const match of result.matches) {
      const item = document.createElement("details");
      item.className = "card";
      const title = document.createElement("summary");
      title.textContent = match.path + " · строка " + match.line;
      const preview = document.createElement("p");
      preview.textContent = match.preview;
      const context = document.createElement("pre");
      context.textContent = match.context.map((line, index) => {
        const number = Math.max(1, match.line - 2) + index;
        return (number === match.line ? "→ " : "  ") + number + "  " + line;
      }).join("\n");
      item.append(title, preview, context);
      results.append(item);
    }
  } catch (error) {
    results.replaceChildren();
    status.textContent = error.message || "Не удалось выполнить поиск.";
  } finally { button.disabled = false; }
});

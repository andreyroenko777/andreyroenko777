"use strict";

const body = document.querySelector("tbody");
const items = document.getElementById("items");
const stockStatus = document.getElementById("stock-status");

async function refreshStock() {
  try {
    const response = await fetch("/api/stock");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    body.replaceChildren();
    items.replaceChildren();
    for (const [sku, count] of result.stock) {
      const row = body.insertRow();
      row.insertCell().textContent = sku;
      row.insertCell().textContent = count;
      const option = document.createElement("option");
      option.value = sku;
      items.append(option);
    }
    stockStatus.textContent = result.stock.length ? "" : "Добавьте первую поставку.";
  } catch (error) {
    stockStatus.textContent = error.message || "Не удалось показать остатки.";
  }
}

for (const form of document.forms) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    const status = form.querySelector('[role="status"]');
    status.textContent = "Сохраняем изменения…";
    button.disabled = true;
    try {
      const response = await fetch("/api/" + form.dataset.action, {
        method: "POST",
        body: new URLSearchParams(new FormData(form)),
      });
      const result = await response.json();
      status.textContent = result.message ?? result.error;
      if (response.ok) await refreshStock();
    } catch (error) {
      status.textContent = "Не удалось получить ответ от сервиса.";
    } finally { button.disabled = false; }
  });
}
document.getElementById("refresh").addEventListener("click", refreshStock);
refreshStock();

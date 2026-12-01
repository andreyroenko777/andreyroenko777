"use strict";

const $ = (selector) => document.querySelector(selector);
const units = {g: "г", ml: "мл", pcs: "шт."};
const formatter = new Intl.DateTimeFormat("ru-RU", {day: "numeric", month: "long", timeZone: "UTC"});
const lotForm = $("#lot-form");
const mealForm = $("#meal-form");
const ingredients = $("#ingredients");
let pantry = null;
let busy = false;

function node(tag, value = "", css = "") {
  const result = document.createElement(tag);
  result.textContent = value;
  if (css) result.className = css;
  return result;
}

function control(label, style, action) {
  const button = node("button", label, "button " + style);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

function quantity(value, unit) {
  return value.toLocaleString("ru-RU") + " " + units[unit];
}

function calendar(day) {
  return formatter.format(new Date(day + "T00:00:00Z"));
}

function status(message, error = false) {
  $("#status").textContent = message;
  $("#status").classList.toggle("error", error);
}

function syncControls() {
  $("#demo").disabled = busy || !pantry || pantry.products.length > 0;
  $("#download").disabled = busy || !shoppingItems().length;
  $("#ingredient-add").disabled = busy || !pantry?.products.length || ingredients.children.length >= 20;
  mealForm.querySelector('button[type="submit"]').disabled = busy || !pantry?.products.length;
  ingredients.querySelectorAll(".ingredient-remove").forEach((button) => {
    button.disabled = busy || ingredients.children.length <= 1;
  });
}

async function request(path, body) {
  if (busy) return false;
  busy = true;
  status("");
  document.querySelectorAll("button, input, select").forEach((field) => { field.disabled = true; });
  try {
    const response = await fetch(path, body === undefined ? undefined : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    pantry = data.state;
    showAll();
    status(data.message || "");
    return true;
  } catch (error) {
    status(error.message, true);
    return false;
  } finally {
    busy = false;
    document.querySelectorAll("button, input, select").forEach((field) => { field.disabled = false; });
    syncControls();
  }
}

function productsFor(select) {
  const previous = select.value;
  select.replaceChildren(new Option(pantry.products.length ? "Выберите продукт" : "Сначала добавьте продукт", ""));
  for (const product of pantry.products) {
    select.add(new Option(product.name + " · " + units[product.unit], product.id));
  }
  select.value = Array.from(select.options).some((item) => item.value === previous) ? previous : "";
}

function addIngredient(item) {
  const block = $("#ingredient-template").content.firstElementChild.cloneNode(true);
  const select = block.querySelector("select");
  if (pantry) productsFor(select);
  if (item) {
    select.value = String(item.product_id);
    block.querySelector("input").value = item.qty;
  }
  block.querySelector("button").addEventListener("click", () => { block.remove(); syncControls(); });
  ingredients.append(block);
  syncControls();
}

function showAll() {
  for (const select of ingredients.querySelectorAll("select")) productsFor(select);
  const day = mealForm.elements.day;
  day.min = pantry.today;
  if (!day.value || day.value < pantry.today) day.value = pantry.today;
  renderLots();
  renderShopping();
  renderMeals();
}

function renderLots() {
  const list = $("#lots");
  list.replaceChildren();
  if (!pantry.lots.length) list.append(node("li", "Здесь появятся продукты и остатки.", "empty"));
  for (const lot of pantry.lots) {
    const entry = node("li", "", "card lot");
    const detail = node("div");
    const expired = lot.expires && lot.expires < pantry.today;
    detail.append(node("strong", lot.name + " · " + quantity(lot.qty, lot.unit)));
    detail.append(node("p", lot.expires
      ? (expired ? "Дата прошла · " : "На упаковке · ") + calendar(lot.expires)
      : "Без даты", expired ? "secondary warn" : "secondary"));
    const remove = control("Убрать", "danger", () => {
      if (window.confirm("Убрать этот остаток из домашних запасов?")) {
        request("/api/lots/" + lot.id + "/discard", {});
      }
    });
    entry.append(detail, remove);
    list.append(entry);
  }
}

function shoppingItems() {
  if (!pantry) return [];
  const period = $("#shopping-period").value;
  if (period === "all") return pantry.shopping;
  const boundary = new Date(pantry.today + "T00:00:00Z");
  boundary.setUTCDate(boundary.getUTCDate() + (period === "week" ? 6 : 0));
  const until = boundary.toISOString().slice(0, 10);
  const items = new Map();
  for (const meal of pantry.meals) {
    if (meal.day > until || !meal.allocation) continue;
    for (const ingredient of meal.allocation) {
      if (!ingredient.missing) continue;
      const item = items.get(ingredient.product_id) ?? {name: ingredient.name, unit: ingredient.unit, qty: 0};
      item.qty += ingredient.missing;
      items.set(ingredient.product_id, item);
    }
  }
  return [...items.values()].sort((a, b) => a.name.localeCompare(b.name, "ru"));
}

function renderShopping() {
  const list = $("#shopping");
  list.replaceChildren();
  const items = shoppingItems();
  if (!items.length) list.append(node("li", "На выбранный период покупать ничего не нужно.", "empty"));
  for (const item of items) {
    const row = node("li");
    row.append(node("span", item.name), node("strong", quantity(item.qty, item.unit)));
    list.append(row);
  }
}

function listedIngredient(item, allocation) {
  const line = node("li", item.name + " · " + quantity(item.qty, item.unit));
  if (allocation) {
    if (item.used.length) {
      const packages = item.used.map((used) => quantity(used.qty, item.unit) +
        (used.expires ? " (" + calendar(used.expires) + ")" : " (без даты)"));
      line.append(node("span", " · из запасов " + packages.join(" + "), "secondary"));
    }
    if (item.missing) line.append(node("span", " · докупить " + quantity(item.missing, item.unit), "warn"));
  }
  return line;
}

function scheduleControl(meal) {
  const form = node("form", "", "schedule");
  const input = document.createElement("input");
  input.type = "date";
  input.min = pantry.today;
  input.value = meal.day >= pantry.today ? meal.day : pantry.today;
  input.setAttribute("aria-label", "Новая дата для " + meal.name);
  input.required = true;
  const button = node("button", "Перенести", "button plain");
  button.type = "submit";
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    request("/api/meals/" + meal.id + "/schedule", {day: input.value});
  });
  form.append(input, button);
  return form;
}

function renderMeals() {
  const list = $("#meals");
  list.replaceChildren();
  const meals = pantry.meals.filter((meal) => meal.status !== "cancelled");
  if (!meals.length) list.append(node("li", "Блюд в меню пока нет.", "empty"));
  for (const meal of meals) {
    const cooked = meal.status === "cooked";
    const past = meal.day < pantry.today && !cooked;
    const entry = node("li", "", "card meal" + (cooked ? " cooked" : ""));
    const top = node("div", "", "meal-head");
    const when = cooked ? "Приготовлено · " + calendar(meal.cooked_on) :
      past ? "Прошедшая дата · " + calendar(meal.day) : calendar(meal.day);
    top.append(node("strong", meal.name), node("span", when, past ? "secondary warn" : "secondary"));
    const needed = node("ul");
    for (const item of meal.allocation || meal.ingredients) {
      needed.append(listedIngredient(item, Boolean(meal.allocation)));
    }
    entry.append(top, needed);
    const actions = node("div", "", "meal-actions");
    if (cooked) {
      const used = meal.usage.map((item) => item.name + " · " + quantity(item.qty, item.unit));
      entry.append(node("p", "Списано: " + used.join(", "), "secondary"));
    } else {
      if (meal.day <= pantry.today) {
        actions.append(control("Приготовлено", "primary", () => request("/api/meals/" + meal.id + "/cook", {})));
      }
      actions.append(scheduleControl(meal), control("Убрать из меню", "danger", () => {
        if (window.confirm("Убрать это блюдо из плана?")) request("/api/meals/" + meal.id + "/cancel", {});
      }));
    }
    actions.append(control("Повторить", "plain", () => {
      $("#meal-editor").open = true;
      mealForm.elements.name.value = meal.name;
      mealForm.elements.day.value = pantry.today;
      ingredients.replaceChildren();
      meal.ingredients.forEach(addIngredient);
      mealForm.elements.name.focus();
    }));
    entry.append(actions);
    list.append(entry);
  }
}

lotForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = lotForm.elements;
  if (await request("/api/lots", {name: form.name.value, qty: form.qty.valueAsNumber,
    unit: form.unit.value, expires: form.expires.value})) lotForm.reset();
});

mealForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = mealForm.elements;
  const selected = Array.from(ingredients.children, (row) => ({
    product_id: Number(row.querySelector("select").value),
    qty: row.querySelector("input").valueAsNumber,
  }));
  if (await request("/api/meals", {name: form.name.value, day: form.day.value, ingredients: selected})) {
    form.name.value = "";
    ingredients.replaceChildren();
    addIngredient();
  }
});

$("#demo").addEventListener("click", async () => {
  if (await request("/api/demo", {})) {
    $("#lot-editor").open = false;
    $("#meal-editor").open = false;
  }
});
$("#ingredient-add").addEventListener("click", () => addIngredient());
$("#shopping-period").addEventListener("change", () => { renderShopping(); syncControls(); });
$("#download").addEventListener("click", () => {
  const text = shoppingItems().map((item) => item.name + " — " + quantity(item.qty, item.unit)).join("\n");
  const url = URL.createObjectURL(new Blob([text + "\n"], {type: "text/plain;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "pantry-shopping.txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

addIngredient();
request("/api/state");

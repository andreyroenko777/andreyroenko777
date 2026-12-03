"use strict";

const get = id => document.getElementById(id);
const roles = {AUTHOR: "Автор заявки", LEAD: "Руководитель", FINANCE: "Финансовый согласующий"};
const actors = {author: roles.AUTHOR, lead: roles.LEAD, finance: roles.FINANCE};
const states = {LEAD_REVIEW: "У руководителя", FINANCE_REVIEW: "На финансовом согласовании",
  NEEDS_WORK: "На доработке", APPROVED: "Согласована", REJECTED: "Отклонена"};
const actions = {SUBMIT: "Заявка отправлена", APPROVE: "Согласовано", RETURN: "Возвращено на доработку",
  REJECT: "Отклонено", RESUBMIT: "Отправлено повторно"};
const categories = {MATERIALS: "Материалы", EQUIPMENT: "Оборудование", OTHER: "Прочее"};
const money = new Intl.NumberFormat("ru", {style: "currency", currency: "RUB"});
const date = new Intl.DateTimeFormat("ru", {dateStyle: "medium", timeStyle: "short"});
let account;
let tickets = [];
let active;
let currentRule;
let detailsRequest = 0;

function element(tag, value = "", css = "") {
  const item = document.createElement(tag);
  item.textContent = value;
  if (css) item.className = css;
  return item;
}

function notify(message, error = false) {
  get("status").textContent = message;
  get("status").classList.toggle("error", error);
}

async function request(path, data) {
  const response = await fetch(path, data === undefined ? undefined : {
    method: "POST",
    headers: {"Content-Type": "application/json", [account.header]: account.csrf},
    body: JSON.stringify(data),
  });
  if (response.redirected) {
    location.assign(response.url);
    throw new Error("Сеанс завершён. Войдите снова.");
  }
  const json = response.headers.get("content-type")?.includes("json") ? await response.json() : {};
  if (!response.ok) throw new Error(json.message || "Действие недоступно. Обновите страницу или войдите снова.");
  return json;
}

function waiting(ticket) {
  return ticket.state === "LEAD_REVIEW" || ticket.state === "FINANCE_REVIEW";
}

function late(ticket) {
  return ticket.deadline !== null && ticket.deadline < Date.now();
}

function renderList() {
  const list = get("list");
  list.replaceChildren();
  const view = get("filter").value;
  const filtered = tickets.filter(ticket => {
    switch (view) {
      case "waiting": return waiting(ticket);
      case "late": return late(ticket);
      case "work": return ticket.state === "NEEDS_WORK";
      case "closed": return ticket.state === "APPROVED" || ticket.state === "REJECTED";
      default: return true;
    }
  });
  if (!filtered.length) list.append(element("p", tickets.length ? "Заявок по фильтру нет." : "Заявок пока нет.", "muted"));
  for (const ticket of filtered) {
    const button = element("button", ticket.title, "ticket secondary");
    button.type = "button";
    if (ticket.id === active) button.setAttribute("aria-current", "true");
    button.append(element("small", states[ticket.state] + " · " + money.format(ticket.cents / 100) +
      (late(ticket) ? " · просрочена" : "")));
    button.addEventListener("click", () => open(ticket.id));
    list.append(button);
  }
}

async function refreshList() {
  tickets = await request("/api/requests");
  renderList();
}

async function open(id, announceError = true) {
  const number = ++detailsRequest;
  try {
    const details = await request("/api/requests/" + id);
    if (number !== detailsRequest) return;
    active = id;
    renderList();
    renderDetails(details);
  } catch (error) {
    if (announceError && number === detailsRequest) notify(error.message, true);
  }
}

function renderDetails({ticket, events}) {
  const detail = get("detail");
  const metadata = element("dl", "", "meta");
  for (const [label, value] of [
    ["Состояние", states[ticket.state]], ["Категория", categories[ticket.category]], ["Сумма", money.format(ticket.cents / 100)],
    ["До", ticket.deadline === null ? "—" : date.format(ticket.deadline) + (late(ticket) ? " · просрочена" : "")],
    ["Маршрут", ticket.finance ? "Руководитель → Финансы" : "Руководитель"],
    ["Версия правил", ticket.ruleRevision + " · " + ticket.hours + " ч на этап"],
  ]) {
    const pair = element("div");
    pair.append(element("dt", label), element("dd", value));
    metadata.append(pair);
  }
  detail.replaceChildren(element("h2", ticket.title), metadata, element("h3", "Обоснование"),
    element("p", ticket.reason, "preline"));
  if ((account.role === "LEAD" && ticket.state === "LEAD_REVIEW") ||
      (account.role === "FINANCE" && ticket.state === "FINANCE_REVIEW")) {
    detail.append(actionForm(ticket, false));
  }
  if (account.role === "AUTHOR" && ticket.state === "NEEDS_WORK") detail.append(actionForm(ticket, true));
  const history = element("ol", "", "timeline");
  for (const event of events) {
    const row = element("li");
    const time = element("time", date.format(event.occurredAt));
    time.dateTime = new Date(event.occurredAt).toISOString();
    row.append(element("strong", actions[event.decision] + " · " + states[event.state]),
      time, element("small", actors[event.actor]));
    if (event.note) row.append(element("div", event.note, "preline"));
    history.append(row);
  }
  detail.append(element("h3", "История решений"), history);
}

function actionForm(ticket, resubmit) {
  const form = element("form");
  form.append(element("h3", resubmit ? "Доработка заявки" : "Решение"));
  const label = element("label", resubmit ? "Уточнённое обоснование" : "Комментарий");
  const note = element("textarea");
  note.rows = 3;
  note.maxLength = 1000;
  if (resubmit) note.value = ticket.reason;
  label.append(note);
  form.append(label);
  if (!resubmit) form.append(element("p", "При возврате или отклонении укажите причину.", "muted"));
  const controls = element("div", "", "actions");
  const options = resubmit ? [["RESUBMIT", "Отправить повторно"]] :
    [["APPROVE", "Согласовать"], ["RETURN", "На доработку"], ["REJECT", "Отклонить"]];
  for (const [value, caption] of options) {
    const button = element("button", caption, value === "APPROVE" || resubmit ? "" : "secondary");
    button.value = value;
    controls.append(button);
  }
  form.append(controls);
  form.addEventListener("submit", event => {
    event.preventDefault();
    const decision = event.submitter?.value;
    if (!decision) return;
    if (decision !== "APPROVE" && !note.value.trim()) {
      notify("Заполните комментарий перед отправкой.", true);
      note.focus();
      return;
    }
    run(form, async () => {
      await request("/api/requests/" + ticket.id, {decision, note: note.value, revision: ticket.revision});
      await refreshList();
      await open(ticket.id, false);
      notify("Решение сохранено.");
    });
  });
  return form;
}

async function run(form, operation) {
  notify("Сохраняем изменения…");
  const buttons = [...form.querySelectorAll("button")];
  buttons.forEach(button => { button.disabled = true; });
  try { await operation(); }
  catch (error) { notify(error.message, true); }
  finally { buttons.forEach(button => { button.disabled = false; }); }
}

function renderRule(rule) {
  currentRule = rule;
  get("rule-form").elements.threshold.value = (rule.thresholdCents / 100).toFixed(2);
  get("rule-form").elements.hours.value = rule.hours;
  get("rule-version").textContent = "Версия " + rule.revision + " применяется к новым заявкам.";
}

get("create").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  run(form, async () => {
    const {id} = await request("/api/requests", Object.fromEntries(new FormData(form)));
    form.reset();
    await refreshList();
    await open(id, false);
    notify("Заявка отправлена.");
  });
});

get("rule-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  run(form, async () => {
    const values = Object.fromEntries(new FormData(form));
    renderRule(await request("/api/rules", {threshold: values.threshold, hours: Number(values.hours),
      revision: currentRule.revision}));
    notify("Правила для новых заявок сохранены.");
  });
});

get("filter").addEventListener("change", renderList);
get("refresh").addEventListener("click", async () => {
  try {
    await refreshList();
    if (active) await open(active);
    if (account.role === "LEAD") renderRule(await request("/api/rules"));
  } catch (error) { notify(error.message, true); }
});

async function initialize() {
  account = await request("/api/session");
  get("role").textContent = roles[account.role];
  get("logout-token").value = account.csrf;
  get("create").hidden = account.role !== "AUTHOR";
  if (account.role === "LEAD") {
    get("export").hidden = false;
    get("rules").hidden = false;
    renderRule(await request("/api/rules"));
  }
  await refreshList();
}

initialize().catch(error => notify(error.message, true));

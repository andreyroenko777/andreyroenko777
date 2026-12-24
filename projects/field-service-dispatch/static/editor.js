for (const picker of document.querySelectorAll("input[data-target]")) {
  const box = document.getElementById(picker.dataset.target);
  const notice = document.getElementById(picker.dataset.target + "-notice");
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    if (file.size > 1500000) {
      notice.textContent = "Размер файла превышает 1,5 МБ.";
      picker.value = "";
      return;
    }
    try {
      const bytes = await file.arrayBuffer();
      if (picker.files[0] !== file) return;
      box.value = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
      notice.textContent = "Файл загружен.";
    } catch {
      if (picker.files[0] !== file) return;
      notice.textContent = "Сохраните файл в UTF-8 и повторите загрузку.";
      picker.value = "";
    }
  });
}

const jobs = document.getElementById("jobs");
if (jobs) {
  const template = document.getElementById("job-template");
  const add = document.querySelector("[data-add]");
  const status = document.getElementById("editor-status");
  add.addEventListener("click", () => {
    if (jobs.children.length >= 120) {
      status.textContent = "Можно добавить до 120 заявок.";
      return;
    }
    jobs.append(template.content.cloneNode(true));
    jobs.lastElementChild.querySelector("input").focus();
    status.textContent = "Строка добавлена.";
  });
  jobs.addEventListener("click", event => {
    if (!event.target.matches("[data-remove]")) return;
    const job = event.target.closest("fieldset");
    const next = job.nextElementSibling || job.previousElementSibling;
    job.remove();
    (next ? next.querySelector("input") : add).focus();
    status.textContent = "Строка удалена.";
  });
}

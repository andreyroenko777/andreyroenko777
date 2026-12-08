"use strict";

const status = document.getElementById("file-status");
for (const input of document.querySelectorAll("input[type=file]")) {
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      if (file.size > 350000) {
        status.textContent = "Выберите файл до 350 КБ.";
        return;
      }
      const text = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
      document.getElementById(input.dataset.target).value = text;
      status.textContent = "Файл загружен в поле формы.";
    } catch {
      status.textContent = "Сохраните файл в UTF-8 и повторите загрузку.";
    } finally {
      input.value = "";
    }
  });
}

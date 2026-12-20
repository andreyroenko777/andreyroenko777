for (const picker of document.querySelectorAll("input[data-target]")) {
  const field = document.getElementById(picker.dataset.target);
  const notice = document.getElementById(picker.dataset.target + "-notice");
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    if (file.size > Number(picker.dataset.limit)) {
      notice.textContent = "Файл превышает 500 КиБ.";
      picker.value = "";
      return;
    }
    try {
      const buffer = await file.arrayBuffer();
      if (picker.files[0] !== file) return;
      field.value = new TextDecoder("utf-8", {fatal: true}).decode(buffer);
      notice.textContent = "Загружен " + file.name;
    } catch {
      if (picker.files[0] !== file) return;
      notice.textContent = "Не удалось прочитать файл. Сохраните CSV в UTF-8.";
      picker.value = "";
    }
  });
}

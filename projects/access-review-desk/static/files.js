for (const picker of document.querySelectorAll("input[data-target]")) {
  const box = document.getElementById(picker.dataset.target);
  const notice = document.getElementById(picker.dataset.target + "-notice");
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    if (file.size > 600000) {
      notice.textContent = "Размер файла превышает 600 КБ.";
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


"""Матрица расхождений и ожидаемые связи."""
from schema import display, read_model, read_sql

LABELS = {"difference": "Расхождение", "extra": "Вне модели", "review": "Нужна проверка"}


def columns(items):
    return "(" + ", ".join(display((item,)) for item in items) + ")"


def relationship(item):
    return f"{columns(item.columns)} → {display(item.table)} {columns(item.references)}"


def compare(model_text, ddl_text):
    expected = read_model(model_text)
    actual, notes = read_sql(ddl_text)
    findings = []

    def add(level, location, rule, before, after, check):
        if len(findings) >= 3000:
            raise ValueError("Слишком много строк отчёта. Разделите модель на части.")
        findings.append(dict(level=level, location=location, rule=rule, expected=before, actual=after, check=check))

    for name in sorted(expected.keys() | actual.keys()):
        title = display(name)
        if name not in actual:
            add("difference", title, "Таблица", "Есть в модели", "Отсутствует",
                "Добавить таблицу и сверить её ключи.")
            continue
        if name not in expected:
            add("extra", title, "Таблица", "Вне модели", "Есть в SQL",
                "Согласовать, входит ли таблица в договорённость.")
            continue
        model, sql = expected[name], actual[name]
        for col in sorted(model.columns.keys() | sql.columns.keys()):
            place = f"{title}.{display((col,))}"
            if col not in sql.columns:
                add("difference", place, "Столбец", "Есть в модели", "Отсутствует",
                    "Добавить столбец и проверить правило заполнения.")
                continue
            if col not in model.columns:
                add("extra", place, "Столбец", "Вне модели", "Есть в SQL",
                    "Уточнить назначение дополнительного столбца.")
                continue
            (want, wanted_null), (got, actual_null) = model.effective(col), sql.effective(col)
            if want != got and got != "Не определён":
                add("difference", place, "Тип", want, got, "Сверить тип, длину и точность с принятой моделью.")
            if wanted_null != actual_null:
                label = {True: "Допускает NULL", False: "Обязателен"}
                add("difference", place, "Обязательность", label[wanted_null], label[actual_null],
                    "Проверить вставку строки с NULL по согласованному правилу.")
        if model.primary != sql.primary:
            add("difference", title, "Первичный ключ", columns(model.primary) if model.primary else "Отсутствует",
                columns(sql.primary) if sql.primary else "Отсутствует",
                "Сверить состав и порядок столбцов первичного ключа.")
        for group in sorted(model.unique - sql.unique):
            add("difference", title, "Уникальность", columns(group), "Отсутствует",
                "Проверить, отклоняется ли повторное значение ключа.")
        for group in sorted(sql.unique - model.unique):
            add("extra", title, "Уникальность", "Вне модели", columns(group),
                "Согласовать, какие дубликаты должны быть допустимы.")
        for item in sorted(model.foreign - sql.foreign):
            add("difference", title, "Внешний ключ", relationship(item), "Отсутствует",
                "Сверить таблицу назначения и соответствие столбцов по позициям.")
        for item in sorted(sql.foreign - model.foreign):
            add("extra", title, "Внешний ключ", "Вне модели", relationship(item),
                "Согласовать связь и проверить вставку записи с отсутствующей ссылкой.")

    for note in notes:
        add("review", "SQL", "Граница сравнения", "Ручная проверка", note,
            "Проверьте итоговое определение таблиц перед выводом о соответствии.")
    links = [{"table": display(name), "columns": columns(key.columns),
              "target": display(key.table), "references": columns(key.references),
              "found": key in actual[name].foreign if name in actual else False}
             for name, table in sorted(expected.items()) for key in sorted(table.foreign)]
    counts = {level: sum(item["level"] == level for item in findings) for level in LABELS}
    verdict = "Нужна ручная проверка" if notes else ("Есть расхождения" if findings else "Модель совпадает")
    return {"findings": findings, "links": links, "counts": counts, "verdict": verdict,
            "model_tables": len(expected), "sql_tables": len(actual)}

"""Чтение табличных выгрузок, загруженных из браузера."""

import csv
from io import StringIO


def records(data, required):
    reader = csv.DictReader(StringIO(data.lstrip("\ufeff"), newline=""), strict=True)
    try:
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("CSV должен содержать строку с уникальными именами столбцов.")
        omitted = set(required) - set(reader.fieldnames)
        if omitted:
            raise ValueError(f"В CSV нет столбцов · {', '.join(sorted(omitted))}.")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Строка {reader.line_num} содержит неверное число полей.")
            yield reader.line_num, {name: row[name].strip() for name in required}
    except csv.Error as error:
        raise ValueError(f"Неверный формат CSV рядом со строкой {reader.line_num}.") from error

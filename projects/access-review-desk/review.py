"""Сверка кадрового снимка с прямыми и наследуемыми назначениями."""
from collections import defaultdict
import csv
from datetime import date
from graphlib import CycleError, TopologicalSorter
from io import StringIO
import re

HEADERS = {
    "employees": ("employee", "status", "role"),
    "policy": ("role", "right"),
    "groups": ("group", "kind", "target"),
    "grants": ("employee", "kind", "target"),
    "exceptions": ("employee", "right", "start", "end"),
}
LABELS = {
    "employees": "Сотрудники", "policy": "Права по ролям", "groups": "Состав групп",
    "grants": "Фактические назначения", "exceptions": "Временные исключения",
}
STATUSES = {
    "extra": "Лишнее право", "missing": "Недостающее право", "allowed": "Исключение",
    "match": "Совпадение", "unknown": "Уточнить источник", "uncertain": "Уточнить состав групп",
}
MAX_PATHS = 30_000
MAX_ROWS = 5_000
MAX_LENGTH = 600_000
IDENTIFIER = re.compile(r"[\w][\w.-]{0,59}")


class Invalid(ValueError):
    """Ошибку можно исправить в исходной таблице."""


def parse_date(value, label):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return day
    except ValueError as error:
        raise Invalid(f"{label}. Укажите дату в формате ГГГГ-ММ-ДД.") from error


def records(source, kind):
    label = LABELS[kind]
    source = source.removeprefix("\ufeff")
    if len(source.encode("utf-8")) > MAX_LENGTH:
        raise Invalid(f"{label}. Размер файла превышает 600 КБ.")
    header = source.partition("\n")[0]
    delimiter = ";" if ";" in header and "," not in header else ","
    reader = csv.reader(StringIO(source, newline=""), delimiter=delimiter, strict=True)
    seen = set()
    try:
        if tuple(item.strip() for item in next(reader, [])) != HEADERS[kind]:
            raise Invalid(f"{label}. Ожидаемые столбцы по порядку — {', '.join(HEADERS[kind])}.")
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            context = f"{label}, строка {line}"
            values = tuple(item.strip() for item in row)
            if len(values) != len(HEADERS[kind]):
                raise Invalid(f"{context}. Проверьте число столбцов.")
            if values in seen:
                raise Invalid(f"{context}. Повтор записи.")
            seen.add(values)
            if len(seen) > MAX_ROWS:
                raise Invalid(f"{label}. Допустимо до {MAX_ROWS} записей.")
            for key, value in zip(HEADERS[kind], values):
                if key in {"start", "end"} or (kind == "employees" and key == "role" and not value):
                    continue
                if not IDENTIFIER.fullmatch(value):
                    raise Invalid(f"{context}. Поле {key} должно содержать от 1 до 60 букв, цифр или знаков _-. Начните с буквы, цифры или _.")
            yield line, values
    except csv.Error as error:
        raise Invalid(f"{label}, строка {reader.line_num}. Проверьте кавычки и разделитель.") from error


def read_policy(sources):
    roles = defaultdict(dict)
    for line, (role, right) in records(sources["policy"], "policy"):
        roles[role][right] = line
    employees = {}
    for line, (person, status, role) in records(sources["employees"], "employees"):
        label = f"Сотрудники, строка {line}"
        if person in employees:
            raise Invalid(f"{label}. Сотрудник «{person}» уже указан.")
        if status not in {"работает", "уволен"}:
            raise Invalid(f"{label}. Допустимые статусы — работает и уволен.")
        if status == "работает" and role not in roles:
            raise Invalid(f"{label}. У роли «{role}» нет правил. Проверьте таблицу прав по ролям.")
        employees[person] = (status, role, line)
    if not employees:
        raise Invalid("Добавьте хотя бы одного сотрудника.")
    return roles, employees


def read_exceptions(source, employees):
    periods = defaultdict(list)
    for line, (person, right, start, end) in records(source, "exceptions"):
        context = f"Временные исключения, строка {line}"
        if person not in employees:
            raise Invalid(f"{context}. Неизвестный сотрудник «{person}».")
        if parse_date(start, context) > parse_date(end, context):
            raise Invalid(f"{context}. Дата начала позже даты окончания.")
        periods[person, right].append((start, end, line))
    return periods


def check_kind(kind, label):
    if kind not in {"группа", "право"}:
        raise Invalid(f"{label}. Укажите группу или право в поле kind.")


def group_paths(source):
    groups = defaultdict(list)
    for line, (group, kind, target) in records(source, "groups"):
        check_kind(kind, f"Состав групп, строка {line}")
        groups[group].append((kind, target, line))
    dependencies = {}
    for group, items in groups.items():
        dependencies[group] = []
        for kind, target, line in items:
            if kind == "группа":
                if target not in groups:
                    raise Invalid(f"Состав групп, строка {line}. Вложенная группа «{target}» отсутствует.")
                dependencies[group].append(target)
    try:
        order = list(TopologicalSorter(dependencies).static_order())
    except CycleError as error:
        raise Invalid("Цикл групп. " + " → ".join(reversed(error.args[1])) + ".") from error

    paths = {}
    count = 0
    for group in order:
        expanded = []
        for kind, target, line in groups[group]:
            entries = [(target, target)] if kind == "право" else paths[target]
            for right, path in entries:
                chain = f"{group} [строка {line}] → {path}"
                count += 1
                if count > MAX_PATHS or len(chain) > 2400:
                    raise Invalid("Слишком много путей или слишком длинная цепочка групп. Сократите состав групп.")
                expanded.append((right, chain))
        paths[group] = expanded
    return paths


def reconcile(sources, day):
    parse_date(day, "Дата сверки")
    roles, employees = read_policy(sources)
    periods = read_exceptions(sources["exceptions"], employees)
    paths = group_paths(sources["groups"])
    actual = defaultdict(list)
    unresolved = set()
    findings = []
    count = 0
    for line, (person, kind, target) in records(sources["grants"], "grants"):
        check_kind(kind, f"Фактические назначения, строка {line}")
        issues = []
        if person not in employees:
            issues.append("Сотрудник отсутствует в кадровом снимке.")
        if kind == "группа" and target not in paths:
            issues.append("Группа отсутствует в справочнике.")
            unresolved.add(person)
        if issues:
            findings.append({"person": person, "right": target, "status": "unknown", "why": " ".join(issues),
                             "paths": [f"Назначения, строка {line} · {kind} {target}"], "basis": []})
            continue
        entries = paths[target] if kind == "группа" else [(target, f"Прямое назначение → {target}")]
        count += len(entries)
        if count > MAX_PATHS:
            raise Invalid("Слишком много путей назначения. Разделите выгрузку на части по сотрудникам.")
        for right, path in entries:
            actual[person, right].append(f"Назначения, строка {line} · {path}")

    expected = {}
    for person, (status, role, _) in employees.items():
        if status == "работает":
            for right, line in roles[role].items():
                expected[person, right] = f"Роль {role} · права по ролям, строка {line}"
                if len(expected) > MAX_PATHS:
                    raise Invalid("Слишком много прав по ролям. Разделите выгрузку по сотрудникам.")

    for person, right in sorted(set(actual) | set(expected)):
        status, role, line = employees[person]
        basis = [f"Сотрудники, строка {line} · {status}" + (f" · {role}" if role else "")]
        if (person, right) in expected:
            basis.append(expected[person, right])
        active = False
        for start, end, period_line in periods.get((person, right), []):
            valid = start <= day <= end and status == "работает"
            active |= valid
            state = "действует" if valid else "не действует"
            basis.append(f"Исключения, строка {period_line} · {start} – {end} · {state}")
        evidence = actual.get((person, right), [])
        if not evidence:
            if person in unresolved:
                result, why = "uncertain", "В неизвестной группе может быть это право."
            else:
                result, why = "missing", "Роль требует право, но в назначениях его нет."
        elif (person, right) in expected:
            result, why = "match", "Право предусмотрено ролью."
        elif active:
            result, why = "allowed", "Назначение разрешено временным исключением."
        else:
            result = "extra"
            why = "Сотрудник уволен." if status == "уволен" else "У текущей роли нет этого права."
        findings.append({"person": person, "right": right, "status": result, "why": why,
                         "paths": evidence, "basis": basis})
    findings.sort(key=lambda row: (row["person"], row["right"], row["status"]))
    for index, row in enumerate(findings, 1):
        row["id"] = index
    return {"findings": findings, "employees": sorted(employees)}

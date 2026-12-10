"""Входные данные одного дня и правила валидации."""
from dataclasses import dataclass
import csv
from io import StringIO
import re

ROOMS = ("room", "capacity")
LESSONS = ("id", "title", "teacher", "group", "size", "room", "start", "duration",
           "alternate_rooms", "alternate_starts", "locked")
CLOSURES = ("kind", "resource", "start", "end")


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    teacher: str
    group: str
    size: int
    room: str
    start: int
    duration: int
    alternate_rooms: tuple
    alternate_starts: tuple
    locked: bool


@dataclass(frozen=True)
class Closure:
    kind: str
    resource: str
    start: int
    end: int


def rows(content, header, label, limit):
    if not content.strip():
        if header == CLOSURES:
            return []
        raise ValueError(f"{label}. Добавьте данные или загрузите пример.")
    if len(content.encode("utf-8")) > 75_000:
        raise ValueError(f"{label}. Допустимый размер файла — 75 КБ.")
    content = content.strip().lstrip("\ufeff")
    delimiter = ";" if content.splitlines()[0].count(";") > content.splitlines()[0].count(",") else ","
    try:
        table = csv.reader(StringIO(content, newline=""), delimiter=delimiter, strict=True)
        if tuple(item.strip() for item in next(table, [])) != header:
            raise ValueError(f"{label}. Заголовки должны идти в таком порядке: " + ", ".join(header))
        result = []
        for record in table:
            if not any(value.strip() for value in record):
                continue
            if len(record) != len(header):
                raise ValueError(f"{label}. Проверьте число полей около строки {table.line_num}.")
            values = [value.strip() for value in record]
            if any(len(value) > 160 or any(ord(char) < 32 for char in value) for value in values):
                raise ValueError(f"{label}. Недопустимое или слишком длинное поле около строки {table.line_num}.")
            result.append(dict(zip(header, values)))
            if len(result) > limit:
                raise ValueError(f"{label}. Максимум строк — {limit}.")
        return result
    except csv.Error as error:
        raise ValueError(f"{label}. Проверьте разделители и кавычки в CSV.") from error


def parse_time(value, allow_end=False):
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise ValueError(f"Время «{value}» должно быть в формате ЧЧ:ММ.")
    hour, minute = map(int, value.split(":"))
    if minute > 59 or (hour > 23 and not (allow_end and hour == 24 and minute == 0)):
        raise ValueError(f"Время «{value}» выходит за пределы дня.")
    return hour * 60 + minute


def time_label(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def positive(value, name, maximum):
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= maximum:
        raise ValueError(f"Поле «{name}» должно содержать целое число от 1 до {maximum}.")
    return int(value)


def variants(value, original, parse):
    candidates = tuple(dict.fromkeys([original, *(parse(v.strip()) for v in value.split("|") if v.strip())]))
    if len(candidates) > 7:
        raise ValueError("У одного занятия может быть до шести дополнительных кабинетов и времён.")
    return candidates


def parse_input(rooms_csv, lessons_csv, closures_csv):
    rooms = {}
    for row in rows(rooms_csv, ROOMS, "Кабинеты", 40):
        name = row["room"]
        if not name or "|" in name or name in rooms:
            raise ValueError("Имена кабинетов должны быть заполнены, уникальны и без символа |.")
        rooms[name] = positive(row["capacity"], "вместимость", 10_000)
    if not rooms:
        raise ValueError("Добавьте хотя бы один кабинет.")

    lessons, identifiers = [], set()
    for row in rows(lessons_csv, LESSONS, "Занятия", 32):
        identifier = row["id"]
        if not all(row[name] for name in ("id", "title", "teacher", "group")) or identifier in identifiers:
            raise ValueError("У каждого занятия нужны название, преподаватель, группа и уникальный ID.")
        identifiers.add(identifier)
        if row["locked"] not in {"0", "1"}:
            raise ValueError(f"Занятие {identifier}. В поле locked используйте 0 или 1.")
        start = parse_time(row["start"])
        duration = positive(row["duration"], "длительность", 1440)
        room = row["room"]
        alternate_rooms = variants(row["alternate_rooms"], room, str)
        alternate_starts = variants(row["alternate_starts"], start, parse_time)
        if any(value not in rooms for value in alternate_rooms):
            raise ValueError(f"Занятие {identifier}. Проверьте названия кабинетов по справочнику.")
        if any(value + duration > 1440 for value in alternate_starts):
            raise ValueError(f"Занятие {identifier}. Занятие выходит за границу дня.")
        lessons.append(Lesson(identifier, row["title"], row["teacher"], row["group"],
                              positive(row["size"], "число участников", 10_000), room, start,
                              duration, alternate_rooms, alternate_starts, row["locked"] == "1"))
    if not lessons:
        raise ValueError("Добавьте хотя бы одно занятие.")

    known = {"room": rooms, "teacher": {lesson.teacher for lesson in lessons}}
    closures = []
    for row in rows(closures_csv, CLOSURES, "Недоступность", 120):
        kind, resource = row["kind"], row["resource"]
        if kind not in known or resource not in known[kind]:
            raise ValueError("В недоступности укажите известный кабинет (room) или преподавателя (teacher).")
        start, end = parse_time(row["start"]), parse_time(row["end"], allow_end=True)
        if start >= end:
            raise ValueError("Конец периода недоступности должен быть позже начала.")
        closures.append(Closure(kind, resource, start, end))
    return rooms, lessons, closures

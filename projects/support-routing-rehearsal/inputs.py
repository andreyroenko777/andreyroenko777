"""Чтение правил, снимка очередей и пакета обращений."""
from dataclasses import dataclass
import csv
from datetime import date, datetime, time, timedelta, timezone
from io import StringIO
import json
import re

TICKET_HEADER = ("id", "received_at", "channel", "topic", "urgency")
CONDITIONS = ("channel", "topic", "urgency")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_BYTES = 225_000


@dataclass(frozen=True)
class Queue:
    capacity: int
    occupied: int
    zone: timezone
    week: dict
    exceptions: dict

    def windows(self, day):
        return self.exceptions.get(day, self.week.get(WEEKDAYS[day.weekday()], ()))


@dataclass(frozen=True)
class Rule:
    id: str
    priority: int
    when: tuple
    queue: str
    fallback: str | None
    response_minutes: int


@dataclass(frozen=True)
class Ticket:
    id: str
    received: datetime
    fields: tuple


def clean_text(value):
    if (not isinstance(value, str) or not value or value != value.strip() or len(value) > 100
            or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)):
        raise ValueError("Ожидается непустое текстовое значение до 100 символов.")
    return value


def bounded_int(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Ожидается целое число от {minimum} до {maximum}.")
    return value


def shape(value, required, optional=()):
    if not isinstance(value, dict) or set(required) - value.keys() or value.keys() - set(required) - set(optional):
        raise ValueError("Проверьте поля объекта по шаблону. Обязательные поля · " + ", ".join(required) + ".")
    return value


def unique_json(fields):
    result = {}
    for key, value in fields:
        clean_text(key)
        if key in result:
            raise ValueError(f"В JSON повторяется ключ «{key}».")
        result[key] = value
    return result


def read_zone(value):
    if not isinstance(value, str) or not re.fullmatch(r"[+-][0-9]{2}:[0-9]{2}", value):
        raise ValueError("Смещение календаря задаётся в формате +03:00.")
    hours, minutes = int(value[1:3]), int(value[4:6])
    if minutes > 59 or hours * 60 + minutes > 14 * 60:
        raise ValueError("Смещение календаря должно быть в диапазоне от −14:00 до +14:00.")
    offset = timedelta(hours=hours, minutes=minutes)
    return timezone(offset if value[0] == "+" else -offset)


def as_minute(value, allow_end=False):
    if allow_end and value == "24:00":
        return 1440
    if isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return int(value[:2]) * 60 + int(value[3:])
    raise ValueError("Ожидается время ЧЧ:ММ. 24:00 допустимо как конец интервала.")


def read_windows(value):
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError("День описывается массивом из максимум 10 рабочих интервалов.")
    intervals = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("Укажите начало и конец каждого интервала.")
        start, end = as_minute(item[0]), as_minute(item[1], allow_end=True)
        if start >= end:
            raise ValueError("Конец рабочего интервала должен наступать позже начала.")
        intervals.append((start, end))
    intervals.sort()
    if any(left[1] > right[0] for left, right in zip(intervals, intervals[1:])):
        raise ValueError("Рабочие интервалы одного дня пересекаются.")
    return intervals


def read_queue(value):
    shape(value, ("capacity", "occupied", "utc_offset", "week"), ("exceptions",))
    capacity = bounded_int(value["capacity"], 0, 100000)
    occupied = bounded_int(value["occupied"], 0, capacity)
    zone = read_zone(value["utc_offset"])
    week = {key: read_windows(windows) for key, windows in shape(value["week"], (), WEEKDAYS).items()}
    if not any(week.values()):
        raise ValueError("Добавьте хотя бы один рабочий интервал в неделю.")
    raw_exceptions = value.get("exceptions", {})
    if not isinstance(raw_exceptions, dict) or len(raw_exceptions) > 366:
        raise ValueError("Исключения задаются словарём с максимум 366 датами.")
    exceptions = {}
    for key, windows in raw_exceptions.items():
        try:
            day = date.fromisoformat(key)
            if day.isoformat() != key:
                raise ValueError()
        except ValueError as error:
            raise ValueError("Для исключения укажите дату ГГГГ-ММ-ДД.") from error
        exceptions[day] = read_windows(windows)
    return Queue(capacity, occupied, zone, week, exceptions)


def parse_config(raw):
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Настройки JSON должны занимать до 225 КБ.")
    try:
        config = json.loads(raw.removeprefix("\ufeff"), object_pairs_hook=unique_json)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Проверьте синтаксис и вложенность JSON настроек.") from error
    shape(config, ("queues", "rules"))
    raw_queues = config["queues"]
    if not isinstance(raw_queues, dict) or not 1 <= len(raw_queues) <= 30:
        raise ValueError("Опишите от 1 до 30 очередей.")
    queues = {}
    for key, value in raw_queues.items():
        try:
            queues[clean_text(key)] = read_queue(value)
        except ValueError as error:
            raise ValueError(f"Очередь «{key}». {error}") from error
    raw_rules = config["rules"]
    if not isinstance(raw_rules, list) or not 1 <= len(raw_rules) <= 200:
        raise ValueError("Добавьте от 1 до 200 правил.")
    rules, seen = [], set()
    for index, value in enumerate(raw_rules, 1):
        try:
            shape(value, ("id", "priority", "when", "queue", "response_minutes"), ("fallback",))
            identifier = clean_text(value["id"])
            if identifier in seen:
                raise ValueError(f"ID «{identifier}» повторяется.")
            seen.add(identifier)
            when = shape(value["when"], (), CONDITIONS)
            conditions = tuple(clean_text(when.get(key, "*")) for key in CONDITIONS)
            primary, fallback = clean_text(value["queue"]), value.get("fallback")
            if fallback is not None:
                fallback = clean_text(fallback)
            if primary not in queues or (fallback is not None and (fallback == primary or fallback not in queues)):
                raise ValueError("Укажите существующие и разные очереди.")
            priority = bounded_int(value["priority"], 0, 9999)
            minutes = bounded_int(value["response_minutes"], 1, 10080)
            rules.append(Rule(identifier, priority, conditions, primary, fallback, minutes))
        except ValueError as error:
            raise ValueError(f"Правило №{index}. {error}") from error
    return queues, rules


def receive_time(value):
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})"
    if re.fullmatch(pattern, value) and 2000 <= int(value[:4]) <= 2099:
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except ValueError:
            pass
    raise ValueError("Дата поступления должна быть с секундами и часовым поясом ISO 8601, годы 2000–2099.")


def parse_tickets(raw):
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Файл обращений должен занимать до 225 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        raise ValueError("Добавьте обращения.")
    delimiter = ";" if ";" in raw.splitlines()[0] else ","
    reader = csv.reader(StringIO(raw, newline=""), delimiter=delimiter, strict=True)
    tickets, seen = [], set()
    try:
        if tuple(value.strip() for value in next(reader, [])) != TICKET_HEADER:
            raise ValueError("Заголовок должен совпадать с шаблоном CSV.")
        for row in reader:
            if not any(value.strip() for value in row):
                continue
            if len(row) != len(TICKET_HEADER):
                raise ValueError("Проверьте количество полей.")
            identifier, received, *fields = (clean_text(value.strip()) for value in row)
            if identifier in seen or "*" in fields:
                raise ValueError("ID должен быть уникальным. Для обращения укажите конкретные признаки.")
            seen.add(identifier)
            tickets.append(Ticket(identifier, receive_time(received), tuple(fields)))
            if len(tickets) > 1000:
                raise ValueError("Добавьте до 1000 обращений.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"Обращения, строка {reader.line_num or 1}. {error}") from error
    if not tickets:
        raise ValueError("В CSV нужна хотя бы одна строка обращения.")
    return tickets

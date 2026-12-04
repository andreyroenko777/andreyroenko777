"""Контракт и проверка журнала согласований."""

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import StringIO

COLUMNS = ("request_id", "revision", "actor", "decision", "previous_state", "state",
           "occurred_at", "previous_deadline", "deadline")
WAITING = {"LEAD_REVIEW": "lead", "FINANCE_REVIEW": "finance"}
ID = re.compile(r"[A-Za-z0-9._-]{1,80}\Z")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|\+00:00)\Z")
MAX_ROWS = 15_000


@dataclass(frozen=True)
class Event:
    request_id: str
    revision: int
    actor: str
    decision: str
    previous_state: str | None
    state: str
    occurred_at: datetime
    previous_deadline: datetime | None
    deadline: datetime | None

    def values(self):
        return tuple(getattr(self, name) for name in COLUMNS)


def parse_time(value):
    """Фиксируем UTC как наивное время для хранения в DuckDB."""
    if not TIMESTAMP.fullmatch(value):
        raise ValueError("Укажите дату и время UTC в формате ISO 8601.")
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0):
        raise ValueError("Укажите время в UTC.")
    return result.replace(tzinfo=None)


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_event(row, as_of):
    revision = row["revision"]
    if not re.fullmatch(r"[1-9][0-9]{0,8}", revision):
        raise ValueError("Версия события должна быть положительным целым числом.")
    occurred = parse_time(row["occurred_at"])
    previous_due = parse_time(row["previous_deadline"]) if row["previous_deadline"] else None
    due = parse_time(row["deadline"]) if row["deadline"] else None
    if occurred > as_of:
        raise ValueError("Время события позже даты среза.")
    current_state = row["state"]
    if (due is None) != (current_state not in WAITING) or (due and due <= occurred):
        raise ValueError("Для этапа согласования нужен срок позже входа на этап.")
    return Event(row["request_id"], int(revision), row["actor"], row["decision"],
                 row["previous_state"] or None, current_state, occurred, previous_due, due)


def allowed(previous, event):
    decision, actor, state = event.decision, event.actor, event.state
    if previous is None:
        return (decision, actor, state) == ("SUBMIT", "author", "LEAD_REVIEW")
    if previous.state == "NEEDS_WORK":
        return (decision, actor, state) == ("RESUBMIT", "author", "LEAD_REVIEW")
    if previous.state not in WAITING or actor != WAITING[previous.state]:
        return False
    if decision == "RETURN":
        return state == "NEEDS_WORK"
    if decision == "REJECT":
        return state == "REJECTED"
    return decision == "APPROVE" and (state == "APPROVED" or
                                      (previous.state == "LEAD_REVIEW" and state == "FINANCE_REVIEW"))


def check_sequence(events):
    previous = None
    for index, event in enumerate(events, 1):
        if event.revision != index:
            return f"Неполная цепочка версий. Ожидалась версия {index}."
        if event.previous_state != (previous.state if previous else None):
            return f"Предыдущее состояние не совпадает. Версия {index}."
        if event.previous_deadline != (previous.deadline if previous else None):
            return f"Предыдущий срок не совпадает. Версия {index}."
        if previous and event.occurred_at < previous.occurred_at:
            return f"Время пошло назад. Версия {index}."
        if not allowed(previous, event):
            return f"Переход или роль противоречат правилам. Версия {index}."
        previous = event
    return None


def inspect(text, as_of):
    reader = csv.DictReader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    by_request = defaultdict(dict)
    flagged, errors = set(), []
    rows = duplicates = unnamed = 0

    def issue(request_id, message, line=None):
        errors.append({"request_id": request_id, "line": line, "message": message})

    try:
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or not set(COLUMNS) <= set(fields):
            raise ValueError("Проверьте заголовок CSV. Требуются столбцы из образца без повторов.")
        for raw in reader:
            rows += 1
            if rows > MAX_ROWS:
                raise ValueError("Импортируйте до 15 000 строк за один раз.")
            request_id = (raw.get("request_id") or "").strip()
            if not ID.fullmatch(request_id) or request_id.startswith(("-", ".")):
                unnamed += 1
                issue(None, "Некорректный идентификатор заявки.", reader.line_num)
                continue
            try:
                if None in raw or any(value is None for value in raw.values()):
                    raise ValueError("Число полей не совпадает с заголовком.")
                event = parse_event({key: raw[key].strip() for key in COLUMNS}, as_of)
            except ValueError as error:
                flagged.add(request_id)
                issue(request_id, str(error), reader.line_num)
                continue
            versions = by_request[request_id]
            previous = versions.setdefault(event.revision, event)
            if previous is event:
                continue
            if previous == event:
                duplicates += 1
            else:
                flagged.add(request_id)
                issue(request_id, f"Две разные записи для версии {event.revision}.", reader.line_num)
    except csv.Error as error:
        raise ValueError(f"CSV не читается рядом со строкой {reader.line_num}.") from error
    if not rows:
        raise ValueError("В журнале нет ни одного события.")

    accepted = []
    accepted_requests = 0
    for request_id, versions in sorted(by_request.items()):
        if request_id in flagged:
            continue
        events = sorted(versions.values(), key=lambda event: event.revision)
        if error := check_sequence(events):
            flagged.add(request_id)
            issue(request_id, error)
            continue
        accepted_requests += 1
        accepted.extend(events)

    quality = {"rows": rows, "accepted": len(accepted), "duplicates": duplicates,
               "excluded": rows - len(accepted) - duplicates,
               "requests": accepted_requests, "excluded_requests": len(flagged),
               "unassigned": unnamed, "issue_count": len(errors), "issues": errors[:100]}
    return accepted, quality

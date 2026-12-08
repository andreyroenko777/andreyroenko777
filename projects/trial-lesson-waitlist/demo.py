"""Проверка бизнес-сценария на вымышленных данных."""

from datetime import datetime, timedelta, timezone

from waitlist import Conflict, Waitlist

MOSCOW = timezone(timedelta(hours=3))


def time(hour, minute):
    return datetime(2026, 12, 10, hour, minute, tzinfo=MOSCOW)


def demo():
    now = time(14, 30)
    lesson = Waitlist(time(18, 0), 1, lambda: now)
    primary = lesson.register("Оля", "register")
    first = lesson.register("Аня", "register")
    second = lesson.register("Борис", "register")
    print("Оля получила единственное место. В очереди Аня и Борис.")

    now = time(15, 10)
    lesson.withdraw("Оля", primary.id, "withdraw")
    deadline = lesson.get("Аня", first.id).expires_at
    print(f"Аня получила приглашение до {deadline:%H:%M} МСК.")

    now = time(17, 10)
    try:
        lesson.accept("Аня", first.id, "late-accept")
    except Conflict as exc:
        print("В 17:10 приглашение Ани уже истекло." if exc.code == "OFFER_EXPIRED" else exc.code)
    deadline = lesson.get("Борис", second.id).expires_at
    print(f"Борис получил приглашение до {deadline:%H:%M} МСК.")

    now = time(17, 20)
    confirmed = lesson.accept("Борис", second.id, "accept")
    repeated = lesson.accept("Борис", second.id, "accept")
    assert confirmed == repeated
    print("Борис подтвердил участие. Повторный запрос вернул то же подтверждение.")
    print(f"Переходов в журнале · {len(lesson.events)}")


if __name__ == "__main__":
    demo()

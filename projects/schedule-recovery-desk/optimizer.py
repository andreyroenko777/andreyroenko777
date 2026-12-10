"""Ограничения и поиск расписания с лексикографической целью."""
from collections import Counter
from dataclasses import dataclass
from time import monotonic

from inputs import time_label


@dataclass(frozen=True)
class Placement:
    room: str
    start: int


def overlaps(first, first_end, second, second_end):
    return first < second_end and second < first_end


def resource_block(lesson, placement, rooms, closures):
    if rooms[placement.room] < lesson.size:
        return "Не хватает мест в кабинете."
    end = placement.start + lesson.duration
    for closure in closures:
        resource = placement.room if closure.kind == "room" else lesson.teacher
        if closure.resource == resource and overlaps(placement.start, end, closure.start, closure.end):
            return "Кабинет закрыт." if closure.kind == "room" else "Преподаватель недоступен."
    return None


def clash(lesson, placement, scheduled):
    for other, assigned in scheduled:
        if not overlaps(placement.start, placement.start + lesson.duration,
                        assigned.start, assigned.start + other.duration):
            continue
        if placement.room == assigned.room:
            return f"Кабинет занят занятием «{other.title}»."
        if lesson.teacher == other.teacher:
            return f"Преподаватель ведёт занятие «{other.title}»."
        if lesson.group == other.group:
            return f"У группы занятие «{other.title}»."
    return None


def cost(lesson, placement):
    return (int((placement.room, placement.start) != (lesson.room, lesson.start)),
            abs(placement.start - lesson.start))


def optimize(rooms, lessons, closures, *, seconds=1.6, max_nodes=160_000):
    occupied, candidates, blocked = [], {}, {}
    for lesson in lessons:
        if not lesson.locked:
            continue
        placement = Placement(lesson.room, lesson.start)
        reason = resource_block(lesson, placement, rooms, closures) or clash(lesson, placement, occupied)
        if reason:
            raise ValueError(f"Закреплённое занятие «{lesson.title}». {reason} Измените входные данные.")
        occupied.append((lesson, placement))

    for lesson in lessons:
        if lesson.locked:
            continue
        viable, reasons = [], Counter()
        for room in lesson.alternate_rooms:
            for start in lesson.alternate_starts:
                placement = Placement(room, start)
                reason = resource_block(lesson, placement, rooms, closures) or clash(lesson, placement, occupied)
                if reason:
                    reasons[reason] += 1
                else:
                    viable.append(placement)
        candidates[lesson.id] = sorted(viable, key=lambda spot: (*cost(lesson, spot), spot.start, spot.room))
        blocked[lesson.id] = reasons

    pending = sorted((lesson for lesson in lessons if not lesson.locked),
                     key=lambda lesson: (len(candidates[lesson.id]), lesson.start, lesson.id))
    unavoidable = [0] * (len(pending) + 1)
    for index in range(len(pending) - 1, -1, -1):
        unavoidable[index] = unavoidable[index + 1] + int(not candidates[pending[index].id])
    # До поиска сохраняем допустимый результат, чтобы лимит времени не терял все размещения.
    locked = list(occupied)
    for lesson in pending:
        for option in candidates[lesson.id]:
            if not clash(lesson, option, occupied):
                occupied.append((lesson, option))
                break
    best = list(occupied)
    score = (len(lessons) - len(best), sum(cost(lesson, spot)[0] for lesson, spot in best),
             sum(cost(lesson, spot)[1] for lesson, spot in best))
    occupied = locked
    deadline = monotonic() + seconds
    visits = 0
    timed_out = False

    def search(index, missing, moved, shift):
        nonlocal score, best, visits, timed_out
        if (missing + unavoidable[index], moved, shift) >= score:
            return
        if index == len(pending):
            score, best = (missing, moved, shift), list(occupied)
            return
        if visits >= max_nodes or monotonic() >= deadline:
            timed_out = True
            return
        visits += 1
        lesson = pending[index]
        for spot in candidates[lesson.id]:
            if not clash(lesson, spot, occupied):
                change, delay = cost(lesson, spot)
                occupied.append((lesson, spot))
                search(index + 1, missing, moved + change, shift + delay)
                occupied.pop()
            if timed_out:
                return
        search(index + 1, missing + 1, moved, shift)

    search(0, 0, 0, 0)
    assigned = {lesson.id: spot for lesson, spot in best}
    result = []
    for lesson in sorted(lessons, key=lambda item: (item.start, item.id)):
        spot = assigned.get(lesson.id)
        if spot is None:
            reasons = blocked[lesson.id].copy()
            for option in candidates[lesson.id]:
                conflict = clash(lesson, option, best)
                if conflict:
                    reasons[conflict] += 1
            base = [f"{reason} Вариантов · {amount}" for reason, amount in reasons.most_common(5)]
            note = " ".join(base) or "Попробуйте добавить варианты и повторить расчёт."
            state = "Требует решения"
        elif cost(lesson, spot)[0]:
            state, note = "Перенос", "Согласуйте время и кабинет с участниками."
        else:
            state, note = "Без изменений", "Закреплено оператором." if lesson.locked else ""
        result.append(dict(id=lesson.id, title=lesson.title, teacher=lesson.teacher, group=lesson.group,
                           old_room=lesson.room, old_start=time_label(lesson.start),
                           new_room=spot.room if spot else "", new_start=time_label(spot.start) if spot else "",
                           new_end=time_label(spot.start + lesson.duration) if spot else "",
                           state=state, note=note))
    return dict(rows=result, missing=score[0], moved=score[1], shift=score[2],
                optimal=not timed_out)

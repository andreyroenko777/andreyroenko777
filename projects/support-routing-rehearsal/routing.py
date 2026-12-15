"""Симуляция назначения команд и расчёт срока первого ответа."""
from datetime import datetime, time, timedelta, timezone

from inputs import parse_config, parse_tickets

HORIZON_DAYS = 370


def due_at(received, queue, minutes):
    start = received.astimezone(queue.zone)
    target = timedelta(minutes=minutes)
    for offset in range(HORIZON_DAYS + 1):
        day = start.date() + timedelta(days=offset)
        midnight = datetime.combine(day, time(), queue.zone)
        for start_minute, end_minute in queue.windows(day):
            window_start = max(start, midnight + timedelta(minutes=start_minute))
            window_end = midnight + timedelta(minutes=end_minute)
            if window_end <= window_start:
                continue
            available = window_end - window_start
            if target <= available:
                return window_start + target
            target -= available
    return None


def simulate(config, tickets_csv):
    queues, rules = parse_config(config)
    tickets = sorted(parse_tickets(tickets_csv), key=lambda ticket: (ticket.received, ticket.id))
    capacity = {name: queue.capacity - queue.occupied for name, queue in queues.items()}
    initial = capacity.copy()
    rows = []
    for ticket in tickets:
        matches = [rule for rule in rules if all(
            expected in {"*", actual} for expected, actual in zip(rule.when, ticket.fields)
        )]
        top = max((rule.priority for rule in matches), default=None)
        winners = [rule for rule in matches if rule.priority == top]
        assigned, preferred, reserve, selected, deadline = "", "", "", "", None
        if not winners:
            status = "Правило не найдено"
            explanation = "Ни одно правило не подошло к каналу, теме и срочности."
        elif len(winners) > 1:
            status = "Конфликт правил"
            explanation = "Несколько правил имеют одинаковый высший приоритет."
        else:
            rule = winners[0]
            selected, preferred, reserve = rule.id, rule.queue, rule.fallback or ""
            if capacity[preferred] > 0:
                assigned = preferred
                status, explanation = "Назначено", "В основной очереди есть место."
            elif reserve and capacity[reserve] > 0:
                assigned = reserve
                status, explanation = "Резервная очередь", "Основная очередь заполнена."
            else:
                status = "Очередь заполнена"
                explanation = ("Основная и резервная очереди заполнены." if reserve
                               else "Основная очередь заполнена, резервная очередь не задана.")
            if assigned:
                capacity[assigned] -= 1
                deadline = due_at(ticket.received, queues[assigned], rule.response_minutes)
                if deadline is None:
                    explanation += f" Срок выходит за горизонт в {HORIZON_DAYS} дней."

        channel, topic, urgency = ticket.fields
        rows.append(dict(id=ticket.id, received=ticket.received.isoformat(), channel=channel,
                         topic=topic, urgency=urgency, matched=[rule.id for rule in matches],
                         top=top, selected=selected, preferred=preferred, reserve=reserve,
                         assigned=assigned, status=status, explanation=explanation,
                         due_local=deadline.isoformat() if deadline else "",
                         due_utc=deadline.astimezone(timezone.utc).isoformat() if deadline else ""))
    return dict(rows=rows, queues=[dict(name=name, before=initial[name], after=capacity[name]) for name in queues],
                assigned=sum(bool(row["assigned"]) for row in rows),
                fallback=sum(row["status"] == "Резервная очередь" for row in rows))

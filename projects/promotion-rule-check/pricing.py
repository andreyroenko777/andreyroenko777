"""Проверка правил скидок и поиск воспроизводимых пересечений."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import csv
from io import StringIO
from itertools import combinations
import re

HEADER = ("id", "from", "until", "channel", "segment", "min_total", "max_total",
          "kind", "value", "priority")
CENT = Decimal("0.01")
LIMIT = Decimal("1000000000")
MAX_RULES = 30
MAX_BYTES = 60_000


@dataclass(frozen=True)
class Cart:
    day: date
    channel: str
    segment: str
    amount: Decimal


@dataclass(frozen=True)
class Rule:
    id: str
    start: date
    end: date
    channel: str
    segment: str
    low: Decimal
    high: Decimal | None
    kind: str
    value: Decimal
    priority: int

    def checks(self, cart):
        checks = (
            (self.start <= cart.day < self.end, "Период действия"),
            (self.channel in {"*", cart.channel}, "Канал"),
            (self.segment in {"*", cart.segment}, "Сегмент"),
            (self.low <= cart.amount and (self.high is None or cart.amount < self.high), "Сумма корзины"),
        )
        return [label for passed, label in checks if not passed]

    def discount(self, total):
        raw = total * self.value / 100 if self.kind == "percent" else self.value
        return min(total, raw.quantize(CENT, rounding=ROUND_HALF_UP))


def parse_day(value):
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise ValueError(f"Дата «{value}» должна быть в формате ГГГГ-ММ-ДД.")


def money(value):
    if not re.fullmatch(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?", value):
        raise ValueError("Введите сумму или процент с точностью до двух знаков.")
    parsed = Decimal(value.replace(",", "."))
    if parsed > LIMIT:
        raise ValueError("Укажите сумму до 1 000 000 000.")
    return parsed


def name(value, label):
    if not value or len(value) > 80 or any(ord(char) < 32 for char in value):
        raise ValueError(f"Заполните поле «{label}», до 80 символов.")
    return value


def read_rules(raw):
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Таблица правил должна занимать до 60 КБ.")
    raw = raw.removeprefix("\ufeff").strip()
    if not raw:
        raise ValueError("Загрузите правила скидок.")
    delimiter = ";" if ";" in raw.splitlines()[0] else ","
    reader = csv.reader(StringIO(raw, newline=""), delimiter=delimiter, strict=True)
    rules, seen = [], set()
    try:
        if tuple(value.strip() for value in next(reader, [])) != HEADER:
            raise ValueError("Заголовок должен совпадать с шаблоном CSV.")
        for row in reader:
            if not any(value.strip() for value in row):
                continue
            if len(row) != len(HEADER):
                raise ValueError("Проверьте количество полей.")
            (identifier, start, end, channel, segment, low, high, kind, value, priority) = (
                entry.strip() for entry in row)
            identifier = name(identifier, "ID")
            if identifier in seen:
                raise ValueError(f"Правило «{identifier}» повторяется.")
            seen.add(identifier)
            start, end = parse_day(start), parse_day(end)
            low, high, value = money(low), money(high) if high else None, money(value)
            if start >= end or (high is not None and low >= high):
                raise ValueError("Конец периода и верхний порог должны быть больше нижней границы.")
            if kind not in {"fixed", "percent"} or not value or (kind == "percent" and value > 100):
                raise ValueError("Используйте fixed или percent с положительной скидкой, для процента — до 100.")
            if not re.fullmatch(r"[0-9]{1,4}", priority):
                raise ValueError("Приоритет должен быть целым числом от 0 до 9999.")
            rules.append(Rule(identifier, start, end, name(channel, "канал"), name(segment, "сегмент"),
                              low, high, kind, value, int(priority)))
            if len(rules) > MAX_RULES:
                raise ValueError(f"Добавьте до {MAX_RULES} правил.")
    except (csv.Error, ValueError) as error:
        raise ValueError(f"Правила, строка {reader.line_num or 1}. {error}") from error
    if not rules:
        raise ValueError("В таблице нужна хотя бы одна строка правила.")
    return rules


def read_cart(values):
    channel = name(values["channel"], "канал")
    segment = name(values["segment"], "сегмент")
    if "*" in {channel, segment}:
        raise ValueError("Для корзины укажите конкретные канал и сегмент.")
    return Cart(parse_day(values["day"]), channel, segment, money(values["subtotal"]))


def rubles(value):
    return format(value, ".2f")


def quote(rules, cart):
    checks = [(rule, rule.checks(cart)) for rule in rules]
    matched = [rule for rule, failures in checks if not failures]
    best = max((rule.priority for rule in matched), default=None)
    winners = [rule for rule in matched if rule.priority == best]
    winner = winners[0] if len(winners) == 1 else None
    conflict = len(winners) > 1
    discount = winner.discount(cart.amount) if winner else Decimal(0)
    decisions = []
    for rule, failures in checks:
        if failures:
            decision = "Не выполнены условия"
        elif rule == winner:
            decision = "Применено"
        elif rule.priority == best:
            decision = "Конфликт приоритета"
        else:
            decision = "Есть правило с более высоким приоритетом"
        decisions.append(dict(id=rule.id, priority=rule.priority, decision=decision, failures=failures))
    return dict(subtotal=rubles(cart.amount), discount=None if conflict else rubles(discount),
                total=None if conflict else rubles(cart.amount - discount),
                selected=winner.id if winner else "", conflict=conflict, decisions=decisions)


def categories(rules, attribute):
    explicit = {getattr(rule, attribute) for rule in rules} - {"*"}
    other = "другой"
    while other in explicit:
        other += "_"
    return sorted(explicit) + [other]


def active_sets(rules, dimensions):
    """Хранит один пример для каждого набора правил, прошедших проверку условий."""
    groups = {(1 << len(rules)) - 1: ()}
    for values, check in dimensions:
        patterns = {}
        for value in values:
            mask = sum(1 << index for index, rule in enumerate(rules) if check(rule, value))
            patterns.setdefault(mask, value)
        combined = {}
        for previous, example in groups.items():
            for mask, value in patterns.items():
                intersection = previous & mask
                if intersection.bit_count() >= 2:
                    combined.setdefault(intersection, (*example, value))
        groups = combined
    return groups


def scan(rules):
    days = sorted({boundary for rule in rules for boundary in (rule.start, rule.end)})
    amounts = sorted({bound for rule in rules for bound in (rule.low, rule.high) if bound is not None})
    domains = (
        (days, lambda rule, day: rule.start <= day < rule.end),
        (categories(rules, "channel"), lambda rule, value: rule.channel in {"*", value}),
        (categories(rules, "segment"), lambda rule, value: rule.segment in {"*", value}),
        (amounts, lambda rule, amount: rule.low <= amount and (rule.high is None or amount < rule.high)),
    )
    examples = {}
    for mask, sample in active_sets(rules, domains).items():
        active = [rule for index, rule in enumerate(rules) if mask & (1 << index)]
        best = max(rule.priority for rule in active)
        cart = Cart(*sample)
        witness = dict(day=cart.day.isoformat(), channel=cart.channel, segment=cart.segment,
                       subtotal=rubles(cart.amount))
        for first, second in combinations(active, 2):
            pair = tuple(sorted((first.id, second.id)))
            conflict = first.priority == second.priority == best
            if pair not in examples or (conflict and not examples[pair]["conflict"]):
                examples[pair] = dict(first=pair[0], second=pair[1], conflict=conflict, witness=witness)
    return sorted(examples.values(), key=lambda row: (not row["conflict"], row["first"], row["second"]))

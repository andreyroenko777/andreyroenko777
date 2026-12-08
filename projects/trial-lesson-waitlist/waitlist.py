"""Исполняемая модель правил записи на одно занятие."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from threading import RLock
from typing import Callable
from uuid import UUID, uuid4


class State(StrEnum):
    WAITING = "WAITING"
    OFFERED = "OFFERED"
    CONFIRMED = "CONFIRMED"
    WITHDRAWN = "WITHDRAWN"
    EXPIRED = "EXPIRED"
    CLOSED = "CLOSED"
    SESSION_CANCELLED = "SESSION_CANCELLED"


ACTIVE = {State.WAITING, State.OFFERED, State.CONFIRMED}
OCCUPIED = {State.OFFERED, State.CONFIRMED}


class Conflict(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Enrollment:
    id: UUID
    owner: str
    queue_order: int
    state: State
    expires_at: datetime | None = None


@dataclass(frozen=True)
class Event:
    id: UUID
    enrollment_id: UUID
    previous: State | None
    state: State
    at: datetime
    expires_at: datetime | None


@dataclass(frozen=True)
class Cancellation:
    reason: str
    affected: int


@dataclass(frozen=True)
class SavedResult:
    target: str
    expires_at: datetime
    response: Enrollment | Cancellation


class Waitlist:
    def __init__(self, starts_at: datetime, capacity: int, clock: Callable[[], datetime]):
        if starts_at.utcoffset() is None or type(capacity) is not int or capacity < 1:
            raise ValueError("Нужны время с часовым поясом и положительная вместимость.")
        self.starts_at = starts_at
        self.cutoff = starts_at - timedelta(minutes=30)
        self.capacity = capacity
        self.clock = clock
        self._items: dict[UUID, Enrollment] = {}
        self._events: list[Event] = []
        self._saved: dict[tuple[str, str, str], SavedResult] = {}
        self._cancellation: Cancellation | None = None
        self._lock = RLock()

    @property
    def events(self) -> tuple[Event, ...]:
        with self._lock:
            return tuple(self._events)

    def get(self, owner: str, identifier: UUID) -> Enrollment:
        with self._lock:
            self._advance(self.clock())
            return self._owned(owner, identifier)

    def tick(self) -> None:
        with self._lock:
            self._advance(self.clock())

    def register(self, owner: str, key: str) -> Enrollment:
        def apply(now: datetime) -> Enrollment:
            existing = next((item for item in self._items.values() if
                             item.owner == owner and item.state in ACTIVE), None)
            if existing is not None:
                return existing
            if self._cancellation is not None:
                raise Conflict("SLOT_CANCELLED")
            if now >= self.cutoff:
                raise Conflict("BOOKING_CLOSED")
            state = State.WAITING if self._occupied() >= self.capacity else State.CONFIRMED
            item = Enrollment(uuid4(), owner, len(self._items) + 1, state)
            self._save_transition(None, item, now)
            return item

        return self._command(owner, "register", key, "", apply)

    def accept(self, owner: str, identifier: UUID, key: str) -> Enrollment:
        def apply(now: datetime) -> Enrollment:
            entry = self._owned(owner, identifier)
            if entry.state == State.EXPIRED:
                raise Conflict("OFFER_EXPIRED")
            if entry.state != State.OFFERED:
                raise Conflict("STATE_CONFLICT")
            return self._transition(entry, State.CONFIRMED, now)

        return self._command(owner, "accept", key, str(identifier), apply)

    def withdraw(self, owner: str, identifier: UUID, key: str) -> Enrollment:
        def apply(now: datetime) -> Enrollment:
            entry = self._owned(owner, identifier)
            if entry.state not in ACTIVE or now >= self.starts_at:
                raise Conflict("STATE_CONFLICT")
            result = self._transition(entry, State.WITHDRAWN, now)
            self._advance(now)
            return result

        return self._command(owner, "withdraw", key, str(identifier), apply)

    def cancel(self, actor: str, role: str, key: str, reason: str) -> Cancellation:
        if role != "admin":
            raise Conflict("FORBIDDEN")
        reason = reason.strip()
        if not 1 <= len(reason) <= 500:
            raise ValueError("Укажите причину длиной от 1 до 500 символов.")

        def apply(now: datetime) -> Cancellation:
            if self._cancellation is not None or now >= self.starts_at:
                raise Conflict("STATE_CONFLICT")
            active = [item for item in self._items.values() if item.state in ACTIVE]
            self._cancellation = Cancellation(reason, len(active))
            for item in active:
                self._transition(item, State.SESSION_CANCELLED, now)
            return self._cancellation

        return self._command(actor, "cancel", key, reason, apply)

    def _command(self, actor: str, name: str, key: str, target: str, apply):
        if not 1 <= len(key) <= 100:
            raise ValueError("Укажите ключ повторного запроса длиной от 1 до 100 символов.")
        with self._lock:
            now = self.clock()
            identity = (actor, name, key)
            cached = self._saved.get(identity)
            if cached and now < cached.expires_at:
                if target != cached.target:
                    raise Conflict("KEY_REUSED")
                return cached.response
            self._advance(now, allocate=name != "cancel")
            result = apply(now)
            self._saved[identity] = SavedResult(target, now + timedelta(hours=24), result)
            return result

    def _owned(self, owner: str, identifier: UUID) -> Enrollment:
        item = self._items.get(identifier)
        if item is None or item.owner != owner:
            raise Conflict("NOT_FOUND")
        return item

    def _occupied(self) -> int:
        return sum(item.state in OCCUPIED for item in self._items.values())

    def _advance(self, now: datetime, *, allocate=True) -> None:
        if self._cancellation is not None:
            return
        for item in tuple(self._items.values()):
            if item.state == State.OFFERED and item.expires_at <= now:
                self._transition(item, State.EXPIRED, now)
        waiting = sorted((item for item in self._items.values() if item.state == State.WAITING),
                         key=lambda item: item.queue_order)
        if now >= self.cutoff:
            for item in waiting:
                self._transition(item, State.CLOSED, now)
            return
        if not allocate:
            return
        available = self.capacity - self._occupied()
        deadline = min(self.cutoff, now + timedelta(hours=2))
        for item in waiting[:available]:
            self._transition(item, State.OFFERED, now, deadline)

    def _transition(self, entry: Enrollment, state: State, now: datetime, deadline=None) -> Enrollment:
        result = replace(entry, state=state, expires_at=deadline)
        self._save_transition(entry.state, result, now)
        return result

    def _save_transition(self, previous, entry: Enrollment, now: datetime) -> None:
        self._items[entry.id] = entry
        self._events.append(Event(uuid4(), entry.id, previous, entry.state, now, entry.expires_at))

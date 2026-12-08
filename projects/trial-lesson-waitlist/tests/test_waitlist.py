from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase

from demo import time
from waitlist import Conflict, State, Waitlist


class WaitlistTest(TestCase):
    def setUp(self):
        self.now = time(14, 30)
        self.lesson = Waitlist(time(18, 0), 1, lambda: self.now)

    def enroll_three(self):
        return [self.lesson.register(name, "register") for name in ("Оля", "Аня", "Борис")]

    def test_direct_and_parallel_last_seat(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda name: self.lesson.register(name, "request"), ["Аня", "Борис"]))
        self.assertCountEqual([entry.state for entry in outcomes], [State.CONFIRMED, State.WAITING])
        first = next(entry for entry in outcomes if entry.state == State.CONFIRMED)
        self.assertEqual(self.lesson.register(first.owner, "another-key"), first)
        self.assertEqual(len(self.lesson.events), 2)

    def test_offer_order_preserves_reservation_and_handles_expiry(self):
        booked, first, second = self.enroll_three()
        self.now = time(15, 10)
        self.lesson.withdraw("Оля", booked.id, "withdraw")
        offered = self.lesson.get("Аня", first.id)
        self.assertEqual((offered.state, offered.expires_at), (State.OFFERED, time(17, 10)))
        newcomer = self.lesson.register("Дима", "register")
        self.assertEqual(newcomer.state, State.WAITING)
        self.assertGreater(newcomer.queue_order, second.queue_order)
        self.now = time(17, 10)
        with self.assertRaisesRegex(Conflict, "OFFER_EXPIRED"):
            self.lesson.accept("Аня", first.id, "accept")
        promoted = self.lesson.get("Борис", second.id)
        self.assertEqual((promoted.state, promoted.expires_at), (State.OFFERED, time(17, 30)))
        self.now = time(17, 20)
        self.assertEqual(self.lesson.accept("Борис", second.id, "accept").state, State.CONFIRMED)

    def test_cutoff_closes_queue_and_allows_late_withdrawal(self):
        booked, first, second = self.enroll_three()
        self.now = time(17, 30)
        self.lesson.tick()
        self.assertEqual(self.lesson.get("Аня", first.id).state, State.CLOSED)
        self.assertEqual(self.lesson.get("Борис", second.id).state, State.CLOSED)
        with self.assertRaisesRegex(Conflict, "BOOKING_CLOSED"):
            self.lesson.register("Дима", "register")
        self.now = time(17, 45)
        self.assertEqual(self.lesson.withdraw("Оля", booked.id, "withdraw").state, State.WITHDRAWN)
        self.assertFalse(any(event.state == State.OFFERED for event in self.lesson.events))

    def test_repeat_key_keeps_original_result_and_rejects_changed_target(self):
        booked, first, second = self.enroll_three()
        self.lesson.withdraw("Оля", booked.id, "withdraw")
        original = self.lesson.accept("Аня", first.id, "answer")
        count = len(self.lesson.events)
        self.assertEqual(self.lesson.accept("Аня", first.id, "answer"), original)
        with self.assertRaisesRegex(Conflict, "KEY_REUSED"):
            self.lesson.accept("Аня", second.id, "answer")
        self.assertEqual(len(self.lesson.events), count)

    def test_other_account_cannot_read_or_accept(self):
        booked, first, _ = self.enroll_three()
        self.lesson.withdraw("Оля", booked.id, "withdraw")
        with self.assertRaisesRegex(Conflict, "NOT_FOUND"):
            self.lesson.get("Дима", first.id)
        with self.assertRaisesRegex(Conflict, "NOT_FOUND"):
            self.lesson.accept("Дима", first.id, "accept")
        self.assertEqual(self.lesson.get("Аня", first.id).state, State.OFFERED)

    def test_administrator_cancellation_replays_and_keeps_audit(self):
        entries = self.enroll_three()
        with self.assertRaisesRegex(Conflict, "FORBIDDEN"):
            self.lesson.cancel("Оля", "participant", "cancel", "Причина")
        cancelled = self.lesson.cancel("Мария", "admin", "cancel", "Замена расписания")
        self.assertEqual(cancelled.affected, 3)
        count = len(self.lesson.events)
        self.assertEqual(self.lesson.cancel("Мария", "admin", "cancel", cancelled.reason), cancelled)
        self.assertEqual(len(self.lesson.events), count)
        self.assertTrue(all(self.lesson.get(entry.owner, entry.id).state == State.SESSION_CANCELLED for entry in entries))

    def test_cancellation_does_not_issue_new_offer_at_expiry(self):
        booked, _, _ = self.enroll_three()
        self.now = time(15, 10)
        self.lesson.withdraw("Оля", booked.id, "withdraw")
        self.now = time(17, 10)
        self.lesson.cancel("Мария", "admin", "cancel", "Замена расписания")
        self.assertEqual(sum(event.state == State.OFFERED for event in self.lesson.events), 1)

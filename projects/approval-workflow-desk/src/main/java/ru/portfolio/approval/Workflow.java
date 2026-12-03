package ru.portfolio.approval;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import ru.portfolio.approval.SecurityConfig.Account;

@Service
class Workflow {
    enum Category { MATERIALS, EQUIPMENT, OTHER }
    enum State { LEAD_REVIEW, FINANCE_REVIEW, NEEDS_WORK, APPROVED, REJECTED }
    enum Decision { SUBMIT, APPROVE, RETURN, REJECT, RESUBMIT }

    record Draft(String title, Category category, String amount, String reason) {}
    record Change(Decision decision, String note, int revision) {}
    record RuleChange(String threshold, int hours, int revision) {}
    record Rule(int revision, long thresholdCents, int hours) {}
    record Ticket(UUID id, String owner, String title, Category category, long cents, String reason,
                  State state, boolean finance, int ruleRevision, int hours, int revision, Long deadline, long updatedAt) {}
    record Event(UUID requestId, int revision, String actor, Decision decision, State previousState, State state,
                 long occurredAt, Long previousDeadline, Long deadline, String note) {}
    record Detail(Ticket ticket, List<Event> events) {}

    static class Problem extends RuntimeException {
        private final HttpStatus status;

        Problem(HttpStatus status, String message) {
            super(message);
            this.status = status;
        }

        HttpStatus status() { return status; }
    }

    private static final RowMapper<Ticket> TICKET = (row, index) -> new Ticket(row.getObject("id", UUID.class),
            row.getString("owner"), row.getString("title"), Category.valueOf(row.getString("category")),
            row.getLong("cents"), row.getString("reason"), State.valueOf(row.getString("state")),
            row.getBoolean("requires_finance"), row.getInt("rule_revision"), row.getInt("hours"),
            row.getInt("revision"), row.getObject("deadline", Long.class), row.getLong("updated_at"));
    private static final RowMapper<Event> EVENT = (row, index) -> {
        String previousState = row.getString("previous_state");
        return new Event(row.getObject("request_id", UUID.class), row.getInt("revision"), row.getString("actor"),
                Decision.valueOf(row.getString("decision")), previousState == null ? null : State.valueOf(previousState),
                State.valueOf(row.getString("state")), row.getLong("occurred_at"),
                row.getObject("previous_deadline", Long.class), row.getObject("deadline", Long.class),
                row.getString("note"));
    };

    private final JdbcTemplate db;

    Workflow(JdbcTemplate db) {
        this.db = db;
    }

    List<Ticket> list(Account actor) {
        String order = " ORDER BY updated_at DESC, id LIMIT 250";
        return switch (actor) {
            case AUTHOR -> db.query("SELECT * FROM approval_request WHERE owner = ?" + order, TICKET, actor.username);
            case FINANCE -> db.query("SELECT * FROM approval_request WHERE requires_finance = TRUE" + order, TICKET);
            case LEAD -> db.query("SELECT * FROM approval_request" + order, TICKET);
        };
    }

    @Transactional(readOnly = true, isolation = org.springframework.transaction.annotation.Isolation.REPEATABLE_READ)
    public Detail detail(Account actor, UUID id) {
        return new Detail(ticket(actor, id), db.query(
                "SELECT * FROM approval_event WHERE request_id = ? ORDER BY revision", EVENT, id));
    }

    Rule rule() {
        return db.queryForObject("SELECT * FROM routing_rule WHERE slot = 1",
                (row, index) -> new Rule(row.getInt("revision"), row.getLong("threshold_cents"), row.getInt("hours")));
    }

    @Transactional
    public Rule updateRule(RuleChange change) {
        if (change.hours() < 1 || change.hours() > 168) invalid("Укажите срок от 1 до 168 часов.");
        long threshold = money(change.threshold());
        int count = db.update("""
                UPDATE routing_rule SET revision = revision + 1, threshold_cents = ?, hours = ?
                WHERE slot = 1 AND revision = ?
                """, threshold, change.hours(), change.revision());
        if (count != 1) stale();
        return new Rule(change.revision() + 1, threshold, change.hours());
    }

    @Transactional
    public UUID submit(Account actor, Draft draft) {
        String title = required(draft.title(), 120, "Краткое название");
        String reason = required(draft.reason(), 1000, "Обоснование");
        if (draft.category() == null) invalid("Выберите категорию.");
        long cents = money(draft.amount());
        Rule active = rule();
        UUID id = UUID.randomUUID();
        long now = Instant.now().toEpochMilli();
        long due = now + Duration.ofHours(active.hours()).toMillis();
        boolean finance = draft.category() == Category.EQUIPMENT || cents >= active.thresholdCents();
        db.update("""
                INSERT INTO approval_request
                (id, owner, title, category, cents, reason, state, requires_finance, rule_revision, hours, revision, deadline, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, id, actor.username, title, draft.category().name(), cents, reason, State.LEAD_REVIEW.name(),
                finance, active.revision(), active.hours(), 1, due, now);
        record(id, 1, actor, Decision.SUBMIT, null, State.LEAD_REVIEW, now, null, due, reason);
        return id;
    }

    @Transactional
    public UUID change(Account actor, UUID id, Change change) {
        Ticket ticket = ticket(actor, id);
        if (ticket.revision() != change.revision()) stale();
        Decision decision = change.decision();
        if (decision == null || decision == Decision.SUBMIT) invalid("Выберите действие.");
        String note = change.note() == null ? "" : change.note().strip();
        if (note.length() > 1000) invalid("Ограничьте комментарий 1000 символами.");
        State next;
        String reason = ticket.reason();
        if (decision == Decision.RESUBMIT) {
            if (actor != Account.AUTHOR || ticket.state() != State.NEEDS_WORK) unavailable();
            reason = required(note, 1000, "Уточнённое обоснование");
            next = State.LEAD_REVIEW;
        } else {
            if (!((actor == Account.LEAD && ticket.state() == State.LEAD_REVIEW)
                    || (actor == Account.FINANCE && ticket.state() == State.FINANCE_REVIEW))) unavailable();
            next = switch (decision) {
                case APPROVE -> actor == Account.LEAD && ticket.finance() ? State.FINANCE_REVIEW : State.APPROVED;
                case RETURN -> State.NEEDS_WORK;
                case REJECT -> State.REJECTED;
                default -> throw new IllegalStateException();
            };
            if (decision != Decision.APPROVE) required(note, 1000, "Причина решения");
        }
        long now = Instant.now().toEpochMilli();
        Long due = (next == State.LEAD_REVIEW || next == State.FINANCE_REVIEW)
                ? now + Duration.ofHours(ticket.hours()).toMillis() : null;
        int nextRevision = ticket.revision() + 1;
        int count = db.update("""
                UPDATE approval_request SET state = ?, reason = ?, revision = ?, deadline = ?, updated_at = ?
                WHERE id = ? AND revision = ?
                """, next.name(), reason, nextRevision, due, now, id, ticket.revision());
        if (count != 1) stale();
        record(id, nextRevision, actor, decision, ticket.state(), next, now, ticket.deadline(), due, note);
        return id;
    }

    List<Event> exportedEvents() {
        return db.query("SELECT * FROM approval_event ORDER BY occurred_at, request_id, revision", EVENT);
    }

    private Ticket ticket(Account actor, UUID id) {
        var tickets = db.query("SELECT * FROM approval_request WHERE id = ?", TICKET, id);
        if (tickets.isEmpty()) throw new Problem(HttpStatus.NOT_FOUND, "Заявка не найдена.");
        Ticket ticket = tickets.getFirst();
        if ((actor == Account.AUTHOR && !ticket.owner().equals(actor.username))
                || (actor == Account.FINANCE && !ticket.finance())) {
            throw new Problem(HttpStatus.NOT_FOUND, "Заявка не найдена.");
        }
        return ticket;
    }

    private void record(UUID id, int revision, Account actor, Decision decision, State previous, State next,
                        long at, Long previousDue, Long due, String note) {
        db.update("""
                INSERT INTO approval_event
                (request_id, revision, actor, decision, previous_state, state, occurred_at, previous_deadline, deadline, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, id, revision, actor.username, decision.name(), previous == null ? null : previous.name(),
                next.name(), at, previousDue, due, note);
    }

    private static long money(String value) {
        if (value != null && value.matches("[0-9]{1,9}([.,][0-9]{1,2})?")) {
            long cents = new BigDecimal(value.replace(',', '.')).setScale(2, RoundingMode.UNNECESSARY)
                    .movePointRight(2).longValueExact();
            if (cents > 0) return cents;
        }
        return invalid("Введите сумму от 0,01 до 999 999 999,99 ₽.");
    }

    private static String required(String value, int limit, String name) {
        String cleaned = value == null ? "" : value.strip();
        if (cleaned.isEmpty() || cleaned.length() > limit) return invalid("Заполните поле «" + name + "».");
        return cleaned;
    }

    private static <T> T invalid(String text) {
        throw new Problem(HttpStatus.UNPROCESSABLE_CONTENT, text);
    }

    private static void stale() {
        throw new Problem(HttpStatus.CONFLICT, "Данные уже изменились. Обновите заявку или настройки и повторите действие.");
    }

    private static void unavailable() {
        throw new Problem(HttpStatus.FORBIDDEN, "Это действие недоступно для вашей роли на текущем этапе.");
    }
}

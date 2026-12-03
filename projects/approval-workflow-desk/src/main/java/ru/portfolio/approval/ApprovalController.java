package ru.portfolio.approval;

import java.nio.charset.StandardCharsets;
import java.security.Principal;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.security.web.csrf.CsrfToken;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.ResponseBody;

import ru.portfolio.approval.SecurityConfig.Account;

@Controller
class ApprovalController {
    private final Workflow workflow;

    ApprovalController(Workflow workflow) {
        this.workflow = workflow;
    }

    @GetMapping("/signin")
    String signin() {
        return "signin";
    }

    @ResponseBody
    @GetMapping("/api/session")
    Map<String, String> session(Principal principal, CsrfToken token) {
        return Map.of("role", Account.forUsername(principal.getName()).name(),
                "csrf", token.getToken(), "header", token.getHeaderName());
    }

    @ResponseBody
    @GetMapping("/api/requests")
    List<Workflow.Ticket> list(Principal principal) {
        return workflow.list(Account.forUsername(principal.getName()));
    }

    @ResponseBody
    @GetMapping("/api/requests/{id}")
    Workflow.Detail details(Principal principal, @PathVariable UUID id) {
        return workflow.detail(Account.forUsername(principal.getName()), id);
    }

    @ResponseBody
    @PostMapping("/api/requests")
    Map<String, UUID> submit(Principal principal, @RequestBody Workflow.Draft data) {
        return Map.of("id", workflow.submit(Account.forUsername(principal.getName()), data));
    }

    @ResponseBody
    @PostMapping("/api/requests/{id}")
    Map<String, UUID> change(Principal principal, @PathVariable UUID id, @RequestBody Workflow.Change data) {
        return Map.of("id", workflow.change(Account.forUsername(principal.getName()), id, data));
    }

    @ResponseBody
    @GetMapping("/api/rules")
    Workflow.Rule rule() {
        return workflow.rule();
    }

    @ResponseBody
    @PostMapping("/api/rules")
    Workflow.Rule changeRule(@RequestBody Workflow.RuleChange data) {
        return workflow.updateRule(data);
    }

    @GetMapping("/api/events.csv")
    ResponseEntity<byte[]> export() {
        var csv = new StringBuilder("request_id,revision,actor,decision,previous_state,state,occurred_at,previous_deadline,deadline\r\n");
        for (var event : workflow.exportedEvents()) {
            csv.append(event.requestId()).append(',').append(event.revision()).append(',')
                    .append(event.actor()).append(',').append(event.decision()).append(',')
                    .append(event.previousState() == null ? "" : event.previousState()).append(',').append(event.state())
                    .append(',').append(Instant.ofEpochMilli(event.occurredAt()))
                    .append(',').append(time(event.previousDeadline())).append(',').append(time(event.deadline())).append("\r\n");
        }
        return ResponseEntity.ok().contentType(new MediaType("text", "csv", StandardCharsets.UTF_8))
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=approval-events.csv")
                .cacheControl(CacheControl.noStore()).body(csv.toString().getBytes(StandardCharsets.UTF_8));
    }

    @ExceptionHandler(Workflow.Problem.class)
    ResponseEntity<Map<String, String>> problem(Workflow.Problem error) {
        return ResponseEntity.status(error.status()).body(Map.of("message", error.getMessage()));
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    ResponseEntity<Map<String, String>> malformed() {
        return ResponseEntity.badRequest().body(Map.of("message", "Проверьте значения полей заявки."));
    }

    private static String time(Long timestamp) {
        return timestamp == null ? "" : Instant.ofEpochMilli(timestamp).toString();
    }
}

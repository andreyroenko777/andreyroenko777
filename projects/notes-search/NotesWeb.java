import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.stream.Collectors;

public final class NotesWeb {
    public static void main(String[] args) throws IOException {
        if (args.length < 1 || args.length > 2) {
            throw new IllegalArgumentException("Запуск · java NotesWeb <папка> [порт]");
        }
        Path root = Path.of(args[0]).toAbsolutePath().normalize();
        if (!Files.isDirectory(root, LinkOption.NOFOLLOW_LINKS)) {
            throw new IllegalArgumentException("Укажите существующую папку с заметками.");
        }
        int port = args.length == 2 ? Integer.parseInt(args[1]) : 8721;
        var server = LocalWeb.server(port);
        LocalWeb.assets(server, Path.of("web"));
        Object indexLock = new Object();
        LocalWeb.route(server, "/api/search", "POST", exchange -> {
            var form = LocalWeb.form(exchange);
            String query = form.getOrDefault("query", "").strip();
            if (query.isEmpty() || query.length() > 300) {
                throw new IllegalArgumentException("Введите поисковый запрос длиной до 300 символов.");
            }
            NotesSearch.Results results;
            try {
                synchronized (indexLock) {
                    results = NotesSearch.find(root, query, 25, "yes".equals(form.get("rebuild")), true);
                }
            } catch (IOException error) {
                LocalWeb.json(exchange, 422, "{\"error\":\"Проверьте доступ к файлам и индексу в папке заметок.\"}");
                return;
            }
            var refresh = results.refresh();
            String matches = results.matches().stream().map(hit -> {
                String context = hit.context().stream().map(LocalWeb::quote).collect(Collectors.joining(","));
                return "{\"path\":" + LocalWeb.quote(hit.path()) + ",\"line\":" + hit.line()
                        + ",\"preview\":" + LocalWeb.quote(hit.preview()) + ",\"context\":[" + context + "]}";
            }).collect(Collectors.joining(","));
            LocalWeb.json(exchange, 200, "{\"matches\":[" + matches + "],\"indexed\":" + refresh.indexed()
                    + ",\"reused\":" + refresh.reused() + ",\"removed\":" + refresh.removed() + "}");
        });
        server.start();
        System.out.printf("http://127.0.0.1:%d%n", server.getAddress().getPort());
    }
}

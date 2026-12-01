import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.Executors;

final class LocalWeb {
    private LocalWeb() {}

    static HttpServer server(int port) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 0);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        return server;
    }

    static void assets(HttpServer server, Path directory) {
        route(server, "/", "GET", exchange -> asset(exchange, directory.resolve("index.html"), "text/html"));
        route(server, "/app.js", "GET", exchange -> asset(exchange, directory.resolve("app.js"), "text/javascript"));
        route(server, "/style.css", "GET", exchange -> asset(exchange, directory.resolve("style.css"), "text/css"));
    }

    private static void asset(HttpExchange exchange, Path path, String type) throws IOException {
        if (!Files.isRegularFile(path)) {
            json(exchange, 404, "{\"error\":\"Файл интерфейса не найден.\"}");
            return;
        }
        send(exchange, 200, type, Files.readAllBytes(path));
    }

    static void route(HttpServer server, String path, String method, HttpHandler handler) {
        server.createContext(path, exchange -> {
            try (exchange) {
                String address = "127.0.0.1:" + server.getAddress().getPort();
                String origin = exchange.getRequestHeaders().getFirst("Origin");
                if (!address.equals(exchange.getRequestHeaders().getFirst("Host"))
                        || (origin != null && !origin.equals("http://" + address))) {
                    json(exchange, 403, "{\"error\":\"Откройте локальный адрес из терминала.\"}");
                    return;
                }
                if (!exchange.getRequestURI().getPath().equals(path)) {
                    json(exchange, 404, "{\"error\":\"Страница не найдена.\"}");
                    return;
                }
                if (!exchange.getRequestMethod().equals(method)) {
                    exchange.getResponseHeaders().set("Allow", method);
                    json(exchange, 405, "{\"error\":\"Метод запроса не поддерживается.\"}");
                    return;
                }
                try {
                    handler.handle(exchange);
                } catch (IllegalArgumentException error) {
                    json(exchange, 422, "{\"error\":" + quote(error.getMessage()) + "}");
                }
            }
        });
    }

    static Map<String, String> parameters(String encoded) {
        Map<String, String> result = new HashMap<>();
        if (encoded == null || encoded.isEmpty()) return result;
        if (encoded.length() > 8192) throw new IllegalArgumentException("Запрос слишком длинный.");
        for (String part : encoded.split("&")) {
            int separator = part.indexOf('=');
            if (separator <= 0) throw new IllegalArgumentException("Проверьте параметры запроса.");
            String name = URLDecoder.decode(part.substring(0, separator), StandardCharsets.UTF_8);
            String value = URLDecoder.decode(part.substring(separator + 1), StandardCharsets.UTF_8);
            if (result.putIfAbsent(name, value) != null) {
                throw new IllegalArgumentException("Параметр запроса указан дважды.");
            }
        }
        return result;
    }

    static Map<String, String> form(HttpExchange exchange) throws IOException {
        String type = exchange.getRequestHeaders().getFirst("Content-Type");
        if (type == null || !type.split(";", 2)[0].equalsIgnoreCase("application/x-www-form-urlencoded")) {
            throw new IllegalArgumentException("Ожидаются данные формы.");
        }
        byte[] source = exchange.getRequestBody().readNBytes(8193);
        if (source.length > 8192) throw new IllegalArgumentException("Запрос слишком длинный.");
        return parameters(new String(source, StandardCharsets.UTF_8));
    }

    static void json(HttpExchange exchange, int status, String body) throws IOException {
        send(exchange, status, "application/json", body.getBytes(StandardCharsets.UTF_8));
    }

    static String quote(String text) {
        if (text == null) return "null";
        StringBuilder json = new StringBuilder("\"");
        for (char character : text.toCharArray()) {
            switch (character) {
                case '"', '\\' -> json.append('\\').append(character);
                default -> {
                    if (character < 32) json.append(String.format("\\u%04x", (int) character));
                    else json.append(character);
                }
            }
        }
        return json.append('"').toString();
    }

    private static void send(HttpExchange exchange, int status, String type, byte[] body) throws IOException {
        var headers = exchange.getResponseHeaders();
        headers.set("Content-Type", type + "; charset=utf-8");
        headers.set("Cache-Control", "no-store");
        headers.set("X-Content-Type-Options", "nosniff");
        headers.set("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'");
        exchange.sendResponseHeaders(status, body.length);
        exchange.getResponseBody().write(body);
    }
}

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Path;
import java.time.Duration;
import java.util.stream.Collectors;

public final class ReservationWeb {
    public static void main(String[] args) throws IOException {
        Path directory = Path.of(args.length == 0 ? ".local" : args[0]).toAbsolutePath();
        int port = args.length < 2 ? 8723 : Integer.parseInt(args[1]);
        var file = new InventoryFile(directory);
        try {
            start(port, file);
        } catch (RuntimeException | IOException error) {
            file.close();
            throw error;
        }
    }

    private static void start(int port, InventoryFile file) throws IOException {
        var inventory = new ReservationDemo.Inventory(file);
        var board = LocalWeb.server(port);
        var stockProcess = ReservationDemo.startInventory(0, inventory);
        var orderProcess = ReservationDemo.startOrders(0, stockProcess.getAddress().getPort());
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            board.stop(0);
            orderProcess.stop(0);
            stockProcess.stop(0);
            try {
                file.close();
            } catch (IOException error) {
                System.err.println(error.getMessage());
            }
        }));

        var client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1)).build();
        LocalWeb.assets(board, Path.of("web"));
        LocalWeb.route(board, "/api/stock", "GET", exchange -> {
            String result = inventory.stock().entrySet().stream()
                    .map(item -> "[" + LocalWeb.quote(item.getKey()) + "," + item.getValue() + "]")
                    .collect(Collectors.joining(","));
            LocalWeb.json(exchange, 200, "{\"stock\":[" + result + "]}");
        });
        LocalWeb.route(board, "/api/restock", "POST", exchange -> {
            var form = LocalWeb.form(exchange);
            String sku = itemCode(form.get("sku"));
            int quantity = quantity(form.get("quantity"));
            int status = inventory.restock(sku, quantity);
            respond(exchange, status, switch (status) {
                case 201 -> "Поставка учтена.";
                case 409 -> "Остаток по артикулу не может превышать 1 000 000.";
                default -> "Не удалось записать изменения. Проверьте папку данных.";
            });
        });
        LocalWeb.route(board, "/api/reserve", "POST", exchange -> {
            var form = LocalWeb.form(exchange);
            String id = form.getOrDefault("id", "");
            if (!id.matches("[a-zA-Z0-9-]{1,64}")) {
                throw new IllegalArgumentException("Для номера заказа используйте буквы A–Z, цифры и дефис.");
            }
            String sku = itemCode(form.get("sku"));
            int quantity = quantity(form.get("quantity"));
            URI endpoint = URI.create("http://127.0.0.1:" + orderProcess.getAddress().getPort()
                    + "/orders/" + id + "/" + sku + "/" + quantity);
            var request = HttpRequest.newBuilder(endpoint).timeout(Duration.ofSeconds(4))
                    .PUT(HttpRequest.BodyPublishers.noBody()).build();
            int status;
            try {
                status = client.send(request, HttpResponse.BodyHandlers.discarding()).statusCode();
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                status = 503;
            } catch (IOException error) {
                status = 503;
            }
            respond(exchange, status, switch (status) {
                case 201 -> "Товар зарезервирован. Повтор с этим номером и теми же данными не спишет остаток второй раз.";
                case 404 -> "Артикул отсутствует. Добавьте поставку и укажите новый номер заказа.";
                case 409 -> "Недостаточно товара или этот номер уже использован для другого резерва.";
                default -> "Сервис недоступен. Повторите запрос с тем же номером заказа.";
            });
        });
        board.start();
        System.out.printf("http://127.0.0.1:%d%n", board.getAddress().getPort());
    }

    private static String itemCode(String sku) {
        if (sku == null || !sku.matches("[a-zA-Z0-9-]{1,32}")) {
            throw new IllegalArgumentException("Для артикула используйте буквы A–Z, цифры и дефис.");
        }
        return sku;
    }

    private static int quantity(String value) {
        if (value == null || !value.matches("[1-9][0-9]{0,5}")) {
            throw new IllegalArgumentException("Введите количество от 1 до 999 999.");
        }
        return Integer.parseInt(value);
    }

    private static void respond(com.sun.net.httpserver.HttpExchange exchange, int status, String message) throws IOException {
        LocalWeb.json(exchange, status, "{\"message\":" + LocalWeb.quote(message) + "}");
    }
}

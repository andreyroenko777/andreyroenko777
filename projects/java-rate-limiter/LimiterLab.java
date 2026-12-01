import java.io.IOException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

public final class LimiterLab {
    private record Arrival(int time, String client) {}

    private static int integer(String value, int lower, int upper, String label) {
        try {
            int number = Integer.parseInt(value);
            if (number >= lower && number <= upper) return number;
        } catch (NumberFormatException ignored) {
            // Сообщение ниже содержит название поля и допустимые значения.
        }
        throw new IllegalArgumentException("%s · допустимый диапазон от %d до %d.".formatted(label, lower, upper));
    }

    private static List<Arrival> parse(String trace) {
        List<Arrival> arrivals = new ArrayList<>();
        String[] lines = trace.strip().split("\\R");
        if (lines.length > 200) throw new IllegalArgumentException("Загрузите до 200 событий за один расчёт.");
        for (int index = 0; index < lines.length; index++) {
            if (index == 0 && lines[index].strip().equals("time_ms,client")) continue;
            String[] fields = lines[index].split(",", -1);
            if (fields.length != 2 || !fields[1].strip().matches("[a-zA-Z0-9_-]{1,32}")) {
                throw new IllegalArgumentException("Строка " + (index + 1) + " должна содержать время в мс и идентификатор клиента.");
            }
            int time = integer(fields[0].strip(), 0, 3_600_000, "Время в строке " + (index + 1));
            arrivals.add(new Arrival(time, fields[1].strip()));
        }
        if (arrivals.isEmpty()) throw new IllegalArgumentException("Добавьте хотя бы одно событие.");
        arrivals.sort(Comparator.comparingInt(Arrival::time));
        return arrivals;
    }

    private static String compare(Map<String, String> input) {
        int burst = integer(input.get("burst"), 1, 200, "Ёмкость");
        int rate = integer(input.get("rate"), 1, 1000, "Пополнение");
        List<Arrival> arrivals = parse(input.getOrDefault("trace", ""));
        long[] clock = {0};
        var shared = new TokenBucket(burst, rate, () -> clock[0]);
        var individual = new HashMap<String, TokenBucket>();
        int sharedCount = 0, individualCount = 0;
        List<String> rows = new ArrayList<>();
        for (Arrival arrival : arrivals) {
            clock[0] = TimeUnit.MILLISECONDS.toNanos(arrival.time());
            var perClient = individual.computeIfAbsent(arrival.client(), ignored ->
                    new TokenBucket(burst, rate, () -> clock[0]));
            var global = shared.tryAcquire();
            var isolated = perClient.tryAcquire();
            sharedCount += global.allowed() ? 1 : 0;
            individualCount += isolated.allowed() ? 1 : 0;
            rows.add("[%d,%s,%b,%d,%b,%d]".formatted(arrival.time(), LocalWeb.quote(arrival.client()),
                    global.allowed(), global.retryAfterSeconds(), isolated.allowed(), isolated.retryAfterSeconds()));
        }
        return "{\"events\":" + arrivals.size() + ",\"clients\":" + individual.size() + ",\"shared\":" + sharedCount
                + ",\"individual\":" + individualCount + ",\"rows\":[" + String.join(",", rows) + "]}";
    }

    public static void main(String[] args) throws IOException {
        int port = args.length == 0 ? 8722 : Integer.parseInt(args[0]);
        var server = LocalWeb.server(port);
        LocalWeb.assets(server, Path.of("web"));
        LocalWeb.route(server, "/api/compare", "POST", exchange ->
                LocalWeb.json(exchange, 200, compare(LocalWeb.form(exchange))));
        server.start();
        System.out.printf("http://127.0.0.1:%d%n", server.getAddress().getPort());
    }
}

import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.channels.OverlappingFileLockException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.util.Map;
import java.util.Properties;

final class InventoryFile implements AutoCloseable {
    private final Path file;
    private final FileChannel channel;
    private final FileLock lock;

    InventoryFile(Path directory) throws IOException {
        Files.createDirectories(directory);
        file = directory.resolve("inventory.properties");
        channel = FileChannel.open(directory.resolve("inventory.lock"),
                StandardOpenOption.CREATE, StandardOpenOption.WRITE);
        try {
            lock = channel.tryLock();
            if (lock == null) throw new IOException("Эту папку уже использует другое окно склада.");
        } catch (IOException | OverlappingFileLockException error) {
            channel.close();
            throw new IOException("Не удалось заблокировать папку склада.", error);
        }
    }

    void load(Map<String, Integer> stock, Map<String, ReservationDemo.Reservation> requests) throws IOException {
        if (!Files.exists(file)) return;
        var state = new Properties();
        try (var input = Files.newInputStream(file)) {
            state.load(input);
        }
        try {
            if (!"1".equals(state.getProperty("format"))) throw new IllegalArgumentException();
            stock.clear();
            for (String key : state.stringPropertyNames()) {
                String value = state.getProperty(key);
                if (key.startsWith("stock.")) {
                    String sku = key.substring(6);
                    int quantity = Integer.parseInt(value);
                    if (!sku.matches("[A-Za-z0-9-]{1,32}") || quantity < 0 || quantity > 1_000_000) {
                        throw new IllegalArgumentException();
                    }
                    stock.put(sku, quantity);
                } else if (key.startsWith("request.")) {
                    String id = key.substring(8);
                    String[] fields = value.split(",", -1);
                    if (!id.matches("[A-Za-z0-9-]{1,64}") || fields.length != 3 || !fields[0].matches("[A-Za-z0-9-]{1,32}")) {
                        throw new IllegalArgumentException();
                    }
                    int quantity = Integer.parseInt(fields[1]);
                    int status = Integer.parseInt(fields[2]);
                    if (quantity < 1 || quantity > 999_999 || (status != 201 && status != 404 && status != 409)) {
                        throw new IllegalArgumentException();
                    }
                    requests.put(id, new ReservationDemo.Reservation(fields[0], quantity, status));
                }
            }
        } catch (IllegalArgumentException error) {
            throw new IOException("Файл остатков повреждён или имеет неизвестный формат.", error);
        }
    }

    void save(Map<String, Integer> stock, Map<String, ReservationDemo.Reservation> requests) throws IOException {
        var state = new Properties();
        state.setProperty("format", "1");
        stock.forEach((key, value) -> state.setProperty("stock." + key, value.toString()));
        requests.forEach((key, value) -> state.setProperty("request." + key,
                value.sku() + "," + value.quantity() + "," + value.status()));
        Path temporary = Files.createTempFile(file.getParent(), "inventory-", ".tmp");
        try {
            try (var output = Files.newOutputStream(temporary)) {
                state.store(output, "Local inventory");
            }
            try (var pending = FileChannel.open(temporary, StandardOpenOption.WRITE)) {
                pending.force(true);
            }
            Files.move(temporary, file, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(temporary);
        }
    }

    @Override public void close() throws IOException {
        try (channel) {
            lock.close();
        }
    }
}

import java.awt.Component;
import java.awt.Container;
import java.awt.Graphics2D;
import java.awt.Window;
import java.awt.image.BufferedImage;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import javax.imageio.ImageIO;
import javax.swing.JButton;
import javax.swing.JTable;
import javax.swing.JTextArea;
import javax.swing.JTextField;
import javax.swing.SwingUtilities;

public final class FolderSyncDeskTest {
    public static void main(String[] args) throws Exception {
        Path testArea = Path.of(System.getProperty("java.io.tmpdir")).toAbsolutePath().normalize();
        Path root = Files.createTempDirectory(testArea, "folder-sync-test-");
        try {
            uiScenario(root, args.length == 1 ? Path.of(args[0]) : null);
            engineEdges(root);
            System.out.println("Folder Sync Desk GUI and filesystem checks passed");
        } finally {
            onUi(() -> {
                Arrays.stream(Window.getWindows()).filter(FolderSyncDesk.class::isInstance)
                        .forEach(Window::dispose);
                return null;
            });
            if (!root.toAbsolutePath().normalize().getParent().equals(testArea)
                    || !root.getFileName().toString().startsWith("folder-sync-test-")) {
                throw new IOException("Refusing cleanup outside the test workspace");
            }
            List<Path> paths;
            try (var tree = Files.walk(root)) {
                paths = tree.sorted(Comparator.reverseOrder()).toList();
            }
            for (Path path : paths) Files.deleteIfExists(path);
        }
    }

    private static void uiScenario(Path root, Path screenshot) throws Exception {
        Path left = Files.createDirectory(root.resolve("a"));
        Path right = Files.createDirectory(root.resolve("b"));
        Path data = root.resolve("app");
        write(left, "Совместное.txt", "Общий учебный текст\n");
        write(right, "Совместное.txt", "Общий учебный текст\n");
        write(left, "Материалы/Новый конспект.txt", "Учебный текст A\n");
        write(right, "Задание.txt", "Учебный текст B\n");
        write(left, "Черновик.txt", "Вымышленный текст A\n");
        write(right, "Черновик.txt", "Вымышленный текст B\n");
        FolderSyncDesk first = open(data, left, right);
        run(first, "scan");
        require(state(first, "Черновик.txt").equals("Конфликт версий"), "Unmatched versions");
        require(state(first, "Задание.txt").equals("Новый файл"), "Missing new file");
        if (screenshot != null) capture(first, screenshot);

        select(first, "Задание.txt");
        onUi(() -> {
            find(first, "file-search", JTextField.class).setText("новый конспект");
            require(find(first, "preview", JTable.class).getRowCount() == 1, "Name search did not filter the plan");
            return null;
        });
        select(first, Path.of("Материалы", "Новый конспект.txt").toString());
        run(first, "apply");
        require(Files.readString(right.resolve("Материалы/Новый конспект.txt")).equals("Учебный текст A\n"),
                "Selected file was not copied");
        require(!Files.exists(left.resolve("Задание.txt")), "Selected file hidden by the filter was copied");
        require(log(first).contains("Слева направо"), log(first));
        onUi(() -> { first.dispose(); return null; });

        write(left, "Совместное.txt", "Исправленная версия\n");
        FolderSyncDesk reopened = open(data, left, right);
        run(reopened, "scan");
        require(state(reopened, "Совместное.txt").equals("Изменён с одной стороны"),
                "Baseline was not reused after restart");
        select(reopened, "Совместное.txt");
        write(right, "Совместное.txt", "Независимое изменение\n");
        run(reopened, "apply");
        require(log(reopened).contains("изменился после сверки"), log(reopened));
        require(Files.readString(right.resolve("Совместное.txt")).equals("Независимое изменение\n"),
                "A stale plan overwrote new data");
        require(state(reopened, "Совместное.txt").equals("Конфликт версий"), "Both sides changed");
    }

    private static void engineEdges(Path root) throws IOException {
        Path left = Files.createDirectory(root.resolve("x"));
        Path right = Files.createDirectory(root.resolve("y"));
        Path state = root.resolve("state");
        write(left, "item.txt", "first");
        write(right, "item.txt", "first");
        SyncEngine.Pair pair = SyncEngine.pair(left, right, state);
        SyncEngine.compare(pair);

        write(right, "item.txt", "second");
        var reverse = SyncEngine.pair(right, left, state);
        require(pair.storage().equals(reverse.storage()), "Folder order affected the stored baseline");
        var preview = SyncEngine.compare(reverse);
        require(find(preview, "item.txt").direction() == SyncEngine.Direction.TO_RIGHT,
                "One-sided update has the wrong direction");
        var result = SyncEngine.copy(preview, Set.of(Path.of("item.txt")));
        require(Files.readString(left.resolve("item.txt")).equals("second"), result.log().toString());
        try (var backups = Files.list(pair.storage().resolve("versions"))) {
            require(Files.readString(backups.findFirst().orElseThrow()).equals("first"), "Version was lost");
        }

        Files.delete(right.resolve("item.txt"));
        var missing = SyncEngine.compare(pair);
        require(find(missing, "item.txt").status() == SyncEngine.Status.MISSING, "Deletion was not identified");
        SyncEngine.copy(missing, Set.of(Path.of("item.txt")));
        require(Files.readString(right.resolve("item.txt")).equals("second"), "Restore failed");

        write(left, "blocked/child.txt", "child");
        write(right, "blocked", "file");
        require(find(SyncEngine.compare(pair), Path.of("blocked", "child.txt").toString()).status()
                == SyncEngine.Status.BLOCKED, "Directory/file collision");
        try {
            SyncEngine.pair(left, left.resolve("blocked"), state);
            throw new AssertionError("Nested roots must be rejected");
        } catch (IOException expected) {
            require(expected.getMessage().contains("не вложены"), expected.getMessage());
        }
    }

    private static SyncEngine.Row find(SyncEngine.Plan plan, String name) {
        return plan.rows().stream().filter(row -> row.relative().toString().equals(name))
                .findFirst().orElseThrow();
    }

    private static void write(Path directory, String name, String text) throws IOException {
        Path file = directory.resolve(name);
        Files.createDirectories(file.getParent());
        Files.writeString(file, text);
    }

    private static FolderSyncDesk open(Path data, Path left, Path right) throws Exception {
        FolderSyncDesk.main(new String[] {data.toString()});
        return onUi(() -> {
            FolderSyncDesk app = Arrays.stream(Window.getWindows()).filter(FolderSyncDesk.class::isInstance)
                    .filter(Window::isShowing).map(FolderSyncDesk.class::cast).findFirst().orElseThrow();
            find(app, "left", JTextField.class).setText(left.toString());
            find(app, "right", JTextField.class).setText(right.toString());
            return app;
        });
    }

    private static void run(FolderSyncDesk app, String control) throws Exception {
        onUi(() -> {
            find(app, control, JButton.class).doClick();
            return null;
        });
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (!onUi(() -> find(app, "scan", JButton.class).isEnabled()) && System.nanoTime() < end) {
            Thread.sleep(25);
        }
        require(onUi(() -> find(app, "scan", JButton.class).isEnabled()), "Waited for " + control);
    }

    private static String state(FolderSyncDesk app, String name) throws Exception {
        return onUi(() -> {
            JTable table = find(app, "preview", JTable.class);
            return (String) table.getValueAt(row(table, name), 2);
        });
    }

    private static void select(FolderSyncDesk app, String name) throws Exception {
        onUi(() -> {
            JTable table = find(app, "preview", JTable.class);
            int index = row(table, name);
            require(table.isCellEditable(index, 0), name + " cannot be selected");
            table.setValueAt(true, index, 0);
            require(find(app, "apply", JButton.class).isEnabled(), "Copy button stayed disabled");
            return null;
        });
    }

    private static int row(JTable table, String name) {
        for (int i = 0; i < table.getRowCount(); i++) {
            if (name.equals(table.getValueAt(i, 1))) return i;
        }
        throw new AssertionError("Missing row: " + name);
    }

    private static String log(FolderSyncDesk app) throws Exception {
        return onUi(() -> find(app, "log", JTextArea.class).getText());
    }

    private static void capture(FolderSyncDesk app, Path path) throws Exception {
        onUi(() -> {
            var table = find(app, "preview", JTable.class);
            int height = table.getRowHeight() * table.getRowCount() + table.getTableHeader().getHeight();
            var image = new BufferedImage(table.getWidth(), height, BufferedImage.TYPE_INT_RGB);
            Graphics2D graphics = image.createGraphics();
            try {
                table.getTableHeader().printAll(graphics);
                graphics.translate(0, table.getTableHeader().getHeight());
                table.printAll(graphics);
            } finally {
                graphics.dispose();
            }
            ImageIO.write(image, "png", path.toFile());
            return null;
        });
    }

    private static <T extends Component> T find(Component current, String name, Class<T> type) {
        if (name.equals(current.getName()) && type.isInstance(current)) return type.cast(current);
        if (current instanceof Container container) {
            for (Component child : container.getComponents()) {
                T match = find(child, name, type);
                if (match != null) return match;
            }
        }
        return null;
    }

    private static <T> T onUi(Callable<T> action) throws Exception {
        FutureTask<T> task = new FutureTask<>(action);
        SwingUtilities.invokeAndWait(task);
        return task.get();
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}

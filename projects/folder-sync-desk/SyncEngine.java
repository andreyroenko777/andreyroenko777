import java.io.IOException;
import java.io.InputStream;
import java.io.Reader;
import java.io.Writer;
import java.nio.channels.FileChannel;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Properties;
import java.util.Set;
import java.util.TreeSet;

final class SyncEngine {
    enum Status {
        SAME("Совпадает"), NEW("Новый файл"), UPDATED("Изменён с одной стороны"),
        MISSING("Отсутствует с одной стороны"), CONFLICT("Конфликт версий"),
        BLOCKED("Перекрыт папкой или ссылкой");

        final String label;
        Status(String label) { this.label = label; }
    }

    enum Direction {
        NONE("—"), TO_LEFT("Справа налево"), TO_RIGHT("Слева направо");

        final String label;
        Direction(String label) { this.label = label; }
    }

    record Pair(Path left, Path right, Path storage) {}

    record Row(Path relative, String left, String right, Status status, Direction direction) {}
    record Plan(Pair pair, List<Row> rows) {}
    record Applied(List<String> log, Plan freshPlan) {}

    private static final String BLOCKED = "blocked";
    private static final LinkOption NO_LINKS = LinkOption.NOFOLLOW_LINKS;

    private SyncEngine() {}

    static Pair pair(Path left, Path right, Path stateRoot) throws IOException {
        left = normalFolder(left);
        right = normalFolder(right);
        Path state = folder(stateRoot, true);
        if (overlaps(left, right)) {
            throw new IOException("Выберите две разные папки, которые не вложены друг в друга.");
        }
        if (overlaps(left, state) || overlaps(right, state)) {
            throw new IOException("Папка приложения пересекается с выбранными папками.");
        }
        List<String> roots = new ArrayList<>(List.of(left.toString(), right.toString()));
        roots.sort(String::compareTo);
        String key = HexFormat.of().formatHex(sha256().digest(
                (roots.get(0) + "\0" + roots.get(1)).getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        Path storage = state.resolve(key);
        return new Pair(left, right, folder(storage, true));
    }

    private static boolean overlaps(Path a, Path b) {
        return a.startsWith(b) || b.startsWith(a);
    }

    private static Path normalFolder(Path path) throws IOException {
        return folder(path, false);
    }

    private static Path folder(Path path, boolean create) throws IOException {
        Path absolute = path.toAbsolutePath().normalize();
        Path step = absolute.getRoot();
        requireDirectory(step, false);
        for (Path part : absolute) {
            step = step.resolve(part);
            requireDirectory(step, create);
        }
        return absolute;
    }

    private static void requireDirectory(Path path, boolean create) throws IOException {
        BasicFileAttributes attrs;
        try {
            attrs = Files.readAttributes(path, BasicFileAttributes.class, NO_LINKS);
        } catch (NoSuchFileException error) {
            if (!create) {
                throw error;
            }
            Files.createDirectory(path);
            attrs = Files.readAttributes(path, BasicFileAttributes.class, NO_LINKS);
        }
        // Older Windows providers may report a junction as both a directory and "other".
        if (!attrs.isDirectory() || attrs.isSymbolicLink() || attrs.isOther()) {
            throw new IOException("Нужна существующая обычная папка: " + path);
        }
    }

    static Plan compare(Pair pair) throws IOException {
        try (var channel = lockChannel(pair); var lock = channel.lock()) {
            return scanAndRemember(pair);
        }
    }

    static Applied copy(Plan plan, Set<Path> selected) throws IOException {
        Pair pair = plan.pair();
        List<String> log = new ArrayList<>();
        try (var channel = lockChannel(pair); var lock = channel.lock()) {
            verifyPair(pair);
            for (Row row : plan.rows()) {
                if (!selected.contains(row.relative()) || row.direction() == Direction.NONE) {
                    continue;
                }
                try {
                    log.add(copyOne(pair, row));
                } catch (IOException error) {
                    log.add(row.relative() + " · пропущен · " + error.getMessage());
                }
            }
            try {
                return new Applied(List.copyOf(log), scanAndRemember(pair));
            } catch (IOException error) {
                log.add("Обновление списка: " + error.getMessage());
                return new Applied(List.copyOf(log), null);
            }
        }
    }

    private static FileChannel lockChannel(Pair pair) throws IOException {
        normalFolder(pair.storage());
        return FileChannel.open(pair.storage().resolve("state.lock"), StandardOpenOption.CREATE,
                StandardOpenOption.WRITE, NO_LINKS);
    }

    private static void verifyPair(Pair pair) throws IOException {
        normalFolder(pair.left());
        normalFolder(pair.right());
        normalFolder(pair.storage());
    }

    private static Plan scanAndRemember(Pair pair) throws IOException {
        verifyPair(pair);
        Map<Path, String> baseline = readBaseline(pair);
        var left = scan(pair.left());
        var right = scan(pair.right());
        Set<Path> paths = new TreeSet<>(baseline.keySet());
        left.addFiles(paths);
        right.addFiles(paths);
        Map<Path, String> next = new HashMap<>(baseline);
        List<Row> rows = new ArrayList<>();
        for (Path relative : paths) {
            String a = left.version(relative);
            String b = right.version(relative);
            if (a == null && b == null) {
                next.remove(relative);
                continue;
            }
            Row row = classify(relative, a, b, baseline.get(relative));
            if (row.status() == Status.SAME) {
                next.put(relative, a);
            }
            rows.add(row);
        }
        if (!next.equals(baseline)) {
            writeBaseline(pair, next);
        }
        return new Plan(pair, List.copyOf(rows));
    }

    private static Row classify(Path path, String left, String right, String baseline) {
        if (BLOCKED.equals(left) || BLOCKED.equals(right)) {
            return new Row(path, left, right, Status.BLOCKED, Direction.NONE);
        }
        if (Objects.equals(left, right)) {
            return new Row(path, left, right, Status.SAME, Direction.NONE);
        }
        if (left == null || right == null) {
            Direction direction = left == null ? Direction.TO_LEFT : Direction.TO_RIGHT;
            if (baseline != null && !baseline.equals(left) && !baseline.equals(right)) {
                return new Row(path, left, right, Status.CONFLICT, Direction.NONE);
            }
            return new Row(path, left, right, baseline == null ? Status.NEW : Status.MISSING, direction);
        }
        if (baseline != null && baseline.equals(left)) {
            return new Row(path, left, right, Status.UPDATED, Direction.TO_LEFT);
        }
        if (baseline != null && baseline.equals(right)) {
            return new Row(path, left, right, Status.UPDATED, Direction.TO_RIGHT);
        }
        return new Row(path, left, right, Status.CONFLICT, Direction.NONE);
    }

    private record Scan(Map<Path, String> entries, Set<Path> directories) {
        void addFiles(Set<Path> paths) { paths.addAll(entries.keySet()); }

        String version(Path relative) {
            if (entries.containsKey(relative)) {
                return entries.get(relative);
            }
            if (directories.contains(relative)) {
                return BLOCKED;
            }
            for (Path parent = relative.getParent(); parent != null; parent = parent.getParent()) {
                if (entries.containsKey(parent)) {
                    return BLOCKED;
                }
            }
            return null;
        }
    }

    private static Scan scan(Path root) throws IOException {
        Scan scan = new Scan(new HashMap<>(), new HashSet<>());
        Files.walkFileTree(root, new SimpleFileVisitor<>() {
            @Override public FileVisitResult preVisitDirectory(Path path, BasicFileAttributes attrs)
                    throws IOException {
                if (!attrs.isDirectory() || attrs.isSymbolicLink() || attrs.isOther()) {
                    scan.entries().put(root.relativize(path), BLOCKED);
                    return FileVisitResult.SKIP_SUBTREE;
                }
                if (!path.equals(root)) {
                    scan.directories().add(root.relativize(path));
                }
                return FileVisitResult.CONTINUE;
            }

            @Override public FileVisitResult visitFile(Path path, BasicFileAttributes attrs)
                    throws IOException {
                String digest = attrs.isRegularFile() && !attrs.isSymbolicLink() && !attrs.isOther()
                        ? hash(path) : BLOCKED;
                scan.entries().put(root.relativize(path), digest);
                return FileVisitResult.CONTINUE;
            }
        });
        return scan;
    }

    private static String copyOne(Pair pair, Row row) throws IOException {
        boolean toRight = row.direction() == Direction.TO_RIGHT;
        Path fromRoot = toRight ? pair.left() : pair.right();
        Path toRoot = toRight ? pair.right() : pair.left();
        String fromDigest = toRight ? row.left() : row.right();
        String toDigest = toRight ? row.right() : row.left();
        Path from = resolve(fromRoot, row.relative());
        Path to = resolve(toRoot, row.relative());
        requireVersion(fromRoot, row.relative(), fromDigest);
        requireVersion(toRoot, row.relative(), toDigest);
        makeParents(toRoot, row.relative().getParent());
        Path temp = Files.createTempFile(to.getParent(), ".foldersync-", ".tmp");
        Path backup = null;
        try {
            copyVerified(from, temp, fromDigest);
            if (toDigest != null) {
                backup = backup(pair, to, toDigest);
            }
            requireVersion(fromRoot, row.relative(), fromDigest);
            requireVersion(toRoot, row.relative(), toDigest);
            if (toDigest == null) {
                Files.move(temp, to);
            } else {
                Files.move(temp, to, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            }
            return row.relative() + " · " + row.direction().label
                    + (backup == null ? "" : " · прежняя версия: " + backup);
        } finally {
            Files.deleteIfExists(temp);
        }
    }

    private static void requireVersion(Path root, Path relative, String expected) throws IOException {
        Path file = resolve(root, relative);
        verifyParents(root, relative.getParent());
        String actual;
        try {
            var attrs = Files.readAttributes(file, BasicFileAttributes.class, NO_LINKS);
            actual = attrs.isRegularFile() && !attrs.isSymbolicLink() && !attrs.isOther() ? hash(file) : BLOCKED;
        } catch (NoSuchFileException error) {
            actual = null;
        }
        if (!Objects.equals(expected, actual)) {
            throw new IOException("файл изменился после сверки");
        }
    }

    private static Path resolve(Path root, Path relative) throws IOException {
        Path file = root.resolve(relative).normalize();
        if (relative.isAbsolute() || !file.startsWith(root) || file.equals(root)) {
            throw new IOException("недопустимый путь");
        }
        return file;
    }

    private static void verifyParents(Path root, Path relative) throws IOException {
        normalFolder(root);
        Path current = root;
        if (relative == null) {
            return;
        }
        for (Path component : relative) {
            current = current.resolve(component);
            if (Files.notExists(current, NO_LINKS)) {
                break;
            }
            normalFolder(current);
        }
    }

    private static void makeParents(Path root, Path relative) throws IOException {
        normalFolder(root);
        Path current = root;
        if (relative == null) {
            return;
        }
        for (Path component : relative) {
            current = current.resolve(component);
            if (Files.notExists(current, NO_LINKS)) {
                Files.createDirectory(current);
            }
            normalFolder(current);
        }
    }

    private static Path backup(Pair pair, Path source, String digest) throws IOException {
        Path directory = pair.storage().resolve("versions");
        folder(directory, true);
        Path saved = Files.createTempFile(directory, "saved-", ".bak");
        try {
            copyVerified(source, saved, digest);
            return saved;
        } catch (IOException error) {
            Files.deleteIfExists(saved);
            throw error;
        }
    }

    private static void copyVerified(Path source, Path target, String expected) throws IOException {
        try (InputStream input = Files.newInputStream(source, NO_LINKS)) {
            Files.copy(input, target, StandardCopyOption.REPLACE_EXISTING);
        }
        if (!expected.equals(hash(target))) {
            throw new IOException("содержимое изменилось во время чтения");
        }
    }

    private static String hash(Path path) throws IOException {
        MessageDigest digest = sha256();
        try (InputStream stream = Files.newInputStream(path, NO_LINKS)) {
            byte[] buffer = new byte[65536];
            for (int n; (n = stream.read(buffer)) != -1;) {
                digest.update(buffer, 0, n);
            }
        }
        return HexFormat.of().formatHex(digest.digest());
    }

    private static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException(error);
        }
    }

    private static Map<Path, String> readBaseline(Pair pair) throws IOException {
        Path path = pair.storage().resolve("baseline.properties");
        if (Files.notExists(path, NO_LINKS)) {
            return Map.of();
        }
        Properties properties = new Properties();
        try (Reader reader = new java.io.InputStreamReader(Files.newInputStream(path, NO_LINKS),
                java.nio.charset.StandardCharsets.UTF_8)) {
            properties.load(reader);
        } catch (IllegalArgumentException error) {
            throw new IOException("Повреждён сохранённый снимок.", error);
        }
        Map<Path, String> baseline = new HashMap<>();
        for (String name : properties.stringPropertyNames()) {
            try {
                Path relative = Path.of(name);
                resolve(pair.left(), relative);
                String digest = properties.getProperty(name);
                if (!digest.matches("[0-9a-f]{64}") || !relative.normalize().equals(relative)) {
                    throw new IllegalArgumentException();
                }
                baseline.put(relative, digest);
            } catch (IllegalArgumentException error) {
                throw new IOException("Повреждён сохранённый снимок.", error);
            }
        }
        return baseline;
    }

    private static void writeBaseline(Pair pair, Map<Path, String> baseline) throws IOException {
        Properties properties = new Properties();
        baseline.forEach((path, hash) -> properties.setProperty(path.toString(), hash));
        Path temp = Files.createTempFile(pair.storage(), "baseline-", ".tmp");
        try {
            try (Writer writer = Files.newBufferedWriter(temp)) {
                properties.store(writer, "Folder Sync Desk");
            }
            Files.move(temp, pair.storage().resolve("baseline.properties"),
                    StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(temp);
        }
    }
}

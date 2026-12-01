import java.io.IOException;
import java.io.PrintStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public final class NotesSearch {
    private static final Pattern WORD = Pattern.compile("[\\p{L}\\p{N}][\\p{L}\\p{M}\\p{N}]*");
    private static final double K1 = 1.2;
    private static final double B = 0.75;

    private record Hit(NoteIndex.Document document, double score) {}
    private record Preview(int lineNumber, String text) {}

    private static String normalize(String text) {
        return Normalizer.normalize(text, Normalizer.Form.NFKC);
    }

    static Matcher words(String text) {
        return WORD.matcher(normalize(text));
    }

    static String term(String word) {
        return word.toLowerCase(Locale.ROOT).replace('ё', 'е');
    }

    private static List<Hit> search(List<NoteIndex.Document> documents, Set<String> query) {
        List<NoteIndex.Document> nonempty = documents.stream()
                .filter(document -> document.words() > 0)
                .toList();
        Map<String, Map<Integer, Integer>> postings = new HashMap<>();
        long totalWords = 0;
        for (int documentId = 0; documentId < nonempty.size(); documentId++) {
            NoteIndex.Document document = nonempty.get(documentId);
            totalWords += document.words();
            for (String term : query) {
                Integer frequency = document.terms().get(term);
                if (frequency != null) {
                    postings.computeIfAbsent(term, key -> new HashMap<>()).put(documentId, frequency);
                }
            }
        }

        if (!postings.keySet().containsAll(query)) {
            return List.of();
        }
        List<Map<Integer, Integer>> termPostings = query.stream()
                .map(postings::get)
                .sorted(Comparator.comparingInt(Map::size))
                .toList();
        int documentCount = nonempty.size();
        double averageLength = (double) totalWords / documentCount;
        List<Hit> hits = new ArrayList<>();
        for (int documentId : termPostings.getFirst().keySet()) {
            if (!termPostings.stream().allMatch(posting -> posting.containsKey(documentId))) {
                continue;
            }
            NoteIndex.Document document = nonempty.get(documentId);
            double adjustment = K1 * (1 - B + B * document.words() / averageLength);
            double score = 0;
            for (var posting : termPostings) {
                double inverseFrequency =
                        Math.log1p((documentCount - posting.size() + 0.5) / (posting.size() + 0.5));
                int frequency = posting.get(documentId);
                score += inverseFrequency * frequency * (K1 + 1) / (frequency + adjustment);
            }
            hits.add(new Hit(document, score));
        }
        hits.sort(Comparator.comparingDouble(Hit::score).reversed()
                .thenComparing(hit -> hit.document().path()));
        return hits;
    }

    private static Preview preview(List<String> lines, Set<String> query) {
        int bestCount = 0;
        Preview best = new Preview(1, "");
        for (int index = 0; index < lines.size(); index++) {
            String line = normalize(lines.get(index)).strip();
            Matcher words = WORD.matcher(line);
            Set<String> matches = new HashSet<>();
            int firstMatch = -1;
            while (words.find()) {
                String word = term(words.group());
                if (query.contains(word)) {
                    if (matches.isEmpty()) {
                        firstMatch = words.start();
                    }
                    matches.add(word);
                }
            }
            if (matches.size() > bestCount) {
                bestCount = matches.size();
                int match = line.codePointCount(0, firstMatch);
                int start = Math.max(0, match - 35);
                int length = line.codePointCount(0, line.length());
                int end = Math.min(length, start + 140);
                String excerpt = line.substring(line.offsetByCodePoints(0, start),
                        line.offsetByCodePoints(0, end));
                if (start > 0) {
                    excerpt = "…" + excerpt;
                }
                if (end < length) {
                    excerpt += "…";
                }
                best = new Preview(index + 1, excerpt);
            }
        }
        return best;
    }

    record Match(String path, int line, double score, String preview, List<String> context) {}
    record Results(NoteIndex.Refresh refresh, List<Match> matches) {}

    static Results find(Path root, String text, int limit, boolean rebuild, boolean withContext) throws IOException {
        if (!Files.isDirectory(root, LinkOption.NOFOLLOW_LINKS)) {
            throw new IllegalArgumentException("Папка отсутствует или является символической ссылкой");
        }
        if (limit < 1) {
            throw new IllegalArgumentException("Лимит должен быть положительным");
        }
        Set<String> query = new LinkedHashSet<>();
        Matcher words = words(text);
        while (words.find()) {
            query.add(term(words.group()));
        }
        if (query.isEmpty()) {
            throw new IllegalArgumentException("В запросе должна быть хотя бы одна буква или цифра");
        }
        NoteIndex.Refresh refresh = NoteIndex.refresh(root, rebuild);
        List<Match> matches = new ArrayList<>();
        for (Hit hit : search(refresh.documents(), query).stream().limit(limit).toList()) {
            List<String> lines = NoteIndex.lines(root, hit.document());
            Preview preview = preview(lines, query);
            List<String> context = withContext
                    ? lines.subList(Math.max(0, preview.lineNumber() - 3),
                                    Math.min(lines.size(), preview.lineNumber() + 2))
                           .stream().map(line -> line.length() > 500 ? line.substring(0, 500) + "…" : line).toList()
                    : List.of();
            matches.add(new Match(hit.document().path(), preview.lineNumber(), hit.score(), preview.text(), context));
        }
        return new Results(refresh, matches);
    }

    static int run(String[] args, PrintStream out, PrintStream err) {
        if (args.length == 1 && args[0].equals("--help")) {
            usage(out);
            return 0;
        }
        boolean rebuild = args.length > 0 && args[0].equals("--rebuild");
        int first = rebuild ? 1 : 0;
        int positional = args.length - first;
        if (positional < 2 || positional > 3) {
            usage(err);
            return 2;
        }
        try {
            Path root = Path.of(args[first]).toAbsolutePath().normalize();
            int limit = positional == 3 ? Integer.parseInt(args[first + 2]) : 10;
            Results results = find(root, args[first + 1], limit, rebuild, false);
            var refresh = results.refresh();
            var output = results.matches().stream().map(hit -> String.format(Locale.ROOT, "%s:%d [%.3f] %s",
                    hit.path(), hit.line(), hit.score(), hit.preview())).toList();
            err.printf("Индекс · indexed=%d reused=%d removed=%d%n",
                    refresh.indexed(), refresh.reused(), refresh.removed());
            if (output.isEmpty()) {
                out.println("Совпадений нет.");
            }
            output.forEach(out::println);
            return 0;
        } catch (IOException | UncheckedIOException | IllegalArgumentException error) {
            err.println("Ошибка поиска · " + error.getMessage());
            return 2;
        }
    }

    private static void usage(PrintStream out) {
        out.println("Запуск · java NotesSearch [--rebuild] <папка> <запрос> [лимит]");
    }

    public static void main(String[] args) {
        if (System.console() != null) {
            System.exit(run(args, System.out, System.err));
        } else {
            PrintStream out = new PrintStream(System.out, true, StandardCharsets.UTF_8);
            PrintStream err = new PrintStream(System.err, true, StandardCharsets.UTF_8);
            System.exit(run(args, out, err));
        }
    }
}

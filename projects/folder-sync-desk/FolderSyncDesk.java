import java.awt.BorderLayout;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.GridLayout;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.function.Consumer;
import javax.swing.BorderFactory;
import javax.swing.JComboBox;
import javax.swing.RowFilter;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import javax.swing.table.TableRowSorter;
import javax.swing.JButton;
import javax.swing.JFileChooser;
import javax.swing.JFrame;
import javax.swing.JLabel;
import javax.swing.JPanel;
import javax.swing.JScrollPane;
import javax.swing.JTabbedPane;
import javax.swing.JTable;
import javax.swing.JTextArea;
import javax.swing.JTextField;
import javax.swing.SwingUtilities;
import javax.swing.SwingWorker;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import javax.swing.table.AbstractTableModel;
import javax.swing.table.DefaultTableCellRenderer;

public final class FolderSyncDesk extends JFrame {
    private static final Color INK = new Color(25, 44, 63);
    private static final Color TINT = new Color(220, 239, 248);
    private final Path data;
    private final List<JButton> controls = new ArrayList<>();
    private final JTextField left = pathField("left");
    private final JTextField right = pathField("right");
    private final JLabel status = new JLabel("Выберите две папки.");
    private final JTextArea log = new JTextArea();
    private final JTabbedPane tabs = new JTabbedPane();
    private final Rows rows = new Rows();
    private final JTable table = new JTable(rows);
    private final TableRowSorter<Rows> sorter = new TableRowSorter<>(rows);
    private final JTextField fileSearch = pathField("file-search");
    private final JComboBox<String> filter = new JComboBox<>(new String[] {"Все файлы", "Можно скопировать", "Только конфликты"});
    private final JButton apply = button("apply", "Копировать отмеченные", this::apply);
    private SyncEngine.Plan plan;
    private boolean busy;

    private FolderSyncDesk(Path data) {
        super("Сверка двух папок");
        this.data = data;
        setDefaultCloseOperation(DISPOSE_ON_CLOSE);
        setMinimumSize(new Dimension(795, 520));
        setSize(1070, 655);
        setLocationByPlatform(true);
        setLayout(new BorderLayout());
        add(header(), BorderLayout.NORTH);
        add(content(), BorderLayout.CENTER);
        status.setName("status");
        status.setForeground(INK);
        status.setBorder(BorderFactory.createEmptyBorder(0, 16, 12, 16));
        add(status, BorderLayout.SOUTH);
        for (JTextField field : List.of(left, right)) {
            field.getDocument().addDocumentListener(new DocumentListener() {
                @Override public void insertUpdate(DocumentEvent event) { reset(); }
                @Override public void removeUpdate(DocumentEvent event) { reset(); }
                @Override public void changedUpdate(DocumentEvent event) { reset(); }
            });
        }
        updateApply();
    }

    private JPanel header() {
        JPanel panel = new JPanel(new BorderLayout(0, 5));
        panel.setBackground(INK);
        panel.setBorder(BorderFactory.createEmptyBorder(15, 18, 15, 18));
        JLabel title = new JLabel("Сверка двух папок");
        title.setFont(title.getFont().deriveFont(Font.BOLD, 24f));
        title.setForeground(Color.WHITE);
        JLabel subtitle = new JLabel("Сверка двух папок с выбором файлов для копирования");
        subtitle.setForeground(new Color(204, 222, 236));
        panel.add(title, BorderLayout.NORTH);
        panel.add(subtitle, BorderLayout.CENTER);
        return panel;
    }

    private JPanel content() {
        JPanel panel = new JPanel(new BorderLayout(0, 11));
        panel.setBorder(BorderFactory.createEmptyBorder(12, 16, 9, 16));
        JPanel settings = new JPanel(new BorderLayout(0, 8));
        JPanel folders = new JPanel(new GridLayout(1, 2, 12, 0));
        folders.add(folder("Левая папка", left, "choose-left"));
        folders.add(folder("Правая папка", right, "choose-right"));
        settings.add(folders, BorderLayout.NORTH);

        JPanel commands = new JPanel(new java.awt.FlowLayout(java.awt.FlowLayout.LEADING, 7, 0));
        commands.add(button("demo", "Загрузить пример", this::demo));
        JButton scan = button("scan", "Сверить папки", this::compare);
        scan.setBackground(TINT);
        commands.add(scan);
        commands.add(apply);
        settings.add(commands, BorderLayout.CENTER);
        JPanel filters = new JPanel(new BorderLayout(8, 0));
        JLabel searchLabel = new JLabel("Найти по имени");
        searchLabel.setLabelFor(fileSearch);
        filter.setName("file-filter");
        filter.getAccessibleContext().setAccessibleName("Фильтр по состоянию");
        filters.add(searchLabel, BorderLayout.WEST);
        filters.add(fileSearch, BorderLayout.CENTER);
        filters.add(filter, BorderLayout.EAST);
        fileSearch.getDocument().addDocumentListener(new DocumentListener() {
            @Override public void insertUpdate(DocumentEvent event) { filterRows(); }
            @Override public void removeUpdate(DocumentEvent event) { filterRows(); }
            @Override public void changedUpdate(DocumentEvent event) { filterRows(); }
        });
        filter.addActionListener(event -> filterRows());
        settings.add(filters, BorderLayout.SOUTH);
        panel.add(settings, BorderLayout.NORTH);

        table.setName("preview");
        table.setRowSorter(sorter);
        table.setFillsViewportHeight(true);
        table.setRowHeight(27);
        table.getColumnModel().getColumn(0).setMaxWidth(82);
        var checkbox = table.getDefaultRenderer(Boolean.class);
        var unavailable = new DefaultTableCellRenderer();
        table.getColumnModel().getColumn(0).setCellRenderer((grid, value, selected, focus, index, column) -> {
            SyncEngine.Row row = rows.data.get(grid.convertRowIndexToModel(index));
            if (row.direction() == SyncEngine.Direction.NONE) {
                return unavailable.getTableCellRendererComponent(grid, "", selected, focus, index, column);
            }
            return checkbox.getTableCellRendererComponent(grid, value, selected, focus, index, column);
        });
        table.getColumnModel().getColumn(1).setPreferredWidth(280);
        table.getColumnModel().getColumn(2).setPreferredWidth(220);
        ((DefaultTableCellRenderer) table.getDefaultRenderer(String.class))
                .putClientProperty("html.disable", true);
        log.setName("log");
        log.setEditable(false);
        log.setLineWrap(true);
        log.setWrapStyleWord(true);
        log.setBorder(BorderFactory.createEmptyBorder(8, 10, 8, 10));
        log.setText("Здесь появятся результаты копирования.");
        tabs.addTab("Файлы", new JScrollPane(table));
        tabs.addTab("Журнал", new JScrollPane(log));
        panel.add(tabs, BorderLayout.CENTER);
        return panel;
    }

    private JPanel folder(String label, JTextField field, String id) {
        JPanel panel = new JPanel(new BorderLayout(6, 4));
        JLabel caption = new JLabel(label);
        caption.setLabelFor(field);
        panel.add(caption, BorderLayout.NORTH);
        panel.add(field, BorderLayout.CENTER);
        panel.add(button(id, "Выбрать…", () -> choose(field)), BorderLayout.EAST);
        return panel;
    }

    private void choose(JTextField field) {
        JFileChooser chooser = new JFileChooser();
        chooser.setFileSelectionMode(JFileChooser.DIRECTORIES_ONLY);
        if (chooser.showOpenDialog(this) == JFileChooser.APPROVE_OPTION) {
            field.setText(chooser.getSelectedFile().getAbsolutePath());
        }
    }

    private void demo() {
        work("Создаю пример…", () -> {
            Files.createDirectories(data);
            Path demo = Files.createTempDirectory(data, "demo-");
            Path a = Files.createDirectory(demo.resolve("left"));
            Path b = Files.createDirectory(demo.resolve("right"));
            Files.writeString(a.resolve("Новый конспект.txt"), "Вымышленный учебный файл A.\n");
            Files.writeString(b.resolve("Задание.txt"), "Вымышленный учебный файл B.\n");
            for (Path side : List.of(a, b)) {
                Files.writeString(side.resolve("План.txt"), "Одинаковый вымышленный план.\n");
            }
            Files.writeString(a.resolve("Черновик.txt"), "Вымышленная редакция A.\n");
            Files.writeString(b.resolve("Черновик.txt"), "Вымышленная редакция B.\n");
            return List.of(a, b);
        }, folders -> {
            left.setText(folders.getFirst().toString());
            right.setText(folders.getLast().toString());
            status.setText("Тестовые папки готовы. Нажмите «Сверить папки».");
        });
    }

    private void compare() {
        if (left.getText().isBlank() || right.getText().isBlank()) {
            status.setText("Выберите обе папки.");
            return;
        }
        String a = left.getText().strip();
        String b = right.getText().strip();
        reset();
        work("Читаю файлы…", () -> SyncEngine.compare(
                SyncEngine.pair(Path.of(a), Path.of(b), data.resolve("state"))), this::show);
    }

    private void apply() {
        Set<Path> selected = visibleSelection();
        if (plan == null || selected.isEmpty()) {
            return;
        }
        SyncEngine.Plan current = plan;
        work("Копирую отмеченные файлы…", () -> SyncEngine.copy(current, selected), result -> {
            if (result.freshPlan() == null) {
                reset();
            } else {
                show(result.freshPlan());
            }
            if (log.getText().startsWith("Здесь появятся")) {
                log.setText("");
            }
            log.append(String.join("\n", result.log()) + "\n");
            status.setText("Результат копирования указан в журнале.");
            tabs.setSelectedIndex(1);
        });
    }

    private void reset() {
        plan = null;
        rows.set(List.of());
        updateApply();
    }

    private void show(SyncEngine.Plan current) {
        plan = current;
        rows.set(current.rows());
        long same = current.rows().stream().filter(row -> row.status() == SyncEngine.Status.SAME).count();
        long conflicts = current.rows().stream()
                .filter(row -> row.status() == SyncEngine.Status.CONFLICT).count();
        status.setText("Совпадает: %d   Расхождений: %d   Конфликтов: %d"
                .formatted(same, current.rows().size() - same, conflicts));
        tabs.setSelectedIndex(0);
    }

    private void filterRows() {
        String search = fileSearch.getText().strip().toLowerCase(java.util.Locale.ROOT);
        int mode = filter.getSelectedIndex();
        sorter.setRowFilter(new RowFilter<Rows, Integer>() {
            @Override public boolean include(Entry<? extends Rows, ? extends Integer> entry) {
                SyncEngine.Row row = rows.data.get(entry.getIdentifier());
                if (mode == 1 && row.direction() == SyncEngine.Direction.NONE) return false;
                if (mode == 2 && row.status() != SyncEngine.Status.CONFLICT) return false;
                return row.relative().toString().toLowerCase(java.util.Locale.ROOT).contains(search);
            }
        });
        updateApply();
    }

    private Set<Path> visibleSelection() {
        Set<Path> matching = new HashSet<>();
        for (int index = 0; index < rows.data.size(); index++) {
            Path relative = rows.data.get(index).relative();
            if (rows.selected.contains(relative) && table.convertRowIndexToView(index) >= 0) matching.add(relative);
        }
        return matching;
    }

    private void updateApply() {
        int count = visibleSelection().size();
        int hidden = rows.selected.size() - count;
        apply.setEnabled(!busy && plan != null && count > 0);
        String label = count == 0 ? "Копировать отмеченные" : "Копировать отмеченные (" + count + ")";
        apply.setText(hidden == 0 ? label : label + " · скрыто " + hidden);
    }

    private void setBusy(boolean value) {
        busy = value;
        controls.forEach(button -> button.setEnabled(!value));
        left.setEnabled(!value);
        right.setEnabled(!value);
        table.setEnabled(!value);
        fileSearch.setEnabled(!value);
        filter.setEnabled(!value);
        updateApply();
    }

    private <T> void work(String message, Callable<T> task, Consumer<T> done) {
        if (busy) return;
        setBusy(true);
        status.setText(message);
        new SwingWorker<T, Void>() {
            @Override protected T doInBackground() throws Exception { return task.call(); }

            @Override protected void done() {
                try {
                    done.accept(get());
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                    status.setText("Действие прервано.");
                } catch (ExecutionException error) {
                    status.setText(error.getCause().getMessage());
                } finally {
                    setBusy(false);
                }
            }
        }.execute();
    }

    private JButton button(String id, String label, Runnable action) {
        JButton button = new JButton(label);
        button.setName(id);
        button.addActionListener(event -> action.run());
        controls.add(button);
        return button;
    }

    private static JTextField pathField(String id) {
        JTextField field = new JTextField();
        field.setName(id);
        return field;
    }

    private final class Rows extends AbstractTableModel {
        private final String[] columns = {"Копировать", "Файл", "Состояние", "Направление"};
        private final Set<Path> selected = new HashSet<>();
        private List<SyncEngine.Row> data = List.of();

        void set(List<SyncEngine.Row> data) {
            this.data = data;
            selected.clear();
            fireTableDataChanged();
            updateApply();
        }

        @Override public int getRowCount() { return data.size(); }
        @Override public int getColumnCount() { return columns.length; }
        @Override public String getColumnName(int column) { return columns[column]; }
        @Override public Class<?> getColumnClass(int column) {
            return column == 0 ? Boolean.class : String.class;
        }

        @Override public Object getValueAt(int index, int column) {
            SyncEngine.Row row = data.get(index);
            return switch (column) {
                case 0 -> selected.contains(row.relative());
                case 1 -> row.relative().toString();
                case 2 -> row.status().label;
                case 3 -> row.direction().label;
                default -> throw new IndexOutOfBoundsException(column);
            };
        }

        @Override public boolean isCellEditable(int index, int column) {
            return !busy && column == 0 && data.get(index).direction() != SyncEngine.Direction.NONE;
        }

        @Override public void setValueAt(Object value, int index, int column) {
            if (!isCellEditable(index, column)) return;
            Path relative = data.get(index).relative();
            if (Boolean.TRUE.equals(value)) {
                selected.add(relative);
            } else {
                selected.remove(relative);
            }
            fireTableCellUpdated(index, column);
            updateApply();
        }
    }

    public static void main(String[] args) {
        if (args.length > 1) {
            System.err.println("Запуск · java FolderSyncDesk [папка данных]");
            System.exit(2);
        }
        Path root = (args.length == 1 ? Path.of(args[0])
                : Path.of(System.getProperty("user.home"), ".folder-sync-desk"))
                .toAbsolutePath().normalize();
        SwingUtilities.invokeLater(() -> new FolderSyncDesk(root).setVisible(true));
    }
}

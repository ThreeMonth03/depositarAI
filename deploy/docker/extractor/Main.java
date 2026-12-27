package org.depositarai.extractor;

import com.google.gson.GsonBuilder;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.StringReader;
import java.io.UncheckedIOException;
import java.io.Writer;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.DateTimeException;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;
import org.apache.commons.csv.CSVFormat;
import org.apache.commons.csv.CSVParser;
import org.apache.commons.csv.CSVRecord;
import org.apache.commons.io.ByteOrderMark;
import org.apache.commons.io.input.BOMInputStream;
import org.apache.pdfbox.contentstream.operator.Operator;
import org.apache.pdfbox.cos.COSBase;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.pdmodel.encryption.InvalidPasswordException;
import org.apache.pdfbox.text.PDFTextStripper;
import org.apache.pdfbox.text.TextPosition;
import org.apache.tika.Tika;
import org.apache.tika.mime.MediaType;
import org.codelibs.fess.crawler.entity.ExtractData;
import org.codelibs.fess.crawler.extractor.impl.CsvExtractor;
import org.codelibs.fess.crawler.extractor.impl.PdfExtractor;

/** Extract one local resource with the shipped Fess parsers. */
public final class Main {
    private static final String DELIMITERS = ",;\t";
    private static final int MAX_TEXT = 65_536;
    // PDFBox keeps the glyphs of a page until it ends. Some give no text.
    private static final int MAX_GLYPHS = 2 * MAX_TEXT;
    // The time starts when a PDF is loaded. After LAST_TEXT_MS, the text so far
    // is the result. PDFBox can need longer for a single step. Then Fess gives
    // up after PDF_MS, or the Service ends this program.
    private static final long LAST_TEXT_MS = 18_000;
    private static final long PDF_MS = 20_000;
    private static final int MAX_COLUMNS = 256;
    private static final int MAX_COLUMN_CHARS = 512;
    private static final int MAX_COLUMN_TOTAL_CHARS = 8_192;
    private static final long MAX_INPUT = 64L * 1024 * 1024;
    private static final long MAX_ROWS = 10_000;
    private static final long MAX_FIELDS = 100_000;
    private static final int MAX_TABLE = 16 * 1024 * 1024;  // Characters
    // More cells in one row would need too much memory.
    private static final int MAX_SEPARATORS = 1_000_000;

    /** Attachments are separate resources. */
    private static final class PageTextExtractor extends PdfExtractor {
        private int pages;
        private int withText;
        private boolean complete;
        private boolean timeCut;
        private long characters;
        private final long started = System.nanoTime();

        private long milliseconds() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        }

        boolean late() {
            return milliseconds() >= LAST_TEXT_MS;
        }

        private void stopIfLate() {
            if (late()) {
                timeCut = true;
                throw new CancellationException();
            }
        }

        @Override
        protected PDFTextStripper createStripper() throws IOException {
            stopIfLate();
            // Fess starts to count here. Loading the file took time too.
            setTimeout(PDF_MS - milliseconds());
            return new PDFTextStripper() {
                private boolean hasText;

                @Override
                public void writeText(PDDocument document, Writer writer)
                        throws IOException {
                    // PDFBox skips pages without a content stream.
                    pages = document.getNumberOfPages();
                    try {
                        super.writeText(document, writer);
                        complete = true;
                    } catch (CancellationException enough) {
                        // The writer has the text so far.
                    }
                }

                @Override
                public void processPage(PDPage page) throws IOException {
                    if (characters > MAX_TEXT) throw new CancellationException();
                    stopIfLate();
                    try {
                        super.processPage(page);
                    } catch (CancellationException enough) {
                        // Keep what this page has so far.
                        writePage();
                        throw enough;
                    }
                }

                @Override
                protected void processOperator(Operator operator,
                        List<COSBase> operands) throws IOException {
                    // A drawing can have millions of lines and no text.
                    stopIfLate();
                    super.processOperator(operator, operands);
                }

                @Override
                protected void processTextPosition(TextPosition glyph) {
                    // One operator can print millions of glyphs.
                    stopIfLate();
                    super.processTextPosition(glyph);
                    // PDFBox has dropped the second print of a bold word.
                    int kept = 0;
                    for (List<TextPosition> article : charactersByArticle) {
                        kept += article.size();
                    }
                    if (kept > MAX_GLYPHS) throw new CancellationException();
                }

                @Override
                protected void writePage() throws IOException {
                    hasText = false;
                    super.writePage();
                    if (hasText) withText++;
                }

                @Override
                protected void writeString(String text) throws IOException {
                    super.writeString(text);
                    characters += text.length();
                    if (!hasText) hasText = !blank(text.replace('\0', ' '));
                }
            };
        }

        void coverage(Map<String, Object> result) {
            if (!complete) result.put("text_truncated", true);
            if (Boolean.TRUE.equals(result.get("text_truncated"))) {
                if ("empty_text".equals(result.get("status"))) {
                    result.put("text_truncated", late());
                } else if (timeCut) {
                    result.put("time_cut", true);
                }
                return;
            }
            result.put("page_count", pages);
            result.put("pages_with_text", withText);
            result.put("may_require_ocr", withText < pages || pages == 0);
        }

        @Override
        protected void extractEmbeddedDocuments(
                PDDocument document, Writer writer) { }

        @Override
        protected void extractAnnotations(
                PDDocument document, Writer writer) { }
    }

    private static Map<String, Object> empty(
            String status, String mime, String digest) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("schema_version", 1);
        result.put("status", status);
        result.put("detected_mime", mime);
        result.put("input_sha256", digest);
        result.put("columns", new ArrayList<String>());
        result.put("text", "");
        result.put("text_truncated", false);
        result.put("rows_observed", null);
        result.put("rows_complete", false);
        result.put("may_require_ocr", false);
        return result;
    }

    private static String boundedText(String content) {
        if (content.length() <= MAX_TEXT) return content;
        int end = MAX_TEXT;
        if (Character.isHighSurrogate(content.charAt(end - 1))) end--;
        return content.substring(0, end);
    }

    /** Check that separators and line breaks agree on the byte order. */
    private static byte[] markUtf16(byte[] bytes) {
        if (bytes.length < 16) return bytes;
        if (bytes[0] == (byte) 0xff || bytes[0] == (byte) 0xfe
                || bytes[0] == (byte) 0xef) return bytes;
        int zero = -1, commas = 0, width = 0, rows = 0;
        for (int i = 0; i + 1 < Math.min(bytes.length, 512); i += 2) {
            int lane = bytes[i] == 0 ? 0 : bytes[i + 1] == 0 ? 1 : -1;
            if (lane < 0) continue;
            int c = bytes[i + 1 - lane];
            if (c != ',' && c != '\n') continue;
            if (zero >= 0 && lane != zero) return bytes;
            zero = lane;
            if (c == ',') {
                commas++;
                continue;
            }
            if (commas == 0 || (rows > 0 && width != commas)) {
                return bytes;
            }
            width = commas;
            commas = 0;
            if (++rows == 3) break;
        }
        if (rows < 3 && !(rows == 2 && commas == width
                && bytes.length <= 512)) return bytes;
        byte[] marked = new byte[bytes.length + 2];
        marked[zero] = (byte) 0xfe;
        marked[1 - zero] = (byte) 0xff;
        System.arraycopy(bytes, 0, marked, 2, bytes.length);
        return marked;
    }

    private record Decoded(String text, String encoding, boolean cut) {}

    private static String decodePrefix(ByteBuffer body, String charset)
            throws java.nio.charset.CharacterCodingException {
        CharBuffer text = CharBuffer.allocate(
                Math.min(body.remaining(), MAX_TABLE));
        var result = Charset.forName(charset).newDecoder()
                .decode(body, text, true);
        // A decoder can report an error just beyond the last character.
        if (result.isError() && text.hasRemaining()) result.throwException();
        text.flip();
        return text.toString();
    }

    private static Decoded decode(byte[] bytes, String encoding,
            boolean syntheticMark)
            throws Exception {
        try (BOMInputStream bom = BOMInputStream.builder()
                .setInputStream(new ByteArrayInputStream(bytes))
                .setByteOrderMarks(ByteOrderMark.UTF_8,
                        ByteOrderMark.UTF_16LE, ByteOrderMark.UTF_16BE,
                        ByteOrderMark.UTF_32LE, ByteOrderMark.UTF_32BE)
                .get()) {
            boolean marked = bom.hasBOM();
            String charset = marked ? bom.getBOMCharsetName()
                    : encoding.equals("utf-8-sig") ? "UTF-8" : encoding;
            int offset = marked ? bom.getBOM().length() : 0;
            ByteBuffer body = ByteBuffer.wrap(bytes, offset,
                    bytes.length - offset);
            String text = decodePrefix(body, charset);
            String original = switch (charset) {
                case "UTF-8", "utf-8" -> marked ? "utf-8-sig" : "utf-8";
                case "UTF-16LE" -> syntheticMark ? "utf-16-le" : "utf-16";
                case "UTF-16BE" -> syntheticMark ? "utf-16-be" : "utf-16";
                case "UTF-32LE", "UTF-32BE" -> "utf-32";
                case "utf-16" -> "utf-16-be";
                default -> encoding;
            };
            return new Decoded(text, original, body.hasRemaining());
        }
    }

    private static String directive(String text) {
        if (!text.regionMatches(true, 0, "sep=", 0, 4)
                || text.length() < 6
                || DELIMITERS.indexOf(text.charAt(4)) < 0) {
            return "";
        }
        if (text.startsWith("\r\n", 5)) return text.substring(0, 7);
        if (text.startsWith("\n", 5) || text.startsWith("\r", 5)) {
            return text.substring(0, 6);
        }
        return "";
    }

    // The original first-record choice uses up to three notes.
    private static final int HEADER_SAMPLE = 6;
    private static final int LAYOUT_SAMPLE = HEADER_SAMPLE + 3;

    private record Sample(List<CSVRecord> rows, boolean malformed) {}

    private static Sample sample(String body, char delimiter)
            throws Exception {
        CSVFormat format = CSVFormat.DEFAULT.builder()
                .setDelimiter(delimiter).get();
        List<CSVRecord> records = new ArrayList<>();
        try {
            beginning(body, String.valueOf(delimiter), false);
        } catch (IllegalArgumentException wide) {
            // With another separator, all these cells can be a single one.
            return new Sample(records, true);
        }
        try (CSVParser parser = format.parse(new StringReader(body))) {
            // Up to three more records can rule out a certain layout.
            for (CSVRecord record : parser) {
                records.add(record);
                if (records.size() == LAYOUT_SAMPLE) break;
            }
        } catch (UncheckedIOException malformed) {
            // A late quotation error cannot erase the first six records.
            if (records.size() < HEADER_SAMPLE) records.clear();
            return new Sample(records, true);
        }
        return new Sample(records, false);
    }

    // Match Python str.strip(), including no-break spaces and NEXT LINE.
    private static boolean blank(String text) {
        return text.codePoints().allMatch(c -> Character.isWhitespace(c)
                || Character.isSpaceChar(c) || c == 0x85);
    }

    private static int width(CSVRecord row) {
        int size = row.size();
        while (size > 0 && blank(row.get(size - 1))) size--;
        return size;
    }

    private static int filled(CSVRecord row) {
        int count = 0;
        for (String cell : row) {
            if (!blank(cell)) count++;
        }
        return count;
    }

    private static final Pattern GROUPED = Pattern.compile(
            "[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\\.[0-9]+)?");
    private static final Pattern ROC = Pattern.compile(
            "(?:民國)?([0-9]{2,3})(?:/([0-9]{1,2})/([0-9]{1,2})"
            + "|年([0-9]{1,2})月([0-9]{1,2})日?)");

    private static boolean numberOrDate(String value) {
        String cell = value.strip();
        if (GROUPED.matcher(cell).matches()) return true;
        var roc = ROC.matcher(cell);
        if (roc.matches()) {
            int month = roc.group(2) == null ? 4 : 2;
            try {
                LocalDate.of(1911 + Integer.parseInt(roc.group(1)),
                        Integer.parseInt(roc.group(month)),
                        Integer.parseInt(roc.group(month + 1)));
                return true;
            } catch (DateTimeException invalid) {
                return false;
            }
        }
        try {
            new java.math.BigDecimal(cell);
            return true;
        } catch (NumberFormatException ignored) {
            try {
                LocalDate.parse(cell.replace('/', '-'));
                return true;
            } catch (DateTimeException invalid) {
                return false;
            }
        }
    }

    private static boolean stable(List<CSVRecord> rows, int start) {
        if (start + 2 >= rows.size()) return false;
        int size = rows.get(start).size();
        return size > 1 && rows.get(start + 1).size() == size
                && rows.get(start + 2).size() == size;
    }

    private static boolean shorter(List<CSVRecord> rows, int start) {
        int size = rows.get(start).size();
        for (CSVRecord prefix : rows.subList(0, start)) {
            if (width(prefix) >= size) return false;
            for (String cell : prefix) {
                if (numberOrDate(cell)) return false;
            }
        }
        return true;
    }

    // Only the first three readings vote. A footer ends the vote.
    private static boolean supports(List<CSVRecord> rows, int start) {
        CSVRecord header = rows.get(start);
        int columns = width(header);
        int end = Math.min(rows.size(), start + 4);
        for (int i = start + 1; i < end; i++) {
            CSVRecord row = rows.get(i);
            if (width(row) != columns || filled(row) < 2) {
                end = i;
                break;
            }
        }
        for (int j = 0; j < columns; j++) {
            String label = header.get(j);
            if (blank(label) || numberOrDate(label)) continue;
            int votes = 0;
            for (int i = start + 1; i < end; i++) {
                String cell = rows.get(i).get(j).strip();
                if (cell.isEmpty() || cell.equals("NA")) continue;
                if (!numberOrDate(cell)) {
                    votes = 0;
                    break;
                }
                votes++;
            }
            if (votes >= 2) return true;
        }
        return false;
    }

    // Preserve the first-record choice for short files and trailing gaps.
    private static int primary(List<CSVRecord> rows) {
        if (rows.isEmpty()) return -1;
        CSVRecord first = rows.get(0);
        if (rows.size() == 1 && first.size() == 1) {
            String cell = first.get(0);
            if (cell.indexOf('\n') >= 0 || cell.indexOf('\r') >= 0) {
                return -1;
            }
        }
        int start = 0;
        while (start < rows.size() && filled(rows.get(start)) <= 1) {
            start++;
        }
        if (start == rows.size() || start == 0) return 0;
        if (start > 3 || !shorter(rows, start)) return -1;
        return supports(rows, start) ? start : -1;
    }

    private static boolean confirmed(List<CSVRecord> rows, int start) {
        if (!stable(rows, start)) return false;
        CSVRecord header = rows.get(start);
        for (CSVRecord row : rows.subList(start + 1, rows.size())) {
            if (row.size() != header.size()) return false;
        }
        List<String> names = header.toList();
        return (start == 0 || named(header))
                && names.stream().noneMatch(Main::blank)
                && names.stream().noneMatch(Main::numberOrDate)
                && names.stream().distinct().count() == header.size()
                && supports(rows, start);
    }

    // Commons CSV accepts whitespace after a closing quote and skips
    // empty records. The strict import example does neither. Inspect only
    // the sampled table, keeping newlines inside quoted cells intact.
    private static boolean strictSample(String text, char separator,
            int start) {
        int records = LAYOUT_SAMPLE;
        boolean first = true;
        boolean empty = true;
        for (int i = start; i < text.length() && records > 0; i++) {
            char c = text.charAt(i);
            if (c == '\r' || c == '\n') {
                if (empty) return false;
                if (c == '\r' && i + 1 < text.length()
                        && text.charAt(i + 1) == '\n') i++;
                records--;
                first = empty = true;
                continue;
            }
            if (first && c == '"') {
                i = closingQuote(text, i);
                if (i == text.length()) return false;
                if (i + 1 < text.length()) {
                    char next = text.charAt(i + 1);
                    if (next != separator && next != '\r' && next != '\n') {
                        return false;
                    }
                }
            }
            first = c == separator;
            empty = false;
        }
        return true;
    }

    /** Return where a quoted cell ends, or the end of the text. */
    private static int closingQuote(String text, int opening) {
        for (int i = opening + 1; i < text.length(); i++) {
            if (text.charAt(i) != '"') continue;
            if (i + 1 == text.length() || text.charAt(i + 1) != '"') return i;
            i++;
        }
        return text.length();
    }

    private static final Pattern YEAR = Pattern.compile(
            "(?:1[89]|20)[0-9]{2}");

    // Below the first row, a reading can look like a heading. It then has a
    // number, a sign for a missing value or one cell too many.
    private static boolean named(CSVRecord header) {
        return !blank(header.get(header.size() - 1))
                && header.toList().stream().allMatch(cell -> blank(cell)
                        || YEAR.matcher(cell.strip()).matches()
                        || word(cell) && !numberOrDate(cell));
    }

    private static boolean word(String cell) {
        return cell.codePoints().anyMatch(Character::isLetter);
    }

    private static CSVRecord run(List<CSVRecord> rows) {
        for (int i = 0; i < 5 && i + 2 < rows.size(); i++) {
            if (!stable(rows, i) || !shorter(rows, i)) continue;
            CSVRecord header = rows.get(i);
            if (i == 0 && header.toList().stream().allMatch(Main::word)) {
                return header;
            }
            // One heading can be blank or a year. The numbers below another
            // one then show where the table starts.
            if ((i == 0 || named(header)) && supports(rows, i)) return header;
        }
        return null;
    }

    private record Header(CSVRecord row, String separator, boolean certain) {}

    private static Header select(Header selected, Sample sample,
            int start, char separator) {
        CSVRecord row = sample.rows().get(start);
        if (width(row) < 2) return selected;
        if (selected != null) {
            return new Header(selected.row(), selected.separator(), false);
        }
        boolean certain = !sample.malformed()
                && confirmed(sample.rows(), start);
        return new Header(row, String.valueOf(separator), certain);
    }

    private static Header header(String body, String delimiters)
            throws Exception {
        CSVRecord single = null;
        boolean multiple = false;
        Header selected = null;
        boolean steady = false;
        Header best = null;
        int widest = 0;
        for (int i = 0; i < delimiters.length(); i++) {
            char separator = delimiters.charAt(i);
            Sample sample = sample(body, separator);
            List<CSVRecord> rows = sample.rows();
            List<CSVRecord> first = rows.subList(0,
                    Math.min(HEADER_SAMPLE, rows.size()));
            multiple |= first.stream().anyMatch(row -> width(row) > 1);
            int start = primary(first);
            if (start >= 0) {
                CSVRecord row = rows.get(start);
                if (!quotedTable(row.get(0))) single = row;
                if (selected == null) steady = stable(rows, start);
                selected = select(selected, sample, start, separator);
            }
            CSVRecord alternative = run(rows);
            if (alternative == null) continue;
            if (alternative.size() > widest) {
                widest = alternative.size();
                best = new Header(alternative, String.valueOf(separator),
                        false);
            } else if (alternative.size() == widest) {
                best = null;
            }
        }
        if (best != null && (!steady || widest > selected.row().size())) {
            return best;
        }
        if (selected != null) return selected;
        if (multiple || delimiters.length() == 1 || single == null) {
            return null;
        }
        return new Header(single, null, false);
    }

    private static int physicalLine(String text, int start) {
        int line = 1;
        for (int i = 0; i < start; i++) {
            char c = text.charAt(i);
            if (c == '\n' || (c == '\r' && text.charAt(i + 1) != '\n')) {
                line++;
            }
        }
        return line;
    }

    private static Map<String, Object> csvRead(Decoded decoded,
            Header header, int start, String digest) {
        int line = physicalLine(decoded.text(), start);
        boolean certain = header.certain() && line <= 64
                && strictSample(decoded.text(), header.separator().charAt(0),
                        start)
                && !decoded.encoding().equals("cp950")
                && !decoded.encoding().equals("utf-32")
                && decoded.text().indexOf('\0') < 0;
        Map<String, Object> facts = new LinkedHashMap<>();
        facts.put("input_sha256", digest);
        facts.put("encoding", decoded.encoding());
        facts.put("separator", header.separator());
        facts.put("header_line", line);
        facts.put("column_count", header.row().size());
        facts.put("certain", certain);
        return facts;
    }

    /** Whether one cell holds rows, because quotes surround the table. */
    private static boolean quotedTable(String cell) {
        return cell.strip().indexOf('\n') >= 0
                && cell.chars().anyMatch(c -> DELIMITERS.indexOf(c) >= 0);
    }

    private static void addColumns(CSVRecord header, List<String> columns) {
        int size = header.size();
        if (size > MAX_COLUMNS) throw new IllegalArgumentException();
        int total = 0;
        for (int i = 0; i < size; i++) {
            String value = header.get(i);
            total += value.length();
            if (value.length() > MAX_COLUMN_CHARS
                    || total > MAX_COLUMN_TOTAL_CHARS) {
                throw new IllegalArgumentException();
            }
            columns.add(value.replace('\0', ' '));
        }
    }

    /** Return all complete rows that the parsers have enough memory for. */
    private static String beginning(String text, String delimiters,
            boolean cut) {
        int separators = 0, end = 0;
        boolean first = true;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (first && c == '"') i = closingQuote(text, i);
            first = c == '\n' || c == '\r';
            if (first) {
                separators = 0;
                end = i + 1;
            } else if (delimiters.indexOf(c) >= 0) {
                first = true;
                if (++separators > MAX_SEPARATORS) {
                    throw new IllegalArgumentException();
                }
            }
        }
        if (!cut) return text;
        if (end == 0) throw new IllegalArgumentException();
        return text.substring(0, end);
    }

    private static ExtractData readCsv(byte[] bytes, String encoding,
            String policy, String name, String digest,
            List<String> columns, Map<String, Object> facts)
            throws Exception {
        byte[] marked = encoding.equals("utf-16") ? bytes : markUtf16(bytes);
        Decoded decoded = decode(marked, encoding, marked != bytes);
        boolean cut = decoded.cut();
        String text = beginning(decoded.text(), DELIMITERS, cut);
        CsvExtractor parser = new CsvExtractor();
        parser.setEncoding("UTF-8");
        parser.setAutoDetectDelimiter(true);
        parser.setMaxRecords(MAX_ROWS);
        parser.setMaxFields(MAX_FIELDS);
        if (policy.equals("first_record")) {
            String directive = directive(text);
            String delimiters = directive.isEmpty()
                    ? DELIMITERS : directive.substring(4, 5);
            Header header = header(text.substring(directive.length()),
                    delimiters);
            if (header != null) {
                addColumns(header.row(), columns);
                if (cut && header.separator() != null) {
                    // A quote after another separator doesn't open a cell.
                    text = beginning(decoded.text(), header.separator(), true);
                }
                int start = directive.length()
                        + Math.toIntExact(header.row().getCharacterPosition());
                // Commons CSV skips blank lines before a record.
                while (start < text.length()
                        && "\r\n".indexOf(text.charAt(start)) >= 0) {
                    start++;
                }
                facts.putAll(csvRead(decoded, header, start, digest));
                text = text.substring(start);
            }
        }
        parser.setHasHeader(!columns.isEmpty());
        parser.setExtractColumnMetadata(true);
        // Fess sees the same decoded text as the header reader.
        byte[] table = text.getBytes(StandardCharsets.UTF_8);
        ExtractData data = parser.getText(new ByteArrayInputStream(table),
                Map.of("resourceName", name));
        if (cut) data.putValue("truncated", "true");
        return data;
    }

    private static Map<String, Object> report(ExtractData data,
            List<String> columns, boolean csv, String mime, String digest) {
        Long rows = null;
        String[] count = data.getValues("row_count");
        if (csv && count != null && count.length == 1) {
            rows = Long.valueOf(count[0]);
        }
        String content = data.getContent() == null ? ""
                : data.getContent().replace('\0', ' ');
        boolean truncated = content.length() > MAX_TEXT;
        truncated |= csv && rows != null && rows >= MAX_ROWS;
        String[] truncation = data.getValues("truncated");
        truncated |= truncation != null
                && Arrays.asList(truncation).contains("true");
        String text = boundedText(content);
        boolean usable = !blank(text)
                || columns.stream().anyMatch(value -> !blank(value));
        if (!usable) columns.clear();
        Map<String, Object> result = empty(
                usable ? "ok" : "empty_text", mime, digest);
        result.put("columns", columns);
        result.put("text", text);
        result.put("text_truncated", truncated);
        result.put("rows_observed", rows);
        result.put("may_require_ocr", !csv && !usable);
        return result;
    }

    private static Map<String, Object> extract(String format, Path input,
            String encoding, String headerPolicy) {
        String mime = "", digest = "";
        PageTextExtractor pdf = null;
        try {
            if (!Files.isRegularFile(input) || Files.size(input) < 1
                    || Files.size(input) > MAX_INPUT) {
                return empty("parse_error", mime, digest);
            }
            byte[] bytes = Files.readAllBytes(input);
            if (bytes.length < 1 || bytes.length > MAX_INPUT) {
                return empty("parse_error", mime, digest);
            }
            digest = HexFormat.of().formatHex(
                    MessageDigest.getInstance("SHA-256").digest(bytes));
            String name = input.getFileName().toString();
            String detected = new Tika().detect(
                    new ByteArrayInputStream(bytes), name);
            mime = MediaType.parse(detected).getBaseType().toString();
            boolean csv = format.equals("CSV");
            if (!(csv ? mime.equals("text/csv") || mime.equals("text/plain")
                    : mime.equals("application/pdf"))) {
                return empty("unsupported_format", mime, digest);
            }
            ExtractData data;
            List<String> columns = new ArrayList<>();
            Map<String, Object> facts = new LinkedHashMap<>();
            if (csv) {
                data = readCsv(bytes, encoding, headerPolicy, name,
                        digest, columns, facts);
            } else {
                pdf = new PageTextExtractor();
                pdf.setMaxContentLength(MAX_INPUT);
                pdf.setMaxTextLength(MAX_TEXT);
                pdf.setCancelGracePeriodMs(1_000L);
                try (InputStream stream = new ByteArrayInputStream(bytes)) {
                    data = pdf.getText(stream,
                            Map.of("resourceName", name));
                }
            }
            Map<String, Object> result = report(
                    data, columns, csv, mime, digest);
            if (pdf != null) pdf.coverage(result);
            if (!facts.isEmpty()) {
                Long rows = (Long) result.get("rows_observed");
                if (rows == null || rows < 2) facts.put("certain", false);
                result.put("csv_read", facts);
            }
            return result;
        } catch (Exception error) {
            Map<String, Object> result = empty("parse_error", mime, digest);
            // Fess can wrap the PDFBox failure. Never send exception text.
            Throwable cause = error;
            for (int i = 0; cause != null && i < 16; i++) {
                if (cause instanceof InvalidPasswordException
                        && mime.equals("application/pdf")) {
                    result.put("password_required", true);
                    return result;
                }
                cause = cause.getCause();
            }
            if (pdf != null && pdf.late()) {
                // Nothing is known about the text of this file yet.
                result = empty("empty_text", mime, digest);
                result.put("text_truncated", true);
                result.put("may_require_ocr", true);
            }
            return result;
        }
    }

    public static void main(String[] arguments) {
        Map<String, Object> result = empty("parse_error", "", "");
        if (arguments.length == 4 && (arguments[0].equals("CSV")
                || arguments[0].equals("PDF"))) {
            result = extract(arguments[0], Path.of(arguments[1]),
                    arguments[2], arguments[3]);
        }
        System.out.println(new GsonBuilder().serializeNulls().create()
                .toJson(result));
    }
}

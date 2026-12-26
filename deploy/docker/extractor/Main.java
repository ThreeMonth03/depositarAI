package org.depositarai.extractor;

import com.google.gson.GsonBuilder;
import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.io.StringReader;
import java.io.UncheckedIOException;
import java.io.Writer;
import java.nio.ByteBuffer;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.apache.commons.csv.CSVFormat;
import org.apache.commons.csv.CSVParser;
import org.apache.commons.csv.CSVRecord;
import org.apache.commons.io.ByteOrderMark;
import org.apache.commons.io.input.BOMInputStream;
import org.apache.pdfbox.Loader;
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.PDPage;
import org.apache.pdfbox.text.PDFTextStripper;
import org.apache.tika.Tika;
import org.apache.tika.mime.MediaType;
import org.codelibs.fess.crawler.entity.ExtractData;
import org.codelibs.fess.crawler.extractor.impl.CsvExtractor;
import org.codelibs.fess.crawler.extractor.impl.PdfExtractor;

/** Extract one local resource with the shipped Fess parsers. */
public final class Main {
    private static final String DELIMITERS = ",;\t";
    private static final int MAX_TEXT = 65_536;
    private static final int MAX_COLUMNS = 256;
    private static final int MAX_COLUMN_CHARS = 512;
    private static final int MAX_COLUMN_TOTAL_CHARS = 8_192;
    private static final long MAX_INPUT = 16L * 1024 * 1024;
    private static final long MAX_ROWS = 10_000;
    private static final long MAX_FIELDS = 100_000;

    /** Attachments are separate resources. */
    private static final class PageTextExtractor extends PdfExtractor {
        @Override
        protected void extractEmbeddedDocuments(
                PDDocument document, Writer writer) { }

        @Override
        protected void extractAnnotations(
                PDDocument document, Writer writer) { }
    }

    /** Count pages independently of the flattened, bounded Fess excerpt. */
    private static final class PageCoverage extends PDFTextStripper {
        private int pagesWithText;
        private boolean hasText;

        PageCoverage() throws java.io.IOException { }

        @Override
        protected void startPage(PDPage page) {
            hasText = false;
        }

        @Override
        protected void writeString(String text) {
            if (!hasText && !text.replace('\0', ' ').isBlank()) {
                pagesWithText++;
                hasText = true;
            }
        }
    }

    private static void pageCoverage(byte[] bytes, Map<String, Object> result)
            throws java.io.IOException {
        try (PDDocument document = Loader.loadPDF(bytes)) {
            int pages = document.getNumberOfPages();
            boolean usable = result.get("status").equals("ok");
            int withText = usable ? 1 : 0;
            if (usable && pages > 1) {
                PageCoverage counter = new PageCoverage();
                counter.writeText(document, Writer.nullWriter());
                withText = counter.pagesWithText;
            }
            result.put("page_count", pages);
            result.put("pages_with_text", withText);
            result.put("may_require_ocr", !usable || withText < pages);
        }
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
        if (bytes.length < 16 || bytes.length % 2 != 0) return bytes;
        if (bytes[0] == (byte) 0xff || bytes[0] == (byte) 0xfe
                || bytes[0] == (byte) 0xef) return bytes;
        int zero = -1, commas = 0, width = 0, rows = 0;
        for (int i = 0; i < Math.min(bytes.length, 512); i += 2) {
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

    private static String decode(byte[] bytes, String encoding)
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
            return Charset.forName(charset).newDecoder().decode(body)
                    .toString();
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

    private static List<CSVRecord> sample(String body, char delimiter)
            throws Exception {
        CSVFormat format = CSVFormat.DEFAULT.builder()
                .setDelimiter(delimiter).get();
        List<CSVRecord> records = new ArrayList<>();
        try (CSVParser parser = format.parse(new StringReader(body))) {
            // Three notes, the header, and two records to confirm its width.
            for (CSVRecord record : parser) {
                records.add(record);
                if (records.size() == 6) break;
            }
        } catch (UncheckedIOException malformed) {
            // A quote can be valid with a different delimiter.
            return List.of();
        }
        return records;
    }

    private static int width(CSVRecord row) {
        int size = row.size();
        while (size > 0 && row.get(size - 1).isBlank()) size--;
        return size;
    }

    private static int filled(CSVRecord row) {
        int count = 0;
        for (String cell : row) {
            if (!cell.isBlank()) count++;
        }
        return count;
    }

    private static boolean numberOrDate(String value) {
        String cell = value.strip();
        try {
            new java.math.BigDecimal(cell);
            return true;
        } catch (NumberFormatException ignored) {
            try {
                java.time.LocalDate.parse(cell.replace('/', '-'));
                return true;
            } catch (java.time.format.DateTimeParseException invalid) {
                return false;
            }
        }
    }

    private static CSVRecord candidate(List<CSVRecord> records) {
        if (records.isEmpty()) return null;
        int index = 0;
        while (index < records.size() && filled(records.get(index)) == 1) {
            index++;
        }
        if (index == records.size() || index == 0) return records.get(0);
        if (index > 3 || records.size() < index + 3) return null;
        CSVRecord header = records.get(index);
        int columns = width(header);
        if (filled(header) < 2) return null;
        List<CSVRecord> data = records.subList(index + 1, records.size());
        for (CSVRecord row : data) {
            if (width(row) != columns || filled(row) < 2) return null;
        }
        for (int column = 0; column < columns; column++) {
            if (header.get(column).isBlank()
                    || numberOrDate(header.get(column))) continue;
            int at = column;
            if (data.stream().allMatch(row -> numberOrDate(row.get(at)))) {
                return header;
            }
        }
        return null;
    }

    private static CSVRecord header(String body, String delimiters)
            throws Exception {
        CSVRecord single = null;
        boolean multiple = false;
        for (int i = 0; i < delimiters.length(); i++) {
            List<CSVRecord> records = sample(body, delimiters.charAt(i));
            CSVRecord candidate = candidate(records);
            if (candidate != null && width(candidate) > 1) {
                return candidate;
            }
            // A ragged table must not become a one-column file under
            // another delimiter.
            multiple |= records.stream().anyMatch(row -> width(row) > 1);
            if (candidate != null) single = candidate;
        }
        return multiple ? null : single;
    }

    private static void addColumns(CSVRecord header, List<String> columns) {
        int size = width(header);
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

    private static ExtractData readCsv(byte[] bytes, String encoding,
            String policy, String name, List<String> columns)
            throws Exception {
        if (!encoding.equals("utf-16")) {
            byte[] marked = markUtf16(bytes);
            if (marked != bytes) encoding = "utf-16";
            bytes = marked;
        }
        String text = decode(bytes, encoding);
        CsvExtractor parser = new CsvExtractor();
        parser.setEncoding(encoding.equals("utf-8-sig") ? "UTF-8" : encoding);
        parser.setAutoDetectDelimiter(true);
        parser.setMaxRecords(MAX_ROWS);
        parser.setMaxFields(MAX_FIELDS);
        if (policy.equals("first_record")) {
            String directive = directive(text);
            String delimiters = directive.isEmpty()
                    ? DELIMITERS : directive.substring(4, 5);
            CSVRecord header = header(text.substring(directive.length()),
                    delimiters);
            if (header != null) {
                addColumns(header, columns);
                int start = directive.length()
                        + Math.toIntExact(header.getCharacterPosition());
                if (start > 0) {
                    // Give Fess the same table, starting at a record boundary.
                    bytes = text.substring(start)
                            .getBytes(StandardCharsets.UTF_8);
                    parser.setEncoding("UTF-8");
                }
            }
        }
        parser.setHasHeader(!columns.isEmpty());
        parser.setExtractColumnMetadata(true);
        return parser.getText(new ByteArrayInputStream(bytes),
                Map.of("resourceName", name));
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
        boolean usable = !text.isBlank()
                || columns.stream().anyMatch(value -> !value.isBlank());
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
            if (csv) {
                data = readCsv(bytes, encoding, headerPolicy, name, columns);
            } else {
                PdfExtractor parser = new PageTextExtractor();
                parser.setMaxContentLength(MAX_INPUT);
                parser.setMaxTextLength(MAX_TEXT);
                parser.setTimeout(20_000L);
                parser.setCancelGracePeriodMs(1_000L);
                try (InputStream stream = new ByteArrayInputStream(bytes)) {
                    data = parser.getText(stream,
                            Map.of("resourceName", name));
                }
            }
            Map<String, Object> result = report(
                    data, columns, csv, mime, digest);
            if (!csv) pageCoverage(bytes, result);
            return result;
        } catch (Exception error) {
            return empty("parse_error", mime, digest);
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

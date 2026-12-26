package org.depositarai.extractor;

import com.google.gson.GsonBuilder;
import java.io.ByteArrayInputStream;
import java.io.IOException;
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
import org.apache.pdfbox.pdmodel.PDDocument;
import org.apache.pdfbox.pdmodel.encryption.InvalidPasswordException;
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
        private int pages;
        private int withText;
        private boolean complete;

        @Override
        protected PDFTextStripper createStripper() throws IOException {
            return new PDFTextStripper() {
                private boolean hasText;

                @Override
                public void writeText(PDDocument document, Writer writer)
                        throws IOException {
                    // PDFBox skips pages without a content stream.
                    pages = document.getNumberOfPages();
                    super.writeText(document, writer);
                    complete = true;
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
                    if (!hasText) hasText = !blank(text.replace('\0', ' '));
                }
            };
        }

        void coverage(Map<String, Object> result) {
            if (!complete
                    || Boolean.TRUE.equals(result.get("text_truncated"))) {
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

    private record Decoded(String text, String encoding) {}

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
            String text = Charset.forName(charset).newDecoder()
                    .decode(body).toString();
            String original = switch (charset) {
                case "UTF-8", "utf-8" -> marked ? "utf-8-sig" : "utf-8";
                case "UTF-16LE" -> syntheticMark ? "utf-16-le" : "utf-16";
                case "UTF-16BE" -> syntheticMark ? "utf-16-be" : "utf-16";
                case "UTF-32LE", "UTF-32BE" -> "utf-32";
                case "utf-16" -> "utf-16-be";
                default -> encoding;
            };
            return new Decoded(text, original);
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

    // Three notes, the header and two records to identify it.
    private static final int HEADER_SAMPLE = 6;

    private record Sample(List<CSVRecord> rows, boolean malformed) {}

    private static Sample sample(String body, char delimiter)
            throws Exception {
        CSVFormat format = CSVFormat.DEFAULT.builder()
                .setDelimiter(delimiter).get();
        List<CSVRecord> records = new ArrayList<>();
        try (CSVParser parser = format.parse(new StringReader(body))) {
            // Up to three more records can rule out a certain layout.
            for (CSVRecord record : parser) {
                records.add(record);
                if (records.size() == 9) break;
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
        // A lone quoted block of lines is no evidence of a header.
        if (records.size() == 1 && records.get(0).size() == 1) {
            String first = records.get(0).get(0);
            if (first.indexOf('\n') >= 0 || first.indexOf('\r') >= 0) {
                return null;
            }
        }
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
            if (blank(header.get(column))
                    || numberOrDate(header.get(column))) continue;
            int at = column;
            if (data.stream().allMatch(row -> numberOrDate(row.get(at)))) {
                return header;
            }
        }
        return null;
    }

    private record Header(CSVRecord row, String separator, boolean certain) {}

    private static boolean confirmed(List<CSVRecord> records,
            CSVRecord header) {
        int start = records.indexOf(header) + 1;
        if (records.size() < start + 2) return false;
        boolean data = false;
        for (CSVRecord row : records.subList(start, records.size())) {
            if (row.size() != header.size()) return false;
            data |= row.toList().stream().anyMatch(Main::numberOrDate);
        }
        List<String> names = header.toList();
        return data && names.stream().noneMatch(Main::blank)
                && names.stream().noneMatch(Main::numberOrDate)
                && names.stream().distinct().count() == header.size();
    }

    private static Header header(String body, String delimiters)
            throws Exception {
        CSVRecord single = null;
        boolean multiple = false;
        Header selected = null;
        for (int i = 0; i < delimiters.length(); i++) {
            char separator = delimiters.charAt(i);
            Sample sample = sample(body, separator);
            List<CSVRecord> rows = sample.rows();
            List<CSVRecord> records = rows.subList(0,
                    Math.min(HEADER_SAMPLE, rows.size()));
            CSVRecord candidate = candidate(records);
            if (candidate != null && width(candidate) > 1) {
                // Keep the reader's first choice but flag competing layouts.
                selected = selected == null
                        ? new Header(candidate, String.valueOf(separator),
                                !sample.malformed()
                                        && confirmed(rows, candidate))
                        : new Header(selected.row(), selected.separator(),
                                false);
            }
            // A ragged table must not become a one-column file under
            // another delimiter.
            multiple |= records.stream().anyMatch(row -> width(row) > 1);
            if (candidate != null && !quotedTable(candidate.get(0))) {
                single = candidate;
            }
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

    private static ExtractData readCsv(byte[] bytes, String encoding,
            String policy, String name, String digest,
            List<String> columns, Map<String, Object> facts)
            throws Exception {
        byte[] marked = encoding.equals("utf-16") ? bytes : markUtf16(bytes);
        Decoded decoded = decode(marked, encoding, marked != bytes);
        String text = decoded.text();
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
        return parser.getText(new ByteArrayInputStream(table),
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
            PageTextExtractor pdf = null;
            List<String> columns = new ArrayList<>();
            Map<String, Object> facts = new LinkedHashMap<>();
            if (csv) {
                data = readCsv(bytes, encoding, headerPolicy, name,
                        digest, columns, facts);
            } else {
                pdf = new PageTextExtractor();
                pdf.setMaxContentLength(MAX_INPUT);
                pdf.setMaxTextLength(MAX_TEXT);
                pdf.setTimeout(20_000L);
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
                    break;
                }
                cause = cause.getCause();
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

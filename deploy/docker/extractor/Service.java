package org.depositarai.extractor;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * Read files for the nightly refresh, one at a time.
 *
 * <p>POST a file to /read/PDF/utf-8/absent to get the report of Main. Main runs in a new process
 * for each file, so a file that breaks it doesn't stop the next one. The Service must be the only
 * program in its container: if a file leaves a process behind, the container ends.
 */
public final class Service {
    private static final int PORT = 8002;
    private static final long MAX_INPUT = 64L * 1024 * 1024;
    private static final int MAX_REPORT = 512 * 1024;
    private static final long MAX_SECONDS = 25;
    private static final byte[] NOTHING = {'{', '}'};
    // The allowed paths and their words for Main, so no text of a request gets into a command.
    private static final Map<String, List<String>> READS = Stream.of("CSV", "PDF")
            .flatMap(format -> Stream.of("utf-8", "utf-8-sig", "utf-16", "cp950")
                    .flatMap(encoding -> Stream.of("first_record", "absent")
                            .map(header -> List.of(format, encoding, header))))
            .collect(Collectors.toMap(words -> "/read/" + String.join("/", words), words -> words));

    private static void answer(HttpExchange exchange, int status, byte[] body) throws IOException {
        try (exchange) {
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, body.length);
            exchange.getResponseBody().write(body);
        }
    }

    private static void read(HttpExchange exchange) throws IOException {
        List<String> words = READS.get(exchange.getRequestURI().getPath());
        String length = exchange.getRequestHeaders().getFirst("Content-Length");
        long size = length == null ? 0 : Long.parseLong(length);
        if (!exchange.getRequestMethod().equals("POST") || words == null || size < 1) {
            answer(exchange, 400, NOTHING);
        } else if (size > MAX_INPUT) {
            answer(exchange, 413, NOTHING);
        } else {
            read(exchange, words);
        }
    }

    private static synchronized void read(HttpExchange exchange, List<String> words)
            throws IOException {
        Path folder = Path.of(System.getProperty("java.io.tmpdir"), "current-file");
        // A container that ended while it read a file has left this folder.
        delete(folder);
        Files.createDirectory(folder,
                PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rwx------")));
        Path input = folder.resolve("resource." + words.get(0).toLowerCase());
        Path output = folder.resolve("report.json");
        byte[] report = NOTHING;
        int status = 400;
        try {
            // This fails if fewer bytes come than Content-Length says.
            Files.copy(exchange.getRequestBody(), input);
            status = 500;
            // With two copies of the largest PDF in /tmp and both Java programs, a full
            // heap still leaves a fifth of the 2 GiB of the container.
            Process parser = new ProcessBuilder(
                    Path.of(System.getProperty("java.home"), "bin", "java").toString(), "-Xmx1300m",
                    "-Djava.io.tmpdir=" + folder, "-Duser.home=" + folder,
                    "-Dlog4j2.configurationFile=/opt/depositarai-extractor/log4j2.xml",
                    "-cp", System.getProperty("java.class.path"), Main.class.getName(),
                    words.get(0), input.toString(), words.get(1), words.get(2))
                    .redirectOutput(output.toFile())
                    .redirectError(ProcessBuilder.Redirect.DISCARD)
                    .start();
            try {
                if (!parser.waitFor(MAX_SECONDS, TimeUnit.SECONDS)) {
                    status = 504;
                } else if (parser.exitValue() == 0 && Files.size(output) <= MAX_REPORT) {
                    report = Files.readAllBytes(output);
                    status = 200;
                }
            } finally {
                parser.destroyForcibly().waitFor();
            }
        } catch (IOException error) {
            System.err.println(status + " " + error);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        } finally {
            endIfNotAlone();
            delete(folder);
        }
        answer(exchange, status, report);
    }

    /**
     * End the container if a process of the last file is still there. It could change the reports
     * of the next files.
     *
     * <p>The request gets no answer. With one, the next request could still reach this container.
     */
    private static void endIfNotAlone() {
        long self = ProcessHandle.current().pid();
        if (ProcessHandle.allProcesses().anyMatch(process -> process.pid() != self)) {
            System.err.println("The last file has left a process behind.");
            Runtime.getRuntime().halt(1);
        }
    }

    private static void delete(Path folder) throws IOException {
        if (Files.notExists(folder, LinkOption.NOFOLLOW_LINKS)) return;
        List<Path> paths;
        try (Stream<Path> found = Files.walk(folder)) {
            paths = found.sorted(Comparator.reverseOrder()).toList();
        }
        for (Path path : paths) Files.delete(path);
    }

    public static void main(String[] arguments) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress(PORT), 0);
        server.createContext("/healthz", exchange -> answer(exchange, 200, NOTHING));
        server.createContext("/read/", exchange -> {
            try (exchange) {
                read(exchange);
            }
        });
        // A probe gets its answer while a file is read.
        server.setExecutor(Executors.newFixedThreadPool(4));
        server.start();
    }
}

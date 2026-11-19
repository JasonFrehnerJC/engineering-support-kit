package com.engineeringsupportkit.sessionmonitor;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.intellij.openapi.project.Project;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;
import java.util.stream.Stream;

final class SessionMonitorClient {
    private static final Duration REQUEST_TIMEOUT = Duration.ofSeconds(2);
    private static final String SERVICE_NAME = "engineering-session-monitor";

    private final Project project;
    private final Path stateRoot;
    private final HttpClient httpClient = HttpClient.newBuilder()
        .connectTimeout(REQUEST_TIMEOUT)
        .build();

    SessionMonitorClient(Project project) {
        this(project, configuredStateRoot());
    }

    SessionMonitorClient(Project project, Path stateRoot) {
        this.project = project;
        this.stateRoot = stateRoot;
    }

    SessionMonitorSnapshot fetchSnapshot() {
        try {
            ServerEndpoint endpoint = discoverEndpoint()
                .orElseThrow(() -> new IOException("monitor is not running"));
            return parseSnapshot(getJson(endpoint.uri("/api/state")), endpoint.port());
        } catch (Exception exception) {
            return SessionMonitorSnapshot.disconnected(exception.getMessage() == null ? "unavailable" : exception.getMessage());
        }
    }

    void listen(Consumer<SessionMonitorSnapshot> consumer) throws IOException, InterruptedException {
        ServerEndpoint endpoint = discoverEndpoint()
            .orElseThrow(() -> new IOException("monitor is not running"));
        HttpRequest request = HttpRequest.newBuilder(endpoint.uri("/api/events"))
            .timeout(Duration.ofMinutes(30))
            .header("Accept", "text/event-stream")
            .GET()
            .build();
        HttpResponse<Stream<String>> response = httpClient.send(request, HttpResponse.BodyHandlers.ofLines());
        if (response.statusCode() / 100 != 2) {
            throw new IOException("event stream returned HTTP " + response.statusCode());
        }
        try (Stream<String> lines = response.body()) {
            for (var iterator = lines.iterator(); iterator.hasNext() && !Thread.currentThread().isInterrupted();) {
                String line = iterator.next();
                if (line.startsWith("data: ")) {
                    consumer.accept(parseSnapshot(JsonParser.parseString(line.substring(6)).getAsJsonObject(), endpoint.port()));
                }
            }
        }
    }

    Optional<URI> dashboardUri() {
        try {
            return discoverEndpoint().map(endpoint -> endpoint.uri("/"));
        } catch (Exception ignored) {
            return Optional.empty();
        }
    }

    void recordDecision(String value, String reason) throws IOException, InterruptedException {
        ServerEndpoint endpoint = discoverEndpoint()
            .orElseThrow(() -> new IOException("monitor is not running"));
        String body = value.equals("clear")
            ? "{\"value\":\"clear\"}"
            : "{\"value\":\"" + value + "\",\"reason\":\"" + reason + "\"}";
        HttpRequest request = HttpRequest.newBuilder(endpoint.uri("/api/decision"))
            .timeout(REQUEST_TIMEOUT)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8))
            .build();
        HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() / 100 != 2) {
            throw new IOException("decision request failed with HTTP " + response.statusCode());
        }
    }

    void startMonitor() throws IOException, InterruptedException {
        List<String> command = monitorCommand();
        Process process = new ProcessBuilder(command)
            .redirectErrorStream(true)
            .redirectOutput(ProcessBuilder.Redirect.DISCARD)
            .start();
        if (!process.waitFor(8, TimeUnit.SECONDS)) {
            process.destroy();
            throw new IOException("monitor start command timed out");
        }
        if (process.exitValue() != 0) {
            throw new IOException("monitor start command exited " + process.exitValue());
        }
    }

    private static final List<String> PROJECT_SCRIPT_PATHS = List.of(
        "Assets/JF/Tools~/ai/session_monitor.sh",
        "Assets/JF/Tools/ai/session_monitor.sh");

    private List<String> monitorCommand() throws IOException {
        String configured = System.getenv("SESSION_MONITOR_COMMAND");
        if (configured != null && !configured.isBlank()) {
            return List.of(configured, "start", "--no-open");
        }
        Path installed = Path.of("/opt/homebrew/bin/codex-monitor");
        if (Files.isExecutable(installed)) {
            return List.of(installed.toString(), "start", "--no-open");
        }
        String basePath = project == null ? null : project.getBasePath();
        if (basePath != null) {
            // Tools~ is hidden from Unity; Tools is the layout before that rename.
            for (String relative : PROJECT_SCRIPT_PATHS) {
                Path projectScript = Path.of(basePath, relative);
                if (Files.isRegularFile(projectScript)) {
                    return List.of("bash", projectScript.toString(), "start", "--no-open");
                }
            }
        }
        throw new IOException("set SESSION_MONITOR_COMMAND or install codex-monitor");
    }

    private Optional<ServerEndpoint> discoverEndpoint() throws IOException, InterruptedException {
        for (Path statePath : stateFiles()) {
            try {
                JsonObject saved = JsonParser.parseString(Files.readString(statePath)).getAsJsonObject();
                int port = integer(saved, "port", 0);
                String expectedToken = string(saved, "instance_token", "");
                if (port <= 0 || expectedToken.isBlank()) {
                    continue;
                }
                ServerEndpoint endpoint = new ServerEndpoint(port);
                JsonObject health = getJson(endpoint.uri("/api/health"));
                if (SERVICE_NAME.equals(string(health, "service", ""))
                    && expectedToken.equals(string(health, "instance_token", ""))) {
                    return Optional.of(endpoint);
                }
            } catch (Exception ignored) {
                // Try the next state file. Stale monitor files are expected.
            }
        }
        return Optional.empty();
    }

    private List<Path> stateFiles() throws IOException {
        if (!Files.isDirectory(stateRoot)) {
            return List.of();
        }
        List<Path> paths = new ArrayList<>();
        try (var stream = Files.list(stateRoot)) {
            stream.filter(path -> path.getFileName().toString().matches("server(?:-[A-Za-z0-9_-]+)?\\.json"))
                .sorted(Comparator.comparingLong(SessionMonitorClient::lastModified).reversed())
                .forEach(paths::add);
        }
        return paths;
    }

    private static Path configuredStateRoot() {
        String configuredRoot = System.getenv("SESSION_MONITOR_STATE_ROOT");
        return configuredRoot == null || configuredRoot.isBlank()
            ? Path.of(System.getProperty("user.home"), ".codex", "session-monitor")
            : Path.of(configuredRoot);
    }

    private static SessionMonitorSnapshot parseSnapshot(JsonObject state, int port) throws IOException {
        JsonObject session = object(state, "session");
        JsonObject phase = object(state, "phase");
        JsonObject warning = object(state, "warning");
        JsonObject tokens = object(object(state, "tokens"), "context");
        JsonObject decision = objectOrEmpty(state, "decision");
        return new SessionMonitorSnapshot(
            true,
            integer(session, "completed_turns", 0),
            nullableDouble(tokens, "used_ratio"),
            string(phase, "current", "Unknown"),
            string(warning, "severity", "unknown"),
            nullableString(decision, "value"),
            nullableString(decision, "reason"),
            port,
            "connected"
        );
    }

    private JsonObject getJson(URI uri) throws IOException, InterruptedException {
        HttpRequest request = HttpRequest.newBuilder(uri).timeout(REQUEST_TIMEOUT).GET().build();
        HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() / 100 != 2) {
            throw new IOException("monitor returned HTTP " + response.statusCode());
        }
        return JsonParser.parseString(response.body()).getAsJsonObject();
    }

    private static JsonObject object(JsonObject parent, String name) throws IOException {
        if (!parent.has(name) || !parent.get(name).isJsonObject()) {
            throw new IOException("monitor response is missing " + name);
        }
        return parent.getAsJsonObject(name);
    }

    private static JsonObject objectOrEmpty(JsonObject parent, String name) {
        return parent.has(name) && parent.get(name).isJsonObject()
            ? parent.getAsJsonObject(name)
            : new JsonObject();
    }

    private static String string(JsonObject object, String name, String fallback) {
        String value = nullableString(object, name);
        return value == null ? fallback : value;
    }

    private static String nullableString(JsonObject object, String name) {
        return object.has(name) && !object.get(name).isJsonNull() ? object.get(name).getAsString() : null;
    }

    private static int integer(JsonObject object, String name, int fallback) {
        return object.has(name) && !object.get(name).isJsonNull() ? object.get(name).getAsInt() : fallback;
    }

    private static Double nullableDouble(JsonObject object, String name) {
        return object.has(name) && !object.get(name).isJsonNull() ? object.get(name).getAsDouble() : null;
    }

    private static long lastModified(Path path) {
        try {
            return Files.getLastModifiedTime(path).toMillis();
        } catch (IOException ignored) {
            return 0;
        }
    }

    private record ServerEndpoint(int port) {
        URI uri(String path) {
            return URI.create("http://127.0.0.1:" + port + path);
        }
    }
}

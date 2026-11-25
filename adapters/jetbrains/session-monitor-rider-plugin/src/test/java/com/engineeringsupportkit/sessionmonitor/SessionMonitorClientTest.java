package com.engineeringsupportkit.sessionmonitor;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

import com.google.gson.JsonParser;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

final class SessionMonitorClientTest {
    private static final String TOKEN = "test-instance-token";
    private static final String SNAPSHOT = """
        {
          "contract_version": 4,
          "session": {"completed_turns": 12},
          "phase": {"current": "Implementation"},
          "warning": {"severity": "advisory"},
          "tokens": {"context": {"used_ratio": 0.625}},
          "decision": {"value": "continue", "reason": "same_acceptance"}
        }
        """;

    @TempDir
    Path stateRoot;

    private HttpServer server;
    private final AtomicReference<String> decisionBody = new AtomicReference<>();

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/api/health", exchange -> respond(exchange, 200,
            "{\"service\":\"engineering-session-monitor\",\"instance_token\":\"" + TOKEN + "\"}"));
        server.createContext("/api/state", exchange -> respond(exchange, 200, SNAPSHOT));
        server.createContext("/api/events", exchange -> respond(exchange, 200,
            "event: state\ndata: " + SNAPSHOT.replace("\n", "") + "\n\n",
            "text/event-stream"));
        server.createContext("/api/decision", exchange -> {
            decisionBody.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            respond(exchange, 200, SNAPSHOT);
        });
        server.start();
        writeState(TOKEN);
    }

    @AfterEach
    void stopServer() {
        server.stop(0);
    }

    @Test
    void verifiesServerAndReadsOnlySanitizedSnapshotFields() {
        SessionMonitorSnapshot snapshot = new SessionMonitorClient(null, stateRoot).fetchSnapshot();

        assertTrue(snapshot.connected());
        assertEquals(12, snapshot.completedTurns());
        assertEquals(0.625, snapshot.contextRatio());
        assertEquals("Implementation", snapshot.phase());
        assertEquals("advisory", snapshot.warning());
        assertEquals("continue", snapshot.decision());
        assertEquals("same_acceptance", snapshot.decisionReason());
    }

    @Test
    void consumesServerSentEventSnapshot() throws Exception {
        AtomicReference<SessionMonitorSnapshot> received = new AtomicReference<>();

        new SessionMonitorClient(null, stateRoot).listen(received::set);

        assertEquals(12, received.get().completedTurns());
    }

    @Test
    void postsBoundedDecisionAndClearRequests() throws Exception {
        SessionMonitorClient client = new SessionMonitorClient(null, stateRoot);

        client.recordDecision("split", "new_deliverable");
        assertEquals("{\"value\":\"split\",\"reason\":\"new_deliverable\"}", decisionBody.get());

        client.recordDecision("clear", "");
        assertEquals("{\"value\":\"clear\"}", decisionBody.get());
    }

    @Test
    void rejectsStateFileWhenHealthTokenDoesNotMatch() throws IOException {
        writeState("wrong-token");

        SessionMonitorSnapshot snapshot = new SessionMonitorClient(null, stateRoot).fetchSnapshot();

        assertFalse(snapshot.connected());
    }

    @Test
    void picksFirstExistingMonitorScriptFromProjectSettings(@TempDir Path projectRoot) throws IOException {
        Path script = projectRoot.resolve("tools/session_monitor.sh");
        Files.createDirectories(script.getParent());
        Files.writeString(script, "#!/bin/sh\n");
        var config = JsonParser.parseString(
            "{\"monitor_scripts\":[\"missing/monitor.sh\",\"tools/session_monitor.sh\"]}").getAsJsonObject();

        assertEquals(
            List.of("bash", script.toString(), "start", "--no-open"),
            SessionMonitorClient.monitorCommand(projectRoot, config).orElseThrow());
        assertTrue(SessionMonitorClient.monitorCommand(projectRoot, new com.google.gson.JsonObject()).isEmpty());
    }

    @Test
    void discoversServerInAnyConfiguredStateRoot(@TempDir Path emptyRoot) {
        SessionMonitorSnapshot snapshot =
            new SessionMonitorClient(null, List.of(emptyRoot, stateRoot)).fetchSnapshot();

        assertTrue(snapshot.connected());
    }

    @Test
    void readsProjectStateRootAndToleratesBadSettings(@TempDir Path projectRoot) throws IOException {
        Files.createDirectories(projectRoot.resolve(".engineering-support-kit"));
        Path configDirectory = projectRoot.resolve(".engineering-support-kit");
        Files.writeString(projectRoot.resolve(SessionMonitorClient.PROJECT_CONFIG), "{\"state_root\":\"/tmp/monitor-state\"}");
        var roots = SessionMonitorClient.configuredStateRoots(
            SessionMonitorClient.readProjectConfig(projectRoot), configDirectory);
        if (System.getenv("SESSION_MONITOR_STATE_ROOT") == null) {
            assertEquals(Path.of("/tmp/monitor-state"), roots.get(0));
        }

        // A relative state_root resolves against the settings file's folder, as the monitor does.
        Files.writeString(projectRoot.resolve(SessionMonitorClient.PROJECT_CONFIG), "{\"state_root\":\"../.monitor-state\"}");
        roots = SessionMonitorClient.configuredStateRoots(
            SessionMonitorClient.readProjectConfig(projectRoot), configDirectory);
        if (System.getenv("SESSION_MONITOR_STATE_ROOT") == null) {
            assertEquals(projectRoot.resolve(".monitor-state"), roots.get(0));
        }

        Files.writeString(projectRoot.resolve(SessionMonitorClient.PROJECT_CONFIG), "{\"state_root\":{}}");
        SessionMonitorClient.configuredStateRoots(SessionMonitorClient.readProjectConfig(projectRoot), configDirectory);
    }

    private void writeState(String token) throws IOException {
        Files.writeString(
            stateRoot.resolve("server-codex.json"),
            "{\"port\":" + server.getAddress().getPort() + ",\"instance_token\":\"" + token + "\"}"
        );
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        respond(exchange, status, body, "application/json");
    }

    private static void respond(HttpExchange exchange, int status, String body, String contentType) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", contentType);
        exchange.sendResponseHeaders(status, bytes.length);
        exchange.getResponseBody().write(bytes);
        exchange.close();
    }
}

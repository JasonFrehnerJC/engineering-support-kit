package com.engineeringsupportkit.sessionmonitor;

record SessionMonitorSnapshot(
    boolean connected,
    int completedTurns,
    Double contextRatio,
    String phase,
    String warning,
    String decision,
    String decisionReason,
    Integer port,
    String detail
) {
    static SessionMonitorSnapshot disconnected(String detail) {
        return new SessionMonitorSnapshot(false, 0, null, "Offline", "offline", null, null, null, detail);
    }

    String displayText() {
        if (!connected) {
            return "Session: Offline";
        }
        String context = contextRatio == null ? "?%" : Math.round(contextRatio * 100) + "%";
        return "Session: " + completedTurns + "t · " + context + " · " + phase + " · " + warning;
    }

    String tooltipText() {
        if (!connected) {
            return "Engineering Session Monitor: " + detail;
        }
        String decisionText = decision == null
            ? "not recorded"
            : decision + (decisionReason == null ? "" : " (" + decisionReason.replace('_', ' ') + ")");
        return "Turns: " + completedTurns
            + " | Phase: " + phase
            + " | Warning: " + warning
            + " | Decision: " + decisionText;
    }
}

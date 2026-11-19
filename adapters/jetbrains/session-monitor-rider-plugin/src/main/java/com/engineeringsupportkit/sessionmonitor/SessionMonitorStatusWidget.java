package com.engineeringsupportkit.sessionmonitor;

import com.intellij.ide.BrowserUtil;
import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.ui.Messages;
import com.intellij.openapi.wm.CustomStatusBarWidget;
import com.intellij.openapi.wm.StatusBar;
import com.intellij.util.concurrency.AppExecutorUtil;
import org.jetbrains.annotations.NotNull;

import javax.swing.JComponent;
import javax.swing.JLabel;
import javax.swing.JMenu;
import javax.swing.JMenuItem;
import javax.swing.JPanel;
import javax.swing.JPopupMenu;
import java.awt.BorderLayout;
import java.awt.Cursor;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

final class SessionMonitorStatusWidget implements CustomStatusBarWidget {
    private final Project project;
    private final SessionMonitorClient client;
    private final JPanel component = new JPanel(new BorderLayout());
    private final JLabel label = new JLabel("Session: Connecting…");
    private volatile SessionMonitorSnapshot snapshot = SessionMonitorSnapshot.disconnected("connecting");
    private volatile long lastUpdateNanos;
    private ScheduledFuture<?> fallbackTask;
    private ScheduledFuture<?> eventTask;

    SessionMonitorStatusWidget(Project project) {
        this.project = project;
        this.client = new SessionMonitorClient(project);
        label.setCursor(Cursor.getPredefinedCursor(Cursor.HAND_CURSOR));
        label.setBorder(javax.swing.BorderFactory.createEmptyBorder(0, 6, 0, 6));
        label.addMouseListener(new MouseAdapter() {
            @Override
            public void mousePressed(MouseEvent event) {
                showMenu(event);
            }
        });
        component.setOpaque(false);
        component.add(label, BorderLayout.CENTER);
    }

    @Override
    public @NotNull String ID() {
        return SessionMonitorWidgetFactory.WIDGET_ID;
    }

    @Override
    public @NotNull JComponent getComponent() {
        return component;
    }

    @Override
    public void install(@NotNull StatusBar statusBar) {
        eventTask = AppExecutorUtil.getAppScheduledExecutorService()
            .scheduleWithFixedDelay(this::listenForEvents, 0, 2, TimeUnit.SECONDS);
        fallbackTask = AppExecutorUtil.getAppScheduledExecutorService()
            .scheduleWithFixedDelay(this::fallbackRefresh, 0, 5, TimeUnit.SECONDS);
    }

    @Override
    public void dispose() {
        if (eventTask != null) {
            eventTask.cancel(true);
        }
        if (fallbackTask != null) {
            fallbackTask.cancel(true);
        }
    }

    private void refresh() {
        acceptSnapshot(client.fetchSnapshot());
    }

    private void fallbackRefresh() {
        if (System.nanoTime() - lastUpdateNanos >= TimeUnit.SECONDS.toNanos(6)) {
            refresh();
        }
    }

    private void listenForEvents() {
        try {
            client.listen(this::acceptSnapshot);
        } catch (Exception ignored) {
            if (System.nanoTime() - lastUpdateNanos >= TimeUnit.SECONDS.toNanos(6)) {
                refresh();
            }
        }
    }

    private void acceptSnapshot(SessionMonitorSnapshot next) {
        snapshot = next;
        lastUpdateNanos = System.nanoTime();
        ApplicationManager.getApplication().invokeLater(() -> {
            if (project.isDisposed()) {
                return;
            }
            label.setText(next.displayText());
            label.setToolTipText(next.tooltipText());
        });
    }

    private void showMenu(MouseEvent event) {
        JPopupMenu menu = new JPopupMenu();
        JMenuItem summary = new JMenuItem(snapshot.tooltipText());
        summary.setEnabled(false);
        menu.add(summary);
        menu.addSeparator();
        menu.add(item("Open dashboard", this::openDashboard));
        menu.add(item("Start or reconnect", this::startMonitor));
        menu.add(item("Refresh", this::refreshAsync));
        JMenu decisions = new JMenu("Record decision");
        decisions.add(item("Continue · same acceptance", () -> decision("continue", "same_acceptance")));
        decisions.add(item("Continue · mode handoff", () -> decision("continue", "mode_handoff")));
        decisions.add(item("Split · owner change", () -> decision("split", "owner_change")));
        decisions.add(item("Split · new deliverable", () -> decision("split", "new_deliverable")));
        decisions.add(item("Split · branch change", () -> decision("split", "branch_change")));
        decisions.addSeparator();
        decisions.add(item("Clear decision", () -> decision("clear", "")));
        menu.add(decisions);
        menu.show(component, event.getX(), event.getY());
    }

    private JMenuItem item(String text, Runnable action) {
        JMenuItem item = new JMenuItem(text);
        item.addActionListener(ignored -> action.run());
        return item;
    }

    private void openDashboard() {
        client.dashboardUri().ifPresentOrElse(
            uri -> BrowserUtil.browse(uri.toString()),
            () -> showError("The verified session monitor is not running.")
        );
    }

    private void startMonitor() {
        runAsync(() -> {
            client.startMonitor();
            refresh();
        });
    }

    private void refreshAsync() {
        AppExecutorUtil.getAppExecutorService().execute(this::refresh);
    }

    private void decision(String value, String reason) {
        runAsync(() -> {
            client.recordDecision(value, reason);
            refresh();
        });
    }

    private void runAsync(ThrowingAction action) {
        AppExecutorUtil.getAppExecutorService().execute(() -> {
            try {
                action.run();
            } catch (Exception exception) {
                showError(exception.getMessage() == null ? "Session monitor action failed." : exception.getMessage());
            }
        });
    }

    private void showError(String message) {
        ApplicationManager.getApplication().invokeLater(() ->
            Messages.showErrorDialog(project, message, "Engineering Session Monitor")
        );
    }

    @FunctionalInterface
    private interface ThrowingAction {
        void run() throws Exception;
    }
}

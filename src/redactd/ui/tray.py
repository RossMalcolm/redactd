"""redactd's tray app for Linux: the counterpart of the macOS menu bar app (RedactdBar.swift).

A shield in the system tray. It shows a notification each time something is redacted, lists what was hidden, reveals
a value for 30 seconds on request, holds the switch for global mode and the per-kind settings, and shows the
guard's question before it redacts. It talks to the guard over the same Unix socket as the Mac app (redactd.events),
so the guard is the same on both.

The question window never takes the keyboard: its buttons cannot be focused and it ignores every key, so a key
pressed while you type somewhere else cannot send a secret.

Run it with `redactd ui`. Needs PySide6 and a desktop with a system tray (KDE Plasma has one; GNOME needs the
AppIndicator extension).
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QProcess, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QFontDatabase, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QScrollArea, QSizePolicy, QSystemTrayIcon, QVBoxLayout, QWidget)

from redactd import paths
from redactd.ui.model import CHOICES, ORDER, REVEAL_SECONDS, Ask, Event, notification, plural

GREEN, GREY, ORANGE = QColor("#3fb950"), QColor("#8b949e"), QColor("#d29922")


def shield(on: bool, count: int = 0, size: int = 64) -> QIcon:
    """The tray icon, drawn here so no image files are needed: green while guarding, grey when the guard is not
    running, with the number of redactions not yet looked at."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64
    path = QPainterPath()
    path.moveTo(32 * s, 4 * s)
    path.lineTo(56 * s, 13 * s)
    path.cubicTo(56 * s, 36 * s, 47 * s, 52 * s, 32 * s, 60 * s)
    path.cubicTo(17 * s, 52 * s, 8 * s, 36 * s, 8 * s, 13 * s)
    path.closeSubpath()
    p.fillPath(path, GREEN if on else GREY)
    p.setPen(QPen(QColor("white"), 5 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPolyline([QPointF(20 * s, 32 * s), QPointF(29 * s, 41 * s), QPointF(45 * s, 24 * s)])
    if count:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#f85149"))
        p.drawEllipse(QRectF(34 * s, 0, 30 * s, 30 * s))
        p.setPen(QColor("white"))
        f = QFont()
        f.setPixelSize(int(20 * s))
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(34 * s, 0, 30 * s, 30 * s), Qt.AlignCenter, str(count) if count < 100 else "99")
    p.end()
    return QIcon(pix)


def label(text: str = "", size: int = 0, grey: bool = False, mono: bool = False, bold: bool = False, wrap: bool = True) -> QLabel:
    w = QLabel(text)
    f = QFontDatabase.systemFont(QFontDatabase.FixedFont) if mono else QFont()
    if size:
        f.setPointSizeF(size)
    f.setBold(bold)
    w.setFont(f)
    w.setWordWrap(wrap)
    w.setTextFormat(Qt.PlainText)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    if grey:
        w.setStyleSheet("color: palette(placeholder-text);")
    return w


def line() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setFrameShadow(QFrame.Sunken)
    return f


class Client:
    """The guard's event socket: one JSON object per line each way. Reconnects every two seconds while the guard is
    not running."""

    def __init__(self, path: Path, on_message, on_state):
        self.path, self.on_message, self.on_state = path, on_message, on_state
        self.sock = QLocalSocket()
        self.sock.connected.connect(self._connected)
        self.sock.disconnected.connect(lambda: self.on_state(False))
        self.sock.readyRead.connect(self._read)
        self.sock.errorOccurred.connect(lambda _e: None)
        self.timer = QTimer(interval=2000, timeout=self._retry)
        self.timer.start()
        self._retry()

    def _retry(self):
        if self.sock.state() == QLocalSocket.UnconnectedState and self.path.exists():
            self.sock.connectToServer(str(self.path))

    def _connected(self):
        self.on_state(True)
        self.send({"app": True})       # this client can show the guard's questions

    def _read(self):
        while self.sock.canReadLine():
            raw = bytes(self.sock.readLine().data())
            try:
                self.on_message(json.loads(raw))
            except ValueError:
                continue

    def send(self, obj: dict):
        if self.sock.state() == QLocalSocket.ConnectedState:
            self.sock.write(QByteArray((json.dumps(obj) + "\n").encode()))
            self.sock.flush()


class Row(QWidget):
    """One redaction: what held it, the line with the value blacked out, where, and Reveal."""

    def __init__(self, app: "Tray", e: Event):
        super().__init__()
        self.app, self.e = app, e
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 8, 12, 8)
        box.setSpacing(2)
        top = QHBoxLayout()
        title = label(e.title[:120], bold=True, wrap=False)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(title, 1)
        if e.sent:
            sent = label("SENT", 7, bold=True, wrap=False)
            sent.setStyleSheet(f"color: {ORANGE.name()};")
            top.addWidget(sent)
        top.addWidget(label(time.strftime("%H:%M", time.localtime(e.ts)), 8, grey=True, wrap=False))
        box.addLayout(top)
        if e.swap:
            box.addWidget(label(e.swap, 8, grey=True))
        box.addWidget(label(e.context, 8, mono=True))
        if e.place:
            box.addWidget(label(e.place, 8, grey=True))
        value = app.revealed.get(e.id)
        bottom = QHBoxLayout()
        if value is not None:
            shown = label(value, 9, mono=True)
            shown.setStyleSheet("background: palette(alternate-base); padding: 3px;")
            box.addWidget(shown)
            bottom.addWidget(label(f"hides itself after {REVEAL_SECONDS} s", 7, grey=True, wrap=False))
        elif e.length:
            bottom.addWidget(label(f"{e.preview} · {e.length} characters", 8, mono=True, grey=True, wrap=False))
            bottom.addStretch(1)
            reveal = QPushButton("Reveal")
            reveal.setFlat(True)
            reveal.setCursor(Qt.PointingHandCursor)
            reveal.clicked.connect(lambda: app.client.send({"reveal": e.id}))
            bottom.addWidget(reveal)
        box.addLayout(bottom)


class Panel(QWidget):
    """The window the tray icon opens: status, global mode, settings, and the list of what was hidden."""

    def __init__(self, app: "Tray"):
        super().__init__()
        self.app = app
        self.setWindowTitle("redactd")
        self.setWindowIcon(shield(True))
        self.setFixedWidth(420)
        self.resize(420, 620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(12, 10, 12, 10)
        head.addWidget(label("redactd", 11, bold=True, wrap=False))
        head.addStretch(1)
        self.status = label("", 9, grey=True, wrap=False)
        head.addWidget(self.status)
        outer.addLayout(head)
        outer.addWidget(line())

        glob = QVBoxLayout()
        glob.setContentsMargins(12, 8, 12, 8)
        self.global_box = QCheckBox("Guard every Claude Code session")
        self.global_box.clicked.connect(lambda on: app.set_global(on))
        glob.addWidget(self.global_box)
        self.global_note = label("", 8, grey=True)
        glob.addWidget(self.global_note)
        outer.addLayout(glob)
        outer.addWidget(line())

        sets = QVBoxLayout()
        sets.setContentsMargins(12, 8, 12, 8)
        self.settings_toggle = QPushButton("What to redact  ▾")
        self.settings_toggle.setFlat(True)
        self.settings_toggle.setStyleSheet("text-align: left; padding: 0;")
        self.settings_toggle.clicked.connect(self.toggle_settings)
        sets.addWidget(self.settings_toggle)
        self.settings_area = QWidget()
        self.settings_layout = QVBoxLayout(self.settings_area)
        self.settings_layout.setContentsMargins(0, 4, 0, 0)
        self.settings_area.hide()
        sets.addWidget(self.settings_area)
        outer.addLayout(sets)
        outer.addWidget(line())

        self.list_area = QScrollArea()
        self.list_area.setWidgetResizable(True)
        self.list_area.setFrameShape(QFrame.NoFrame)
        outer.addWidget(self.list_area, 1)
        outer.addWidget(line())

        foot = QHBoxLayout()
        foot.setContentsMargins(12, 6, 12, 6)
        self.count = label("", 8, grey=True, wrap=False)
        foot.addWidget(self.count, 1)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setFlat(True)
        self.clear_button.clicked.connect(lambda: app.client.send({"clear": True}))
        foot.addWidget(self.clear_button)
        quit_button = QPushButton("Quit")
        quit_button.setFlat(True)
        quit_button.clicked.connect(QApplication.quit)
        foot.addWidget(quit_button)
        outer.addLayout(foot)

    def toggle_settings(self):
        show = not self.settings_area.isVisible()
        self.settings_area.setVisible(show)
        self.settings_toggle.setText("What to redact  " + ("▴" if show else "▾"))
        if show:
            self.app.client.send({"settings": True})

    def refresh(self):
        a = self.app
        self.status.setText("● guarding" if a.connected else "○ not running")
        self.status.setStyleSheet(f"color: {(GREEN if a.connected else GREY).name()};")
        self.global_box.setChecked(a.global_on)
        self.global_box.setEnabled(not a.global_busy)
        note = (("Turning off…" if a.global_on else "Turning on, loading the model…") if a.global_busy
                else a.global_error or ("On. The guard also starts when you log in." if a.global_on
                                        else "Off. Only agents started with redactd run are guarded."))
        self.global_note.setText(note)
        self.global_note.setStyleSheet("color: %s;" % (ORANGE.name() if a.global_error and not a.global_busy else "palette(placeholder-text)"))
        self.refresh_settings()
        holder = QWidget()
        rows = QVBoxLayout(holder)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        if not a.events:
            empty = label("Nothing redacted yet." if a.connected else "Start it with `redactd run claude`.", 10, grey=True)
            empty.setAlignment(Qt.AlignCenter)
            rows.addWidget(empty)
        for e in a.events:
            rows.addWidget(Row(a, e))
            rows.addWidget(line())
        rows.addStretch(1)
        self.list_area.setWidget(holder)
        hidden = sum(not e.sent for e in a.events)
        self.count.setText(f"{hidden} hidden · kept in memory only" if a.events else "")
        self.clear_button.setVisible(bool(a.events))

    def refresh_settings(self):
        a, box = self.app, self.settings_layout
        while box.count():
            item = box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not a.kinds:
            box.addWidget(label("Settings show when the guard is running.", 8, grey=True))
            return
        for kind, name in a.kinds:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(label(name[:1].upper() + name[1:], 9, wrap=False), 1)
            group = QButtonGroup(row)
            for mode, title in CHOICES:
                b = QPushButton(title)
                b.setCheckable(True)
                b.setChecked(a.modes.get(kind) == mode)
                if mode == "off" and b.isChecked():
                    b.setStyleSheet(f"QPushButton:checked {{ background: {ORANGE.name()}; color: white; }}")
                b.clicked.connect(lambda _=False, k=kind, m=mode: a.client.send({"set": k, "mode": m}))
                group.addButton(b)
                h.addWidget(b)
            box.addWidget(row)
        box.addWidget(label("No answer to a question means redact." if a.asking else
                            "Asking is off for this guard, so Ask redacts.", 8, grey=True))
        if a.modes.get("secret") == "off":
            warn = label("Secrets are being sent to the model provider as they are.", 8, bold=True)
            warn.setStyleSheet(f"color: {ORANGE.name()};")
            box.addWidget(warn)
        box.addWidget(label("Applies to new tool output. Output already checked keeps its earlier result.", 8, grey=True))

    def showEvent(self, event):
        self.app.seen()
        super().showEvent(event)

    def closeEvent(self, event):      # closing the window keeps the app in the tray
        event.ignore()
        self.hide()


class AskWindow(QWidget):
    """The guard's question. Stays on top and never takes the keyboard."""

    def __init__(self, app: "Tray"):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.app = app
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("redactd is asking")
        self.setFixedWidth(440)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(14, 12, 14, 12)
        self.timer = QTimer(self, interval=500, timeout=self.tick)
        self.countdown: QLabel | None = None

    # Keys never reach the buttons: pressing Return or Space while this window happens to have focus does nothing.
    def keyPressEvent(self, event):
        event.accept()

    def keyReleaseEvent(self, event):
        event.accept()

    def tick(self):
        ask = self.app.asks[0] if self.app.asks else None
        if ask and self.countdown:
            self.countdown.setText(f"redacts in {max(0, int(ask.deadline - time.time()))} s")

    def refresh(self):
        asks = self.app.asks
        if not asks:
            self.timer.stop()
            self.hide()
            return
        ask = asks[0]
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                QWidget().setLayout(item.layout())      # drops the old layout and its widgets
        head = QHBoxLayout()
        head.addWidget(label(ask.question(), 11, bold=True), 1)
        self.countdown = label("", 8, grey=True, wrap=False)
        head.addWidget(self.countdown)
        self.box.addLayout(head)
        first = ask.items[0] if ask.items else Event(0)
        if first.asked:
            self.box.addWidget(label("YOU ASKED", 7, grey=True, bold=True))
            self.box.addWidget(label(first.asked[:400], 9))
        if first.said or first.purpose:
            self.box.addWidget(label("THE AGENT SAYS", 7, grey=True, bold=True))
            self.box.addWidget(label((first.said or first.purpose)[:400], 9))
        for kind, rows in ask.groups():
            self.box.addWidget(label(f"{len(rows)} {plural(kind, len(rows))}".upper(), 7, grey=True, bold=True))
            for text, times in rows[:12]:
                self.box.addWidget(label(text + (f"   ×{times}" if times > 1 else ""), 9, mono=True))
            if len(rows) > 12:
                self.box.addWidget(label(f"and {len(rows) - 12} more", 8, grey=True))
        self.box.addWidget(label("FROM", 7, grey=True, bold=True))
        for s in ask.sources()[:4]:
            self.box.addWidget(label(s[:200], 8, mono=True))
        if len(asks) > 1:
            self.box.addWidget(label(f"{len(asks) - 1} more waiting", 8, grey=True))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for text, allow in (("Send as is", True), ("Redact", False)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.setAutoDefault(False)
            b.setDefault(False)
            b.clicked.connect(lambda _=False, i=ask.id, al=allow: self.app.answer(i, al))
            buttons.addWidget(b)
        self.box.addLayout(buttons)
        self.tick()
        self.timer.start()
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()

    def place(self):
        """Top right of the screen, as on a Mac. Wayland ignores this (the desktop places windows), which is why the
        app runs through XWayland when it can (see main)."""
        screen = QApplication.primaryScreen()
        if screen:
            area = screen.availableGeometry()
            self.move(area.right() - self.width() - 16, area.top() + 16)


class Tray:
    def __init__(self, sock: Path):
        self.events: list[Event] = []
        self.revealed: dict[int, str] = {}
        self.asks: list[Ask] = []
        self.modes: dict[str, str] = {}
        self.kinds: list[tuple[str, str]] = []
        self.connected = self.asking = False
        self.unseen = 0
        self.burst: list[Event] = []
        self.global_on = (paths.HOME / "global.json").exists()
        self.global_busy, self.global_error = False, ""
        self.process: QProcess | None = None

        self.icon = QSystemTrayIcon(shield(False))
        self.icon.setToolTip("redactd")
        self.panel = Panel(self)
        self.ask_window = AskWindow(self)
        menu = QMenu()
        menu.addAction("Show what was hidden", self.show_panel)
        menu.addSeparator()
        self.global_action = QAction("Guard every Claude Code session", menu, checkable=True)
        self.global_action.triggered.connect(self.set_global)
        menu.addAction(self.global_action)
        menu.addSeparator()
        menu.addAction("Quit", QApplication.quit)
        self.menu = menu
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(self.activated)
        self.icon.show()
        self.watch = QTimer(interval=3000, timeout=self.check_global)
        self.watch.start()
        self.client = Client(sock, self.receive, self.state)
        self.refresh()

    # ---- the guard

    def state(self, connected: bool):
        self.connected = connected
        if connected:
            self.events, self.revealed = [], {}
        else:
            self.asks = []
            self.ask_window.refresh()
        self.refresh()

    def receive(self, m: dict):
        kind = m.get("type")
        if kind == "event":
            e = Event.from_message(m)
            self.events.insert(0, e)
            if not m.get("backlog") and not e.sent:
                self.burst.append(e)
                if not self.panel.isVisible():
                    self.unseen += 1
                if len(self.burst) == 1:
                    QTimer.singleShot(800, self.notify)
            if not m.get("backlog"):
                self.refresh()
        elif kind == "value":
            self.revealed[m.get("id")] = m.get("value") or ""
            QTimer.singleShot(REVEAL_SECONDS * 1000, lambda i=m.get("id"): self.hide_value(i))
            self.refresh()
        elif kind == "ask":
            if not any(a.id == m.get("ask") for a in self.asks):
                self.asks.append(Ask.from_message(m))
                self.ask_window.refresh()
        elif kind == "ask_done":
            self.asks = [a for a in self.asks if a.id != m.get("ask")]
            self.ask_window.refresh()
        elif kind == "hello":
            self.asking = bool(m.get("ask"))
        elif kind == "settings":
            self.modes = m.get("modes") or {}
            names = m.get("names") or {}
            self.kinds = [(k, names[k]) for k in ORDER if k in names]
            self.panel.refresh_settings()
        elif kind == "cleared":
            self.events, self.revealed, self.unseen = [], {}, 0
            self.refresh()
        elif kind == "ready":
            self.refresh()

    def answer(self, ident: int, allow: bool):
        self.client.send({"answer": ident, "allow": allow})
        self.asks = [a for a in self.asks if a.id != ident]
        self.ask_window.refresh()

    def hide_value(self, ident):
        if self.revealed.pop(ident, None) is not None:
            self.refresh()

    def notify(self):
        batch, self.burst = self.burst, []
        if batch:
            title, body = notification(batch)
            self.icon.showMessage(title, body, shield(True), 6000)

    # ---- global mode: runs `redactd global on|off`, the same as in a terminal

    def check_global(self):
        on = (paths.HOME / "global.json").exists()
        if on != self.global_on and not self.global_busy:
            self.global_on = on
            self.refresh()

    def set_global(self, on: bool):
        if self.global_busy:
            return
        self.global_busy, self.global_error = True, ""
        self.refresh()
        p = QProcess()
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.finished.connect(lambda code, _status: self.global_done(p, code))
        p.start(sys.executable, ["-m", "redactd.cli", "global", "on" if on else "off"])
        self.process = p

    def global_done(self, p: QProcess, code: int):
        out = bytes(p.readAll().data()).decode(errors="replace").strip().splitlines()
        self.global_busy = False
        self.global_on = (paths.HOME / "global.json").exists()
        self.global_error = "" if code == 0 else (out[-1] if out else "redactd global failed")[:200]
        self.refresh()

    # ---- the window

    def activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.panel.hide() if self.panel.isVisible() else self.show_panel()

    def show_panel(self):
        self.panel.refresh()
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()

    def seen(self):
        self.unseen = 0
        self.refresh_icon()

    def refresh_icon(self):
        self.icon.setIcon(shield(self.connected, self.unseen))
        self.icon.setToolTip("redactd: " + ("guarding" if self.connected else "not running")
                             + (f", {self.unseen} new" if self.unseen else ""))

    def refresh(self):
        self.global_action.setChecked(self.global_on)
        self.global_action.setEnabled(not self.global_busy)
        self.refresh_icon()
        if self.panel.isVisible():
            self.panel.refresh()


def single_instance() -> object | None:
    """A lock held for as long as this app runs; None if another copy already holds it."""
    paths.HOME.mkdir(parents=True, exist_ok=True)
    f = open(paths.HOME / "tray.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def platform() -> str | None:
    """On Wayland a window cannot choose where it goes or stay on top, so the question would open wherever the
    desktop puts it. Through XWayland it can, so use that when it is there. REDACTD_TRAY_WAYLAND=1 keeps Wayland."""
    if os.environ.get("QT_QPA_PLATFORM") or os.environ.get("REDACTD_TRAY_WAYLAND"):
        return None
    if os.environ.get("WAYLAND_DISPLAY") and os.environ.get("DISPLAY"):
        return "xcb"
    return None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if choice := platform():
        os.environ["QT_QPA_PLATFORM"] = choice + ";wayland"     # falls back to Wayland if XWayland will not start
    sock = Path(argv[0]) if argv else paths.SOCK
    lock = single_instance()
    if lock is None:
        return 0                       # already running
    app = QApplication(sys.argv[:1])
    app.setApplicationName("redactd")
    app.setDesktopFileName("redactd")
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("redactd: this desktop has no system tray. On GNOME, install the AppIndicator extension.", file=sys.stderr)
    tray = Tray(sock)  # noqa: F841  (kept alive by this frame)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

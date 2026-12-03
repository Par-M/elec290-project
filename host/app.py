import argparse
import json
import os
import queue
import sys
import threading
import time

import serial
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import link

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
SEND_TIMEOUT = 10         # seconds to wait for TX OK / TX FAIL after one SEND
BUSY_RETRIES = 15         # how many times to retry when the board says BUSY

# Lines that finish one SEND (see processLine() / onEvent() in arduino_main.ino).
RESULTS = ("TX OK", "TX FAIL", "TX ERROR", "TOO LONG", "USAGE", "LINE TOO LONG", "UNKNOWN COMMAND")
REJECT_REASONS = {"1": "malformed", "2": "wrong sender ID", "3": "replayed", "4": "bad tag / wrong key"}
BOARD_NAMES = {"A": "Uno WiFi Rev2 · 0x0A", "B": "Uno R3 · 0x0B"}
NO_STATUS = "The port opened but the board did not answer STATUS - is the ELEC 290 sketch flashed?"

# Colours and style sheet (Queen's red).
RED = "#B90E31"
GRAY = "#F0F0F2"
MUTED = "#8E8E93"
LINE = "#E5E5EA"
FONTS = ["Segoe UI", "SF Pro Text", ".AppleSystemUIFont", "Helvetica Neue", "Noto Sans"]

BASE_STYLE = f"""
* {{ outline: none; font-size: 14px; color: #1C1C1E; }}
QPushButton, QComboBox {{ background: #F2F2F7; border: none; border-radius: 14px; padding: 6px 14px; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QLineEdit {{ background: #F2F2F7; border: 2px solid #F2F2F7; border-radius: 19px;
             padding: 0 12px; min-height: 34px; font-size: 15px; }}
QLineEdit:focus {{ background: white; border-color: {RED}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle {{ background: #D1D1D6; border-radius: 2px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QProgressBar {{ background: {LINE}; border: none; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {RED}; border-radius: 2px; }}
#muted {{ color: {MUTED}; }}
#warn {{ color: {RED}; font-size: 12px; }}
#pill {{ font-size: 12px; }}
#primary {{ background: {RED}; color: white; border-radius: 19px; min-height: 38px;
            font-size: 15px; font-weight: 600; }}
#primary:disabled {{ background: #E9AEBB; }}
"""

PAIRING_STYLE = f"""
#pairing {{ background: #FAFAFA; }}
#card {{ background: white; border: 1px solid {LINE}; border-radius: 18px; }}
#title {{ font-size: 21px; font-weight: 600; }}
#role {{ border: 2px solid #F2F2F7; padding: 12px 14px; text-align: left; font-size: 15px; }}
#role:checked {{ background: #FCEEF1; border-color: {RED}; color: {RED}; }}
"""

CHAT_STYLE = f"""
#chat, QScrollArea {{ background: #FAFAFA; border: none; }}
#header {{ background: white; border-bottom: 1px solid {LINE}; }}
#composer {{ background: white; border-top: 1px solid {LINE}; }}
#back {{ background: transparent; padding: 0 0 3px 0; max-width: 22px; font-size: 28px; }}
#avatar {{ background: #F7DDE3; color: {RED}; border-radius: 19px; }}
#name {{ font-size: 16px; font-weight: 600; }}
#sub {{ color: {MUTED}; font-size: 11px; }}
#send, #attach {{ border-radius: 18px; padding: 0; min-width: 36px; max-width: 36px;
                  min-height: 36px; max-height: 36px; font-size: 19px; font-weight: 600; }}
#send {{ background: {RED}; color: white; }}
#send:disabled {{ background: #E9AEBB; }}
"""

def make_layout(kind, parent, widgets, margins=(0, 0, 0, 0), spacing=0):
    layout = kind(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        layout.addWidget(widget)
    return layout

def short_result(line):
    # Short text for the header, e.g. "TX FAIL: no ACK from the other board".
    if "NO ACK" in line:
        return "TX FAIL: no ACK from the other board"
    if "channel busy" in line:
        return "TX FAIL: IR channel busy"
    return line.split(":")[0]

def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            return dict(json.load(f))
    except (OSError, ValueError, TypeError):
        return {}

def save_settings(settings):
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(settings, f)
    except OSError:
        pass

def escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;")

class Bubble(QWidget):
    # One chat bubble: the text (or a file card), a progress bar and a time/state line.
    def __init__(self, text, mine, size=None, kind="text"):
        super().__init__()
        self.kind = kind
        self.stamp = time.strftime("%H:%M")
        self.label = QLabel(text, wordWrap=True, textFormat=Qt.PlainText)
        if mine:
            colors = f"background: {RED}; color: white;"
        else:
            colors = f"background: {GRAY}; color: #1C1C1E;"
        self.label.setStyleSheet(colors + "border-radius: 18px; padding: 10px 14px; font-size: 15px;")
        self.label.ensurePolished()
        width = self.label.fontMetrics().horizontalAdvance(text)
        if size is not None:
            size_color = "#F3C4CE" if mine else MUTED
            self.label.setTextFormat(Qt.RichText)
            self.label.setText(f"<b>📄 {escape(text)}</b><br>"
                               f"<span style='font-size:12px; color:{size_color}'>{size} bytes</span>")
            width = max(width + 30, 150)
        self.bar = QProgressBar(textVisible=False, visible=False)
        self.meta = QLabel()
        self.box = make_layout(QVBoxLayout, self, [], spacing=3)
        side = Qt.AlignRight if mine else Qt.AlignLeft
        for widget in (self.label, self.bar, self.meta):
            self.box.addWidget(widget, alignment=side)
        self.label.setFixedWidth(min(290, width + 40))
        self.label.setMinimumHeight(self.label.heightForWidth(self.label.width()))
        self.bar.setFixedWidth(self.label.width() - 24)
        self.set_state("Sending..." if mine else "")

    def set_progress(self, done, total):
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.bar.show()
        self.set_state(f"chunk {done}/{total}")

    def set_state(self, state, color=MUTED):
        if not state.startswith("chunk "):
            self.bar.hide()
        if state:
            self.meta.setText(f"{self.stamp}  ·  {state}")
        else:
            self.meta.setText(self.stamp)
        self.meta.setStyleSheet(f"color: {color}; font-size: 11px; padding: 0 8px;")

class ChatWindow(QWidget):
    # Signals carry results from the worker threads back to the GUI thread.
    got_line = Signal(str)
    job_update = Signal(object, str, str)
    connect_done = Signal(str, object)

    def __init__(self, name=None):
        super().__init__(windowTitle="IR Messages", minimumSize=QSize(420, 600), size=QSize(480, 720))
        self.name = name
        self.settings = load_settings()
        self.ser, self.connected, self.port_name = None, False, ""
        self.role = None          # role the user picked
        self.board_role = None    # role the board reported in STATUS
        self.board_id = ""
        self.last = "none"
        self.last_mine = None
        self.incoming_file = None
        self.sent = self.failed = self.pending = self.rejected = 0
        self.outbox = queue.Queue()
        self.results = queue.Queue()
        self.stitcher = link.Stitcher()
        self.receiver = link.FileReceiver()
        self.got_line.connect(self.on_line)
        self.job_update.connect(self.on_job)
        self.connect_done.connect(self.on_connected)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.build_pairing())
        self.stack.addWidget(self.build_chat())
        make_layout(QVBoxLayout, self, [self.stack])
        threading.Thread(target=self.send_loop, daemon=True).start()

    # Pairing screen
    def build_pairing(self):
        page = QWidget(objectName="pairing")
        card = QFrame(objectName="card")
        card.setFixedWidth(380)
        self.role_group = QButtonGroup()
        role_row = QHBoxLayout()
        role_row.setSpacing(10)
        for letter in ("A", "B"):
            button = QPushButton(f"I am Device {letter}\n{BOARD_NAMES[letter]}", objectName="role", checkable=True)
            button.setProperty("role", letter)
            button.setChecked(self.settings.get("role") == letter)
            self.role_group.addButton(button)
            role_row.addWidget(button)
        self.role_group.buttonClicked.connect(self.pick_role)
        self.role = self.settings.get("role")

        self.ports = QComboBox(minimumHeight=32)
        refresh = QPushButton("Refresh", clicked=self.fill_ports)
        port_row = QHBoxLayout()
        port_row.setSpacing(8)
        port_row.addWidget(self.ports, 1)
        port_row.addWidget(refresh)

        self.port_hint = QLabel(objectName="warn")
        self.pair_msg = QLabel(objectName="muted", wordWrap=True)
        self.connect_btn = QPushButton("Connect", objectName="primary", clicked=self.connect_clicked)
        self.use_board = QPushButton(objectName="pill", visible=False, clicked=self.use_board_role)
        title = QLabel("Pair your IR messenger", objectName="title")
        intro = QLabel("Choose the board plugged into this computer, then connect.", objectName="muted", wordWrap=True)

        layout = make_layout(QVBoxLayout, card, [title, intro], (26, 24, 26, 26), 10)
        layout.addLayout(role_row)
        layout.addWidget(QLabel("USB port", objectName="muted"))
        layout.addLayout(port_row)
        for widget in (self.port_hint, self.connect_btn, self.pair_msg, self.use_board):
            layout.addWidget(widget)
        outer = QVBoxLayout(page)
        outer.addWidget(card, alignment=Qt.AlignCenter)
        self.fill_ports()
        return page

    def pick_role(self, button):
        self.role = button.property("role")

    def fill_ports(self):
        self.ports.clear()
        found = link.find_ports()
        for score, device, label in found:
            self.ports.addItem(label, device)
        saved = self.ports.findData(self.settings.get("port"))
        self.ports.setCurrentIndex(max(saved, 0))
        if found and found[0][0] < 2:
            self.port_hint.setText("")
        else:
            self.port_hint.setText("No board found - check the USB cable and drivers")

    def connect_clicked(self):
        self.start_connect(self.ports.currentData())

    def start_connect(self, port):
        if not port:
            self.warn("Plug in the board, press Refresh and pick its port.")
            return
        self.drop_port()
        self.port_name = port
        self.connect_btn.setEnabled(False)
        self.use_board.hide()
        self.pair_msg.setText("Waiting for the board to reset...")
        self.status.setText(f"<span style='color:#FF9500'>●</span>&nbsp;{port} · waiting for board to reset...")
        threading.Thread(target=self.connect_worker, args=(port,), daemon=True).start()

    def connect_worker(self, port):
        # Runs in a thread: opening the port resets the board, which takes ~2 s.
        try:
            ser = link.open_port(port)
        except (serial.SerialException, OSError, ValueError) as error:
            self.connect_done.emit(port, str(error))
            return
        reader = link.LineReader(ser)
        try:
            info = link.handshake(reader)
        except (serial.SerialException, OSError):
            info = None
        if info is None:
            ser.close()
            self.connect_done.emit(port, None)
        else:
            self.connect_done.emit(port, (ser, reader, info))

    def on_connected(self, port, result):
        self.connect_btn.setEnabled(True)
        self.pair_msg.setText("")
        if isinstance(result, str):
            self.update_status()
            self.warn(f"Could not open {port}.\n\n{result}\n\nClose the Arduino Serial Monitor "
                      "(only one program can use the port) and try again.")
            return
        if result is None:
            self.pair_msg.setText(NO_STATUS)
            self.update_status()
            if self.stack.currentIndex() == 1:
                self.add_system(NO_STATUS, RED)
            return

        self.ser, reader, info = result
        self.connected = True
        self.board_role = info["ROLE"]
        self.board_id = "0x%02X" % int(info["SELF"], 16)
        threading.Thread(target=self.read_loop, args=(self.ser, reader), daemon=True).start()

        # The role is fixed when the board is flashed, so a mismatch needs the user.
        if self.role and self.role != self.board_role and port != "fake":
            self.show_mismatch()
            return
        if self.stack.currentIndex() == 1:
            self.add_system("Reconnected")
        self.enter_chat(self.board_role)

    def show_mismatch(self):
        self.stack.setCurrentIndex(0)
        self.pair_msg.setText(f"<b style='color:#1C1C1E'>Board says: Device {self.board_role} · {self.board_id}</b><br>"
                              f"<span style='color:{RED}'>You picked Device {self.role}, but this board was "
                              "flashed as the other role. Use the board's role, or reflash it.</span>")
        self.use_board.setText(f"Use Device {self.board_role}")
        self.use_board.show()
        self.update_status()

    def use_board_role(self):
        self.enter_chat(self.board_role)

    def enter_chat(self, role):
        self.role = role
        for button in self.role_group.buttons():
            button.setChecked(button.property("role") == role)
        if self.port_name != "fake":
            self.settings = {"role": role, "port": self.port_name}
            save_settings(self.settings)
        if self.name:
            peer = self.name
        elif role == "A":
            peer = "Device B"
        else:
            peer = "Device A"
        self.peer.setText(peer)
        initials = [word[0] for word in peer.split()[:2]]
        self.avatar.setText("".join(initials).upper())
        self.stack.setCurrentIndex(1)
        self.update_status()

    # Chat screen
    def build_chat(self):
        page = QWidget()
        header = QFrame(objectName="header")
        self.avatar = QLabel(objectName="avatar", alignment=Qt.AlignCenter)
        self.avatar.setFixedSize(38, 38)
        self.peer = QLabel(objectName="name")
        self.status = QLabel(objectName="sub")
        self.stats = QLabel(objectName="sub")
        self.link_btn = QPushButton("Test link", objectName="pill", clicked=self.link_clicked)
        names = QWidget()
        make_layout(QVBoxLayout, names, [self.peer, self.status, self.stats], spacing=1)
        back = QPushButton("‹", objectName="back", toolTip="Back to pairing", clicked=self.go_back)
        back.setCursor(Qt.PointingHandCursor)
        header_row = make_layout(QHBoxLayout, header, [back, self.avatar, names], (10, 10, 16, 10), 8)
        header_row.setStretchFactor(names, 1)
        header_row.addWidget(self.link_btn)

        inner = QWidget(objectName="chat")
        self.bubbles = make_layout(QVBoxLayout, inner, [], (14, 8, 14, 12))
        self.bubbles.addStretch()
        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setWidget(inner)
        self.scroll.verticalScrollBar().rangeChanged.connect(self.scroll_to_bottom)

        composer = QFrame(objectName="composer")
        attach = QPushButton("+", objectName="attach", toolTip="Attach file", clicked=self.attach_clicked)
        self.entry = QLineEdit(placeholderText="Message", returnPressed=self.send_typed)
        self.send_btn = QPushButton("↑", objectName="send", toolTip="Send", enabled=False, clicked=self.send_typed)
        self.entry.textChanged.connect(self.text_changed)
        make_layout(QHBoxLayout, composer, [attach, self.entry, self.send_btn], (12, 10, 12, 12), 8)
        make_layout(QVBoxLayout, page, [header, self.scroll, composer])
        return page

    def go_back(self):
        # Leave chat: close the port, forget the history and show pairing again.
        self.drop_port()
        while not self.outbox.empty():
            self.outbox.get_nowait()
        self.results.put("board disconnected")
        while self.bubbles.count() > 1:
            self.bubbles.takeAt(1).widget().setParent(None)
        self.sent = self.failed = self.pending = self.rejected = 0
        self.last, self.last_mine = "none", None
        self.stitcher, self.receiver = link.Stitcher(), link.FileReceiver()
        self.use_board.hide()
        self.pair_msg.setText("")
        self.fill_ports()
        self.stack.setCurrentIndex(0)
        self.update_status()

    def scroll_to_bottom(self, low, high):
        self.scroll.verticalScrollBar().setValue(high)

    def text_changed(self, text):
        self.send_btn.setEnabled(text.strip() != "")

    def warn(self, text):
        QMessageBox.warning(self, "IR Messages", text)

    def update_status(self):
        if not self.connected:
            color, state = "#FF3B30", "disconnected"
        elif self.pending:
            color, state = "#FF9500", "sending"
        else:
            color, state = "#34C759", "connected"
        me = ""
        if self.role and self.board_id:
            me = f"You: Device {self.role} · {self.board_id} · "
        self.status.setText(f"<span style='color:{color}'>●</span>&nbsp;{me}{self.port_name} · {state}")
        self.stats.setText(f"last: {self.last} · sent {self.sent} · failed {self.failed} · dropped {self.rejected}")
        self.link_btn.setText("Test link" if self.connected else "Reconnect")

    def link_clicked(self):
        if self.connected:
            self.send_text(f"ping from {self.role}", "ping")
        else:
            self.start_connect(self.port_name)

    def add_bubble(self, text, mine, size=None, kind="text"):
        bubble = Bubble(text, mine, size, kind)
        gap = 4 if mine == self.last_mine else 14   # group bubbles from the same side
        bubble.box.setContentsMargins(0, gap, 0, 0)
        self.last_mine = mine
        self.bubbles.addWidget(bubble)
        return bubble

    def add_system(self, text, color=MUTED):
        # Small centred line, e.g. "Dropped a bad message".
        self.last_mine = None
        label = QLabel(text, alignment=Qt.AlignCenter, wordWrap=True)
        label.setStyleSheet(f"color: {color}; font-size: 11px; padding: 10px 24px 2px 24px;")
        self.bubbles.addWidget(label)

    # Sending (a worker thread sends one payload at a time)
    def send_typed(self):
        self.send_text(self.entry.text())

    def send_text(self, text, kind="text"):
        text = link.clean(text)
        if text == "":
            return
        if not self.connected:
            self.warn("Connect to a board first.")
            return
        if kind == "text":
            self.entry.clear()
        bubble = self.add_bubble(text, True, kind=kind)
        self.queue_job(bubble, link.text_payloads(text))

    def attach_clicked(self):
        path = QFileDialog.getOpenFileName(self, "Send file")[0]
        self.send_file(path)

    def send_file(self, path):
        if not path:
            return
        if not self.connected:
            self.warn("Connect to a board first.")
            return
        try:
            payloads = link.file_payloads(path)
        except (OSError, ValueError) as error:
            self.warn(f"Cannot send that file: {error}.")
            return
        _, size, name = payloads[0].split(" ", 2)
        bubble = self.add_bubble(name, True, int(size), "file")
        self.queue_job(bubble, payloads)

    def queue_job(self, bubble, payloads):
        self.pending += 1
        self.update_status()
        self.outbox.put((bubble, payloads))

    def send_loop(self):
        while True:
            bubble, payloads = self.outbox.get()
            result = "TX OK"
            for i, payload in enumerate(payloads):
                if bubble.kind == "file":
                    self.job_update.emit(bubble, f"chunk {i + 1}/{len(payloads)}", "")
                result = self.send_one(payload)
                if not result.startswith("TX OK"):
                    break
            if result.startswith("TX OK"):
                self.job_update.emit(bubble, "Delivered", result)
            else:
                self.job_update.emit(bubble, "Not Delivered", result)

    def send_one(self, payload):
        # One SEND, then wait for its result line. BUSY means try again shortly.
        if not link.payload_ok(payload):
            return "invalid message"
        for attempt in range(BUSY_RETRIES):
            self.clear_results()
            if not self.connected:
                return "board disconnected"
            try:
                self.ser.write(f"SEND {payload}\n".encode())
                line = self.results.get(timeout=SEND_TIMEOUT)
            except queue.Empty:
                return "no reply from board"
            except (serial.SerialException, OSError, AttributeError):
                return "board disconnected"
            if line != "BUSY":
                return line
            time.sleep(0.3)
        return "board stayed BUSY"

    def clear_results(self):
        # Forget stale replies left over from an earlier SEND.
        while not self.results.empty():
            self.results.get_nowait()

    def on_job(self, bubble, state, result):
        if bubble.parent() is None:   # history was cleared by Back
            return
        if state.startswith("chunk "):
            done, total = state[6:].split("/")
            bubble.set_progress(int(done), int(total))
            return
        ok = state == "Delivered"
        self.pending -= 1
        if ok:
            self.sent += 1
        else:
            self.failed += 1
        self.last = short_result(result)
        if bubble.kind == "ping":
            self.show_ping_result(ok, result)
        bubble.set_state(state, MUTED if ok else RED)
        self.update_status()

    def show_ping_result(self, ok, result):
        if ok:
            self.last = "Link OK - delivered"
            self.add_system(f"Link test: {self.last} ({result[7:-1]})")
        elif "reply from" in result:
            self.last = "No reply from board"
            self.add_system(f"Link test: {self.last}", RED)
        else:
            self.last = "No ACK - check IR alignment"
            self.add_system(f"Link test: {self.last} ({short_result(result)})", RED)

    # Receiving (a worker thread reads lines, the GUI thread handles them)
    def read_loop(self, ser, reader):
        while ser is self.ser:   # stops when the port is dropped or replaced
            try:
                line = reader.next()
            except (serial.SerialException, OSError, TypeError, AttributeError, ValueError):
                if ser is self.ser:
                    self.connected = False
                    self.results.put("board disconnected")
                    self.got_line.emit("DISCONNECTED")
                return
            if not line or line.startswith(link.IGNORE):
                continue
            if line == "BUSY" or line.startswith(RESULTS):
                self.results.put(line)
            self.got_line.emit(line)

    def on_line(self, line):
        if line == "DISCONNECTED":
            self.connected = False
            self.last = "board disconnected"
            self.add_system("Board disconnected - plug it back in and press Reconnect", RED)
        elif line.startswith("RX REJECT"):
            code = line[10:]
            self.rejected += 1
            reason = REJECT_REASONS.get(code, code)
            self.add_system(f"Dropped a bad/tampered message ({reason})", RED)
        elif line.startswith("RECV "):
            self.on_payload(line[5:])
        elif line == "BUSY" or line.startswith(RESULTS):
            self.last = short_result(line)
        self.update_status()

    def on_payload(self, payload):
        if link.is_file_header(payload):
            self.receiver.start(payload)
            name = self.receiver.name or "file"
            self.incoming_file = self.add_bubble(name, False, self.receiver.size, "file")
            if self.receiver.name is None:   # empty file, already saved
                self.incoming_file.set_state("saved")
            return
        if self.receiver.name is None:
            text = self.stitcher.feed(payload)
            if text is not None:
                self.add_bubble(text, False)
            return
        saved = self.receiver.feed(payload)
        if saved:
            self.incoming_file.set_state("saved " + saved)
        elif self.receiver.name is None:
            # Not file data after all: mark the file broken and show this as chat.
            self.incoming_file.set_state("file incomplete", RED)
            self.on_payload(payload)
        else:
            done = len(self.receiver.data) // 12
            self.incoming_file.set_progress(done, self.receiver.total)

    def drop_port(self):
        ser = self.ser
        self.ser = None
        self.connected = False
        if ser:
            ser.close()

    def closeEvent(self, event):
        self.drop_port()

def main():
    parser = argparse.ArgumentParser(description="IR chat window for the ELEC 290 Arduino IR link")
    parser.add_argument("--port", help="connect straight away, e.g. COM5 or /dev/ttyACM0")
    parser.add_argument("--fake", action="store_true", help="demo with a pretend board that echoes back")
    parser.add_argument("--name", help="name shown in the header (default: the other device)")
    args = parser.parse_args()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setPalette(app.style().standardPalette())
    app.setFont(QFont(FONTS))
    app.setStyleSheet(BASE_STYLE + PAIRING_STYLE + CHAT_STYLE)
    window = ChatWindow(args.name)
    window.show()
    if args.fake:
        window.start_connect("fake")
    elif args.port:
        window.start_connect(args.port)
    sys.exit(app.exec())

if __name__ == "__main__":
    main()

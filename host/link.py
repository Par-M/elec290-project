import os
import re
import threading
import time

import serial
import serial.tools.list_ports

# Numbers that must match the firmware (config.hpp / protocol.hpp).
BAUD = 115200
MAX_PAYLOAD = 24          # PROTO_MAX_PAYLOAD: longest SEND text in bytes
FILE_LIMIT = 4096         # biggest file the app will send, bytes
BANNER = "ELEC290 SECURE LINK READY"

# Long messages are cut into pieces. Each piece starts with 0x1E then "M"
# (more pieces follow) or "E" (last piece). The marker also stops a piece from
# starting with a space, which the firmware would strip.
MORE = "\x1eM"
END = "\x1eE"

# Board output that is not chat: IR debug, banner, HELP text, STATUS lines.
IGNORE = ("PHY ", BANNER, "COMMANDS:", "  ", "WIFI", "SELFTEST", "IRTX", "IRRX",
          "TX QUEUED", "ROLE ", "SELF ", "PEER ", "EPOCH ", "COUNTER ", "LINK ",
          "BUSY ", "BOARD ")

# USB vendor IDs: Arduino, Arduino.org, CH340, FTDI, CP210x.
ARDUINO_VID = 0x2341
SERIAL_VIDS = (0x2341, 0x2A03, 0x1A86, 0x0403, 0x10C4)

# Serial ports
def port_score(port):
    # 0 = genuine Arduino, 1 = USB-serial chip, 2 = anything else
    if port.vid == ARDUINO_VID:
        return 0
    text = f"{port.description} {port.manufacturer or ''}"
    if port.vid in SERIAL_VIDS or "Arduino" in text or "CH340" in text:
        return 1
    return 2

def find_ports():
    # List of (score, device, label), best match first.
    found = []
    for port in serial.tools.list_ports.comports():
        label = f"{port.device} - {port.description}"
        found.append((port_score(port), port.device, label))
    found.sort()
    return found

def open_port(name):
    if name == "fake":
        return FakeSerial()
    return serial.Serial(name, BAUD, timeout=0.1, write_timeout=2)

class LineReader:
    # Collects bytes from the port and hands back one whole line at a time.
    def __init__(self, ser):
        self.ser = ser
        self.buf = b""

    def next(self):
        while b"\n" not in self.buf:
            waiting = self.ser.in_waiting
            chunk = self.ser.read(max(waiting, 1))
            if not chunk:
                return None
            self.buf = self.buf + chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return line.rstrip(b"\r").decode("utf-8", "replace")

def wait_for_reset(reader, seconds):
    # Opening the port resets the board. Wait for its banner (or the timeout).
    end = time.time() + seconds
    while time.time() < end:
        line = reader.next()
        if line and line.startswith(BANNER):
            end = min(end, time.time() + 0.4)   # let HELP finish printing
    reader.ser.reset_input_buffer()
    reader.buf = b""

def read_status(reader):
    # Send STATUS and collect "KEY value" lines until the last one (WIFI).
    reader.ser.write(b"STATUS\n")
    info = {}
    end = time.time() + 1.5
    while time.time() < end and "WIFI" not in info:
        line = reader.next() or ""
        key, _, value = line.partition(" ")
        if key.isupper() and value:
            info[key] = value
    return info

def handshake(reader, reset_wait=2.5):
    # Returns the STATUS dict if the ELEC 290 sketch answered, else None.
    wait_for_reset(reader, reset_wait)
    for attempt in range(2):
        info = read_status(reader)
        if info.get("ROLE") in ("A", "B") and "SELF" in info:
            return info
    return None

# Payloads
def clean(text):
    # The firmware ends a line at CR/LF and cannot carry NUL.
    text = text.replace("\r", " ").replace("\n", " ").replace("\0", "")
    return text.strip()

def payload_ok(payload):
    # Never send a bare SEND, a leading blank (trimmed by the board) or >24 bytes.
    if payload.strip() == "":
        return False
    if payload[0] in " \t":
        return False
    if "\r" in payload or "\n" in payload or "\0" in payload:
        return False
    return len(payload.encode()) <= MAX_PAYLOAD

def split_utf8(data, size):
    # Cut bytes into pieces of at most `size` without splitting a character.
    pieces = []
    while data:
        n = min(len(data), size)
        while n < len(data) and (data[n] & 0xC0) == 0x80:
            n -= 1
        pieces.append(data[:n].decode())
        data = data[n:]
    return pieces

def text_payloads(text):
    data = text.encode()
    fits = len(data) <= MAX_PAYLOAD
    if fits and not text.startswith(" ") and not text.startswith("\x1e"):
        return [text]
    pieces = split_utf8(data, MAX_PAYLOAD - 2)
    payloads = []
    for piece in pieces[:-1]:
        payloads.append(MORE + piece)
    payloads.append(END + pieces[-1])
    return payloads

class Stitcher:
    # Joins MORE/END pieces back into one message. Plain payloads pass through.
    def __init__(self, timeout=20):
        self.parts = []
        self.last = 0
        self.timeout = timeout

    def feed(self, payload):
        if time.time() - self.last > self.timeout:
            self.parts = []   # drop a half-finished message that never ended
        self.last = time.time()
        if payload.startswith(MORE):
            self.parts.append(payload[2:])
            return None
        if payload.startswith(END):
            text = "".join(self.parts) + payload[2:]
            self.parts = []
            return text
        return payload

# Files: first payload "@F <size> <name>", then 12 bytes per payload as 24 hex chars.
def file_payloads(path):
    size = os.path.getsize(path)
    if size > FILE_LIMIT:
        raise ValueError(f"file is {size} bytes, max is {FILE_LIMIT}")
    with open(path, "rb") as f:
        data = f.read()
    header = f"@F {size} "
    name = os.path.basename(path).replace(" ", "_")
    name = name[:MAX_PAYLOAD - len(header)] or "file"
    payloads = [header + name]
    for i in range(0, size, 12):
        payloads.append(data[i:i + 12].hex())
    return payloads

def is_file_header(payload):
    parts = payload.split(" ")
    return len(parts) == 3 and parts[0] == "@F" and parts[1].isdigit()

class FileReceiver:
    # name is None when no file is in progress.
    def __init__(self, folder="received"):
        self.folder = folder
        self.name = None

    def start(self, payload):
        _, size, name = payload.split(" ")
        safe = re.sub(r"[^\w.-]", "_", name).lstrip(".")
        self.name = safe or "file"
        self.size = int(size)
        self.data = b""
        self.total = (self.size + 11) // 12
        if self.size == 0:
            return self.save()
        return None

    def feed(self, payload):
        try:
            self.data += bytes.fromhex(payload)
        except ValueError:
            self.name = None   # not file data: give up on this file
            return None
        if len(self.data) < self.size:
            return None
        return self.save()

    def save(self):
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, self.name)
        with open(path, "wb") as f:
            f.write(self.data[:self.size])
        self.name = None
        return path

# Pretend board for --fake: prints the same lines as the firmware and echoes
# every SEND back as RECV, so the app can be tried without hardware.
class FakeSerial:
    def __init__(self, role="A"):
        self.buf = bytearray()
        self.cv = threading.Condition()
        self.counter = 0
        self.gone = False
        if role == "A":
            board, peer, wifi = "UNO WIFI REV2", "B", "WIFI DOWN"
        else:
            board, peer, wifi = "UNO R3", "A", "WIFI NOT AVAILABLE"
        self.status = [f"ROLE {role}", f"SELF 0x{role}", f"PEER 0x{peer}", "EPOCH 3",
                       "COUNTER 0", "LINK IR", "BUSY NO", f"BOARD {board}", wifi]
        self.reply(0.2, f"{BANNER} ({board}, DEVICE {role})", "COMMANDS:", "  HELP")

    def inject(self, *lines):
        with self.cv:
            for line in lines:
                self.buf += (line + "\r\n").encode()
            self.cv.notify_all()

    def reply(self, delay, *lines):
        threading.Timer(delay, self.inject, lines).start()

    def close(self):
        self.gone = True
        self.inject()

    def check(self):
        if self.gone:
            raise serial.SerialException("device disconnected")

    @property
    def in_waiting(self):
        self.check()
        return len(self.buf)

    def read(self, n=1):
        with self.cv:
            self.cv.wait_for(lambda: self.buf or self.gone, 0.1)
            self.check()
            data = bytes(self.buf[:n])
            del self.buf[:n]
            return data

    def reset_input_buffer(self):
        self.buf.clear()

    def write(self, data):
        self.check()
        line = data.decode("utf-8", "replace").rstrip("\r\n")
        self.reply(0.1, *self.answer(line))
        return len(data)

    def answer(self, line):
        cmd, _, arg = line.partition(" ")
        cmd = cmd.upper()
        arg = arg.lstrip(" \t")
        if cmd == "STATUS":
            return self.status
        if cmd != "SEND":
            return ["UNKNOWN COMMAND - type HELP"]
        if not arg:
            return ["USAGE: SEND <text>"]
        self.counter += 1
        return ["TX QUEUED", f"PHY edges=241 bytes=24 | ctr {self.counter}",
                "TX OK (1 attempt(s))", "RECV " + arg]

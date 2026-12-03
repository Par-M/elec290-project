# IR Messages: User Guide

> **Status:** this app has only been checked against a simulated board (`--fake`
> mode). It has **not** been tested on real hardware. Expect to find problems the
> first time it is used with two real Arduinos.

## 1. What it is

Two computers, each with an Arduino plugged in over USB. The Arduinos run the
project firmware (`arduino_main/arduino_main.ino`) and send encrypted packets
(ChaCha20-Poly1305) to each other over infrared. This app is a chat window that
types the firmware's serial commands for you (`STATUS`, `SEND <text>`) and shows
what the board prints back (`RECV`, `TX OK`, `TX FAIL`, `RX REJECT`, `BUSY`).

## 2. Hardware

| | Device A | Device B |
|---|---|---|
| Board | Arduino Uno WiFi Rev2 | Arduino Uno R3 |
| Node ID (`config.hpp`) | `0x0A` | `0x0B` |
| Wi-Fi fallback | yes (WiFiNINA) | no |

Per board (pins from `phy.hpp` and `config.hpp`):

- IR LED driver on **pin 9** (`PHY_TX_PIN`), 38 kHz carrier.
- TSOP38238 IR receiver output on **pin 2** (`PHY_RX_PIN`, interrupt INT0).
- Status RGB LED (common cathode, one shared 220 Ω resistor) on pins **4 / 5 / 6**
  (red / green / blue). Red = sending, green = idle, blue flash = message received.
- A USB cable to the computer.

The IR LED driver circuit (transistor, resistor values) is not defined in the
firmware; use your team's schematic.

## 3. Flashing the boards

1. Install the Arduino IDE. Install the library that provides `ChaChaPoly.h`
   (in the Library Manager this is the **Crypto** library by Rhys Weatherley). On
   the Rev2 the **WiFiNINA** library is also needed.
2. Open `arduino_main/arduino_main.ino` (the other files in that folder open as tabs).
3. **Tools → Board**: choose *Arduino Uno WiFi Rev2* for Device A, or *Arduino Uno*
   for Device B. Pick the port and press Upload. Do it for each board.

**How the role is chosen.** It is fixed at compile time in `config.hpp`. By default
the board you select decides it: Uno WiFi Rev2 → Device A, anything else supported
(Uno R3) → Device B. To override, define `DEVICE_ROLE_A` or `DEVICE_ROLE_B` before
`config.hpp` is included (the comment says "e.g. with a compiler flag"). Defining
both, or neither, stops the build with an error. To change a board's role you must
re-flash it; the app cannot change it.

**arduino_secrets.h.** Only needed for the optional Wi-Fi fallback on the Rev2.
Copy `arduino_secrets.example.h` to `arduino_secrets.h` and fill in the SSID,
password and the other board's IP. The build works without it (it is included only
if it exists), and this app does not use Wi-Fi.

**Keys and pairing.** There is no pairing exchange in the firmware. Both boards
contain the same hard-coded 32-byte key in `encryption.hpp`, so flashing both
boards from the same source "pairs" them. Each board only accepts packets whose
sender ID is the other role (`PEER_ID`), so you need exactly one A and one B. The
firmware notes that a key in source code is acceptable for this course prototype
only. The **Pair** screen in this app only picks the role and the USB port and
checks the board with `STATUS`. It sends nothing over IR.

Each board also stores a boot counter ("epoch") in EEPROM and counts messages, so
the same nonce is never reused and replayed packets are rejected.

## 4. Placing the boards

From the firmware: the link runs at 1 kbit/s (Manchester code, 500 µs half-bit)
on a 38 kHz carrier. A board listens before it talks and waits for 2 ms of silence.
A full frame takes about 0.3–0.5 s. Range and angle are not defined in the
firmware.

General advice (not measured for this project):

- Point each IR LED straight at the other board's receiver, with a clear line of
  sight. Start close (10–30 cm) and move apart once it works.
- Keep them out of sunlight and away from bright lamps and other IR remotes.
- Both boards must be powered and running the sketch, because every message needs
  an ACK back.
- The `IRTX` / `IRRX` commands in the Arduino Serial Monitor test the IR hardware
  (close the app first).

## 5. Installing the app

You need **Python 3.10 or newer** (python.org; on Windows tick *Add python.exe to
PATH*).

- **Windows:** double-click `host/setup_windows.bat`, then start with `run.bat`.
- **macOS / Linux:** `sh host/setup_mac_linux.sh`, then start with `./run.sh`.

The setup script makes a `.venv` folder and installs `pyserial` and `PySide6`
from `requirements.txt`. It also writes the `run.bat` / `run.sh` launcher.

Drivers and permissions:

- Clone boards with a **CH340** USB chip need the CH340 driver on Windows and macOS.
  Genuine Arduino boards do not.
- **Linux:** add yourself to the serial group, then log out and back in:
  `sudo usermod -aG dialout $USER` (on Arch-based systems the group is `uucp`).

## 6. Pairing two computers

Do this on **both** computers:

1. Plug in the board and **close the Arduino Serial Monitor** (only one program can
   use the port).
2. Start the app. Choose **I am Device A** or **I am Device B** to match the board.
3. The USB port list puts Arduino boards (by USB vendor ID) first. Press
   **Refresh** if you plugged the board in after starting.
4. Press **Connect**. Opening the port resets the board, so the app waits about
   2 s for the board to start, then sends `STATUS`.
5. If the board answers, the chat opens. The header shows your role, the board's
   ID, the port and counters.
   - If the board reports the **other role**, the app warns you. Either press
     **Use Device X** or re-flash the board.
   - Your role and port are saved in `host/settings.json` for next time.
   - Press **‹** at the left of the chat header to disconnect and return to this
     screen, so you can pick a different board or role (the chat history is cleared).
6. When both computers are connected, press **Test link** on one of them. It sends
   `ping from A` (or B). "Link OK - delivered" means the other board received
   the packet and sent back an ACK. The other computer shows the ping as a message.

## 7. Sending messages and files

- Type and press Enter. Under your bubble: *Sending...*, *Delivered* (`TX OK`) or
  *Not Delivered* (any failure).
- One firmware packet holds **24 bytes** of text. Longer messages are split into
  pieces with a small marker and joined again on the other side. **Joining only
  works if both computers run this app.** In the Serial Monitor, the pieces show as
  separate `RECV` lines that start with an invisible 0x1E byte.
- **Files** (the + button) up to **4 KB (4096 bytes)**. They are sent as a header
  plus 12 bytes per packet (as hex), so a 4 KB file is about 343 packets. The
  receiver saves them in a `received/` folder in the directory the app was started
  from.
- Packets go one at a time; the next one waits for the previous `TX OK`. If one
  fails, the rest of that message or file is stopped.
- Speed: one frame lasts about 0.3–0.5 s plus the ACK (firmware estimate). This
  has **not been measured**; expect a 4 KB file to take minutes.
- If the board answers `BUSY`, the app retries every 0.3 s, up to 15 times.

## 8. Demo mode

`run.bat --fake` / `./run.sh --fake` uses a pretend Device A that answers like the
firmware and echoes every message back as if the other board had replied. Nothing
is saved to `settings.json` in this mode. Other options: `--port COM5` (connect
straight away) and `--name "Alex"` (name in the header).

## 9. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| "Could not open ... access denied / busy" | Another program has the port. Close the Arduino Serial Monitor (or another copy of the app). |
| "No board found" / empty port list | Bad or charge-only USB cable, missing CH340 driver, or (Linux) not in `dialout`. |
| "did not answer STATUS" | The board is not running `arduino_main.ino`, or uses a different baud rate (must be 115200). Re-flash and try again. |
| "Board says Device X, you picked Y" | The board was flashed as the other role. Use the board's role or re-flash. |
| Not Delivered: "no ACK from the other board" (`TX FAIL: NO ACK after 4 attempts`) | The other board did not reply after 1 try + 3 retries. Check alignment, distance, bright light, and that the other board is on and running the sketch. |
| Not Delivered: "IR channel busy" | The receiver kept seeing IR (8 busy checks in a row). Remove other IR sources or bright light. |
| `BUSY` / "board stayed BUSY" | The board was still sending the previous packet. Wait and resend. |
| "Dropped a bad/tampered message (...)" | `RX REJECT` from the firmware: 1 = malformed (often a garbled IR frame), 2 = wrong sender ID (both boards have the same role), 3 = replayed (old counter), 4 = bad tag / wrong key (corrupted frame or different key). |
| "no reply from board" | The board printed no result within 10 s. Check the cable, then Reconnect. |
| "Board disconnected" | The USB cable was unplugged or the board reset. Plug it back in and press **Reconnect** in the header. |

## 10. Firmware limitations

These come from the firmware and the repo's test notes. The app does not change them.

- **Long packets may fail.** `tests/02_length.txt` says messages above about 16
  characters may overflow the receiver's 512-edge buffer (`MAX_EDGES` in `phy.cpp`)
  and fail with `RX REJECT 1/4` or no ACK. Full 24-byte pieces from this app (long
  text, file chunks) are affected.
- **Bare `SEND`.** The firmware answers `USAGE: SEND <text>` to an empty send, but
  the app never sends one anyway.
- **Leading spaces are trimmed** from `SEND` text by the firmware. The app's
  long-message marker keeps pieces from starting with a space.
- **Host line limit:** 48 characters per line (`CFG_HOST_LINE_MAX`). Longer lines get
  `LINE TOO LONG`.
- **Reset on open.** Opening the serial port resets the board. The app waits for
  it; anything in flight is lost and the epoch goes up by one.
- **One message at a time** per board. A second `SEND` during a transfer gets
  `BUSY`.
- **Shared, hard-coded key.** Anyone with the source code has the key.
- The firmware prints a `PHY ...` debug line for every received frame
  (`PHY_DEBUG 1`). The app hides these.

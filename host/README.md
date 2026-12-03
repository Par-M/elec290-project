# IR Messages (host app)

A small chat window for the ELEC 290 secure IR link. Each computer runs this app
and talks over USB to its own Arduino running `arduino_main/arduino_main.ino`. The
two Arduinos carry the messages between them over infrared.

## Quick start

1. Flash the boards with `arduino_main/arduino_main.ino` (Device A = Uno WiFi Rev2,
   Device B = Uno R3).
2. Install Python 3.10+, then run `setup_windows.bat` (Windows) or
   `sh setup_mac_linux.sh` (macOS/Linux) in this folder.
3. Close the Arduino Serial Monitor, then start `run.bat` or `./run.sh`.
4. Pick Device A or B, check the port and press **Connect**. Press **Test link**
   once both computers are connected.

Try it without a board: `run.bat --fake` or `./run.sh --fake`.

Full instructions, limitations and troubleshooting: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

This app has only been checked against the simulated board in `--fake` mode.
It has **not** been tested on real hardware yet.

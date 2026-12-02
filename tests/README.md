# IR link test messages

Copy each non-`#` line into the Arduino IDE Serial Monitor (115200 baud, New Line),
one at a time. Run every file in both directions: R3 -> Rev2, then Rev2 -> R3.

| File | Checks |
|---|---|
| `01_basic.txt` | the link works at all |
| `02_length.txt` | where longer messages start failing |
| `03_characters.txt` | special characters, including the sync byte `~` |
| `04_repeat.txt` | message counter / replay protection |
| `05_errors.txt` | input validation and BUSY |

For each failure, record the message length, the sender's `TX FAIL` line and the
receiver's `PHY ...` line.

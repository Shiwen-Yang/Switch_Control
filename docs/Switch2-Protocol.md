# Switch 2 native mode: protocol notes

NXBT's native Switch 2 mode emulates a **Pro Controller 2** over Bluetooth
LE. The console doesn't use standard HID-over-GATT or SMP pairing for it,
so this mode is built on community reverse engineering. This page records
what NXBT implements, where each fact comes from, and what is still unverified.

## Sources

- [ndeadly/switch2_controller_research](https://github.com/ndeadly/switch2_controller_research):
  GATT layout, command channel, pairing, input reports, flash layout.
  No license is published, so NXBT uses the documented facts only and copies
  no code.
- [esp-cpp/espp `switch2_pro`](https://github.com/esp-cpp/espp/pull/765)
  (MIT): an ESP32-C6 firmware that pairs with and drives a real Switch 2.
  Used to cross-check replies and test vectors. No code is copied.
- [Nadeflore/switch2-controllers](https://github.com/Nadeflore/switch2-controllers):
  the host side (PC reading a real controller). Useful for command framing.

## What NXBT implements

| Part | Where | Notes |
|---|---|---|
| Advertising (pair / reconnect / wake) | `profiles/switch2/protocol.py` `advertising_data()` | Flags + 26-byte Nintendo manufacturer data. Reconnect embeds the console address; wake sets byte 0x0B = 0x81 |
| GATT database | `profiles/switch2/server.py` `_build_gatt()` | Same handles as a real controller (0x0001–0x0030), checked at start-up |
| Command channel | `Switch2Protocol.handle_command()` | Writes to 0x0014 (plain) and 0x0016 (33-byte rumble prefix); replies on 0x001A / 0x001E (14 zero bytes prefix) |
| Pairing (cmd 0x15) | `_pairing_step()` | LTK = A1 XOR B1; B2 = AES-128-ECB(rev(LTK), rev(A2)). Tested against the published vectors |
| Encryption | `Switch2Profile._long_term_key()` | Supplies the LTK when the console starts LE encryption. Input only streams on an encrypted link |
| Flash reads (cmd 0x02) | `default_flash()` | VID/PID, colours, stick calibration; unmapped addresses read 0xFF |
| Input report | `Switch2Protocol.input_report()` | 63 bytes, sent on handle 0x000E at the live connection interval, including C, GL and GR |

## Unverified (test these on real hardware first)

1. **5 ms connection interval.** About 1.5 s after the input subscription,
   the console moves the link to 5 ms. That is below the 7.5 ms minimum of
   pre-6.0 Bluetooth. Whether a given PC radio accepts it is the main open
   question. Run with `-vv` and watch for `Connection interval now 5.00 ms`.
2. **LTK byte order.** NXBT hands the LTK to the controller in the order
   computed (as espp does). If the console fails to encrypt right after
   pairing, set `NXBT_S2_LTK_REVERSED=1` and pair again.
3. **Static characteristic and descriptor values** (0x0003, 0x0007, 0x000A,
   descriptors 0x000C/0x0010/...) are empty, as in espp. No source documents
   their contents.
4. **Flash contents.** The calibration blocks follow a real controller's
   structure with NXBT's own calibration. NXBT reports a placeholder serial
   number (`NXBT0000000000`), not a real controller's serial.
5. **Wake from sleep** is implemented as documented (directed reconnect
   advertising with the wake flag) but not tested on a console.

## Switch 1 mode on a Switch 2

The Switch 2 accepts original Switch controllers over Bluetooth Classic, so
NXBT's Switch 1 mode works on it too. Known differences, reported by the
maintained [nuxbt](https://github.com/hannahbee91/nuxbt) fork:

- The console doesn't store a bond with the emulated controller. NXBT
  doesn't rely on one: it remembers the console's address in
  `~/.nxbt/consoles.json` and pages it directly.
- The pairing screen can stay open longer than BlueZ's old 180 s
  discoverable timeout. NXBT has no timeout.
- It can't wake the console, and it has no C/GL/GR buttons.

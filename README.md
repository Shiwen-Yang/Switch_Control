<h1 align="center">
  <br>
  <img src="docs/img/nxbt-logo.png" alt="NXBT" width="200">
  <br>
  NXBT
  <br>
</h1>

<h4 align="center">Control a Nintendo Switch or Switch 2 from your browser.</h4>

NXBT turns a Bluetooth radio into a Nintendo controller. Open its webapp in a
browser and play with your keyboard or any gamepad, or run macros.

- **Switch 2 native mode:** emulates a Pro Controller 2 over Bluetooth LE,
  including the C, GL and GR buttons.
- **Switch 1 mode:** emulates the original Pro Controller over Bluetooth
  Classic. Works on the original Switch, and on the Switch 2, which accepts
  original controllers.
- Runs on Linux with the built-in Bluetooth, or on Linux, macOS and Windows
  with a USB Bluetooth dongle. Uses Google's
  [Bumble](https://google.github.io/bumble/) stack, so no BlueZ setup,
  D-Bus or VM is needed.

> **Status:** v1 is a rewrite. Both modes pass end-to-end tests against a
> simulated console. The Switch 2 native mode is built on community reverse
> engineering and hasn't been confirmed on every radio yet. See
> [Switch 2 protocol notes](docs/Switch2-Protocol.md).

## Quick start

```bash
pip install "nxbt[fast]"
```

(`[fast]` adds uvloop for steadier timing on Linux and macOS. Plain
`pip install nxbt` works too.)

Check that your radio works (Linux built-in adapter shown; use `usb:0` for a
dongle):

```bash
sudo btmgmt --index 0 power off
```

```bash
sudo nxbt probe --transport hci-socket:0
```

Start the webapp:

```bash
sudo nxbt serve --transport hci-socket:0
```

Open the printed URL (`http://127.0.0.1:8000/`), pick your console, then:

- **Switch 2:** on the console, open the Controllers menu and start pairing a
  new controller.
- **Switch 1 / compatibility:** open **Controllers → Change Grip/Order**.

The page switches to the controller view once the console accepts it. Next
time, NXBT reconnects to the same console by itself.

Full setup, including macOS, Windows, LAN access and Docker:
[docs/Installation.md](docs/Installation.md).

## Which mode should I use?

| | Switch 2 native | Switch 1 / compatibility |
|---|---|---|
| Works on | Switch 2 | Switch, Switch 2 |
| Bluetooth | LE | Classic |
| C, GL, GR buttons | Yes | No |
| Wake console from sleep | Protocol implemented, not in the webapp yet | No |
| Radio requirement | Must accept a 5 ms LE connection interval (`nxbt probe`) | Any radio with Classic |

If native mode drops the connection right after pairing, your radio probably
can't keep up with the console's 5 ms interval. Use compatibility mode.

## Controls

Keyboard: left stick `W A S D`, right stick arrow keys, stick clicks `T`/`Y`,
D-pad `G V B N`, `A B X Y` = `L K I J`, `L`/`ZL` = `1`/`2`, `R`/`ZR` =
`8`/`9`, Plus/Minus `6`/`7`, Home/Capture `[`/`]`, C/GL/GR `C`/`Q`/`E`.

Gamepads use the browser's standard mapping. Plug one in, press a button,
and choose it from the input list.

## Macros

Type a macro into the webapp and press **Run Macro**:

```
LOOP 3
    A 0.1s
    0.5s
L_STICK@+100+000 1s
```

Each line holds the buttons to press, then how long to hold them. See
[docs/Macros.md](docs/Macros.md) for the full syntax.

## Scripting

The webapp is the only frontend, but everything it does is plain Python:

```python
import asyncio
from nxbt.runtime import Runtime

async def main():
    runtime = Runtime("usb:0")
    index = await runtime.create("switch2")   # or "switch1"
    controller = runtime.controller(index)
    await controller.wait_until_connected()

    await controller.press("A")
    macro_id = controller.queue_macro("B 0.1s\n0.1s")
    await controller.wait_for_macro(macro_id)
    await runtime.close()

asyncio.run(main())
```

## How it works

```
browser ──Socket.IO──> nxbt.web ──> nxbt.core (input, macros)
                                        │
                    ┌───────────────────┴──────────────────┐
           profiles/switch1 (Classic HID)       profiles/switch2 (LE GATT)
                    └───────────────────┬──────────────────┘
                              Bumble host stack ──HCI──> your radio
```

- `nxbt/core`: buttons, sticks, macro parser and runner.
- `nxbt/profiles/switch1`: Switch 1 HID protocol (subcommands, SPI reads),
  served over L2CAP PSM 17/19.
- `nxbt/profiles/switch2`: Pro Controller 2 GATT server, command channel,
  0x15 pairing and LTK encryption.
- `nxbt/radio`: opens the HCI transport.
- `nxbt/web`: aiohttp + Socket.IO server and the static page.

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The tests run both profiles end to end against scripted fake consoles over
Bumble's in-memory radio, so no hardware is needed. The browser test needs
Chromium for Playwright. Set `NXBT_CHROMIUM` to use an existing binary.

## Troubleshooting

**`nxbt probe` / `serve` can't open `hci-socket:0`.** BlueZ still owns the
adapter (`sudo btmgmt --index 0 power off`), or you're not root.

**The console doesn't see the controller.** Make sure you're on the pairing
screen for the mode you picked: Change Grip/Order for Switch 1 mode, the
pair-new-controller screen for native Switch 2 mode.

**Switch 2 native mode pairs, then disconnects.** Usually the radio rejects
the 5 ms interval; run with `-vv` and check the log. If the log shows
encryption failing instead, try `NXBT_S2_LTK_REVERSED=1`, and please open
an issue with the log.

**Reconnect doesn't work.** Delete the console's entry from
`~/.nxbt/consoles.json` (Switch 1 mode) or `~/.nxbt/switch2_bonds.json`
(native mode) and pair again.

## Credits

- [dekuNukem/Nintendo_Switch_Reverse_Engineering](https://github.com/dekuNukem/Nintendo_Switch_Reverse_Engineering):
  the Switch 1 controller protocol.
- [ndeadly/switch2_controller_research](https://github.com/ndeadly/switch2_controller_research)
  and [esp-cpp/espp](https://github.com/esp-cpp/espp): the Switch 2
  controller protocol.
- [hannahbee91/nuxbt](https://github.com/hannahbee91/nuxbt): Switch 2
  compatibility-mode findings.
- [Google Bumble](https://github.com/google/bumble): the Bluetooth stack.
- NXBT 0.x by Reece Walsh (Brikwerk).

## License

MIT

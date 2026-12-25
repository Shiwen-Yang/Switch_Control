# Installing and running NXBT

NXBT is a Python package with a built-in web server. You run it on the
computer that owns the Bluetooth radio and open the page in any browser.
No Docker, VM or BlueZ configuration is needed.

```bash
pip install nxbt
```

Python 3.11 or newer is required.

On Linux and macOS, `pip install "nxbt[fast]"` also installs
[uvloop](https://github.com/MagicStack/uvloop). NXBT uses it automatically.
It keeps the 5 ms Switch 2 report loop closer to schedule (in testing,
median timer lateness dropped from about 0.7 ms to 0.2 ms). Set
`NXBT_NO_UVLOOP=1` to turn it off.

## Choosing a radio

NXBT drives the Bluetooth controller directly through
[Bumble](https://google.github.io/bumble/), so the operating system's own
Bluetooth stack must let go of it. Which radio you can use depends on the OS:

| OS | Built-in Bluetooth | USB Bluetooth dongle |
|---|---|---|
| Linux | Yes: `--transport hci-socket:0` | Yes: `--transport usb:0` |
| macOS | No (the OS won't release it) | Yes: `--transport usb:0` |
| Windows | No (the OS won't release it) | Yes, after installing the WinUSB driver with [Zadig](https://zadig.akeo.ie/) |

On macOS and Windows a cheap USB dongle (Realtek RTL8761B or CSR8510 based)
is enough. The dongle is then used only by NXBT, not by the OS.

### Linux with the built-in adapter

Bumble needs raw access to the adapter, so BlueZ must release it and NXBT
needs `CAP_NET_ADMIN`:

```bash
sudo btmgmt --index 0 power off
```

```bash
sudo nxbt serve --transport hci-socket:0
```

To use your normal Bluetooth devices again afterwards:

```bash
sudo btmgmt --index 0 power on
```

### Any OS with a USB dongle

```bash
nxbt serve --transport usb:0
```

On Linux, give your user access to the dongle with a udev rule instead of
running as root. `usb:0` means "the first Bluetooth dongle". Bumble's
[USB transport docs](https://google.github.io/bumble/transports/usb.html)
list other ways to pick one.

## Checking the radio: `nxbt probe`

```bash
nxbt probe --transport usb:0
```

This prints the radio's Bluetooth version, whether it supports Classic
(needed for Switch 1 mode), and whether it advertises the Bluetooth 6.0
"shorter connection intervals" feature.

Native Switch 2 mode is the part most likely to depend on the radio. The
console runs its controllers at a 5 ms connection interval, which is below
the 7.5 ms minimum of older Bluetooth versions. Many radios accept it
anyway. If yours doesn't, pairing completes and the link drops right after.
In that case use Switch 1 mode, which the Switch 2 also accepts. See the
README for what that mode can't do.

## Opening the webapp

`nxbt serve` prints the URL. By default it only listens on `127.0.0.1`.

To use it from a phone or another computer on your network:

```bash
nxbt serve --host 0.0.0.0
```

NXBT then prints a URL with an access token (`?token=...`). Anyone with
that URL can control your console, so keep it private. Add `--ssl` for HTTPS
with a self-signed certificate. Some browsers only expose all gamepad
features on secure pages.

## Docker (Linux only)

A container needs the host's network and either the built-in adapter or the
USB dongle passed through:

```bash
docker build -t nxbt .
```

```bash
docker run --rm --network host --cap-add NET_ADMIN nxbt --transport hci-socket:0
```

```bash
docker run --rm --network host --device /dev/bus/usb nxbt --transport usb:0
```

Docker Desktop on macOS and Windows runs containers in a VM that can't reach
your Bluetooth hardware. Use `pip install` there instead.

## Where NXBT keeps its state

`~/.nxbt/` (override with `NXBT_HOME`):

- `keys.json`: Bluetooth Classic link keys (Switch 1 mode)
- `consoles.json`: consoles to reconnect to in Switch 1 mode
- `switch2_bonds.json`: Switch 2 pairing keys (native mode)
- `cert.pem` / `key.pem`: the self-signed HTTPS certificate

Delete a file to forget the consoles in it.

"""Opening a Bluetooth controller through Bumble.

Transport specs are Bumble's (https://google.github.io/bumble/transports/):

* ``hci-socket:0``  Linux built-in adapter hci0, no extra hardware. Needs
  CAP_NET_ADMIN (root) and the adapter released by BlueZ
  (``sudo btmgmt --index 0 power off`` or ``sudo systemctl stop bluetooth``).
* ``usb:0``         first USB dongle (Linux/macOS/Windows; WinUSB on Windows).
* ``serial:/dev/ttyUSB0,1000000`` an HCI UART controller.
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from bumble.device import Device, DeviceConfiguration
from bumble.hci import Address
from bumble.keys import JsonKeyStore
from bumble.transport import open_transport

logger = logging.getLogger(__name__)

DEFAULT_TRANSPORT = os.environ.get("NXBT_TRANSPORT", "hci-socket:0")


def state_dir() -> Path:
    d = Path(os.environ.get("NXBT_HOME", Path.home() / ".nxbt"))
    d.mkdir(parents=True, exist_ok=True)
    return d


@asynccontextmanager
async def open_device(config: DeviceConfiguration, transport: str = DEFAULT_TRANSPORT,
                      keystore_namespace: str = "default"):
    """Open the HCI transport and yield a powered-on Bumble Device."""
    logger.info("Opening HCI transport %s", transport)
    async with await open_transport(transport) as hci:
        device = Device.from_config_with_hci(config, hci.source, hci.sink)
        device.keystore = JsonKeyStore(keystore_namespace, str(state_dir() / "keys.json"))
        await device.power_on()
        logger.info("Controller address: %s", device.public_address)
        yield device


def controller_address(device: Device) -> str:
    """The radio's public BD_ADDR as AA:BB:CC:DD:EE:FF."""
    addr: Address = device.public_address
    return addr.to_string(with_type_qualifier=False)

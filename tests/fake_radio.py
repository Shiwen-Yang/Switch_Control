"""In-memory Bluetooth link (Bumble LocalLink) for end-to-end tests."""
from __future__ import annotations

from bumble.controller import Controller
from bumble.device import Device, DeviceConfiguration
from bumble.hci import Address
from bumble.host import Host
from bumble.link import LocalLink
from bumble.transport.common import AsyncPipeSink


class FakeRadio:
    def __init__(self):
        self.link = LocalLink()
        self.n = 0

    def device(self, config: DeviceConfiguration, address: str) -> Device:
        self.n += 1
        public = Address(address, Address.PUBLIC_DEVICE_ADDRESS)
        ctrl = Controller(f"C{self.n}", link=self.link, public_address=public)
        config.address = public
        return Device(config=config, host=Host(ctrl, AsyncPipeSink(ctrl)))


def console_config() -> DeviceConfiguration:
    cfg = DeviceConfiguration()
    cfg.name = "Nintendo Switch"
    cfg.classic_enabled = True
    return cfg

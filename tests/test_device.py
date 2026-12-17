"""BLE connection: retries, host-wide lock. No real Bluetooth needed."""

import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import pypixelcolor
import pytest
from bleak.exc import BleakDeviceNotFoundError
from pypixelcolor.lib.device_info import DeviceInfo

from ipixel.display import device


class FakePanel(device.Panel):
    """A Panel without Bluetooth: fails `failures` times, then connects."""

    def __init__(self, failures: int) -> None:  # no super(): no event loop thread needed
        self.address = "AA:BB:CC:DD:EE:FF"
        self.failures = failures
        self.connects = 0
        self.disconnects = 0
        self.link_up = True

    def check_link(self) -> None:
        if not self.link_up:
            raise RuntimeError("Not connected.")

    @property
    def info(self) -> DeviceInfo:
        return DeviceInfo(
            device_type=0, mcu_version="0.0", wifi_version="0.0", width=32, height=32, has_wifi=False, password_flag=255
        )

    def connect(self) -> None:
        self.connects += 1
        if self.connects <= self.failures:
            raise BleakDeviceNotFoundError(self.address, "not found")
        self.link_up = True

    def disconnect(self) -> None:
        self.disconnects += 1

    def set_brightness(self, level: int) -> None:
        pass

    def delete(self, slot: int) -> None:
        pass


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr(device.time, "sleep", sleeps.append)
    monkeypatch.setattr(device, "release_stale_connection", lambda address: None)
    return sleeps


def test_retries_until_connected(no_wait: list[float]) -> None:
    panel = FakePanel(failures=2)
    device.connect_device(panel, attempts=None)
    assert panel.connects == 3
    assert panel.disconnects == 2  # each failed attempt is cleaned up
    assert len(no_wait) == 2


def test_gives_up_after_attempts() -> None:
    panel = FakePanel(failures=5)
    with pytest.raises(BleakDeviceNotFoundError):
        device.connect_device(panel, attempts=3)
    assert panel.connects == 3


def test_retry_delay_grows_then_caps() -> None:
    assert 3 <= device.retry_delay(1) <= 5
    assert 6 <= device.retry_delay(2) <= 8
    assert device.retry_delay(50) <= device.RETRY_MAX_S + 2


def sync(panel: FakePanel, draw: Callable[[str], None], *, changed: bool, attempts: int | None = None) -> None:
    device.sync_panel(panel, "100", draw, changed=changed, wipe_slot=0, brightness=100, attempts=attempts)


def test_sync_same_count_link_up_sends_nothing() -> None:
    panel, drawn = FakePanel(failures=0), []
    sync(panel, drawn.append, changed=False)
    assert (panel.connects, drawn) == (0, [])


def test_sync_new_count_is_drawn() -> None:
    panel, drawn = FakePanel(failures=0), []
    sync(panel, drawn.append, changed=True)
    assert (panel.connects, drawn) == (0, ["100"])


def test_sync_redraws_same_count_after_panel_restart() -> None:
    panel, drawn = FakePanel(failures=0), []
    panel.link_up = False
    sync(panel, drawn.append, changed=False)
    assert (panel.connects, drawn) == (1, ["100"])


def test_sync_retries_until_redraw_succeeds(no_wait: list[float]) -> None:
    panel, calls = FakePanel(failures=0), []

    def draw(text: str) -> None:
        calls.append(text)
        if len(calls) < 3:
            raise RuntimeError("no ack from device")

    panel.link_up = False
    sync(panel, draw, changed=False)
    assert calls == ["100"] * 3
    assert panel.connects == 3
    assert len(no_wait) == 2  # first recovery is immediate, the next ones back off


def test_sync_gives_up_after_attempts() -> None:
    panel = FakePanel(failures=0)

    def draw(text: str) -> None:
        raise RuntimeError("no ack from device")

    with pytest.raises(RuntimeError, match="no ack"):
        sync(panel, draw, changed=True, attempts=3)
    assert panel.connects == 2


def test_check_link_detects_a_dropped_link() -> None:
    """Pin pypixelcolor's behavior: its disconnect callback makes get_device_info() raise."""
    panel = device.Panel("AA:BB:CC:DD:EE:FF")
    with pytest.raises(RuntimeError):
        panel.check_link()
    client: Any = pypixelcolor.AsyncClient(panel.address)  # private fields are set below
    client._connected = client._session._connected = True
    client._session._device_info = FakePanel(failures=0).info
    panel._client = client
    panel.check_link()
    client._session._on_disconnect(None)  # what bleak calls when the link drops
    with pytest.raises(RuntimeError):
        panel.check_link()


@pytest.mark.skipif(sys.platform != "linux", reason="abstract UNIX sockets are Linux-only (BlueZ hosts)")
def test_ble_lock_is_exclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(device.time, "sleep", time.sleep)
    holding = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with device.ble_lock():
            holding.set()
            release.wait(5)

    thread = threading.Thread(target=holder)
    thread.start()
    holding.wait(5)
    with pytest.raises(TimeoutError):
        with device.ble_lock(timeout=0.1):
            pass
    release.set()
    thread.join()
    with device.ble_lock(timeout=0.1):
        pass

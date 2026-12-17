"""CLI: exit codes, SIGTERM, no silent fallbacks."""

import signal
import urllib.error

import pytest
from click.testing import CliRunner

from ipixel import cli
from ipixel.display import device


def invoke(*args: str) -> int:
    return CliRunner().invoke(cli.main, list(args), env={"YOUTUBE_SOURCE": "", "IPIXEL_BRIGHTNESS": ""}).exit_code


def test_sigterm_handler_exits_cleanly() -> None:
    with pytest.raises(SystemExit) as exc:
        cli._exit_on_sigterm(signal.SIGTERM, None)
    assert exc.value.code == 0


def test_save_slot_requires_static() -> None:
    assert invoke("--channel", "UCxxxxxxxxxxxxxxxxxxxxxx", "--save-slot", "2", "--print-count") == 2


def test_studio_without_cookies_is_an_error(tmp_path) -> None:
    missing = str(tmp_path / "none.txt")
    assert invoke("--channel", "UCxxxxxxxxxxxxxxxxxxxxxx", "--cookies", missing, "--preview") == 2


def test_missing_channel_name_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "fetch_channel_name", lambda channel_id: None)
    assert invoke("--channel", "UCxxxxxxxxxxxxxxxxxxxxxx", "--source", "live", "--print-count") == 1


def test_print_count_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "fetch_channel_name", lambda channel_id: "Chan")
    monkeypatch.setattr(cli, "fetch_count", lambda *args, **kwargs: 1234)
    result = CliRunner().invoke(
        cli.main, ["--channel", "UCxxxxxxxxxxxxxxxxxxxxxx", "--source", "live", "--print-count"]
    )
    assert result.exit_code == 0
    assert "Chan 1.234" in result.stdout


def run_live_loop(monkeypatch: pytest.MonkeyPatch, counts: list[int | Exception], drops: set[int]) -> list[str]:
    """Run the live loop once per entry of `counts`; the link drops during the sleeps listed in `drops`."""
    drawn: list[str] = []
    link = {"up": True}
    sleeps = 0
    pending = iter(counts)

    class FakePanel:
        def __init__(self, address: str) -> None:
            self.address = address

        def check_link(self) -> None:
            if not link["up"]:
                raise RuntimeError("Not connected.")

        def disconnect(self) -> None:
            pass

    def connect(*args: object, **kwargs: object) -> None:
        link["up"] = True

    def fetch(*args: object, **kwargs: object) -> int:
        value = next(pending)
        if isinstance(value, Exception):
            raise value
        return value

    def sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps == len(counts):
            raise KeyboardInterrupt
        if sleeps in drops:
            link["up"] = False

    monkeypatch.setattr(cli, "Panel", FakePanel)
    monkeypatch.setattr(cli, "connect_device", connect)
    monkeypatch.setattr(device, "connect_device", connect)
    monkeypatch.setattr(cli, "fetch_count", fetch)
    monkeypatch.setattr(cli, "display_count", lambda panel, name, text, **kwargs: drawn.append(text))
    monkeypatch.setattr(cli.time, "sleep", sleep)
    args = ("--channel", "UCxxxxxxxxxxxxxxxxxxxxxx", "--name", "Chan", "--source", "live", "--address", "AA")
    assert invoke(*args) == 0
    return drawn


def test_live_unchanged_count_is_sent_once(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_live_loop(monkeypatch, [100, 100, 100], drops=set()) == ["100"]


def test_live_unchanged_count_is_resent_after_panel_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_live_loop(monkeypatch, [100, 100, 100], drops={1}) == ["100", "100"]


def test_live_count_is_resent_while_youtube_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    down = urllib.error.URLError("down")
    assert run_live_loop(monkeypatch, [100, down, down], drops={1}) == ["100", "100"]

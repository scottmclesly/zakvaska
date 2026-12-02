"""The networks this computer knows, read from sample output.

Every name here is made up, and no test runs `networksetup`, `security` or
`nmcli`: `wifi_known.run` is replaced throughout.
"""

from __future__ import annotations

import subprocess

import pytest

from app.services import wifi_known
from app.services.wifi_known import Seen
from tests.fake_node import HARDWARE_PORTS

PREFERRED = "Preferred networks on en0:\n\tRye Loft\n\tGranary Guest\n\t Mill & Sons \n\tRye Loft\n"

NMCLI = (
    "Rye Loft:802-11-wireless\n"
    "Wired connection 1:802-3-ethernet\n"
    "Mill\\: upstairs:802-11-wireless\n"
    "lo:loopback\n"
    "Granary Guest:802-11-wireless\n"
)


class Fake:
    def __init__(self, answers: dict[str, str | None]) -> None:
        self.answers, self.calls = answers, []

    def __call__(self, args, timeout):
        self.calls.append((list(args), timeout))
        for key, value in self.answers.items():
            if key in args:
                return value
        return None


class TestMac:
    @pytest.fixture(autouse=True)
    def _mac(self, monkeypatch):
        monkeypatch.setattr(wifi_known, "system", lambda: "mac")

    def test_the_wifi_interface_is_found_among_the_ports(self):
        assert wifi_known.mac_wifi_device(HARDWARE_PORTS) == "en0"
        assert wifi_known.mac_wifi_device("Hardware Port: Ethernet\nDevice: en4\n") is None

    def test_names_are_read_one_to_a_line_spaces_and_all(self):
        assert wifi_known.mac_preferred(PREFERRED) == [
            "Rye Loft", "Granary Guest", " Mill & Sons ", "Rye Loft",
        ]

    def test_known_networks_each_once(self, monkeypatch):
        fake = Fake({"-listallhardwareports": HARDWARE_PORTS,
                     "-listpreferredwirelessnetworks": PREFERRED})
        monkeypatch.setattr(wifi_known, "run", fake)

        assert wifi_known.networks() == ["Rye Loft", "Granary Guest", " Mill & Sons "]
        assert fake.calls[1][0][-1] == "en0"

    def test_no_wifi_interface_is_no_networks(self, monkeypatch):
        monkeypatch.setattr(wifi_known, "run", Fake({"-listallhardwareports": "nothing"}))
        assert wifi_known.networks() == []

    def test_the_password_is_asked_of_the_keychain_and_given_time(self, monkeypatch):
        fake = Fake({"find-generic-password": "caraway-and-malt\n"})
        monkeypatch.setattr(wifi_known, "run", fake)

        assert wifi_known.password("Rye Loft") == "caraway-and-malt"
        args, timeout = fake.calls[0]
        assert args == ["security", "find-generic-password", "-D", "AirPort network password",
                        "-a", "Rye Loft", "-w"]
        assert timeout == 90.0

    def test_a_prompt_refused_or_unanswered_is_no_password(self, monkeypatch):
        monkeypatch.setattr(wifi_known, "run", Fake({}))
        assert wifi_known.password("Rye Loft") is None


class TestLinux:
    @pytest.fixture(autouse=True)
    def _linux(self, monkeypatch):
        monkeypatch.setattr(wifi_known, "system", lambda: "linux")

    def test_only_the_wifi_connections_and_colons_unescaped(self):
        assert wifi_known.nmcli_wifi(NMCLI) == ["Rye Loft", "Mill: upstairs", "Granary Guest"]

    def test_networks_and_password_through_nmcli(self, monkeypatch):
        fake = Fake({"NAME,TYPE": NMCLI, "802-11-wireless-security.psk": "caraway-and-malt\n"})
        monkeypatch.setattr(wifi_known, "run", fake)

        assert wifi_known.networks() == ["Rye Loft", "Mill: upstairs", "Granary Guest"]
        assert wifi_known.password("Rye Loft") == "caraway-and-malt"
        assert fake.calls[-1][0][-2:] == ["id", "Rye Loft"]

    def test_no_saved_password_reads_as_none(self, monkeypatch):
        monkeypatch.setattr(wifi_known, "run", Fake({"802-11-wireless-security.psk": "\n"}))
        assert wifi_known.password("Granary Guest") is None


class TestElsewhere:
    def test_an_unknown_system_knows_nothing_and_runs_nothing(self, monkeypatch):
        fake = Fake({})
        monkeypatch.setattr(wifi_known, "system", lambda: "")
        monkeypatch.setattr(wifi_known, "run", fake)

        assert wifi_known.networks() == []
        assert wifi_known.password("Rye Loft") is None
        assert fake.calls == []


class TestRun:
    """The one function that starts a program. It is given fakes of
    `subprocess.run` here: nothing is started."""

    def test_what_went_wrong_never_comes_out(self, monkeypatch):
        secret = "caraway-and-malt"

        def boom(args, **kwargs):
            raise subprocess.TimeoutExpired(args, 1.0, output=secret)

        monkeypatch.setattr(wifi_known.subprocess, "run", boom)
        assert wifi_known.run(["security", "-w"], 1.0) is None

    def test_a_missing_tool_and_a_refusal_are_both_none(self, monkeypatch):
        def missing(args, **kwargs):
            raise FileNotFoundError(args[0])

        monkeypatch.setattr(wifi_known.subprocess, "run", missing)
        assert wifi_known.run(["nmcli"], 1.0) is None

        refused = subprocess.CompletedProcess(["security"], 44, stdout="", stderr="denied")
        monkeypatch.setattr(wifi_known.subprocess, "run", lambda args, **kw: refused)
        assert wifi_known.run(["security"], 1.0) is None

    def test_the_program_is_given_no_stdin_and_a_time_limit(self, monkeypatch):
        seen = {}

        def fine(args, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(args, 0, stdout="ok\n", stderr="")

        monkeypatch.setattr(wifi_known.subprocess, "run", fine)
        assert wifi_known.run(["scutil"], 5.0) == "ok\n"
        assert seen["timeout"] == 5.0 and seen["stdin"] == subprocess.DEVNULL


class TestChoosing:
    SCAN = [
        {"ssid": "Rye Loft 5G", "rssi": -41, "ch": 44, "secure": True},
        {"ssid": "Rye Loft", "rssi": -48, "ch": 6, "secure": True},
        {"ssid": "Corner Cafe", "rssi": -30, "ch": 11, "secure": True},
        {"ssid": "Library Free", "rssi": -80, "ch": 1, "secure": False},
        {"ssid": "", "rssi": -20, "ch": 1},
        "nonsense",
        {"ssid": "Rye Loft", "rssi": -60, "ch": 1, "secure": True},
    ]

    def test_a_scan_is_read_strongest_first_each_name_once(self):
        seen = wifi_known.read_scan(self.SCAN, ["Rye Loft"])

        assert [s.ssid for s in seen] == ["Corner Cafe", "Rye Loft 5G", "Rye Loft", "Library Free"]
        assert [s.known for s in seen] == [False, False, True, False]
        assert seen[2].rssi == -48 and seen[3].secure is False

    def test_a_known_24ghz_network_beats_a_stronger_5ghz_one(self):
        seen = wifi_known.read_scan(self.SCAN, ["Rye Loft", "Rye Loft 5G"])
        assert wifi_known.best(seen).ssid == "Rye Loft"

    def test_5ghz_is_taken_when_it_is_all_that_is_known(self):
        seen = wifi_known.read_scan(self.SCAN, ["Rye Loft 5G"])
        assert wifi_known.best(seen).ssid == "Rye Loft 5G"

    def test_among_known_24ghz_the_strongest(self):
        seen = [Seen("A", -70, 1, True, True), Seen("B", -50, 11, True, True)]
        assert wifi_known.best(seen).ssid == "B"

    def test_nothing_known_is_nothing_chosen(self):
        assert wifi_known.best(wifi_known.read_scan(self.SCAN, ["Granary Guest"])) is None
        assert wifi_known.read_scan(None) == []

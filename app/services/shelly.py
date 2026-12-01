"""A Shelly smart plug on the LAN: is it on, and switch it.

The proofing box's heater is plugged into a Shelly Plug (Gen2 and later,
Gen4 included), which answers a small RPC over plain HTTP on the local
network. This is the whole of what Zakvaska says to it, and it is two
questions long:

- `Switch.GetStatus`: is the relay on, what is it drawing, how warm is the
  plug itself.
- `Switch.Set`: turn the relay on or off. An ON may carry `toggle_after`,
  the plug's own flip-back timer: it turns itself off again that many
  seconds later unless another ON arrives first. That timer is the watchdog
  (see `services/heater.py`); it runs in the plug, so it holds when this
  process has died.

**Only those two methods exist here, and none may be added lightly.** No
reboot, no factory reset, no firmware update, no configuration writes: the
address is checked so that nothing typed into the settings box can turn a
status request into one, and the path is built here, never passed in.

Like the phone push it is fenced in: a three-second timeout, every failure
raised as one `ShellyError` with a sentence fit to show the baker, and one
function, `http_get`, that touches the network. Tests replace it.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

#: How long one request may take. The scheduler tick waits on it.
TIMEOUT_S = 3
#: The plug has one relay.
SWITCH_ID = 0

# An IPv4 address or a host name, and nothing else: no scheme, no path, no
# query, no user, no spaces. A label is letters, digits and hyphens.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
_ALL_DIGITS = re.compile(r"[0-9.]+")
_ADDRESS = re.compile(r"(?P<host>[A-Za-z0-9.-]{1,253})(?::(?P<port>[0-9]{1,5}))?")


class ShellyError(Exception):
    """The plug could not be asked or did not answer sensibly."""


@dataclass(frozen=True)
class ShellyStatus:
    on: bool
    #: Watts through the relay now, where the plug measures it.
    power_w: float | None = None
    #: The plug's own temperature, in Celsius. Not the box's.
    temp_c: float | None = None


def clean_address(raw: str | None) -> str:
    """The plug's address as it may be used, or ShellyError.

    `192.168.1.40`, `shelly-box.local`, either with `:port`. Checked before
    any request is made, every time one is made.
    """
    value = (raw or "").strip()
    match = _ADDRESS.fullmatch(value)
    if match is None:
        raise ShellyError(
            "The plug's address is an IP address or a name, like 192.168.1.40"
        )
    host, port = match.group("host"), match.group("port")
    if not _HOST.fullmatch(host):
        raise ShellyError(
            "The plug's address is an IP address or a name, like 192.168.1.40"
        )
    if _ALL_DIGITS.fullmatch(host):
        parts = host.split(".")
        if len(parts) != 4 or any(len(p) > 3 or int(p) > 255 for p in parts):
            raise ShellyError("That is not an IP address: four numbers up to 255")
    if port is not None and not 1 <= int(port) <= 65535:
        raise ShellyError("That port is not one a plug can listen on")
    return value


def http_get(url: str, timeout: float) -> bytes:
    """The one function that touches the network. Tests replace it."""
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.read()
    except urllib.error.HTTPError as exc:
        raise ShellyError(f"the plug answered {exc.code}") from None
    except TimeoutError:
        raise ShellyError(f"no answer from the plug within {timeout:g} seconds") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ShellyError(
                f"no answer from the plug within {timeout:g} seconds"
            ) from None
        raise ShellyError(f"could not reach the plug ({exc.reason})") from None
    except (OSError, ValueError) as exc:
        raise ShellyError(f"could not reach the plug ({exc})") from None


def _call(ip: str, method: str, query: str) -> dict:
    """One RPC. `method` and `query` come only from this module."""
    address = clean_address(ip)
    url = f"http://{address}/rpc/{method}?{query}"
    try:
        body = http_get(url, TIMEOUT_S)
    except ShellyError:
        raise
    except Exception as exc:  # noqa: BLE001 - nothing here may take the tick down
        raise ShellyError(f"could not ask the plug ({type(exc).__name__})") from None
    try:
        answer = json.loads(body)
    except (TypeError, ValueError):
        raise ShellyError("the plug's answer was not JSON") from None
    if not isinstance(answer, dict):
        raise ShellyError("the plug's answer was not what a Shelly sends")
    if "code" in answer and "message" in answer:
        raise ShellyError(f"the plug refused it ({str(answer['message'])[:80]})")
    return answer


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def status(ip: str) -> ShellyStatus:
    """Whether the relay is on. Raises ShellyError; never anything else."""
    answer = _call(ip, "Switch.GetStatus", f"id={SWITCH_ID}")
    output = answer.get("output")
    if not isinstance(output, bool):
        raise ShellyError("the plug did not say whether it is on")
    temperature = answer.get("temperature")
    return ShellyStatus(
        on=output,
        power_w=_number(answer.get("apower")),
        temp_c=_number(temperature.get("tC")) if isinstance(temperature, dict) else None,
    )


def switch(ip: str, on: bool, auto_off_s: int | None = None) -> None:
    """Turn the relay on or off. Raises ShellyError; never anything else.

    `auto_off_s` goes with an ON only: the plug turns itself off again after
    that many seconds unless it is told ON again first.
    """
    query = f"id={SWITCH_ID}&on={'true' if on else 'false'}"
    if on and auto_off_s is not None:
        seconds = int(auto_off_s)
        if seconds <= 0:
            raise ShellyError("the auto-off time must be a positive number of seconds")
        query += f"&toggle_after={seconds}"
    answer = _call(ip, "Switch.Set", query)
    if "was_on" not in answer:
        raise ShellyError("the plug did not confirm the switch")

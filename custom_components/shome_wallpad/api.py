"""Async client for the unofficial sHome (Samsung SDS / Zigbang) cloud API.

Only depends on aiohttp so that check_shome.py can use it without Home Assistant.
Protocol knowledge comes from ripe-avocado/shome_ha (MIT); see README.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import aiohttp

BASE_URL = "https://shome-api.samsung-ihp.com/"
SALT = "IHRESTAPI"

LIGHT = "light"
HEAT = "heat"
COOL = "cool"
OUTLET = "outlet"
DOOR = "door"
MASTER = "master"

# Newer ("MHPS") homes: API path -> (kind, inventory prefix)
MHPS_TYPES = {
    "light": (LIGHT, "jm"),
    "dimming": (LIGHT, "dm"),
    "sensitive_light": (LIGHT, "sjm"),
    "boiler/bl": (HEAT, "bl"),
    "boiler/br": (HEAT, "br"),
    "aircon": (COOL, "ac"),
    "outswitch": (MASTER, "os"),
}
# Older homes: thngModelTypeId -> (kind, API path)
LEGACY_IDS = {
    "TD00000069": (LIGHT, "light"),
    "TD00000072": (COOL, "aircon"),
    "TD00000075": (HEAT, "heater"),
    "TE00000075": (OUTLET, "smartConcent"),
}
LEGACY_NAMES = {
    "LIGHT": (LIGHT, "light"),
    "AIRCON": (COOL, "aircon"),
    "HEATER": (HEAT, "heater"),
    "DOORLOCK": (DOOR, "doorlocks"),
}
TEMP_RANGE = {HEAT: (5, 40), COOL: (18, 30)}

RESCAN_POLLS = 20
RETRY_DELAY = 1.0
INVENTORY_TTL = 1800
MIN_LOGIN_GAP = 60

# user id -> monotonic time until which the server refuses logins. Kept at module level
# because retrying during a lockout restarts the server's timer, even across reloads.
_LOCKED_UNTIL: dict[str, float] = {}


class ShomeError(Exception):
    """Request failed; worth retrying later."""


class ShomeForbidden(ShomeError):
    """Rejected even with a brand-new token, so this home does not have the feature."""


class ShomeAuthError(ShomeError):
    """The account details are wrong and must be entered again."""


class ShomeLocked(ShomeError):
    """Logins are temporarily blocked."""


@dataclass(frozen=True)
class Device:
    """One controllable thing."""

    kind: str
    dtype: str
    address: str
    name: str
    parent: str = ""
    on: bool | None = None
    current: float | None = None
    target: float | None = None

    @property
    def key(self) -> str:
        return f"{self.dtype}:{self.parent}:{self.address}"


@dataclass
class Snapshot:
    """Everything known after one poll."""

    devices: dict[str, Device] = field(default_factory=dict)
    unsupported: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def hash_password(password: str) -> str:
    """The server only ever receives this hash, so the plain password is never stored."""
    return hashlib.sha512(password.encode()).hexdigest()


def device_id_for(user_id: str) -> str:
    """Stable ID, because an account may only register eight mobile devices."""
    return hashlib.sha256(f"shome_wallpad:{user_id}".encode()).hexdigest()[:16]


def signed(query: dict[str, str] | None, *path_values: str) -> dict[str, str]:
    params = dict(query or {})
    params["createDate"] = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    text = SALT + "".join(path_values) + "".join(params.values())
    params["hashData"] = hashlib.sha512(text.encode()).hexdigest()
    return params


def _id(value: Any) -> str | None:
    text = "" if value is None else str(value)
    return text if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", text) else None


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _temperature(value: Any) -> float | None:
    # Panels report 0 when they have no reading.
    number = _number(value)
    return number if number is not None and 0 < number <= 60 else None


def _power(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("on", "true"):
        return True
    if text in ("off", "false"):
        return False
    number = _number(value)
    return None if number is None else number != 0


def _rows(data: dict, name: str) -> list[dict]:
    rows = data.get(name)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def classify_legacy(item: dict) -> tuple[str, str] | None:
    """Return (kind, API path) for a thing in an older home."""
    if found := LEGACY_IDS.get(str(item.get("thngModelTypeId"))):
        return found
    type_name = _text(item.get("thngModelTypeName"))
    if found := LEGACY_NAMES.get(type_name.upper()):
        return found
    if "콘센트" in type_name or "대기전력" in type_name:
        return OUTLET, "smartConcent"
    if "도어락" in type_name or "도어록" in type_name:
        return DOOR, "doorlocks"
    return None


class ShomeApi:
    """Client for one account. The session must keep cookies between requests."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        user_id: str,
        password_hash: str,
        *,
        base_url: str = BASE_URL,
    ) -> None:
        self._session = session
        self._user_id = user_id
        self._password_hash = password_hash
        self._base_url = base_url
        self._token: str | None = None
        self._login_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._last_login = -math.inf
        self._wallpad: str | None = None
        self._forbidden: set[str] = set()
        self._polls = 0
        self._present: set[str] = set()
        self._things: list[dict] = []
        self._things_at = -math.inf
        self.is_mhps: bool | None = None

    # -- transport ---------------------------------------------------------

    async def _send(self, method: str, path: str, params: dict[str, str]) -> tuple[int, dict]:
        """Send one request at a time.

        At least one real home randomly loses device types when requests overlap.
        """
        async with self._send_lock:
            return await self._send_now(method, path, params)

    async def _send_now(
        self, method: str, path: str, params: dict[str, str]
    ) -> tuple[int, dict]:
        headers = {
            "X-APP-VERSION": "3.1.48",
            "X-OS-TYPE": "ANDROID",
            "X-OS-VERSION": "13",
            "X-DEVICE-MODEL": "home-assistant",
            "Accept-Language": "ko",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        # Errors never include the URL: its query string carries the credentials.
        try:
            async with self._session.request(
                method,
                self._base_url + path,
                params=params,
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=12),
            ) as response:
                status = response.status
                body = await response.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise ShomeError(f"sHome 서버에 연결할 수 없습니다 ({type(err).__name__})") from None
        if status == 401:
            return status, {}
        if not 200 <= status < 300:
            raise ShomeError(f"sHome 서버 오류 (HTTP {status})")
        if not body.strip():
            return status, {}
        try:
            data = json.loads(body)
        except ValueError:
            raise ShomeError("sHome 응답을 해석할 수 없습니다") from None
        return status, data if isinstance(data, dict) else {}

    async def login(self) -> None:
        wait = _LOCKED_UNTIL.get(self._user_id, 0) - time.monotonic()
        if wait > 0:
            raise ShomeLocked(f"로그인이 잠겨 있습니다. 약 {math.ceil(wait / 60)}분 뒤에 다시 시도합니다")

        self._token = None
        self._last_login = time.monotonic()
        # Older homes need the session cookies this call sets.
        try:
            await self._send(
                "GET",
                "v18/users/checkAppVersion",
                signed({"appName": "SHOME", "osType": "ANDROID", "currentVersion": "30148"}),
            )
        except ShomeError:
            pass

        status, data = await self._send(
            "PUT",
            "v18/users/login",
            signed(
                {
                    "userId": self._user_id,
                    "password": self._password_hash,
                    "mobileDeviceIdno": device_id_for(self._user_id),
                    "appRegstId": "",
                    "language": "KOR",
                }
            ),
        )
        token = data.get("accessToken")
        if isinstance(token, str) and token:
            self._token = token
            self._wallpad = _id(data.get("ihdId"))
            self.is_mhps = _power(data.get("isMhpsUser")) is True
            return

        result = str(data.get("result"))
        minutes = _number(data.get("loginLimitTimeCeil")) or 0
        if result in ("1", "2") or minutes > 0:
            minutes = minutes if minutes > 0 else 10
            _LOCKED_UNTIL[self._user_id] = time.monotonic() + (minutes + 1) * 60
            raise ShomeLocked(f"로그인이 잠겼습니다. 약 {math.ceil(minutes)}분 뒤에 다시 시도하세요")
        if result == "3" or status == 401:
            raise ShomeAuthError("아이디 또는 비밀번호가 맞지 않습니다")
        if result == "4":
            raise ShomeAuthError("등록 가능한 모바일 기기 수(8대)를 넘었습니다. 앱에서 기기를 정리하세요")
        if result == "5":
            raise ShomeAuthError("sHome 앱에서 재가입이나 비밀번호 재설정이 필요합니다")
        raise ShomeError(f"로그인에 실패했습니다 (코드 {result})")

    async def _request(
        self, method: str, path: str, *path_values: str, query: dict[str, str] | None = None
    ) -> dict:
        if self._token is None:
            async with self._login_lock:
                if self._token is None:
                    await self.login()
        used = self._token
        status, data = await self._send(method, path, signed(query, *path_values))
        if status != 401:
            return data

        async with self._login_lock:
            if self._token == used:
                if time.monotonic() - self._last_login < MIN_LOGIN_GAP:
                    # The token was just issued, so logging in again would not help.
                    raise ShomeForbidden("이 기능을 사용할 권한이 없습니다")
                await self.login()
        status, data = await self._send(method, path, signed(query, *path_values))
        if status == 401:
            raise ShomeForbidden("이 기능을 사용할 권한이 없습니다")
        return data

    # -- reading -----------------------------------------------------------

    async def poll(self, previous: Snapshot | None = None) -> Snapshot:
        """Read all devices. Groups that fail keep their previous values."""
        if self._token is None:
            async with self._login_lock:
                if self._token is None:
                    await self.login()
        old = previous or Snapshot()
        snapshot = await (self._poll_mhps(old) if self.is_mhps else self._poll_legacy(old))
        self._polls += 1
        return snapshot

    async def _gather(self, jobs: dict[Any, Any]) -> dict[Any, Any]:
        """Run several reads, keeping errors as results."""
        results = await asyncio.gather(*jobs.values(), return_exceptions=True)
        for result in results:
            if isinstance(result, (ShomeAuthError, ShomeLocked)) or (
                isinstance(result, BaseException) and not isinstance(result, ShomeError)
            ):
                raise result
        return dict(zip(jobs, results, strict=True))

    async def _mhps_get(self, path: str, *path_values: str) -> dict:
        return await self._request("GET", f"v18/mhps/auth/device/{path}", *path_values)

    async def _poll_mhps(self, old: Snapshot) -> Snapshot:
        if not self._things or time.monotonic() - self._things_at > INVENTORY_TTL:
            try:
                self._things = _rows(await self._mhps_get("all_list"), "deviceList")
                self._things_at = time.monotonic()
            except (ShomeAuthError, ShomeLocked):
                raise
            except ShomeError:
                pass  # Only used for names.
        names = {
            str(item.get("id")): " ".join(
                dict.fromkeys(filter(None, (_text(item.get("location")), _text(item.get("name")))))
            )
            for item in self._things
        }

        prefixes = {
            match.group()
            for item in self._things
            if (match := re.match(r"[a-z]+", str(item.get("id"))))
        }
        expected = [dtype for dtype, (_, prefix) in MHPS_TYPES.items() if prefix in prefixes]
        if expected:
            types = expected
        else:
            full = not self._present or self._polls % RESCAN_POLLS == 0
            types = [
                dtype
                for dtype in MHPS_TYPES
                if dtype not in self._forbidden and (full or dtype in self._present)
            ]
        replies = await self._gather(
            {dtype: self._mhps_rows(dtype, dtype in expected) for dtype in types}
        )
        devices = dict(old.devices)
        errors = [reply for reply in replies.values() if isinstance(reply, ShomeError)]
        failed = []
        for dtype, reply in replies.items():
            if isinstance(reply, ShomeForbidden) and not expected:
                self._forbidden.add(dtype)
                continue
            if isinstance(reply, ShomeError):
                failed.append(dtype)
                self._present.add(dtype)  # Ask again on the next poll.
                continue
            kind, prefix = MHPS_TYPES[dtype]
            for row in reply:
                address = _id(row.get("address"))
                if address is None:
                    continue
                self._present.add(dtype)
                name = _mhps_name(kind, address, names.get(prefix + address))
                device = _mhps_device(kind, dtype, address, name, row)
                devices[device.key] = device
        if errors and len(errors) == len(replies):
            self._forbidden.clear()
            raise errors[0]
        unsupported = sorted(prefixes - {prefix for _, prefix in MHPS_TYPES.values()})
        return Snapshot(devices, unsupported, failed)

    async def _mhps_rows(self, dtype: str, expected: bool) -> list[dict]:
        """Read one device type, retrying once if a type that must exist is missing."""
        for attempt in range(2):
            try:
                rows = _rows(await self._mhps_get(f"{dtype}/all_state"), "deviceList")
            except (ShomeAuthError, ShomeLocked):
                raise
            except ShomeError:
                if attempt or not expected:
                    raise
            else:
                if rows or not expected:
                    return rows
            if not attempt:
                await asyncio.sleep(RETRY_DELAY)
        raise ShomeError(f"{dtype} 목록이 비어 있습니다")

    async def _read_things(self) -> list[dict]:
        if not self._wallpad:
            raise ShomeError("계정에 연결된 월패드 정보를 찾을 수 없습니다")
        things: list[dict] = []
        while len(things) < 120:
            # The first page must be requested without paging parameters.
            page = {"offset": str(len(things)), "limit": "3"} if things else None
            data = await self._request(
                "GET", f"v16/settings/{self._wallpad}/devices/", self._wallpad, query=page
            )
            rows = _rows(data, "deviceList")
            things += rows
            paging = data.get("pagination")
            total = _number(paging.get("total")) if isinstance(paging, dict) else None
            if not rows or total is None or len(things) >= total:
                break
        return things

    async def _poll_legacy(self, old: Snapshot) -> Snapshot:
        # Outlets only report their state in the inventory, so then read it every time.
        has_outlet = any((classify_legacy(item) or ("",))[0] == OUTLET for item in self._things)
        if not self._things or has_outlet or time.monotonic() - self._things_at > INVENTORY_TTL:
            try:
                self._things = await self._read_things()
                self._things_at = time.monotonic()
            except (ShomeAuthError, ShomeLocked):
                raise
            except ShomeError:
                if not self._things:
                    raise

        devices = dict(old.devices)
        groups: dict[tuple[str, str, str], Any] = {}
        unsupported: set[str] = set()
        for item in self._things:
            found = classify_legacy(item)
            thing = _id(item.get("thngId"))
            if found is None or thing is None:
                unsupported.add(
                    f"{_text(item.get('thngModelTypeName')) or '?'} ({item.get('thngModelTypeId')})"
                )
                continue
            kind, dtype = found
            if kind in (OUTLET, DOOR):
                name = _text(item.get("nickname")) or _LABELS[kind]
                on = _power(item.get("onoff")) if kind == OUTLET else None
                device = Device(kind, dtype, thing, name, on=on)
                devices[device.key] = device
            else:
                groups[(kind, dtype, thing)] = self._legacy_state(dtype, thing)

        replies = await self._gather(groups)
        errors = [reply for reply in replies.values() if isinstance(reply, ShomeError)]
        if errors and len(errors) == len(replies):
            raise errors[0]
        for (kind, dtype, thing), reply in replies.items():
            if isinstance(reply, ShomeError):
                continue
            for row in reply:
                if device := _legacy_device(kind, dtype, thing, row):
                    devices[device.key] = device
        return Snapshot(devices, sorted(unsupported))

    async def _legacy_state(self, dtype: str, thing: str) -> list[dict]:
        data = await self._request("GET", f"v18/settings/{dtype}/{thing}", thing)
        return _rows(data, "deviceInfoList")

    # -- control -----------------------------------------------------------

    async def set_power(self, device: Device, on: bool) -> None:
        address, value = device.address, "1" if on else "0"
        if device.kind == DOOR:
            raise ValueError("doors have no power state")
        if device.kind == OUTLET:
            word = "on" if on else "off"
            await self._request(
                "PUT", f"v16/settings/smartConcent/{address}/{word}", address, word
            )
        elif device.parent:
            await self._legacy_set(device, "on-off", "ON" if on else "OFF")
        elif device.kind == MASTER:
            gas, extinguisher = await self._entrance_valves(address)
            await self._mhps_get(
                f"outswitch/{address}/power/{value}/{gas}/{extinguisher}",
                address,
                value,
                gas,
                extinguisher,
            )
        elif device.dtype == "boiler/bl":
            water = await self._hot_water(address)
            await self._mhps_get(f"boiler/bl/{address}/power/{value}/{water}", address, value, water)
        else:
            await self._mhps_get(f"{device.dtype}/{address}/power/{value}", address, value)

    async def _entrance_valves(self, address: str) -> tuple[str, str]:
        """This command also sets the gas and extinguisher valves; keep them as they are."""
        reply = await self._mhps_get("outswitch/all_state")
        for row in _rows(reply, "deviceList"):
            if _id(row.get("address")) == address:
                values = []
                for name in ("gv01", "fe01"):
                    value = row.get(name)
                    # Homes without the valve omit it; "1" means open, so nothing is shut off.
                    on = True if value in (None, "") else _power(value)
                    if on is None:
                        break
                    values.append("1" if on else "0")
                else:
                    return values[0], values[1]
        raise ShomeError("현관 스위치 상태를 확인할 수 없어 일괄소등을 바꾸지 않았습니다")

    async def _hot_water(self, address: str) -> str:
        """This command also sets hot water, so read it first to leave it unchanged."""
        reply = await self._mhps_get("boiler/bl/all_state")
        for row in _rows(reply, "deviceList"):
            if _id(row.get("address")) == address:
                value = row.get("powerWater")
                if value in (None, ""):
                    return "0"  # Heating-only panel.
                if (on := _power(value)) is not None:
                    return "1" if on else "0"
        raise ShomeError("온수 상태를 확인할 수 없어 난방 전원을 바꾸지 않았습니다")

    async def set_temperature(self, device: Device, degrees: int) -> None:
        low, high = TEMP_RANGE[device.kind]
        if not low <= degrees <= high:
            raise ValueError("temperature out of range")
        value = str(degrees)
        if device.parent:
            await self._legacy_set(device, "temperature", value)
            return
        name = "heatingdesireroom" if device.kind == HEAT else "desiretemp"
        await self._mhps_get(
            f"{device.dtype}/{device.address}/one_function/{name}/{value}",
            device.address,
            name,
            value,
        )

    async def _legacy_set(self, device: Device, action: str, value: str) -> None:
        await self._request(
            "PUT",
            f"v18/settings/{device.dtype}/{device.parent}/{device.address}/{action}",
            device.parent,
            device.address,
            query={"state": value},
        )

    async def open_door(self, device: Device) -> None:
        if device.kind != DOOR:
            raise ValueError("not a door")
        await self._request(
            "PUT",
            f"v16/settings/doorlocks/{device.address}/open-mode",
            device.address,
            query={"pin": ""},
        )


_LABELS = {LIGHT: "조명", HEAT: "난방", COOL: "에어컨", OUTLET: "콘센트", DOOR: "현관문", MASTER: "현관 일괄 조명"}


def _mhps_name(kind: str, address: str, name: str | None) -> str:
    """Heating and the entrance switch are registered under just a room name."""
    label = _LABELS[kind]
    if kind == MASTER:
        return label if address == "01" else f"{label} {address}"
    if not name:
        return f"{label} {address}"
    return name if kind == LIGHT or label in name else f"{name} {label}"


def _mhps_device(kind: str, dtype: str, address: str, name: str, row: dict) -> Device:
    device = Device(kind, dtype, address, name)
    if kind == HEAT:
        return replace(
            device,
            on=_power(row.get("powerRoom" if dtype == "boiler/bl" else "power")),
            current=_temperature(row.get("heatingRoom")),
            target=_temperature(row.get("heatingDesireRoom")),
        )
    if kind == COOL:
        return replace(
            device,
            on=_power(row.get("power")),
            current=_temperature(row.get("currentTemp")),
            target=_temperature(row.get("desireTemp")),
        )
    if kind == MASTER:
        return replace(device, on=_power(row.get("jm00")))
    on = _power(row.get("power"))
    return replace(device, on=_power(row.get("level")) if on is None else on)


def _legacy_device(kind: str, dtype: str, thing: str, row: dict) -> Device | None:
    address = _id(row.get("deviceId"))
    if address is None:
        return None
    name = _text(row.get("nickname")) or f"{_LABELS[kind]} {address}"
    device = Device(kind, dtype, address, name, parent=thing, on=_power(row.get("deviceStatus")))
    if kind == LIGHT:
        return device
    return replace(
        device,
        current=_temperature(row.get("currentTemp")),
        target=_temperature(row.get("setTemp")),
    )

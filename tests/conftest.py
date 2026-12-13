import asyncio
import hashlib
import sys
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).parent.parent))
from custom_components.shome_wallpad import api as shome  # noqa: E402

PASSWORD = "fixture-password"


class FakeCloud:
    """Imitates the sHome server and checks every request signature."""

    def __init__(self, mhps):
        self.mhps = mhps
        self.token = "t0"
        self.logins = 0
        self.login_reply = None
        self.down = False
        self.commands = []
        self.forbidden = set()
        self.things = [{"id": "jm01", "name": "천장", "location": "거실"}, {"id": "bl01", "name": "거실"}, {"id": "os01", "name": "거실"}, {"id": "vf01"}]
        self.busy = 0
        self.max_busy = 0
        self.empty_once = set()
        self.light = {"11": 0, "12": 1}
        self.heat = {"on": 1, "target": 22, "water": 1}
        self.outlet = "on"
        self.entrance = {"address": "01", "jm00": 1, "gv01": 0}

    def signature_ok(self, request, *path_values):
        values = [v for k, v in request.query.items() if k != "hashData"]
        text = "IHRESTAPI" + "".join(path_values) + "".join(values)
        return request.query["hashData"] == hashlib.sha512(text.encode()).hexdigest()

    async def handle(self, request):
        """Like the real server, lose data when requests overlap."""
        self.busy += 1
        self.max_busy = max(self.max_busy, self.busy)
        try:
            await asyncio.sleep(0.005)
            self.overlap = self.busy > 1
            return await self.reply(request)
        finally:
            self.busy -= 1

    async def reply(self, request):
        path = request.path.strip("/")
        if self.down:
            return web.Response(status=503)
        if path == "v18/users/checkAppVersion":
            assert self.signature_ok(request)
            reply = web.json_response({})
            reply.set_cookie("JSESSIONID", "cookie")
            return reply
        if path == "v18/users/login":
            assert self.signature_ok(request)
            assert request.query["password"] == hashlib.sha512(PASSWORD.encode()).hexdigest()
            self.logins += 1
            if self.login_reply:
                return web.json_response(self.login_reply)
            self.token = f"t{self.logins}"
            return web.json_response(
                {"accessToken": self.token, "ihdId": "WP1", "isMhpsUser": int(self.mhps), "result": 0}
            )
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        parts = path.split("/")
        return web.json_response(self.mhps_call(request, parts) if self.mhps else self.legacy(request, parts))

    def legacy(self, request, p):
        assert request.cookies.get("JSESSIONID") == "cookie"
        if p[:2] == ["v16", "settings"] and p[-1] == "devices":
            assert self.signature_ok(request, "WP1")
            things = [
                {"thngId": "L1", "thngModelTypeId": "TD00000069", "thngModelTypeName": "LIGHT"},
                {"thngId": "H1", "thngModelTypeId": "TD00000075"},
                {"thngId": "O1", "thngModelTypeId": "TE00000075", "nickname": "거실 콘센트", "onoff": self.outlet},
                {"thngId": "D1", "thngModelTypeId": "X", "thngModelTypeName": "DOORLOCK", "nickname": "현관문"},
                {"thngId": "Z1", "thngModelTypeId": "TD00000078", "thngModelTypeName": "MOTION"},
            ]
            offset = int(request.query.get("offset", 0))
            return {"deviceList": things[offset : offset + 3], "pagination": {"total": 5}}
        if request.method == "GET":
            assert self.signature_ok(request, p[3])
            if p[2] == "light":
                return {"deviceInfoList": [
                    {"deviceId": int(k), "nickname": f"조명{k}", "deviceStatus": v} for k, v in self.light.items()
                ]}
            return {"deviceInfoList": [{"deviceId": 1, "nickname": "방", "deviceStatus": self.heat["on"],
                                        "currentTemp": 24, "setTemp": self.heat["target"]}]}
        state = request.query.get("state")
        if p[2] in ("light", "heater"):
            assert self.signature_ok(request, p[3], p[4])
        self.commands.append(("/".join(p[2:]), state))
        if p[2] == "light":
            self.light[p[4]] = int(state == "ON")
        elif p[2] == "heater":
            self.heat["on" if p[5] == "on-off" else "target"] = (
                int(state == "ON") if p[5] == "on-off" else int(state)
            )
        elif p[2] == "smartConcent":
            assert self.signature_ok(request, p[3], p[4])
            self.outlet = p[4]
        elif p[2] == "doorlocks":
            assert self.signature_ok(request, p[3])
        return {}

    def mhps_call(self, request, p):
        rest = p[4:]
        if rest == ["all_list"]:
            return {"deviceList": self.things}
        if rest[-1] == "all_state":
            assert self.signature_ok(request)
            dtype = "/".join(rest[:-1])
            if self.overlap or dtype in self.empty_once:
                self.empty_once.discard(dtype)
                return {"deviceList": []}
            if dtype in self.forbidden:
                raise web.HTTPUnauthorized
            if dtype == "light":
                return {"deviceList": [{"address": "01", "power": self.light["11"]}]}
            if dtype == "boiler/bl":
                return {"deviceList": [{"address": "01", "powerRoom": self.heat["on"], "powerWater": self.heat["water"],
                                        "heatingRoom": 21, "heatingDesireRoom": self.heat["target"]}]}
            if dtype == "outswitch":
                return {"deviceList": [self.entrance]}
            return {"deviceList": []}
        self.commands.append(("/".join(rest), None))
        if rest[0] == "light":
            assert self.signature_ok(request, rest[1], rest[3])
            self.light["11"] = int(rest[3])
        elif rest[0] == "outswitch":
            assert self.signature_ok(request, rest[1], *rest[3:])
            self.entrance["jm00"] = int(rest[3])
        elif rest[3] == "power":
            assert self.signature_ok(request, rest[2], rest[4], rest[5])
            self.heat["on"], self.heat["water"] = int(rest[4]), int(rest[5])
        else:
            assert self.signature_ok(request, rest[2], rest[4], rest[5])
            self.heat["target"] = int(rest[5])
        return {}


@pytest.fixture
def mhps():
    return False


@pytest.fixture
async def cloud(mhps, monkeypatch, socket_enabled):
    fake = FakeCloud(mhps)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    monkeypatch.setattr(shome.ShomeApi.__init__, "__kwdefaults__", {"base_url": str(server.make_url("/"))})
    # HA's cookie jar ignores cookies from bare IP addresses; the real host is a name.
    from http.cookies import SimpleCookie

    original = shome.ShomeApi.__init__

    def init(self, session, *args, **kwargs):
        original(self, session, *args, **kwargs)
        session._cookie_jar._unsafe = True

    monkeypatch.setattr(shome.ShomeApi, "__init__", init)
    shome._LOCKED_UNTIL.clear()
    monkeypatch.setattr(shome, "RETRY_DELAY", 0)
    yield fake
    await server.close()


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    return

#!/usr/bin/env python3
"""sHome 계정으로 로그인해 기기 목록만 읽습니다. 아무것도 제어하지 않습니다."""

import asyncio
import getpass
import importlib.util
import sys
from pathlib import Path

import aiohttp

path = Path(__file__).parent / "custom_components/shome_wallpad/api.py"
spec = importlib.util.spec_from_file_location("shome_api", path)
api = importlib.util.module_from_spec(spec)
sys.modules["shome_api"] = api
spec.loader.exec_module(api)


async def diagnose(client) -> list[str]:
    """종류별로 서버가 무엇을 돌려주는지 읽습니다. "없음"과 "읽기 실패"를 구분하기 위한 것입니다."""
    lines = []

    async def read(label, request, show):
        try:
            rows = api._rows(await request, "deviceList")
        except api.ShomeForbidden:
            lines.append(f"  {label}: 권한 없음(401)")
        except api.ShomeError as err:
            lines.append(f"  {label}: 실패 - {err}")
        else:
            lines.append(f"  {label}: {len(rows)}개 " + "; ".join(show(row) for row in rows))

    def state(row):
        return ", ".join(f"{k}={row[k]}" for k in row if k in STATE_FIELDS)

    await read("기기 목록", client._mhps_get("all_list"),
               lambda r: f"{r.get('id')}({r.get('location') or '-'}/{r.get('name') or '-'})")
    for dtype in [*api.MHPS_TYPES, "fan", "curtain", "gasvalve"]:
        await read(dtype, client._mhps_get(f"{dtype}/all_state"), state)
    if client._wallpad:
        await read("구형 방식 목록",
                   client._request("GET", f"v16/settings/{client._wallpad}/devices/", client._wallpad),
                   lambda r: f"{r.get('thngModelTypeName')}({r.get('thngModelTypeId')})")
    return lines


STATE_FIELDS = {
    "address", "power", "level", "powerRoom", "powerWater", "heatingRoom", "heatingDesireRoom",
    "currentTemp", "desireTemp", "jm00", "gv01", "fe01",
}


async def main() -> int:
    user_id = input("sHome 아이디: ").strip()
    password = getpass.getpass("sHome 비밀번호 (화면에 표시되지 않음): ")
    async with aiohttp.ClientSession() as session:
        client = api.ShomeApi(session, user_id, api.hash_password(password))
        try:
            snapshot = await client.poll()
        except api.ShomeError as err:
            print(f"실패: {err}")
            return 1
        details = await diagnose(client) if client.is_mhps else []
    print(f"\n로그인 성공. 세대 유형: {'신형(MHPS)' if client.is_mhps else '구형(레거시)'}")
    print(f"제어할 수 있는 기기 {len(snapshot.devices)}개")
    for device in snapshot.devices.values():
        state = {True: "켜짐", False: "꺼짐", None: "상태 모름"}[device.on]
        temperature = f", 현재 {device.current}도, 설정 {device.target}도" if device.kind in (api.HEAT, api.COOL) else ""
        print(f"  [{device.kind}] {device.name}: {state}{temperature}")
    if snapshot.unsupported:
        print("아직 지원하지 않는 기기 종류:", ", ".join(snapshot.unsupported))
    if snapshot.failed:
        print("이번에 읽지 못한 종류:", ", ".join(snapshot.failed))
    if details:
        print("\n진단 정보:")
        print("\n".join(details))
    return 0


sys.exit(asyncio.run(main()))

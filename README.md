# sHome Wallpad (Home Assistant 통합)

Unofficial Home Assistant integration for Samsung SDS wallpads used with the Zigbang sHome app (lights, heating, AC).

직방 스마트홈(sHome) 앱과 같은 서버를 통해 삼성SDS 월패드를 제어합니다. 비공식이며 인터넷 연결이 필요합니다.

| 기능 | 구형 세대 | 신형 세대(MHPS) |
|---|---|---|
| 조명 켜기/끄기 | O | O |
| 난방 켜기/끄기, 온도 | O | O |
| 에어컨 | O | O |
| 현관 일괄 조명 스위치 | X | 실험적 |
| 벽면 콘센트 | 실험적 | X |
| 현관문 열기 (기본 꺼짐) | 실험적 | X |
| 초인종 알림, 방문자 사진 | X | X |

## 1. 먼저 확인 (읽기 전용)

```bash
uv run --no-project --with aiohttp python check_shome.py
```

sHome 계정으로 로그인해 세대 유형과 기기 목록만 출력합니다. 비밀번호는 저장하지 않습니다.

## 2. 설치 (HA 2026.12 이상)

**HACS:** HACS > 오른쪽 위 메뉴 > 사용자 지정 저장소에 `https://github.com/dduneon/ha-shome-wallpad`를 "Integration"으로 추가하고 설치한 뒤 HA를 재시작합니다.

**직접 설치:**
1. `custom_components/shome_wallpad` 폴더를 HA의 `/config/custom_components/` 안에 복사합니다.
2. HA를 재시작합니다.
3. 설정 > 기기 및 서비스 > 통합 구성요소 추가 > `sHome Wallpad`를 고르고 로그인합니다.

상태 확인 주기(기본 30초)와 현관문 버튼은 통합의 설정에서 바꿉니다.

## 보안

- HA에는 비밀번호 원문 대신 SHA-512 해시를 저장합니다. 다만 sHome 서버는 이 해시로 로그인을 받으므로, HA 백업 파일은 비밀번호처럼 다뤄야 합니다.
- 현관문 버튼을 켜면 HA를 쓸 수 있는 사람은 누구나 문을 열 수 있습니다.

## 출처

프로토콜과 요청 형식은 [ripe-avocado/shome_ha](https://github.com/ripe-avocado/shome_ha)(MIT, `THIRD_PARTY_LICENSE`)를 참고했습니다.
구형 세대 API는 layland/RamianShome, LuterGS/shome_ha_integration, homebridge-shome의 동작을 참고해 새로 작성했습니다.

## 테스트

```bash
pip install pytest-homeassistant-custom-component
pytest -o asyncio_mode=auto tests
```

난방 테스트 2개는 HA 2026.12의 새 온도 단위 API를 쓰므로, `pytest-homeassistant-custom-component`가 HA 2026.12 이상을 지원해야 통과합니다 (2026-12-14 기준 최신판은 HA 2026.10).

## 주의

삼성SDS, 직방과 관계없는 비공식 프로젝트입니다. 서버 동작이 바뀌면 언제든 멈출 수 있고, 사용에 따른 책임은 사용자에게 있습니다.

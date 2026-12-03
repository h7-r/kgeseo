"""시험운영 종료 판정과 종료 가드(STEP 23A, 설계 `docs/service_shutdown_design_v0.2.md`).

- 판정: `종료 = SERVICE_FORCE_ENDED or 지금 >= SERVICE_ENDS_AT`. 지금 시각은 요청마다 시계 의존성(`get_service_clock`)으로 읽는다 —
  재시작 없이 시각이 지나면 바뀐다. 시험은 이 의존성만 바꾼다(가드를 끄는 길은 없다). 강제 종료 설정은 시작 때 읽는다.
- 응답: 410 `{"detail": {"code": "service_ended", "message": "시험운영이 종료되었습니다."}}` · `Cache-Control: no-store`(FE 계약 B4).
  다른 410(익명 세션 만료 `"Anonymous session has expired."`)과는 `detail.code` 로 가른다.
- 가드는 **요청 입구 판정**이다. 종료 직전에 가드를 지난 요청은 끝까지 처리된다(종료 뒤 쓰기 확인은 운영 절차 단계 5).
- 전역 미들웨어가 아니라 라우트 의존성(`require_service_active`)으로 붙인다. 순서는 Origin(403) → 종료(410) → IP 빈도(429) → 본문.
  예외 판단이 인증 뒤에 필요한 두 곳(이메일 로그인 · `GET /me`)은 핸들러 안에서 `is_service_ended` 로 본다.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, HTTPException, status

from app.core.config import KST, Settings, settings

SERVICE_ENDED_CODE = "service_ended"
SERVICE_ENDED_MESSAGE = "시험운영이 종료되었습니다."
ADMIN_ROLE = "admin"

ServiceClock = Callable[[], datetime]
ServicePhase = Literal["active", "ended"]


def system_clock() -> datetime:
    """실제 시각(UTC, 시간대 있음)."""
    return datetime.now(timezone.utc)


def get_service_clock() -> ServiceClock:
    """요청마다 쓸 시계. 운영은 실제 시각, 시험은 `app.dependency_overrides` 로 바꾼다."""
    return system_clock


def is_service_ended(now: datetime, config: Settings | None = None) -> bool:
    config = config or settings
    if now.tzinfo is None:
        raise ValueError("service clock must be timezone-aware")
    return config.service_force_ended or now >= config.service_ends_at


def service_phase(now: datetime, config: Settings | None = None) -> ServicePhase:
    return "ended" if is_service_ended(now, config) else "active"


def service_ends_at_kst(config: Settings | None = None) -> datetime:
    """공개 상태에 싣는 종료 시각(+09:00 표기). 강제 종료 중에도 설정값 그대로다."""
    return (config or settings).service_ends_at.astimezone(KST)


def service_ended_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_410_GONE,
        detail={"code": "service_ended", "message": SERVICE_ENDED_MESSAGE},
        headers={"Cache-Control": "no-store"},
    )


def is_admin_role(role: str | None) -> bool:
    return role == ADMIN_ROLE


async def require_service_active(
    clock: ServiceClock = Depends(get_service_clock),
) -> None:
    """종료 뒤 막는 라우트의 의존성. 인증 · 세션 · DB · 외부 호출보다 먼저 410 으로 끝낸다."""
    if is_service_ended(clock()):
        raise service_ended_error()

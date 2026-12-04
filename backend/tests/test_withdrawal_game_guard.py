"""회원 게임 쓰기 직전 탈퇴 확인(STEP 22) — MySQL 없이 보는 부분.

실제 잠금 · 경합(18 경우 · 게스트 · NPC 계산 · 같은 회원 · 로그인 겹침)은 `test_withdrawal_game_race_mysql.py` 가 격리 MySQL 로 본다.
여기서는 순서(회원 확인이 세션 잠금보다 먼저) · 오류 계약 · 승계 실패 분기 · NPC 재시도 분기만 본다.
"""

import asyncio
import logging

import pytest
from fastapi import Response
from starlette.requests import Request

from app.schemas.hint import HintUnlockRequest
from app.schemas.interaction import NavigateInteraction, NavigatePayload
from app.services import guest_session, npc_turn_service
from app.services.hint import unlock_hint
from app.services.interaction import process_interaction
from app.services.play_principal import (
    PLAY_LOGIN_REQUIRED,
    PlayPrincipal,
    member_user_id,
    play_login_required,
)
from app.services.play_session import PlaySessionNotFoundError
from app.services.user_session import WithdrawnAccountError


class FakeDb:
    """회원 확인(`db.scalar`) · 세션 잠금(`db.get`) · rollback 순서만 적는다."""

    def __init__(self, active: bool) -> None:
        self.active = active
        self.calls: list[str] = []

    async def scalar(self, statement):
        assert "app_users" in str(statement)  # 회원 행 잠금 읽기(`_active_flag`)
        self.calls.append("member")
        return self.active

    async def get(self, *args, **kwargs):
        self.calls.append("session_lock")
        return None  # 이어서 PlaySessionNotFoundError — 그 앞 순서만 본다

    async def rollback(self) -> None:
        self.calls.append("rollback")


def navigate() -> NavigateInteraction:
    return NavigateInteraction(
        client_event_id="11111111-1111-4111-8111-111111111111",
        interaction_type="navigate",
        target_id="Z2",
        zone_id="Z1",
        payload=NavigatePayload(),
    )


def hint_request() -> HintUnlockRequest:
    return HintUnlockRequest(
        client_event_id="22222222-2222-4222-8222-222222222222", target_level=1
    )


def run_interaction(db, member):
    return process_interaction(db, "s", navigate(), member_user_id=member)


def run_hint(db, member):
    return unlock_hint(
        db,
        "s",
        "PZ_A",
        hint_request(),
        hint_source=None,
        access_policy=None,
        member_user_id=member,
    )


@pytest.mark.parametrize(
    "run", [run_interaction, run_hint], ids=["interaction", "hint"]
)
def test_member_check_precedes_session_lock(run) -> None:
    db = FakeDb(active=True)
    with pytest.raises(PlaySessionNotFoundError):
        asyncio.run(run(db, "member-1"))
    assert db.calls == ["member", "session_lock", "rollback"]


@pytest.mark.parametrize(
    "run", [run_interaction, run_hint], ids=["interaction", "hint"]
)
def test_withdrawn_member_writes_nothing(run) -> None:
    db = FakeDb(active=False)
    with pytest.raises(WithdrawnAccountError):
        asyncio.run(run(db, "member-1"))
    # 세션을 잠그지도 읽지도 않고 되돌린다
    assert db.calls == ["member", "rollback"]


@pytest.mark.parametrize(
    "run", [run_interaction, run_hint], ids=["interaction", "hint"]
)
def test_guest_request_skips_member_check(run) -> None:
    db = FakeDb(active=False)
    with pytest.raises(PlaySessionNotFoundError):
        asyncio.run(run(db, None))
    assert db.calls == ["session_lock", "rollback"]


def test_member_user_id_only_for_member_principals() -> None:
    assert member_user_id(PlayPrincipal(kind="user", user_id="u-1")) == "u-1"
    guest = PlayPrincipal(kind="guest", guest_session_id="g", anonymous_session_id="a")
    assert member_user_id(guest) is None


def test_withdrawn_refusal_uses_existing_play_401() -> None:
    error = play_login_required()
    assert error.status_code == 401
    assert error.detail == PLAY_LOGIN_REQUIRED == "Play session cookie required."
    assert error.headers == {"Cache-Control": "no-store"}


def test_npc_turn_does_not_retry_withdrawn_member(monkeypatch) -> None:
    calls = []

    async def once(db, play_session_id, request, **options):
        calls.append(options)
        raise WithdrawnAccountError

    monkeypatch.setattr(npc_turn_service, "_process_npc_turn_once", once)
    with pytest.raises(WithdrawnAccountError):
        asyncio.run(
            npc_turn_service.process_npc_turn(
                None, "s", None, store="store", member_user_id="u-1"
            )
        )
    assert calls == [{"store": "store", "member_user_id": "u-1"}]


class FakeTx:
    def __init__(self, bind, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeBound:
    bind = object()


def guest_request() -> Request:
    cookie = f"{guest_session.GUEST_COOKIE}=synthetic-guest-token".encode()
    return Request({"type": "http", "headers": [(b"cookie", cookie)]})


@pytest.mark.parametrize(
    "outcome, cleared",
    [(WithdrawnAccountError(), False), (RuntimeError("db"), False), (2, True)],
    ids=["withdrawn", "other-failure", "transferred"],
)
def test_transfer_keeps_guest_cookie_unless_transferred(
    outcome, cleared, monkeypatch, caplog
) -> None:
    async def transfer(tx, token, user_id):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(guest_session, "AsyncSession", FakeTx)
    # 앞선 시험이 alembic 명령(로깅 fileConfig — 기존 로거를 끈다)을 돌렸으면 이 로거가 꺼져 있다. 이 시험 동안만 켠다
    monkeypatch.setattr(logging.getLogger(guest_session.__name__), "disabled", False)
    monkeypatch.setattr(guest_session, "_transfer", transfer)
    response = Response()
    with caplog.at_level(logging.INFO, logger=guest_session.__name__):
        result = asyncio.run(
            guest_session.transfer_guest_to_user(
                FakeBound(), guest_request(), response, "u-1"
            )
        )
    assert result == (outcome if cleared else None)
    assert ("set-cookie" in response.headers) is cleared
    if isinstance(outcome, WithdrawnAccountError):
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "withdrawn" in caplog.records[0].getMessage()
        assert "synthetic-guest-token" not in caplog.text

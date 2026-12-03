"""시험운영 종료 가드(STEP 23A) — 격리 MySQL 로 보는 부분.

실행 조건 · 안전 장치는 `test_npc_turn_idempotency_mysql.py` 와 같다(`NPC_IDEMPOTENCY_MYSQL_*`). 실제 라우터 · 쿠키 · 소유권 · Origin.
계정 · 비밀번호 · 닉네임 · 이메일은 모두 가상 값이다. 시계는 시험이 정한다(`real_service_clock`) — 운영 중에 준비하고 종료로 넘긴다.

- 로그인 행렬: 비밀번호가 맞는 관리자만 200(세션 · 쿠키, 게스트 승계 없음 — END-D8), 그 밖은 같은 410 · 쿠키 · 세션 없음.
  모든 비관리자 결과(회원 맞는 비밀번호 포함)가 같은 횟수에서 기존 잠금(429 · Retry-After)에 걸린다(END-D2 · D3).
- `/me`: 관리자 세션 200 · 회원 세션 410 · 세션 없음 · 만료 · 폐기는 기존 401(B9).
- 막는 쓰기: 회원 · 게스트 쿠키로 보내도 410 이고, 그 요청들이 **SQL 문장을 하나도 실행하지 않는다**(잠금 · 부수 효과 없음), 표 건수 그대로.
- 열린 경로: 공지 · 상태 · health · 로그아웃(세션 폐기 쓰기) · 관리자 API.
- 진행 중 요청 한계: 운영 중에 가드를 지난 요청은 그 뒤 종료 시각이 지나도 끝까지 처리된다(입구 판정). 다음 요청부터 410.
"""

import asyncio
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from app.api.v1 import interactions as interactions_api
from app.core.config import SERVICE_ENDS_AT_DEFAULT
from app.main import app
from app.models.account_data import (
    GamePlaySave,
    LoginThrottle,
    UserCharacter,
    UserSession,
)
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.beta_event import BetaEvent
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.inquiry import Inquiry
from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.services.guest_session import GUEST_COOKIE
from app.services.local_auth import utc_now
from app.services.service_phase import get_service_clock
from app.services.user_session import SESSION_COOKIE, hash_session_token
from tests.test_npc_turn_idempotency_mysql import mysql_run
from tests.test_npc_turn_idempotency_mysql import pytestmark as _isolated
from tests.test_withdrawal_game_race_mysql import (
    LEGACY_CASE,
    PASSWORD,
    TIMEOUT,
    Gate,
    Inflight,
    anonymous,
    browser,
    interact,
    interact_body,
    real_app,
    started,
)

pytestmark = [_isolated, pytest.mark.real_play_auth, pytest.mark.real_service_clock]

BEFORE = SERVICE_ENDS_AT_DEFAULT - timedelta(seconds=1)
AFTER = SERVICE_ENDS_AT_DEFAULT + timedelta(seconds=1)
ENDED_BODY = {
    "detail": {"code": "service_ended", "message": "시험운영이 종료되었습니다."}
}
WRONG = "Synthetic-Wrong-9!"
# 가상 닉네임(「관리자」 등 사칭 낱말은 가입 규칙이 막는다 — 역할은 닉네임과 무관하게 DB role 로만 정한다)
NICKNAMES = {"admin": "은행나무", "member": "단풍나무", "withdrawn": "소나무숲"}


@contextmanager
def service_clock():
    state = {"now": BEFORE}
    app.dependency_overrides[get_service_clock] = lambda: lambda: state["now"]
    try:
        yield state
    finally:
        app.dependency_overrides.pop(get_service_clock, None)


async def register(client, role: str) -> tuple[str, str]:
    email = f"end-{role}-{uuid4().hex[:8]}@example.invalid"
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "nickname": NICKNAMES[role],
            "consent": {"terms": True, "privacy": True, "age": True},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["user"]["user_id"], email


async def make_admin(sessions, user_id: str) -> None:
    async with sessions() as db, db.begin():
        await db.execute(
            update(AppUser).where(AppUser.id == user_id).values(role="admin")
        )


async def count(sessions, model, *where) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(model).where(*where))


TABLES = (
    AppUser,
    AuthIdentity,
    UserSession,
    GamePlaySave,
    UserCharacter,
    Inquiry,
    BetaEvent,
    AnonymousSession,
    GuestSession,
    GuestSessionTransfer,
    PlaySession,
    InteractionEvent,
)


async def table_counts(sessions) -> dict[str, int]:
    return {model.__tablename__: await count(sessions, model) for model in TABLES}


def refused(response) -> None:
    assert response.status_code == 410, response.text
    assert response.json() == ENDED_BODY
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers


async def login(client, email: str, password: str = PASSWORD):
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


# ── 로그인 ──


def test_ended_login_admits_only_the_correct_admin_and_skips_guest_transfer(
    monkeypatch,
):
    async def scenario(sessions):
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                setup, guest = browser(), browser()
                try:
                    admin_id, admin_email = await register(setup, "admin")
                    await make_admin(sessions, admin_id)
                    member_id, member_email = await register(browser(), "member")
                    leaving = browser()
                    _, withdrawn_email = await register(leaving, "withdrawn")
                    gone = await leaving.post(
                        "/api/v1/me/withdrawal", json={"password": PASSWORD}
                    )
                    assert gone.status_code == 204, gone.text
                    # 게스트 진행(운영 중에 만든 회차)
                    anonymous_id = await anonymous(guest)
                    guest_session_id = await started(guest, anonymous_id, LEGACY_CASE)
                    guest_token = guest.cookies.get(GUEST_COOKIE)
                    sessions_before = await count(sessions, UserSession)

                    clock["now"] = AFTER
                    for email, password in [
                        (f"nobody-{uuid4().hex[:6]}@example.invalid", PASSWORD),
                        (member_email, PASSWORD),
                        (member_email, WRONG),
                        (admin_email, WRONG),
                        (withdrawn_email, PASSWORD),
                    ]:
                        response = await login(browser(), email, password)
                        refused(response)
                    assert await count(sessions, UserSession) == sessions_before

                    # 비밀번호가 맞는 관리자 — 게스트 쿠키가 있는 브라우저여도 승계하지 않는다(END-D8)
                    ok = await login(guest, admin_email)
                    assert ok.status_code == 200, ok.text
                    cookies = ok.headers.get_list("set-cookie")
                    assert any(c.startswith(f"{SESSION_COOKIE}=") for c in cookies)
                    assert not any(
                        c.startswith(f"{GUEST_COOKIE}=") for c in cookies
                    )  # 게스트 쿠키를 지우지 않음
                    assert guest.cookies.get(GUEST_COOKIE) == guest_token
                    assert await count(sessions, UserSession) == sessions_before + 1
                    assert await count(sessions, GuestSessionTransfer) == 0
                    guest_row = await one_guest(sessions, guest_token)
                    assert guest_row.revoked_at is None
                    owner = await one_owner(sessions, guest_session_id)
                    assert owner == (None, anonymous_id)
                    # 그 관리자 세션으로 /me 는 기존 200(B9)
                    me = await guest.get("/api/v1/me")
                    assert me.status_code == 200
                    assert me.json()["user_id"] == admin_id
                    assert member_id != admin_id
                    print(
                        "RESULT login matrix: admin 200 (no transfer), 5 non-admin outcomes 410"
                    )
                finally:
                    await setup.aclose()
                    await guest.aclose()

    mysql_run(scenario)


async def one_guest(sessions, token):
    async with sessions() as db:
        return await db.scalar(
            select(GuestSession).where(
                GuestSession.token_hash == hash_session_token(token)
            )
        )


async def one_owner(sessions, play_session_id):
    async with sessions() as db:
        row = (
            await db.execute(
                select(
                    PlaySession.owner_user_id, PlaySession.owner_anonymous_session_id
                ).where(PlaySession.id == play_session_id)
            )
        ).one()
    return tuple(row)


@pytest.mark.parametrize(
    "case",
    [
        "unknown",
        "member-correct",
        "member-wrong",
        "admin-wrong",
        "admin-correct-after-lock",
    ],
)
def test_every_non_admin_outcome_counts_toward_the_same_lock(case, monkeypatch):
    """종료 뒤 410 도 기존 실패 집계에 들어간다 — 다섯 번째 뒤 여섯 번째가 기존 429 · Retry-After(계정 존재 · 비밀번호 일치와 무관)."""

    async def scenario(sessions):
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                setup = browser()
                try:
                    email, password = (
                        f"nobody-{uuid4().hex[:6]}@example.invalid",
                        PASSWORD,
                    )
                    if case.startswith("member"):
                        _, email = await register(setup, "member")
                        password = PASSWORD if case == "member-correct" else WRONG
                    if case.startswith("admin"):
                        admin_id, email = await register(setup, "admin")
                        await make_admin(sessions, admin_id)
                        password = WRONG
                    clock["now"] = AFTER
                    for _ in range(5):
                        refused(await login(browser(), email, password))
                    assert await count(sessions, LoginThrottle) >= 1
                    final_password = (
                        PASSWORD if case == "admin-correct-after-lock" else password
                    )
                    locked = await login(browser(), email, final_password)
                    assert locked.status_code == 429, locked.text
                    assert locked.json()["detail"]["code"] == "login_locked"
                    assert int(locked.headers["retry-after"]) > 0
                    assert "set-cookie" not in locked.headers
                    print(f"RESULT lock {case}: 5x410 then 429")
                finally:
                    await setup.aclose()

    mysql_run(scenario)


# ── /me ──


def test_ended_me_contract_by_session_state(monkeypatch):
    async def scenario(sessions):
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                admin, member, nobody = browser(), browser(), browser()
                try:
                    admin_id, _ = await register(admin, "admin")
                    await make_admin(sessions, admin_id)
                    member_id, _ = await register(member, "member")
                    clock["now"] = AFTER
                    assert (await admin.get("/api/v1/me")).status_code == 200
                    refused(await member.get("/api/v1/me"))
                    missing = await nobody.get("/api/v1/me")
                    assert (missing.status_code, missing.json()) == (
                        401,
                        {"detail": "Login required."},
                    )
                    async with sessions() as db, db.begin():
                        await db.execute(
                            update(UserSession)
                            .where(UserSession.app_user_id == member_id)
                            .values(expires_at=utc_now() - timedelta(minutes=1))
                        )
                        await db.execute(
                            update(UserSession)
                            .where(UserSession.app_user_id == admin_id)
                            .values(revoked_at=utc_now())
                        )
                    assert (
                        await member.get("/api/v1/me")
                    ).status_code == 401  # 만료 — 기존 401
                    assert (
                        await admin.get("/api/v1/me")
                    ).status_code == 401  # 폐기 — 관리자도 기존 401
                    print("RESULT /me: admin 200, member 410, none/expired/revoked 401")
                finally:
                    for client in (admin, member, nobody):
                        await client.aclose()

    mysql_run(scenario)


# ── 막는 쓰기 ──


def test_ended_member_and_guest_writes_run_no_sql_and_change_no_rows(monkeypatch):
    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                member, guest = browser(), browser()
                try:
                    await register(member, "member")
                    member_session = await started(
                        member, await anonymous(member), LEGACY_CASE
                    )
                    guest_session = await started(
                        guest, await anonymous(guest), LEGACY_CASE
                    )
                    before = await table_counts(sessions)
                    async with sessions() as db:
                        played = dict(
                            (
                                await db.execute(
                                    select(PlaySession.id, PlaySession.last_played_at)
                                )
                            ).all()
                        )
                    clock["now"] = AFTER
                    base = "/api/v1/play-sessions"
                    requests = [
                        (
                            member,
                            "PUT",
                            "/api/v1/me/game-save",
                            {"revision": 0, "data": {}},
                        ),
                        (member, "DELETE", "/api/v1/me/game-save", None),
                        (member, "GET", "/api/v1/me/game-save", None),
                        (member, "PUT", "/api/v1/me/character", {}),
                        (member, "POST", "/api/v1/me/password", {}),
                        (
                            member,
                            "POST",
                            "/api/v1/me/withdrawal",
                            {"password": PASSWORD},
                        ),
                        (member, "POST", "/api/v1/inquiries", {}),
                        (member, "POST", "/api/v1/lobby/ticket", None),
                        (member, "POST", "/api/v1/beta-events", {"events": []}),
                        (member, "POST", "/api/v1/anonymous-sessions", None),
                        (
                            member,
                            "POST",
                            base,
                            {
                                "anonymous_session_id": str(uuid4()),
                                "case_id": LEGACY_CASE,
                            },
                        ),
                        (member, "GET", f"{base}/{member_session}", None),
                        (
                            member,
                            "POST",
                            f"{base}/{member_session}/interactions",
                            interact_body(str(uuid4())),
                        ),
                        (member, "POST", f"{base}/{member_session}/npc/turns", {}),
                        (member, "POST", f"{base}/{member_session}/hints", {}),
                        (
                            guest,
                            "POST",
                            f"{base}/{guest_session}/interactions",
                            interact_body(str(uuid4())),
                        ),
                        (
                            guest,
                            "POST",
                            base,
                            {
                                "anonymous_session_id": str(uuid4()),
                                "case_id": LEGACY_CASE,
                            },
                        ),
                        (guest, "POST", "/api/v1/beta-events", {"events": []}),
                        (guest, "GET", f"/api/v1/cases/{LEGACY_CASE}/bundle", None),
                    ]
                    with Inflight(bind) as inflight:
                        for client, method, url, body in requests:
                            refused(await client.request(method, url, json=body))
                    # 막힌 요청은 SQL 을 하나도 실행하지 않았다 — 인증 조회 · 회원 확인 잠금 · 회차 잠금 · 쓰기 모두 없음
                    assert inflight.seen == [], inflight.seen[:5]
                    assert await table_counts(sessions) == before
                    async with sessions() as db:
                        after = dict(
                            (
                                await db.execute(
                                    select(PlaySession.id, PlaySession.last_played_at)
                                )
                            ).all()
                        )
                    assert after == played
                    print(
                        f"RESULT blocked writes: {len(requests)} requests 410, 0 SQL statements, row counts unchanged"
                    )
                finally:
                    await member.aclose()
                    await guest.aclose()

    mysql_run(scenario)


# ── 열린 경로 ──


def test_ended_keeps_public_status_logout_and_admin_routes(monkeypatch):
    async def scenario(sessions):
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                admin, member, public = browser(), browser(), browser()
                try:
                    admin_id, _ = await register(admin, "admin")
                    await make_admin(sessions, admin_id)
                    member_id, _ = await register(member, "member")
                    clock["now"] = AFTER
                    status = await public.get("/api/v1/site/status")
                    assert status.status_code == 200
                    assert status.json()["service"] == {
                        "phase": "ended",
                        "ends_at": "2027-01-01T00:00:00+09:00",
                    }
                    assert (await public.get("/api/v1/notices")).status_code == 200
                    assert (
                        await public.get("/api/v1/notices/999999")
                    ).status_code == 404
                    assert (await public.get("/api/v1/health")).status_code == 200
                    assert (await public.get("/api/v1/health/ready")).status_code == 200
                    assert (await admin.get("/api/v1/admin/users")).status_code == 200
                    assert (
                        await admin.get("/api/v1/admin/settings")
                    ).status_code == 200
                    # 회원은 관리자 API 에서 기존 403(410 아님)
                    assert (await member.get("/api/v1/admin/users")).status_code == 403
                    out = await member.post("/api/v1/me/logout")
                    assert out.status_code == 204
                    async with sessions() as db:
                        revoked = await db.scalar(
                            select(func.count())
                            .select_from(UserSession)
                            .where(
                                UserSession.app_user_id == member_id,
                                UserSession.revoked_at.is_not(None),
                            )
                        )
                    assert revoked == 1
                    print(
                        "RESULT allowed: status/notices/health/admin 200, member admin 403, logout 204"
                    )
                finally:
                    for client in (admin, member, public):
                        await client.aclose()

    mysql_run(scenario)


# ── 진행 중 요청의 한계 ──


def test_request_that_passed_the_guard_before_the_end_still_completes(monkeypatch):
    """가드는 요청 입구 판정이다. 운영 중에 가드를 지난 쓰기는 종료 시각이 지나도 끝까지 처리된다 — 운영 절차 단계 5 가 확인한다."""

    async def scenario(sessions):
        async with real_app(sessions, monkeypatch):
            with service_clock() as clock:
                member = browser()
                try:
                    await register(member, "member")
                    play_session_id = await started(
                        member, await anonymous(member), LEGACY_CASE
                    )
                    gate = Gate()
                    original = interactions_api.process_external_interaction

                    async def gated(*args, **kwargs):
                        await gate.hold()  # 가드 · 인증 · 소유권을 지난 뒤
                        return await original(*args, **kwargs)

                    monkeypatch.setattr(
                        interactions_api, "process_external_interaction", gated
                    )
                    event_id = str(uuid4())
                    request = asyncio.create_task(
                        interact(member, play_session_id, event_id)
                    )
                    await gate.wait_reached()
                    clock["now"] = AFTER  # 그 사이 종료 시각이 지났다
                    gate.release.set()
                    response = await asyncio.wait_for(request, TIMEOUT)
                    assert response.status_code == 200, response.text
                    assert (
                        await count(
                            sessions,
                            InteractionEvent,
                            InteractionEvent.play_session_id == play_session_id,
                            InteractionEvent.client_event_id == event_id,
                        )
                        == 1
                    )
                    monkeypatch.setattr(
                        interactions_api, "process_external_interaction", original
                    )
                    refused(await interact(member, play_session_id))
                    print(
                        "RESULT in-flight: request admitted before the end completed (200, event stored); next 410"
                    )
                finally:
                    await member.aclose()

    mysql_run(scenario)

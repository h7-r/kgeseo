"""회원 탈퇴 ↔ 진행 중인 게임 쓰기 경합 회귀 시험(STEP 22 · 감사 SEC-005 / INT-001, 격리 MySQL).

실행 조건 · 안전 장치는 `test_npc_turn_idempotency_mysql.py` 와 같다(`NPC_IDEMPOTENCY_MYSQL_*`). 실제 라우터 · 쿠키 주체 ·
소유권 · Origin 을 그대로 쓰고(`real_play_auth`), 탈퇴는 실제 `withdraw_member` 를 **다른 트랜잭션**에서 부른다.
계정 · 답 · 메시지는 모두 가상 값이다.

원래 재현 기록(12/03, 수정 전 main `32ede431`): 같은 18 경우가 「취약한 동작」을 기대값으로 모두 통과했다(18/18) — 순서 B · C 의
12 경우가 결함 확인(원문 답 · 메시지 해시 · 탈퇴 회원 회차의 새 이벤트 · 새 회차 · 승계). 로그와 판정은 설계 문서
`docs/withdrawal_game_race_design_v0.1.md` §2 에 남겼다. 이 파일은 그 재현을 **고정 기대값**의 회귀 시험으로 바꾼 것이다 —
취약한 동작으로는 통과하지 않는다.

순서(경로마다 셋):
- A 게임 쓰기가 먼저 잠금을 쥔다(commit 직전 flush 뒤에서 멈춤) → 탈퇴 시작 → 탈퇴가 회원 행에서 기다리는지 확인 → 게임 commit →
  탈퇴 commit. 게임은 성공하고, 탈퇴가 그 입력(원문 답 · 메시지 해시)까지 지운다.
- B 게임 요청이 인증을 마친 뒤 멈춤 → 탈퇴가 끝까지 commit → 게임 요청 계속 → 401, 아무것도 쓰지 않는다.
- C 게임 요청이 인증을 마친 뒤 멈춤 → 탈퇴가 모든 문장을 마치고 commit 직전에서 멈춤(잠금 보유) → 게임 요청 계속 → 게임이 회원 행
  공유 잠금에서 막혔는지 확인 → 탈퇴 commit → 게임 요청 끝 → B 와 같은 결과.
- 승계(로그인 뒤 게스트 진행 옮김)의 B · C 는 로그인 응답은 그대로 200 이고, 승계 전체를 되돌려 게스트 회차 · 소유 · 쿠키를 지킨다.

멈춤은 sleep 이 아니라 비동기 gate 다. 「막혔다」의 근거는 (1) 그 요청의 SQL 문장이 실행 중(cursor execute 가 돌아오지 않음)인 채
상대가 gate 에 서 있는 동안 계속 남아 있는 것, (2) 다른 접속의 `NOWAIT` 잠금 시도(3572)다. `performance_schema.data_lock_waits` 는
시험 계정이 읽지 못하면 `unavailable` 로 남긴다. 결과는 HTTP 상태뿐 아니라 저장된 행으로 본다.
"""

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Callable
from uuid import uuid4

import httpx
import pymysql
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import Session
from sqlalchemy.util import await_only

from app.api.v1 import auth as auth_api
from app.api.v1 import hints as hints_api
from app.api.v1 import interactions as interactions_api
from app.api.v1 import npc as npc_api
from app.api.v1 import play_sessions as play_api
from app.api.v1.hints import get_hint_economy_config
from app.api.v1.npc import get_hint_ref_keys, get_npc_case_access_reader
from app.api.v1.play_sessions import get_new_session_publication_guard
from app.core.config import settings
from app.db.session import get_db
from app.main import app
from app.models.account_data import UserSession
from app.models.app_user import AppUser
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.services import guest_session as guest_service
from app.services import npc_turn_service
from app.services.account_withdrawal import withdraw_member
from app.services.guest_session import GUEST_COOKIE
from app.services.hint_balance import HintEconomyConfig
from app.services.npc_case_access import read_case_npc_access
from app.services.session_content import get_pinned_content_store
from app.services.user_session import SESSION_COOKIE, hash_session_token
from tests.conftest import published_guard
from tests.test_fe_integration_contract_mysql import (
    LEGACY_CASE,
    LEGACY_LOCK,
    LEGACY_ZONE,
)
from tests.test_hint_balance_mysql import CASE, pinned, store_with
from tests.test_npc_case_access_mysql import publish_state
from tests.test_npc_general_pack import OFFICIAL
from tests.test_npc_turn import FP
from tests.test_npc_turn_idempotency_mysql import mysql_run
from tests.test_npc_turn_idempotency_mysql import pytestmark as _isolated

pytestmark = [_isolated, pytest.mark.real_play_auth]

ORIGIN = "http://localhost:5175"
PASSWORD = "Synthetic-Only-9!"
NICKNAME = "탈퇴경합회원"  # 시험마다 새 schema — 한 명만 만든다(무작위 닉네임은 금칙어에 걸릴 수 있다)
STAMP = "2026-12-03T12:00:00+09:00"
SYNTHETIC_ANSWER = "가상-탈퇴경합-답"
SYNTHETIC_MESSAGE = "가상 질문 탈퇴경합"
TIMEOUT = 30  # 모든 대기의 상한(초)
PROOF_SECONDS = (
    1.0  # 막힌 문장이 상대가 gate 에 서 있는 동안 계속 남아 있어야 하는 시간
)
PLAY_LOGIN_REQUIRED = "Play session cookie required."
ER_LOCK_NOWAIT = 3572
EVIDENCE: list[str] = []


@pytest.fixture(autouse=True)
def official_pack_configured(monkeypatch):
    monkeypatch.setattr(settings, "npc_general_pack", OFFICIAL)


# ── gate · 세션 클래스 ──


class Gate:
    def __init__(self, when: Callable[[Session], bool] | None = None) -> None:
        self.reached = asyncio.Event()
        self.release = asyncio.Event()
        self.when = when  # 이 조건의 flush · commit 에서만 멈춘다(없으면 처음 것)

    async def hold(self) -> None:
        self.reached.set()
        await asyncio.wait_for(self.release.wait(), TIMEOUT)

    async def wait_reached(self) -> None:
        await asyncio.wait_for(self.reached.wait(), TIMEOUT)


class GameSync(Session):
    """게임 · 로그인 요청의 DB 세션(get_db)."""


class TransferSync(Session):
    """로그인 뒤 승계 트랜잭션(`guest_session.transfer_guest_to_user` 가 따로 여는 세션)."""


class WithdrawSync(Session):
    """탈퇴 트랜잭션."""


ARMED: dict[type, Gate] = {}


def _hold_if_armed(session) -> None:
    gate = ARMED.get(type(session))
    if gate is None or (gate.when is not None and not gate.when(session)):
        return
    del ARMED[type(session)]  # 한 번만
    # 동기 세션 이벤트 — async 세션의 greenlet 안이라 await_only 로 기다린다(이 트랜잭션의 잠금은 그대로 쥔다)
    await_only(gate.hold())


for _cls in (GameSync, TransferSync):
    # flush(INSERT · UPDATE 실행) 뒤 · COMMIT 전 — 쓰기가 잠금을 모두 쥔 순간(after_flush 의 session.new 는 flush 전 상태)
    event.listen(_cls, "after_flush", lambda session, _ctx: _hold_if_armed(session))
# 탈퇴는 모든 문장을 실행한 뒤 commit 직전(before_commit) — 탈퇴가 잠금을 모두 쥔 순간
event.listen(WithdrawSync, "before_commit", _hold_if_armed)


def adds(model) -> Callable[[Session], bool]:
    return lambda session: any(isinstance(obj, model) for obj in session.new)


class Inflight:
    """엔진에서 실행 중(cursor execute 가 아직 돌아오지 않음)인 문장. `seen` 은 실행한 모든 문장."""

    def __init__(self, engine) -> None:
        self.engine = engine.sync_engine
        self.now: dict[int, str] = {}
        self.seen: list[str] = []

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._before)
        event.listen(self.engine, "after_cursor_execute", self._after)
        event.listen(self.engine, "handle_error", self._error)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._before)
        event.remove(self.engine, "after_cursor_execute", self._after)
        event.remove(self.engine, "handle_error", self._error)

    def _before(self, conn, cursor, statement, *args):
        flat = " ".join(statement.split())
        self.now[id(conn)] = flat
        self.seen.append(flat)

    def _after(self, conn, *args):
        self.now.pop(id(conn), None)

    def _error(self, context):
        self.now.pop(id(context.connection), None)

    def matching(self, needles: tuple[str, ...]) -> tuple[int, str] | None:
        for key, statement in list(self.now.items()):
            upper = statement.upper()
            if all(needle.upper() in upper for needle in needles):
                return key, statement
        return None


LOCK_WAITS_SQL = text(
    """
SELECT r.OBJECT_NAME, r.INDEX_NAME, r.LOCK_MODE, b.LOCK_MODE
FROM performance_schema.data_lock_waits w
JOIN performance_schema.data_locks r ON r.ENGINE_LOCK_ID = w.REQUESTING_ENGINE_LOCK_ID
JOIN performance_schema.data_locks b ON b.ENGINE_LOCK_ID = w.BLOCKING_ENGINE_LOCK_ID
"""
)


async def lock_waits(sessions) -> str:
    try:
        async with sessions() as db:
            rows = (await db.execute(LOCK_WAITS_SQL)).all()
    except Exception as error:  # 권한 없음 등 — 근거 (1) · (2)만 쓴다
        return f"unavailable({type(error).__name__})"
    return (
        "; ".join(f"{t}.{i} wants {req} blocked by {blk}" for t, i, req, blk in rows)
        or "none"
    )


async def prove_blocked(sessions, inflight: Inflight, needles, label: str) -> str:
    """needles 를 담은 문장이 실행 중인 채 PROOF_SECONDS 동안 남아 있음을 확인한다(상대는 gate 에 서 있다)."""
    deadline = time.monotonic() + 10
    found = inflight.matching(needles)
    while found is None:
        assert time.monotonic() < deadline, f"{label}: no in-flight statement {needles}"
        await asyncio.sleep(0.02)
        found = inflight.matching(needles)
    await asyncio.sleep(PROOF_SECONDS)
    again = inflight.matching(needles)
    assert again == found, f"{label}: statement finished while the other side held"
    waits = await lock_waits(sessions)
    line = f"EVIDENCE {label}: blocked=[{found[1][:110]}] lock_waits=[{waits}]"
    EVIDENCE.append(line)
    print(line)
    return line


def member_row_free(bind, user_id: str, mode: str) -> bool:
    """다른 접속에서 회원 행 잠금을 `NOWAIT` 로 시도한다. 잡히면 True, 충돌 잠금을 누가 쥐고 있으면(3572) False.

    `FOR UPDATE` 는 공유 · 배타 어느 잠금과도, `FOR SHARE` 는 배타 잠금과만 부딪친다. 잡은 잠금은 바로 되돌린다."""
    url = bind.url
    connection = pymysql.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        database=url.database,
        autocommit=False,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("START TRANSACTION")
            try:
                cursor.execute(
                    f"SELECT id FROM app_users WHERE id = %s {mode} NOWAIT", (user_id,)
                )
            except pymysql.err.OperationalError as error:
                if error.args and error.args[0] == ER_LOCK_NOWAIT:
                    return False
                raise
            return True
    finally:
        connection.rollback()
        connection.close()


# ── 실제 라우터 · 브라우저 ──


@asynccontextmanager
async def real_app(sessions, monkeypatch):
    game = async_sessionmaker(**{**sessions.kw, "sync_session_class": GameSync})

    async def override_get_db():
        async with game() as db:
            yield db

    overrides = {
        get_db: override_get_db,
        get_pinned_content_store: lambda: store_with(pinned()),
        get_new_session_publication_guard: lambda: published_guard,
        get_hint_economy_config: HintEconomyConfig,
        get_hint_ref_keys: lambda: None,
    }
    app.dependency_overrides.update(overrides)
    original_session = guest_service.AsyncSession
    monkeypatch.setattr(
        guest_service,
        "AsyncSession",
        lambda bind, **kw: original_session(
            bind, sync_session_class=TransferSync, **kw
        ),
    )
    try:
        yield
    finally:
        ARMED.clear()
        for dependency in (*overrides, get_npc_case_access_reader):
            app.dependency_overrides.pop(dependency, None)


def browser() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Origin": ORIGIN},
    )


async def register(client) -> tuple[str, str]:
    email = f"wd-race-{uuid4().hex[:10]}@example.invalid"
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "nickname": NICKNAME,
            "consent": {"terms": True, "privacy": True, "age": True},
        },
    )
    assert response.status_code == 201, response.text
    assert client.cookies.get(SESSION_COOKIE)
    return response.json()["user"]["user_id"], email


async def anonymous(client) -> str:
    response = await client.post("/api/v1/anonymous-sessions")
    assert response.status_code == 201, response.text
    return response.json()["data"]["anonymous_session_id"]


async def start(client, anonymous_id: str, case_id: str, version=None):
    body = {"anonymous_session_id": anonymous_id, "case_id": case_id}
    if version is not None:
        body["content_version"] = version
    return await client.post("/api/v1/play-sessions", json=body)


async def started(client, anonymous_id, case_id, version=None) -> str:
    response = await start(client, anonymous_id, case_id, version)
    assert response.status_code == 201, response.text
    return response.json()["data"]["play_session_id"]


def interact_body(event_id: str) -> dict:
    return {
        "client_event_id": event_id,
        "client_timestamp": STAMP,
        "zone_id": LEGACY_ZONE,
        "action": "input",
        "target_type": "object",
        "target_id": LEGACY_LOCK,
        "payload": {"answer": SYNTHETIC_ANSWER},
    }


def npc_body(event_id: str, trigger: str) -> dict:
    body = {"client_event_id": event_id, "client_timestamp": STAMP, "trigger": trigger}
    if trigger == "player_message":
        body["message"] = SYNTHETIC_MESSAGE
    return body


def hint_body(event_id: str) -> dict:
    return {
        "client_event_id": event_id,
        "client_timestamp": STAMP,
        "puzzle_id": "PZ_A",
        "target_level": 1,
    }


async def interact(client, play_session_id: str, event_id: str | None = None):
    return await client.post(
        f"/api/v1/play-sessions/{play_session_id}/interactions",
        json=interact_body(event_id or str(uuid4())),
    )


async def login(client, email: str):
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )


# ── 탈퇴 ──


async def withdraw(sessions, user_id: str) -> None:
    maker = async_sessionmaker(**{**sessions.kw, "sync_session_class": WithdrawSync})
    async with maker() as db:
        await withdraw_member(db, user_id, PASSWORD)


# ── 경로 정의 ──

SHARE = "SHARE"  # MySQL 8 방언: with_for_update(read=True) → FOR SHARE
# 수정 뒤 막히는 곳은 모든 경로에서 회원 행이다 — 게임은 회원 행 공유 잠금(`ensure_member_for_write`)을 세션 · 이벤트 · 게스트 다음
# 쓰기보다 먼저 잡고, 탈퇴는 회원 행 배타 잠금을 데이터 표보다 먼저 잡는다.
#   C: 게임 요청이 탈퇴의 회원 배타 잠금에 막힌다 → `SELECT … app_users … FOR SHARE`
#   A: 탈퇴가 게임의 회원 공유 잠금에 막힌다 → `SELECT … app_users … FOR UPDATE`
# 참고(수정 전 재현): 탈퇴의 회차 공유 잠금(`SELECT play_sessions.id … WHERE owner_user_id = ? FOR SHARE`)은 owner_user_id 색인만
# 읽는 덮는 색인 읽기라 InnoDB 가 보조 색인 행 · 간격에만 공유 잠금을 건다 — 게임의 회차 `FOR UPDATE`(기본 키)와 부딪치지 않는다.
# 그래서 수정 전에는 이벤트 범위 잠금 ↔ 이벤트 INSERT 에서만 순서가 정해졌다(설계 문서 §2-3).
GAME_BLOCKED_ON = ("app_users", SHARE)
WITHDRAWAL_BLOCKED_ON = ("app_users", "FOR UPDATE")


@dataclass(frozen=True)
class RacePath:
    name: str
    gate_module: object  # 인증을 마친 뒤 멈출 라우트 모듈의 서비스 호출
    gate_name: str
    armed_class: type = GameSync


PATHS = {
    "interaction": RacePath(
        "interaction", interactions_api, "process_external_interaction"
    ),
    "npc_player": RacePath("npc_player", npc_api, "process_npc_turn"),
    "npc_auto": RacePath("npc_auto", npc_api, "process_npc_turn"),
    "hint": RacePath("hint", hints_api, "unlock_hint"),
    "create": RacePath("create", play_api, "create_play_session"),
    "transfer": RacePath(
        "transfer", auth_api, "transfer_guest_to_user", armed_class=TransferSync
    ),
}
EVENT_PATHS = ("interaction", "npc_player", "npc_auto", "hint")
# 플레이어 활동(last_played_at)을 남기는 경로 — auto 턴은 남기지 않는다(PR #230)
ACTIVITY_PATHS = ("interaction", "npc_player", "hint")


@dataclass
class World:
    sessions: object
    member: httpx.AsyncClient
    user_id: str
    email: str
    play_session_id: str | None = None
    guest: httpx.AsyncClient | None = None
    guest_sessions: tuple[str, ...] = ()
    guest_token: str | None = None
    event_id: str = field(default_factory=lambda: str(uuid4()))


async def prepare(path: str, sessions, member, guest) -> World:
    if path == "transfer":
        # 회원은 다른 브라우저에서 가입(그 브라우저에 게스트 진행 없음) → 게스트 브라우저가 그 계정으로 로그인
        user_id, email = await register(member)
        anonymous_id = await anonymous(guest)
        first = await started(guest, anonymous_id, LEGACY_CASE)
        second = await started(guest, anonymous_id, LEGACY_CASE)
        return World(
            sessions,
            member,
            user_id,
            email,
            guest=guest,
            guest_sessions=(first, second),
            guest_token=guest.cookies.get(GUEST_COOKIE),
        )
    user_id, email = await register(member)
    world = World(sessions, member, user_id, email)
    if path in ("npc_player", "npc_auto", "hint"):
        await publish_state(sessions, fingerprint=FP)
        world.play_session_id = await started(member, await anonymous(member), CASE, 1)
    elif path == "interaction":
        world.play_session_id = await started(
            member, await anonymous(member), LEGACY_CASE
        )
    else:  # create — 요청에 쓸 익명 세션만 미리
        world.play_session_id = await anonymous(member)
    return world


async def send(path: str, w: World) -> httpx.Response:
    base = f"/api/v1/play-sessions/{w.play_session_id}"
    if path == "interaction":
        return await interact(w.member, w.play_session_id, w.event_id)
    if path == "npc_player":
        return await w.member.post(
            f"{base}/npc/turns", json=npc_body(w.event_id, "player_message")
        )
    if path == "npc_auto":
        return await w.member.post(
            f"{base}/npc/turns", json=npc_body(w.event_id, "auto")
        )
    if path == "hint":
        return await w.member.post(f"{base}/hints", json=hint_body(w.event_id))
    if path == "create":
        return await start(w.member, w.play_session_id, LEGACY_CASE)
    return await login(w.guest, w.email)


# ── 저장 상태 ──


async def one(sessions, statement):
    async with sessions() as db:
        return await db.scalar(statement)


async def event_row(sessions, play_session_id, event_id) -> InteractionEvent | None:
    return await one(
        sessions,
        select(InteractionEvent).where(
            InteractionEvent.play_session_id == play_session_id,
            InteractionEvent.client_event_id == event_id,
        ),
    )


async def owners(sessions, ids) -> dict[str, tuple[str | None, str | None]]:
    async with sessions() as db:
        rows = (
            await db.execute(
                select(
                    PlaySession.id,
                    PlaySession.owner_user_id,
                    PlaySession.owner_anonymous_session_id,
                ).where(PlaySession.id.in_(list(ids)))
            )
        ).all()
    return {row[0]: (row[1], row[2]) for row in rows}


async def snapshot(sessions, ids) -> dict[str, tuple]:
    """회차 행의 쓰기 대상 열 + 그 회차 이벤트 수 — 거절된 요청 뒤 하나도 바뀌지 않아야 한다."""
    async with sessions() as db:
        rows = (
            await db.execute(
                select(
                    PlaySession.id,
                    PlaySession.last_played_at,
                    PlaySession.updated_at,
                    PlaySession.hint_balance,
                    PlaySession.help_used,
                    PlaySession.state_json,
                    PlaySession.owner_user_id,
                    PlaySession.owner_anonymous_session_id,
                ).where(PlaySession.id.in_(list(ids)))
            )
        ).all()
        counts = dict(
            (
                await db.execute(
                    select(InteractionEvent.play_session_id, func.count())
                    .where(InteractionEvent.play_session_id.in_(list(ids)))
                    .group_by(InteractionEvent.play_session_id)
                )
            ).all()
        )
    return {row[0]: (*row[1:], counts.get(row[0], 0)) for row in rows}


async def member_sessions(sessions, user_id) -> set[str]:
    async with sessions() as db:
        return set(
            (
                await db.scalars(
                    select(PlaySession.id).where(PlaySession.owner_user_id == user_id)
                )
            ).all()
        )


def refused_401(response: httpx.Response) -> None:
    assert response.status_code == 401, response.text
    assert response.json() == {"detail": PLAY_LOGIN_REQUIRED}
    assert response.headers.get("cache-control") == "no-store"


async def check(
    path: str, order: str, w: World, response: httpx.Response, before: dict
) -> str:
    """저장된 행으로 결과를 판정하고 한 줄 요약을 돌려준다(고정 기대값)."""
    s = w.sessions
    member = await one(s, select(AppUser).where(AppUser.id == w.user_id))
    assert member.deleted_at is not None  # 탈퇴는 어느 순서에서나 끝났다
    assert (
        await one(
            s,
            select(func.count())
            .select_from(UserSession)
            .where(UserSession.app_user_id == w.user_id),
        )
        == 0
    )
    refused = order in ("B", "C")

    if path in EVENT_PATHS:
        row = await event_row(s, w.play_session_id, w.event_id)
        after = await snapshot(s, [w.play_session_id])
        if refused:
            refused_401(response)
            assert row is None
            # last_played_at · updated_at · 힌트 잔액 · 상태 · 소유자 · 이벤트 수 모두 그대로
            assert after == before["snapshot"]
            return "401, no event, session row unchanged"
        assert response.status_code == 200, response.text
        assert row is not None
        payload = row.payload_json or {}
        prior = before["snapshot"][w.play_session_id]
        if path in ACTIVITY_PATHS:
            assert after[w.play_session_id][0] >= prior[0]  # 탈퇴 전에 확정된 활동
        else:
            assert after[w.play_session_id][0] == prior[0]  # auto 는 활동이 아니다
        if path == "interaction":
            assert payload.get("answer") is None  # 탈퇴가 commit 된 입력을 null 로
            return "200, answer nulled by withdrawal"
        if path == "npc_player":
            assert payload.get("message_sha256") is None
            return "200, message_sha256 nulled by withdrawal"
        return f"200, {row.interaction_type} event committed before withdrawal"

    if path == "create":
        new = await member_sessions(s, w.user_id) - before["owned"]
        if refused:
            refused_401(response)
            assert not new  # 탈퇴 회원 소유의 새 회차 없음
            return "401, no session created"
        assert response.status_code == 201, response.text
        assert len(new) == 1  # 탈퇴 전에 만든 회차(회차는 탈퇴 뒤에도 남는다, WD-05)
        return "201, session created before withdrawal"

    # transfer
    assert response.status_code == 200, (
        response.text
    )  # 로그인 자체는 승계 전에 commit 됐다
    owned = await owners(s, w.guest_sessions)
    guest = await one(
        s,
        select(GuestSession).where(
            GuestSession.token_hash == hash_session_token(w.guest_token)
        ),
    )
    transfers = await one(
        s,
        select(func.count())
        .select_from(GuestSessionTransfer)
        .where(GuestSessionTransfer.app_user_id == w.user_id),
    )
    if refused:
        assert await snapshot(s, w.guest_sessions) == before["snapshot"]
        assert all(
            owner == (None, guest.anonymous_session_id) for owner in owned.values()
        )
        assert transfers == 0 and guest.revoked_at is None
        assert w.guest.cookies.get(GUEST_COOKIE) == w.guest_token  # 게스트 쿠키 유지
        # 기존 계약 그대로: 로그인 응답의 세션 쿠키는 탈퇴가 이미 지운 세션이다 — 계정 API 는 401
        me = await w.guest.get("/api/v1/me")
        assert me.status_code == 401, me.text
        # 게스트 진행은 그대로 이어서 할 수 있다(죽은 로그인 쿠키는 무시되고 게스트 쿠키로 주체가 정해진다)
        resumed = await interact(w.guest, w.guest_sessions[0])
        assert resumed.status_code == 200, resumed.text
        assert (await owners(s, w.guest_sessions[:1]))[w.guest_sessions[0]] == (
            None,
            guest.anonymous_session_id,
        )
        return "200 login (dead cookie), transfer rolled back, guest progress + cookie kept, guest play resumes"
    assert all(owner == (w.user_id, None) for owner in owned.values())
    assert transfers == 1 and guest.revoked_at is not None
    assert w.guest.cookies.get(GUEST_COOKIE) is None
    return f"200 login, {len(owned)} guest sessions transferred before withdrawal, guest revoked, cookie cleared"


# ── 시험 ──


@pytest.mark.parametrize("order", ["A", "B", "C"])
@pytest.mark.parametrize("path", list(PATHS))
def test_withdrawal_and_member_game_write_race(path, order, monkeypatch):
    spec = PATHS[path]

    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            member, guest = browser(), browser()
            try:
                w = await prepare(path, sessions, member, guest)
                watched = (
                    w.guest_sessions
                    if path == "transfer"
                    else [w.play_session_id]
                    if path in EVENT_PATHS
                    else []
                )
                before = {
                    "owned": await member_sessions(sessions, w.user_id),
                    "snapshot": await snapshot(sessions, watched),
                }
                with Inflight(bind) as inflight:
                    label = f"{path}/{order}"
                    if order == "A":
                        game_gate = Gate()
                        ARMED[spec.armed_class] = game_gate
                        request = asyncio.create_task(send(path, w))
                        await (
                            game_gate.wait_reached()
                        )  # 게임 쓰기가 잠금을 쥐고 commit 전
                        # 게임이 회원 행 공유 잠금을 쥐고 있다(배타 시도는 실패, 공유 시도는 성공)
                        assert not member_row_free(bind, w.user_id, "FOR UPDATE")
                        assert member_row_free(bind, w.user_id, "FOR SHARE")
                        withdrawal = asyncio.create_task(withdraw(sessions, w.user_id))
                        await prove_blocked(
                            sessions, inflight, WITHDRAWAL_BLOCKED_ON, label
                        )
                        game_gate.release.set()
                        response = await asyncio.wait_for(request, TIMEOUT)
                        await asyncio.wait_for(withdrawal, TIMEOUT)
                    else:
                        route_gate = Gate()
                        original = getattr(spec.gate_module, spec.gate_name)

                        async def gated(*args, **kwargs):
                            await route_gate.hold()  # 인증 · 소유권 확인을 마친 뒤
                            return await original(*args, **kwargs)

                        monkeypatch.setattr(spec.gate_module, spec.gate_name, gated)
                        request = asyncio.create_task(send(path, w))
                        await route_gate.wait_reached()
                        if order == "B":
                            await asyncio.wait_for(
                                withdraw(sessions, w.user_id), TIMEOUT
                            )
                            route_gate.release.set()
                            response = await asyncio.wait_for(request, TIMEOUT)
                        else:
                            hold = Gate()
                            ARMED[WithdrawSync] = hold
                            withdrawal = asyncio.create_task(
                                withdraw(sessions, w.user_id)
                            )
                            await (
                                hold.wait_reached()
                            )  # 탈퇴가 모든 잠금을 쥐고 commit 전
                            route_gate.release.set()
                            await prove_blocked(
                                sessions, inflight, GAME_BLOCKED_ON, label
                            )
                            assert not request.done()
                            hold.release.set()
                            await asyncio.wait_for(withdrawal, TIMEOUT)
                            response = await asyncio.wait_for(request, TIMEOUT)
                summary = await check(path, order, w, response, before)
                line = f"RESULT {path}/{order}: {summary}"
                EVIDENCE.append(line)
                print(line)
            finally:
                await member.aclose()
                await guest.aclose()

    mysql_run(scenario)


def test_guest_play_writes_do_not_touch_member_rows(monkeypatch):
    """게스트 요청은 그대로다 — 생성 · 상호작용 · 힌트 · NPC(player · auto) 모두 성공하고 app_users 문장을 하나도 실행하지 않는다."""

    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            guest = browser()
            try:
                anonymous_id = await anonymous(guest)
                await publish_state(sessions, fingerprint=FP)
                with Inflight(bind) as inflight:
                    legacy = await started(guest, anonymous_id, LEGACY_CASE)
                    fixed = await started(guest, anonymous_id, CASE, 1)
                    base = f"/api/v1/play-sessions/{fixed}"
                    responses = [
                        await interact(guest, legacy),
                        await guest.post(f"{base}/hints", json=hint_body(str(uuid4()))),
                        await guest.post(
                            f"{base}/npc/turns",
                            json=npc_body(str(uuid4()), "player_message"),
                        ),
                        await guest.post(
                            f"{base}/npc/turns", json=npc_body(str(uuid4()), "auto")
                        ),
                    ]
                for response in responses:
                    assert response.status_code == 200, response.text
                touched = [s for s in inflight.seen if "app_users" in s.lower()]
                assert not touched, touched
                print(
                    f"RESULT guest: 4 writes 200, statements={len(inflight.seen)}, app_users=0"
                )
            finally:
                await guest.aclose()

    mysql_run(scenario)


@pytest.mark.parametrize("recompute", [False, True], ids=["compute", "recompute"])
def test_npc_player_message_computes_without_member_lock(recompute, monkeypatch):
    """NPC 계산(생성 포함, 확정 전 재계산 포함) 동안 회원 행은 잠겨 있지 않고, 회원 공유 잠금은 그 뒤에야 잡힌다."""

    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            member = browser()
            try:
                user_id, _ = await register(member)
                await publish_state(sessions, fingerprint=FP)
                play_session_id = await started(
                    member, await anonymous(member), CASE, 1
                )
                seen: list[tuple[str, bool]] = []
                original_turn = npc_turn_service.run_player_message_turn
                original_guard = npc_turn_service.ensure_member_for_write

                def turn(*args, **kwargs):
                    seen.append(
                        ("compute", member_row_free(bind, user_id, "FOR UPDATE"))
                    )
                    return original_turn(*args, **kwargs)

                async def guard(db, uid):
                    await original_guard(db, uid)
                    seen.append(("guard", member_row_free(bind, uid, "FOR UPDATE")))

                monkeypatch.setattr(npc_turn_service, "run_player_message_turn", turn)
                monkeypatch.setattr(npc_turn_service, "ensure_member_for_write", guard)
                if recompute:
                    # 확정 트랜잭션의 다시 읽기만 근거가 달라진 것처럼 — 승인 · 게시 공유 잠금을 쥔 채 다시 계산하는 경로
                    async def reader(db, pin, *, lock):
                        access = await read_case_npc_access(db, pin, lock=lock)
                        if lock:
                            return replace(access, basis=(*access.basis, "changed"))
                        return access

                    app.dependency_overrides[get_npc_case_access_reader] = lambda: (
                        reader
                    )
                response = await member.post(
                    f"/api/v1/play-sessions/{play_session_id}/npc/turns",
                    json=npc_body(str(uuid4()), "player_message"),
                )
                assert response.status_code == 200, response.text
                computes = 2 if recompute else 1
                assert seen == [("compute", True)] * computes + [("guard", False)]
                print(f"RESULT npc {'recompute' if recompute else 'compute'}: {seen}")
            finally:
                await member.aclose()

    mysql_run(scenario)


def test_same_member_concurrent_game_writes_do_not_wait_on_member_row(monkeypatch):
    """회원 행은 공유 잠금이라 같은 회원의 쓰기끼리 회원 행에서 서로 기다리지 않는다.

    첫 요청(상호작용)이 회원 공유 · 회차 배타 잠금을 쥔 채 멈춘 동안, 같은 회원의 새 회차 생성(회원 공유 잠금 + INSERT 의 회원 FK 공유
    잠금)이 끝난다. 둘째 요청을 이벤트를 쓰는 요청으로 하지 않은 까닭: 서로 다른 회차라도 `interaction_events` INSERT 끼리 기다리는
    경우가 수정 전 main 에서도 관찰됐다(회원 행과 무관, 설계 문서 §6) — 여기서는 회원 행 공유 잠금만 본다.
    """

    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            member = browser()
            try:
                user_id, _ = await register(member)
                anonymous_id = await anonymous(member)
                first_id = await started(member, anonymous_id, LEGACY_CASE)
                gate = Gate()
                ARMED[GameSync] = gate
                first = asyncio.create_task(interact(member, first_id))
                await (
                    gate.wait_reached()
                )  # 첫 요청이 회원 공유 · 회차 배타 잠금을 쥐고 commit 전
                assert not member_row_free(bind, user_id, "FOR UPDATE")
                second = await asyncio.wait_for(
                    start(member, anonymous_id, LEGACY_CASE), TIMEOUT
                )
                assert second.status_code == 201, second.text
                assert not first.done()  # 둘째가 첫째를 기다리지 않고 끝났다
                gate.release.set()
                first_response = await asyncio.wait_for(first, TIMEOUT)
                assert first_response.status_code == 200, first_response.text
                assert len(await member_sessions(sessions, user_id)) == 2
                print("RESULT same-member: session created while interaction held")
            finally:
                await member.aclose()

    mysql_run(scenario)


@pytest.mark.parametrize("first", ["game", "login"])
def test_login_and_member_game_write_overlap(first, monkeypatch):
    """같은 회원의 로그인(회원 행 배타)과 게임 쓰기(회원 행 공유)가 겹치면 뒤에 온 쪽이 기다렸다가 둘 다 성공한다(이 순서에서 교착 오류 없음)."""

    async def scenario(sessions):
        bind = sessions.kw["bind"]
        async with real_app(sessions, monkeypatch):
            member, other = browser(), browser()
            try:
                user_id, email = await register(member)
                play_session_id = await started(
                    member, await anonymous(member), LEGACY_CASE
                )
                with Inflight(bind) as inflight:
                    if first == "game":
                        gate = Gate()
                        ARMED[GameSync] = gate
                        game = asyncio.create_task(interact(member, play_session_id))
                        await gate.wait_reached()
                        signing_in = asyncio.create_task(login(other, email))
                        await prove_blocked(
                            sessions,
                            inflight,
                            ("UPDATE app_users",),
                            "login waits game",
                        )
                    else:
                        gate = Gate(when=adds(UserSession))
                        ARMED[GameSync] = gate
                        signing_in = asyncio.create_task(login(other, email))
                        await (
                            gate.wait_reached()
                        )  # 로그인이 회원 행 배타 잠금을 쥐고 commit 전
                        assert not member_row_free(bind, user_id, "FOR SHARE")
                        game = asyncio.create_task(interact(member, play_session_id))
                        await prove_blocked(
                            sessions, inflight, GAME_BLOCKED_ON, "game waits login"
                        )
                    gate.release.set()
                    game_response = await asyncio.wait_for(game, TIMEOUT)
                    login_response = await asyncio.wait_for(signing_in, TIMEOUT)
                assert game_response.status_code == 200, game_response.text
                assert login_response.status_code == 200, login_response.text
                assert (
                    await one(
                        sessions,
                        select(func.count())
                        .select_from(UserSession)
                        .where(UserSession.app_user_id == user_id),
                    )
                    == 2
                )
                print(f"RESULT login overlap ({first} first): both 200")
            finally:
                await member.aclose()
                await other.aclose()

    mysql_run(scenario)

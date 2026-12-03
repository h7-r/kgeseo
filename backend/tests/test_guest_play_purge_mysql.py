"""격리 MySQL 에서 게스트 플레이 데이터 정기 파기(`guest_play_purge`, STEP 20-2C-3C)를 본다.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`). 전체 migration 체인을 적용하고 끝나면 표를 지운다.
서비스에는 가상 기준 시각을 넣어 경계를 본다. CLI(실제 시계)는 지금 시각 기준 하루 단위 여유를 둔 데이터로 본다. 모든 값은 가상이다.
"""

import asyncio
import hashlib
import os
import re
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.beta_event import BetaEvent
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.interaction_event import InteractionEvent
from app.models.npc_turn_idempotency import NpcTurnRequest, NpcTurnResponseBody
from app.models.play_session import PlaySession
from app.services import data_retention as retention
from app.services.local_auth import utc_now
from scripts import backfill_last_played_at as backfill_cli
from scripts import purge_retention_data as cli
from tests.test_admin_api_mysql import mysql_run
from tests.test_fe_integration_contract_mysql import LEGACY_CASE, Contract

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

TASK = retention.TASK_GUEST_PLAY_PURGE
NOW = datetime(2026, 12, 20, 3, 0, 0)
CUT = NOW - timedelta(days=30)
US = timedelta(microseconds=1)
DAY = timedelta(days=1)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


# ── 가상 데이터 ──


class World:
    def __init__(self, sessions) -> None:
        self.sessions = sessions
        self.anon: dict[str, str] = {}
        self.guest: dict[str, str] = {}
        self.play: dict[str, str] = {}
        self.users: dict[str, str] = {}

    async def _add(self, *rows) -> None:
        async with self.sessions() as db, db.begin():
            for row in rows:
                db.add(row)
                await db.flush()

    async def anonymous(self, name: str, created: datetime) -> str:
        anon_id = str(uuid4())
        await self._add(
            AnonymousSession(
                id=anon_id, created_at=created, expires_at=created + 14 * DAY
            )
        )
        self.anon[name] = anon_id
        return anon_id

    async def guest_(
        self, name: str, created: datetime, *, expires: datetime | None = None
    ):
        anon_id = await self.anonymous(name, created)
        guest_id = str(uuid4())
        await self._add(
            GuestSession(
                id=guest_id,
                anonymous_session_id=anon_id,
                token_hash=hashlib.sha256(guest_id.encode()).hexdigest(),
                created_at=created,
                expires_at=expires or created + 14 * DAY,
            )
        )
        self.guest[name] = guest_id
        return guest_id

    async def member(self, name: str) -> str:
        user_id = str(uuid4())
        await self._add(
            AppUser(
                id=user_id,
                email=f"purge-{user_id[:8]}@example.invalid",
                nickname=f"gp{user_id[:6]}",
                created_at=NOW - 90 * DAY,
                updated_at=NOW - 90 * DAY,
            )
        )
        self.users[name] = user_id
        return user_id

    async def session(
        self,
        name: str,
        anon: str,
        last_played_at: datetime | None,
        *,
        owner: str = "guest",
        user: str | None = None,
        events: int = 1,
        npc_requests: int = 0,
        npc_bodies: int = 0,
    ) -> str:
        sid = str(uuid4())
        created = (last_played_at or CUT) - DAY
        await self._add(
            PlaySession(
                id=sid,
                anonymous_session_id=self.anon[anon],
                case_id="case_001",
                state_json={},
                created_at=created,
                updated_at=NOW,  # updated_at 은 기준이 아니다(최근이어도 지운다)
                owner_user_id=self.users[user] if owner == "member" else None,
                owner_anonymous_session_id=self.anon[anon]
                if owner == "guest"
                else None,
                last_played_at=last_played_at,
            )
        )
        self.play[name] = sid
        for _ in range(events):
            await self.event(name)
        for index in range(npc_requests):
            request_id = str(uuid4())
            await self._add(
                NpcTurnRequest(
                    play_session_id=sid,
                    turn_request_id=request_id,
                    request_body_hash="x" * 64,
                    status="completed",
                    case_id="case_001",
                    content_version=1,
                    content_fingerprint="sha256:" + "0" * 64,
                    created_at=created,
                )
            )
            if index < npc_bodies:
                await self._add(
                    NpcTurnResponseBody(
                        play_session_id=sid,
                        turn_request_id=request_id,
                        response_json={},
                        created_at=created,
                    )
                )
        return sid

    async def event(
        self, name: str, payload: dict | None = None, kind: str = "submit_answer"
    ):
        await self._add(
            InteractionEvent(
                id=str(uuid4()),
                play_session_id=self.play[name],
                client_event_id=str(uuid4()),
                interaction_type=kind,
                target_id=None,
                payload_json=payload or {},
                result_type="incorrect",
                response_json={},
                created_at=CUT - 2 * DAY,
            )
        )

    async def transfer(self, guest: str, user: str, count: int = 1) -> None:
        await self._add(
            GuestSessionTransfer(
                id=str(uuid4()),
                guest_session_id=self.guest[guest],
                anonymous_session_id=self.anon[guest],
                app_user_id=self.users[user],
                play_session_count=count,
                transferred_at=CUT - 20 * DAY,
            )
        )

    async def beta(self, guest: str) -> None:
        await self._add(
            BetaEvent(
                event_id=str(uuid4()),
                received_at=CUT - 2 * DAY,
                event_type="stage_reached",
                guest_session_id=self.guest[guest],
                data={},
            )
        )

    async def exists(self, model, key: str) -> bool:
        async with self.sessions() as db:
            return await db.get(model, key) is not None

    async def count(self, model, *where) -> int:
        async with self.sessions() as db:
            return await db.scalar(
                select(func.count()).select_from(model).where(*where)
            )


async def standard_world(sessions) -> World:
    w = World(sessions)
    await w.member("m1")
    await w.member("m2")
    # A: 경계 3종 — 직전(남김) · 정확히 30일(지움) · 지남(지움). 최근 회차가 남아 게스트 · 익명은 남는다
    await w.guest_("A", CUT - 20 * DAY)
    await w.session("A_before", "A", CUT + US)
    await w.session("A_exact", "A", CUT)
    await w.session("A_after", "A", CUT - US)
    # B: 활동 시각 NULL(백필 전) — 보호
    await w.guest_("B", CUT - 20 * DAY)
    await w.session("B_null", "B", None)
    # 레거시(두 소유자 NULL) — 게스트 행 없는 옛 익명 세션
    await w.anonymous("L", CUT - 40 * DAY)
    await w.session("L_legacy", "L", CUT - 10 * DAY, owner="legacy")
    # 회원 회차(오래됨) — 보호
    await w.guest_("M", CUT - 40 * DAY)
    await w.session(
        "M_member", "M", CUT - 10 * DAY, owner="member", user="m1", npc_requests=1
    )
    # D: 승계된 게스트 — 회차는 회원 소유(익명 세션 참조 유지) · 승계 기록 → 게스트 · 익명 보호
    await w.guest_("D", CUT - 40 * DAY)
    await w.session("D_transferred", "D", CUT - 10 * DAY, owner="member", user="m2")
    await w.transfer("D", "m2")
    # E: 오래된 회차 하나 — 회차 · 이벤트 3 · NPC 요청 2(본문 1) · 게스트 · 익명 모두 지움. 베타 기록은 남는다
    await w.guest_("E", CUT - 20 * DAY)
    await w.session("E_old", "E", CUT - 5 * DAY, events=3, npc_requests=2, npc_bodies=1)
    await w.beta("E")
    # F: 오래된 회차는 지우지만 익명 세션을 회원 회차가 참조 → 게스트 · 익명 보호
    await w.guest_("F", CUT - 20 * DAY)
    await w.session("F_old", "F", CUT - 5 * DAY)
    await w.session("F_member_ref", "F", NOW - DAY, owner="member", user="m1")
    # G: 회차 없는 게스트 정확히 44일(지움) · H: 44일 직전(남김) · I: 회차 없지만 승계 기록(남김)
    await w.guest_("G", NOW - 44 * DAY)
    await w.guest_("H", NOW - 44 * DAY + US)
    await w.guest_("I", NOW - 60 * DAY)
    await w.transfer("I", "m1", count=0)
    # J: 아직 유효한 게스트(수명 설정이 바뀐 경우를 가정)의 오래된 회차 — 보호
    await w.guest_("J", CUT - 20 * DAY, expires=NOW + DAY)
    await w.session("J_active", "J", CUT - 5 * DAY)
    return w


EXPECTED_PLAN = {
    "play_sessions": 4,  # A_exact · A_after · E_old · F_old
    "interaction_events": 6,  # 1 + 1 + 3 + 1
    "npc_turn_requests": 2,
    "npc_turn_response_bodies": 1,
    "guest_sessions": 2,  # E(회차 정리 뒤) · G(회차 없음 44일)
    "anonymous_sessions": 2,
    "protected_null_last_played": 1,
    "protected_null_backfill_missing": 1,  # B_null — 백필 기준으로는 채워졌어야 함
    "protected_recent": 1,
    "protected_active_guest": 1,
}
EXPECTED_DONE = {
    "play_sessions": 4,
    "interaction_events": 6,
    "npc_turn_requests": 2,
    "npc_turn_response_bodies": 1,
    "guest_sessions": 2,
    "anonymous_sessions": 2,
    "kept_guest_sessions": 2,  # A(최근 회차) · F(회원 참조)
    "kept_anonymous_sessions": 2,
}
DELETED = {"A_exact", "A_after", "E_old", "F_old"}


async def plan_of(sessions, now=NOW) -> retention.TaskPlan:
    async with sessions() as db:
        (item,) = await retention.plan(db, now, (TASK,))
    return item


async def run(sessions, now=NOW, batch_size=500) -> retention.TaskResult:
    return await retention.run_task(sessions, TASK, now, batch_size=batch_size)


async def assert_end_state(w: World) -> None:
    for name, sid in w.play.items():
        assert await w.exists(PlaySession, sid) == (name not in DELETED), name
    for name in ("E", "G"):
        assert not await w.exists(GuestSession, w.guest[name]), name
        assert not await w.exists(AnonymousSession, w.anon[name]), name
    for name in ("A", "B", "M", "D", "F", "H", "I", "J"):
        assert await w.exists(GuestSession, w.guest[name]), name
        assert await w.exists(AnonymousSession, w.anon[name]), name
    assert await w.exists(AnonymousSession, w.anon["L"])  # 게스트 행 없는 옛 익명 세션
    assert await w.count(BetaEvent) == 1  # 베타 기록은 종료 파기까지
    assert await w.count(GuestSessionTransfer) == 2
    assert await w.count(AppUser) == 2
    # 남은 회차의 이벤트 · NPC 행은 그대로
    assert await w.count(InteractionEvent) == len(w.play) - len(DELETED) + 0
    assert await w.count(NpcTurnRequest) == 1  # 회원 회차의 요청


# ── 실제 FK ──


def test_mysql_foreign_keys_on_the_purged_tables_are_what_the_design_assumes():
    async def scenario(sessions):
        async with sessions() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT k.TABLE_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, r.DELETE_RULE "
                        "FROM information_schema.KEY_COLUMN_USAGE k "
                        "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
                        "  ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
                        "WHERE k.TABLE_SCHEMA = DATABASE() AND k.REFERENCED_TABLE_NAME IN "
                        "('play_sessions', 'anonymous_sessions', 'guest_sessions', 'npc_turn_requests')"
                    )
                )
            ).all()
            triggers = (
                (
                    await db.execute(
                        text(
                            "SELECT EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()"
                        )
                    )
                )
                .scalars()
                .all()
            )
        # 규칙을 적지 않은 FK 는 MySQL 이 NO ACTION 으로 보이고, InnoDB 에서 NO ACTION 은 RESTRICT 와 같다(즉시 거부)
        assert {tuple(row) for row in rows} == {
            ("interaction_events", "play_session_id", "play_sessions", "NO ACTION"),
            ("npc_turn_requests", "play_session_id", "play_sessions", "CASCADE"),
            (
                "npc_turn_response_bodies",
                "play_session_id",
                "npc_turn_requests",
                "CASCADE",
            ),
            (
                "npc_turn_response_bodies",
                "turn_request_id",
                "npc_turn_requests",
                "CASCADE",
            ),
            (
                "play_sessions",
                "anonymous_session_id",
                "anonymous_sessions",
                "NO ACTION",
            ),
            (
                "play_sessions",
                "owner_anonymous_session_id",
                "anonymous_sessions",
                "NO ACTION",
            ),
            (
                "guest_sessions",
                "anonymous_session_id",
                "anonymous_sessions",
                "NO ACTION",
            ),
            (
                "guest_session_transfers",
                "guest_session_id",
                "guest_sessions",
                "NO ACTION",
            ),
        }
        # 정리 대상 표에는 트리거가 없다(승인 기록 표의 두 개뿐)
        assert set(triggers) == {"npc_approval_reviews"}

    mysql_run(scenario)


# ── 경계 · 보호 · 표별 건수 ──


def test_mysql_plan_then_purge_boundaries_protections_and_table_counts():
    async def scenario(sessions):
        w = await standard_world(sessions)
        item = await plan_of(sessions)
        assert dict(item.details) == EXPECTED_PLAN
        assert item.targets == 4
        result = await run(sessions)
        assert result.error_code is None
        assert dict(result.details) == EXPECTED_DONE
        assert (result.processed, result.batches) == (4, 1)
        await assert_end_state(w)
        # 재실행: 0
        again = await run(sessions)
        assert again.processed == 0 and dict(again.details)["guest_sessions"] == 0
        assert dict((await plan_of(sessions)).details)["play_sessions"] == 0

    mysql_run(scenario)


def test_mysql_only_protected_rows_means_zero_deletions():
    async def scenario(sessions):
        w = World(sessions)
        await w.member("m1")
        await w.guest_("A", CUT - 20 * DAY)
        await w.session("recent", "A", CUT + DAY)
        await w.session("null", "A", None)
        await w.guest_("M", CUT - 40 * DAY)
        await w.session("member", "M", CUT - 10 * DAY, owner="member", user="m1")
        item = await plan_of(sessions)
        assert item.targets == 0 and dict(item.details)["guest_sessions"] == 0
        result = await run(sessions)
        assert (result.processed, result.batches, result.error_code) == (0, 0, None)
        assert await w.count(PlaySession) == 3 and await w.count(GuestSession) == 2

    mysql_run(scenario)


@pytest.mark.parametrize(
    ("batch_size", "batches"), [(1, 7), (2, 4), (6, 2), (7, 1), (500, 1)]
)
def test_mysql_batch_boundaries_fill_with_unplayed_guests(batch_size, batches):
    async def scenario(sessions):
        w = World(sessions)
        for index in range(5):
            await w.guest_(f"g{index}", CUT - 20 * DAY)
            await w.session(f"s{index}", f"g{index}", CUT - DAY, events=2)
        for index in range(2):
            await w.guest_(f"u{index}", NOW - 50 * DAY)
        result = await run(sessions, batch_size=batch_size)
        assert result.error_code is None
        assert (result.processed, result.batches) == (5, batches)
        done = dict(result.details)
        assert (
            done["interaction_events"],
            done["guest_sessions"],
            done["anonymous_sessions"],
        ) == (
            10,
            7,
            7,
        )
        assert await w.count(PlaySession) == 0 and await w.count(GuestSession) == 0

    mysql_run(scenario)


# ── 원자성 · 재시도 ──


def _fail_on(engine, prefix: str, errno: int, times: int = 1):
    state = {"left": times, "seen": 0}

    class _Err(Exception):
        def __init__(self) -> None:
            super().__init__(errno, "(가상) 오류")

    def hook(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith(prefix) and state["left"] > 0:
            state["left"] -= 1
            state["seen"] += 1
            raise OperationalError(statement, params, _Err())

    event.listen(engine, "before_cursor_execute", hook)
    return state, lambda: event.remove(engine, "before_cursor_execute", hook)


def test_mysql_failure_after_session_delete_rolls_back_the_whole_batch():
    async def scenario(sessions):
        w = await standard_world(sessions)
        before = (
            await w.count(PlaySession),
            await w.count(InteractionEvent),
            await w.count(GuestSession),
        )
        engine = sessions.kw["bind"].sync_engine
        _, remove = _fail_on(engine, "DELETE FROM ANONYMOUS_SESSIONS", 1146)
        try:
            result = await run(sessions)
        finally:
            remove()
        assert result.error_code == "OperationalError" and result.processed == 0
        assert (
            await w.count(PlaySession),
            await w.count(InteractionEvent),
            await w.count(GuestSession),
        ) == before
        assert await w.count(NpcTurnRequest) == 3  # CASCADE 도 되돌려졌다

    mysql_run(scenario)


def test_mysql_deadlock_in_a_batch_is_retried_in_a_new_transaction():
    async def scenario(sessions):
        w = await standard_world(sessions)
        engine = sessions.kw["bind"].sync_engine
        state, remove = _fail_on(engine, "DELETE FROM INTERACTION_EVENTS", 1213)
        try:
            result = await run(sessions)
        finally:
            remove()
        assert state["seen"] == 1
        assert result.error_code is None and dict(result.details) == EXPECTED_DONE
        await assert_end_state(w)

    mysql_run(scenario)


# ── 동시성: 후보 선정 뒤 · 잠금 직전의 변화 ──


class HookSession(AsyncSession):
    hook = None

    async def execute(self, statement, *args, **kwargs):
        sql = str(statement)
        if (
            HookSession.hook is not None
            and "FROM guest_sessions" in sql
            and "FOR UPDATE" in sql
        ):
            hook, HookSession.hook = HookSession.hook, None  # 처음 한 번만
            await hook()
        return await super().execute(statement, *args, **kwargs)


def hooked(sessions):
    return async_sessionmaker(
        sessions.kw["bind"], class_=HookSession, expire_on_commit=False
    )


@pytest.mark.parametrize(
    "change",
    ["activity", "transfer", "new_guest_session", "member_session_ref", "auto_event"],
)
def test_mysql_changes_between_selection_and_lock_are_rechecked(change):
    async def scenario(sessions):
        w = await standard_world(sessions)
        e_sid = w.play["E_old"]

        async def side_effect():
            async with sessions() as db, db.begin():
                if change == "activity":  # 앱이 활동을 기록(3A) — 회차가 최근이 된다
                    await db.execute(
                        update(PlaySession)
                        .where(PlaySession.id == e_sid)
                        .values(last_played_at=NOW - DAY)
                    )
                elif change == "transfer":  # 승계(회원 소유로)
                    await db.execute(
                        update(PlaySession)
                        .where(PlaySession.id == e_sid)
                        .values(
                            owner_user_id=w.users["m1"], owner_anonymous_session_id=None
                        )
                    )
                elif change == "new_guest_session":  # 같은 게스트의 새 회차
                    db.add(
                        PlaySession(
                            id=str(uuid4()),
                            anonymous_session_id=w.anon["E"],
                            case_id="case_001",
                            state_json={},
                            created_at=NOW - DAY,
                            updated_at=NOW - DAY,
                            owner_anonymous_session_id=w.anon["E"],
                            last_played_at=NOW - DAY,
                        )
                    )
                elif change == "member_session_ref":  # 회원 회차가 그 익명 세션을 참조
                    db.add(
                        PlaySession(
                            id=str(uuid4()),
                            anonymous_session_id=w.anon["E"],
                            case_id="case_001",
                            state_json={},
                            created_at=NOW - DAY,
                            updated_at=NOW - DAY,
                            owner_user_id=w.users["m2"],
                            last_played_at=NOW - DAY,
                        )
                    )
                else:  # NPC auto 이벤트(활동 아님 — 시각 안 바뀜)
                    db.add(
                        InteractionEvent(
                            id=str(uuid4()),
                            play_session_id=e_sid,
                            client_event_id=str(uuid4()),
                            interaction_type="npc_turn",
                            target_id=None,
                            payload_json={"trigger": "auto"},
                            result_type="no_reply",
                            response_json={},
                            created_at=NOW - DAY,
                        )
                    )

        HookSession.hook = side_effect
        try:
            result = await run(hooked(sessions))
        finally:
            HookSession.hook = None
        assert result.error_code is None
        e_kept = await w.exists(PlaySession, e_sid)
        guest_kept = await w.exists(GuestSession, w.guest["E"])
        anon_kept = await w.exists(AnonymousSession, w.anon["E"])
        if change in ("activity", "transfer"):
            assert e_kept and guest_kept and anon_kept
            assert result.processed == 3
        elif change in ("new_guest_session", "member_session_ref"):
            # 오래된 회차는 지우고, 새 참조 때문에 게스트 · 익명은 남긴다
            assert not e_kept and guest_kept and anon_kept
            assert result.processed == 4
        else:  # auto 이벤트는 보존 기간을 늘리지 않는다 — 회차와 함께 지워진다
            assert not e_kept and not guest_kept and not anon_kept
            assert dict(result.details)["interaction_events"] == 7
        # 다른 회차 · 회원 데이터는 그대로
        assert await w.exists(PlaySession, w.play["M_member"])
        assert await w.exists(PlaySession, w.play["F_member_ref"])
        assert await w.count(AppUser) == 2

    mysql_run(scenario)


def test_mysql_app_holding_the_session_row_makes_purge_wait_then_recheck():
    async def scenario(sessions):
        w = await standard_world(sessions)
        e_sid = w.play["E_old"]
        async with sessions() as holder:
            # 앱이 회차 행을 잠그고(상호작용 FOR UPDATE) 활동을 기록하는 중 — 아직 commit 전
            await holder.execute(
                select(PlaySession.id).where(PlaySession.id == e_sid).with_for_update()
            )
            await holder.execute(
                update(PlaySession)
                .where(PlaySession.id == e_sid)
                .values(last_played_at=NOW - DAY)
            )
            task = asyncio.create_task(run(sessions))
            await asyncio.sleep(0.8)
            assert not task.done()  # 회차 행 잠금 대기
            await holder.commit()
        result = await task
        assert result.error_code is None
        assert await w.exists(PlaySession, e_sid) and await w.exists(
            GuestSession, w.guest["E"]
        )
        assert result.processed == 3

    mysql_run(scenario)


def test_mysql_purge_racing_real_app_requests_breaks_nothing():
    """파기(배치 1)와 실제 API 요청(다른 회차의 상호작용 · 새 게스트 · 새 회차)을 동시에 — 요청 실패 0, 파기 오류 0,
    대상만 지워진다. 요청끼리는 하나씩 보낸다(서로 다른 회차 동시 요청의 기존 교착과 섞지 않으려고, 3B 와 같은 방식)."""

    async def scenario(sessions):
        w = await standard_world(sessions)
        async with Contract(sessions) as api:
            anonymous_id = await api.anonymous()
            live = (await api.start(anonymous_id, LEGACY_CASE)).json()["data"][
                "play_session_id"
            ]

            async def app_stream():
                responses = []
                for i in range(10):
                    responses.append(
                        await api.interact(live, str(uuid4()), f"오답(가상){i}")
                    )
                    if i % 3 == 0:
                        new_anon = await api.anonymous()
                        responses.append(await api.start(new_anon, LEGACY_CASE))
                return responses

            result, responses = await asyncio.gather(
                run(sessions, batch_size=1), app_stream()
            )
        assert result.error_code is None
        assert {r.status_code for r in responses} <= {200, 201}
        # 배치 1 — 지운 건수는 같고, A 의 두 회차가 두 배치에 걸쳐 kept_* 는 배치마다 센다(A 두 번 + F)
        assert dict(result.details) == {
            **EXPECTED_DONE,
            "kept_guest_sessions": 3,
            "kept_anonymous_sessions": 3,
        }
        await assert_end_state_with_extra(w, live)

    mysql_run(scenario)


async def assert_end_state_with_extra(w: World, live: str) -> None:
    for name, sid in w.play.items():
        assert await w.exists(PlaySession, sid) == (name not in DELETED), name
    assert await w.exists(PlaySession, live)


# ── 실행 잠금 · CLI ──


class _KeepEngine:
    async def dispose(self):
        pass


@pytest.fixture
def cli_on_test_db(monkeypatch):
    import app.db.session as session_module

    def install(sessions):
        monkeypatch.setattr(session_module, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(session_module, "engine", _KeepEngine())
        monkeypatch.setattr(
            settings, "db_name", make_url(os.environ["ADMIN_API_MYSQL_URL"]).database
        )
        return settings.db_name

    return install


async def real_clock_world(sessions) -> World:
    """CLI 용(실제 시계) — 경계에서 하루 이상 떨어진 값만."""
    now = utc_now()
    cut = now - timedelta(days=30)
    w = World(sessions)
    await w.member("m1")
    await w.guest_("A", cut - 20 * DAY)
    await w.session("A_recent", "A", cut + DAY)
    await w.session("A_old", "A", cut - DAY, events=2)
    await w.guest_("E", cut - 20 * DAY)
    await w.session("E_old", "E", cut - DAY, events=3, npc_requests=1, npc_bodies=1)
    await w.guest_("G", now - 50 * DAY)
    await w.guest_("M", cut - 40 * DAY)
    await w.session("M_member", "M", cut - 10 * DAY, owner="member", user="m1")
    return w


def fields(line: str) -> dict[str, int]:
    return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}


def task_line(out: str, task: str) -> str:
    (line,) = [row for row in out.splitlines() if f"task={task} " in row]
    return line


def test_mysql_cli_dry_run_execute_repeat_and_other_tasks_untouched(
    cli_on_test_db, capsys
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w = await real_clock_world(sessions)
        counts = (
            await w.count(PlaySession),
            await w.count(GuestSession),
            await w.count(InteractionEvent),
        )

        assert await cli._run(cli.parse_args([])) == cli.EXIT_OK
        dry = capsys.readouterr().out
        line = task_line(dry, TASK)
        assert "status=DRY_RUN" in line and "changed=0" in line
        assert fields(line) | {} == {
            **fields(line),
            "targets": 2,
            "expected_play_sessions": 2,
            "expected_interaction_events": 5,
            "expected_npc_turn_requests": 1,
            "expected_npc_turn_response_bodies": 1,
            "expected_guest_sessions": 2,
            "expected_anonymous_sessions": 2,
            "expected_protected_recent": 1,
        }
        # 기존 6종 줄에는 표별 건수가 붙지 않는다(형식 그대로)
        for task in retention.TASKS[:6]:
            assert "expected_" not in task_line(dry, task)
        assert (
            await w.count(PlaySession),
            await w.count(GuestSession),
            await w.count(InteractionEvent),
        ) == counts

        argv = ["--execute", "--confirm", db_name, "--tasks", TASK]
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        out = capsys.readouterr()
        line = task_line(out.out, TASK)
        assert "status=OK" in line
        got = fields(line)
        assert (got["processed"], got["play_sessions"], got["interaction_events"]) == (
            2,
            2,
            5,
        )
        assert (
            got["guest_sessions"],
            got["anonymous_sessions"],
            got["kept_guest_sessions"],
        ) == (2, 2, 1)
        assert (got["npc_turn_requests"], got["npc_turn_response_bodies"]) == (1, 1)
        for task in retention.TASKS[:6]:
            assert f"task={task} status=NOT_SELECTED changed=0" in out.out
        for text_ in (out.out, out.err):
            assert not UUID.search(text_) and "example.invalid" not in text_
        assert await w.exists(PlaySession, w.play["A_recent"]) and await w.exists(
            PlaySession, w.play["M_member"]
        )

        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        again = fields(task_line(capsys.readouterr().out, TASK))
        assert (
            again["processed"],
            again["guest_sessions"],
            again["anonymous_sessions"],
        ) == (0, 0, 0)

    mysql_run(scenario)


def test_mysql_purge_and_backfill_exclude_each_other(cli_on_test_db, capsys):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w = await real_clock_world(sessions)
        before = await w.count(PlaySession)
        lock = cli.LOCK_PREFIX + db_name
        async with sessions() as holder:
            assert (
                await holder.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock})
            ).scalar() == 1
            purge_code = await cli._run(
                cli.parse_args(["--execute", "--confirm", db_name, "--tasks", TASK])
            )
            backfill_code = await backfill_cli._run(
                backfill_cli.parse_args(["--execute", "--confirm", db_name])
            )
            await holder.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock})
        assert (purge_code, backfill_code) == (cli.EXIT_BUSY, cli.EXIT_BUSY)
        assert await w.count(PlaySession) == before
        capsys.readouterr()

    mysql_run(scenario)


def test_mysql_lock_lost_after_the_first_batch_runs_no_more(
    cli_on_test_db, capsys, monkeypatch
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        now = utc_now()
        w = World(sessions)
        for index in range(4):
            await w.guest_(f"g{index}", now - 60 * DAY)
            await w.session(f"s{index}", f"g{index}", now - 40 * DAY)
        lock_name = cli.LOCK_PREFIX + db_name
        captured: dict = {}

        class Captured(cli._RunLock):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                captured["lock"] = self

        monkeypatch.setattr(cli, "_RunLock", Captured)
        original = retention._RUNNERS[TASK]
        other = sessions()

        async def steal_after_first(db, now_, batch_size):
            result = await original(db, now_, batch_size)
            if "stolen" not in captured:
                captured["stolen"] = True
                await captured["lock"].db.execute(
                    text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name}
                )
                assert (
                    await other.execute(
                        text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name}
                    )
                ).scalar() == 1
            return result

        monkeypatch.setitem(retention._RUNNERS, TASK, steal_after_first)
        try:
            code = await cli._run(
                cli.parse_args(
                    [
                        "--execute",
                        "--confirm",
                        db_name,
                        "--tasks",
                        TASK,
                        "--batch-size",
                        "1",
                    ]
                )
            )
        finally:
            await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name})
            await other.close()
        out = capsys.readouterr()
        assert code == cli.EXIT_DB_ERROR
        line = task_line(out.out, TASK)
        assert "status=PARTIAL" in line and "reason=lock_taken" in line
        assert fields(line)["batches"] == 1 and fields(line)["play_sessions"] == 1
        assert await w.count(PlaySession) == 3  # 첫 배치만 확정

    mysql_run(scenario)


def test_mysql_member_withdrawal_racing_the_purge_keeps_both_contracts():
    """회원 탈퇴(요청 게스트 → 회원 → 인증 수단 → 회원 회차 FOR SHARE → 회원 이벤트)와 파기(만료 게스트 → 게스트 회차 → 이벤트 →
    식별자)를 동시에 — 서로 다른 행만 잠가 교착 없이 둘 다 끝나고, 파기는 회원 회차를 지우지 않으며 탈퇴는 게스트 대상에 영향이 없다."""
    from app.models.auth_identity import AuthIdentity
    from app.services.account_withdrawal import withdraw_member
    from app.services.local_auth import hash_password

    password = "Purge-Race-4471"  # 가상 비밀번호(시험 전용)

    async def scenario(sessions):
        for _round in range(3):
            w = await standard_world(sessions)
            m1 = w.users["m1"]
            async with sessions() as db, db.begin():
                db.add(
                    AuthIdentity(
                        id=str(uuid4()),
                        app_user_id=m1,
                        provider="local",
                        provider_subject=f"purge-race-{m1[:8]}@example.invalid",
                        password_hash=hash_password(password),
                        created_at=NOW - 90 * DAY,
                        updated_at=NOW - 90 * DAY,
                    )
                )

            async def withdraw():
                async with sessions() as db:
                    await withdraw_member(db, m1, password)

            result, _ = await asyncio.gather(run(sessions, batch_size=1), withdraw())
            assert result.error_code is None
            assert dict(result.details)["play_sessions"] == 4
            async with sessions() as db:
                member = await db.get(AppUser, m1)
                assert member.deleted_at is not None  # 탈퇴 완료
            # 회원 회차(탈퇴해도 행은 남는다)와 그 회차가 참조하는 익명 세션 · 게스트는 그대로
            assert await w.exists(PlaySession, w.play["M_member"])
            assert await w.exists(PlaySession, w.play["F_member_ref"])
            assert await w.exists(GuestSession, w.guest["F"])
            assert await w.exists(AnonymousSession, w.anon["F"])
            assert not await w.exists(PlaySession, w.play["E_old"])
            # 다음 회차를 위해 이 회차의 데이터를 비운다(FK 순서)
            async with sessions() as db, db.begin():
                for table in (
                    "npc_turn_response_bodies",
                    "npc_turn_requests",
                    "interaction_events",
                    "play_sessions",
                    "guest_session_transfers",
                    "guest_sessions",
                    "anonymous_sessions",
                    "beta_events",
                    "auth_identities",
                    "app_users",
                ):
                    await db.execute(text(f"DELETE FROM {table}"))

    mysql_run(scenario)


@pytest.mark.parametrize("which", ["picked_only", "all_sessions"])
def test_mysql_full_batch_all_ineligible_before_lock_still_ends(which):
    """고른 배치(가득 참)가 잠그기 전에 모두 대상에서 빠져도(앱 활동 기록) 다음 배치가 나머지를 처리하고 실행이 끝난다(12/03 R01).

    빠진 행은 commit 된 변경이라 다음 배치의 새 스냅숏에서 대상이 아니다 — 같은 행을 다시 고르지 않는다."""

    async def scenario(sessions):
        w = World(sessions)
        for index in range(4):
            await w.guest_(f"g{index}", CUT - 20 * DAY)
            await w.session(f"s{index}", f"g{index}", CUT - DAY, events=1)
        await w.guest_("u0", NOW - 50 * DAY)
        # 회차 후보는 owner_anonymous_session_id 순 — 첫 배치(크기 2)가 고를 두 회차
        first_two = [
            w.play[f"s{i}"] for i in sorted(range(4), key=lambda i: w.anon[f"g{i}"])[:2]
        ]
        recent = first_two if which == "picked_only" else list(w.play.values())

        async def side_effect():
            async with sessions() as db, db.begin():
                await db.execute(
                    update(PlaySession)
                    .where(PlaySession.id.in_(recent))
                    .values(last_played_at=NOW - DAY)
                )

        HookSession.hook = side_effect
        try:
            result = await asyncio.wait_for(
                run(hooked(sessions), batch_size=2), timeout=60
            )
        finally:
            HookSession.hook = None
        assert result.error_code is None
        for sid in w.play.values():
            assert await w.exists(PlaySession, sid) == (sid in recent)
        assert not await w.exists(GuestSession, w.guest["u0"])
        if which == "picked_only":
            # 1: 2 고름 · 0 삭제(가득 찬 배치) → 2: 남은 2 삭제 → 3: 회차 없는 게스트 1(배치보다 적음) → 끝
            assert (result.processed, result.batches) == (2, 3)
        else:
            # 1: 2 고름 · 0 삭제 → 2: 회차 후보 없음 · 회차 없는 게스트 1 → 끝
            assert (result.processed, result.batches) == (0, 2)
        assert dict(result.details)["guest_sessions"] == (
            3 if which == "picked_only" else 1
        )

    mysql_run(scenario)

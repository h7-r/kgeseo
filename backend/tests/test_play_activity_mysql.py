"""격리 MySQL 에서 회차 마지막 플레이 시각(`play_sessions.last_played_at`, GUEST-D1 · 12/02)을 본다.

실행 조건 · 안전 장치는 `test_npc_turn_idempotency_mysql.py`와 같다(`NPC_IDEMPOTENCY_MYSQL_*`). 실제 라우터 · 의존성은
`test_fe_integration_contract_mysql.Contract` 를 그대로 쓴다(레거시 `case_001` 실제 콘텐츠, 버전 고정은 가상 `case_test` v1).

- 갱신: 회차 생성 · 상호작용(오답 포함) · 힌트 요청(새 해금 · 다시 보기) · NPC player_message — 값은 그 이벤트의 `created_at`.
- 미갱신: NPC auto · 재전송 · 조회(세션 · 단서 · 번들) · 게스트 재발급 · 거절 요청(409 · 404 · 4xx).
- 트랜잭션: 이벤트 INSERT 가 실패하면 시각도 함께 취소. 동시성: 잠금을 기다린 이른 시각이 늦은 시각을 덮지 않음.
- 마이그레이션: 기존 행 NULL 유지 · 색인 열 순서 · downgrade/upgrade 반복.
"""

import asyncio
import os
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, func, select, text

from app.core.config import settings
from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.services.play_activity import touch_locked_play_session, touch_play_session
from tests.test_content_release_mysql import mysql_run
from tests.test_fe_integration_contract_mysql import (
    LEGACY_CASE,
    Contract,
    legacy_answer,
    npc_request,
)
from tests.test_hint_balance_mysql import CASE, pinned, seed, store_with
from tests.test_npc_case_access_mysql import publish_state
from tests.test_npc_general_pack import OFFICIAL
from tests.test_npc_turn import FP
from tests.test_npc_turn_idempotency_mysql import script

pytestmark = pytest.mark.skipif(
    os.environ.get("NPC_IDEMPOTENCY_MYSQL_ISOLATED") != "1",
    reason="explicit isolated NPC idempotency MySQL test database required",
)

REVISION = "4efc37c15f8c"
FAIL_EVENT_ID = str(uuid4())


@pytest.fixture(autouse=True)
def official_pack_configured(monkeypatch):
    monkeypatch.setattr(settings, "npc_general_pack", OFFICIAL)


async def times(sessions, session_id: str) -> tuple[datetime, datetime | None]:
    async with sessions() as db:
        row = (
            await db.execute(
                select(PlaySession.created_at, PlaySession.last_played_at).where(
                    PlaySession.id == session_id
                )
            )
        ).one()
        return row.created_at, row.last_played_at


async def last_played(sessions, session_id: str) -> datetime | None:
    return (await times(sessions, session_id))[1]


async def event_time(sessions, session_id: str, client_event_id: str) -> datetime:
    async with sessions() as db:
        return await db.scalar(
            select(InteractionEvent.created_at).where(
                InteractionEvent.play_session_id == session_id,
                InteractionEvent.client_event_id == client_event_id,
            )
        )


async def event_count(
    sessions, session_id: str, interaction_type: str | None = None
) -> int:
    query = (
        select(func.count())
        .select_from(InteractionEvent)
        .where(InteractionEvent.play_session_id == session_id)
    )
    if interaction_type:
        query = query.where(InteractionEvent.interaction_type == interaction_type)
    async with sessions() as db:
        return await db.scalar(query)


def auto_request(event_id: str | None = None) -> dict:
    return {
        "client_event_id": event_id or str(uuid4()),
        "client_timestamp": "2026-11-03T12:00:00+09:00",
        "trigger": "auto",
    }


# ── 레거시 case_001: 생성 · 상호작용 · 조회 · 거절 ──


def test_mysql_create_and_interactions_update_reads_and_rejections_do_not():
    async def scenario(sessions):
        async with Contract(sessions) as api:
            anonymous_id = await api.anonymous()
            created = await api.start(anonymous_id, LEGACY_CASE)
            assert created.status_code == 201, created.text
            sid = created.json()["data"]["play_session_id"]
            created_at, start = await times(sessions, sid)
            # 회차 생성 = 활동. 생성 시각으로 시작한다
            assert start == created_at

            # 조회 · 이어하기 · 단서 · 번들 · 게스트 재발급은 활동이 아니다
            read = await api.read(sid)
            clues = await api.client.get(f"/api/v1/play-sessions/{sid}/clues")
            assert (await api.session_bundle(sid)).status_code == 200
            assert (await api.case_bundle(LEGACY_CASE)).status_code == 200
            await api.anonymous()
            assert read.status_code == clues.status_code == 200
            assert await last_played(sessions, sid) == start

            wrong_id, right_id = str(uuid4()), str(uuid4())
            wrong = await api.interact(sid, wrong_id, "틀린 답(가상)")
            assert wrong.json()["result_type"] == "incorrect"
            after_wrong = await last_played(sessions, sid)
            # 오답도 확정된 상호작용 — 이벤트와 같은 시각
            assert after_wrong == await event_time(sessions, sid, wrong_id)
            assert after_wrong > start

            replay = await api.interact(sid, wrong_id, "틀린 답(가상)")
            conflict = await api.interact(sid, wrong_id, "다른 답(가상)")
            assert replay.json() == wrong.json() and conflict.status_code == 409
            assert await last_played(sessions, sid) == after_wrong

            right = await api.interact(sid, right_id, legacy_answer())
            assert right.json()["result_type"] == "correct"
            after_right = await last_played(sessions, sid)
            assert (
                after_right == await event_time(sessions, sid, right_id) > after_wrong
            )

            # 해결 뒤 같은 답 다시 제출(상태 변화 없음 · already_completed)도 확정 상호작용
            again_id = str(uuid4())
            again = await api.interact(sid, again_id, legacy_answer())
            assert again.json()["result_type"] == "already_completed"
            after_again = await last_played(sessions, sid)
            assert (
                after_again == await event_time(sessions, sid, again_id) > after_right
            )

            # 거절 요청: 힌트 원문 없음(404) · 레거시 NPC(409) — 행이 없고 시각도 그대로
            no_hint = await api.hint(sid, 1, puzzle_id="PUZZLE_FIRE_CABINET_LOCK")
            npc = await api.npc(sid, npc_request())
            assert (no_hint.status_code, npc.status_code) == (404, 409)
            assert await last_played(sessions, sid) == after_again

            # 응답 계약: 새 열은 어떤 응답에도 나오지 않는다
            for response in (created, read, wrong, right, await api.read(sid)):
                assert "last_played_at" not in response.text

    mysql_run(scenario)


# ── 버전 고정 세션: NPC player_message · auto · 힌트 ──


def test_mysql_npc_player_message_and_hints_update_auto_and_replays_do_not():
    async def scenario(sessions):
        await publish_state(sessions, fingerprint=FP)
        async with Contract(sessions) as api:
            created = await api.start(await api.anonymous(), CASE, 1)
            assert created.status_code == 201, created.text
            sid = created.json()["data"]["play_session_id"]
            start = await last_played(sessions, sid)

            talk = npc_request()
            first = await api.npc(sid, talk)
            assert first.status_code == 200, first.text
            after_talk = await last_played(sessions, sid)
            assert (
                after_talk
                == await event_time(sessions, sid, talk["client_event_id"])
                > start
            )

            replay = await api.npc(sid, talk)
            assert replay.json() == first.json()
            auto_before = await event_count(sessions, sid, "npc_turn")
            auto = await api.npc(sid, auto_request())
            assert auto.status_code == 200, auto.text
            # auto 턴은 이벤트가 남지만 활동이 아니다
            assert await event_count(sessions, sid, "npc_turn") == auto_before + 1
            assert await last_played(sessions, sid) == after_talk

            hint_id = str(uuid4())
            unlocked = await api.hint(sid, 1, hint_id)
            assert unlocked.status_code == 200, unlocked.text
            after_hint = await last_played(sessions, sid)
            assert after_hint == await event_time(sessions, sid, hint_id) > after_talk

            assert (await api.hint(sid, 1, hint_id)).json() == unlocked.json()  # 재전송
            assert await last_played(sessions, sid) == after_hint

            reopen_id = str(uuid4())
            reopened = await api.hint(
                sid, 1, reopen_id
            )  # 이미 연 단계 다시 보기(이벤트 있음)
            assert reopened.status_code == 200
            after_reopen = await last_played(sessions, sid)
            assert (
                after_reopen == await event_time(sessions, sid, reopen_id) > after_hint
            )

            skipped = await api.hint(
                sid, 2, puzzle_id="PZ_B"
            )  # 1단계 건너뜀 · 접근 조건 → 거절
            assert skipped.status_code >= 400
            assert await last_played(sessions, sid) == after_reopen
            assert "last_played_at" not in first.text + unlocked.text

    mysql_run(scenario)


def test_mysql_existing_null_row_stays_null_on_reads_and_starts_on_first_activity():
    async def scenario(sessions):
        sid = await seed(sessions, balance=3)  # 마이그레이션 전부터 있던 회차처럼 NULL
        assert await last_played(sessions, sid) is None
        async with Contract(sessions, store=store_with(pinned())) as api:
            assert (await api.read(sid)).status_code == 200
            assert await last_played(sessions, sid) is None
            hint_id = str(uuid4())
            assert (await api.hint(sid, 1, hint_id)).status_code == 200
        # 백필 전이라도 새 활동은 기록한다(백필은 `IS NULL` 조건이라 이 값을 덮지 않는다)
        assert await last_played(sessions, sid) == await event_time(
            sessions, sid, hint_id
        )

    mysql_run(scenario)


# ── 트랜잭션: 이벤트 저장이 실패하면 시각도 취소 ──


def _fail_marked_event(mapper, connection, target):
    if target.client_event_id == FAIL_EVENT_ID:
        raise RuntimeError("(가상) 이벤트 저장 실패")


def test_mysql_failed_event_insert_rolls_back_last_played_at():
    async def scenario(sessions):
        await publish_state(sessions, fingerprint=FP)
        event.listen(InteractionEvent, "before_insert", _fail_marked_event)
        try:
            async with Contract(sessions) as api:
                legacy = (await api.start(await api.anonymous(), LEGACY_CASE)).json()
                pinned_ = (await api.start(await api.anonymous(), CASE, 1)).json()
                legacy_id = legacy["data"]["play_session_id"]
                pinned_id = pinned_["data"]["play_session_id"]
                before = {
                    sid: await last_played(sessions, sid)
                    for sid in (legacy_id, pinned_id)
                }
                # 상호작용(잠근 행에 ORM 으로 기록)
                with pytest.raises(RuntimeError):
                    await api.interact(legacy_id, FAIL_EVENT_ID, "틀린 답(가상)")
                # NPC player_message(이벤트 INSERT 전에 조건부 UPDATE 가 이미 실행된 경로)
                with pytest.raises(RuntimeError):
                    await api.npc(pinned_id, npc_request(FAIL_EVENT_ID))
                # 힌트
                with pytest.raises(RuntimeError):
                    await api.hint(pinned_id, 1, FAIL_EVENT_ID)
        finally:
            event.remove(InteractionEvent, "before_insert", _fail_marked_event)
        for sid, value in before.items():
            assert await last_played(sessions, sid) == value
            assert await event_count(sessions, sid) == 0

    mysql_run(scenario)


# ── 동시성: 잠금을 기다린 이른 시각이 늦은 시각을 덮지 않는다 ──


@pytest.mark.parametrize("waiting_path", ["conditional_update", "locked_orm"])
def test_mysql_waiter_with_earlier_time_does_not_move_value_backwards(waiting_path):
    async def scenario(sessions):
        sid = await seed(sessions, balance=0)
        early = datetime(2026, 12, 2, 1, 0, 0, 1)
        late = early + timedelta(seconds=5)

        async def waiter():
            async with sessions() as db:
                if waiting_path == "conditional_update":
                    await touch_play_session(db, sid, early)
                else:
                    row = await db.get(
                        PlaySession, sid, with_for_update=True, populate_existing=True
                    )
                    touch_locked_play_session(row, early)
                await db.commit()

        async with sessions() as holder:
            await touch_play_session(
                holder, sid, late
            )  # 행 배타 잠금을 쥔 채 아직 commit 전
            task = asyncio.create_task(waiter())
            await asyncio.sleep(0.5)
            assert not task.done()  # 잠금을 기다리는 중
            await holder.commit()
        await task
        assert await last_played(sessions, sid) == late

    mysql_run(scenario)


def test_mysql_concurrent_requests_leave_the_latest_event_time():
    async def scenario(sessions):
        await publish_state(sessions, fingerprint=FP)
        async with Contract(sessions) as api:
            legacy_id = (await api.start(await api.anonymous(), LEGACY_CASE)).json()[
                "data"
            ]["play_session_id"]
            pinned_id = (await api.start(await api.anonymous(), CASE, 1)).json()[
                "data"
            ]["play_session_id"]
            wrongs = await asyncio.gather(
                *(
                    api.interact(legacy_id, str(uuid4()), f"오답{i}(가상)")
                    for i in range(6)
                )
            )
            # 같은 회차에 player_message 를 동시에 여럿 보내면(FE 는 한 번에 하나) 1단계 재전송 조회의
            # `FOR UPDATE` 간격 잠금 때문에 교착이 나고, 재시도(3회)를 다 쓰면 실패한다 — 활동 시각 기록 전에도
            # 같은 현상(12/02 측정: 60턴 중 기록 전 10 · 기록 후 6 실패). 여기서는 확정된 턴만 놓고 불변식을 본다.
            talks = await asyncio.gather(
                *(api.npc(pinned_id, npc_request()) for _ in range(6)),
                return_exceptions=True,
            )
        assert {r.status_code for r in wrongs} == {200}
        committed_talks = [
            t
            for t in talks
            if not isinstance(t, BaseException) and t.status_code == 200
        ]
        assert committed_talks  # 적어도 하나는 확정된다
        async with sessions() as db:
            for sid, kind, expected in (
                (legacy_id, "submit_answer", 6),
                (pinned_id, "npc_turn", len(committed_talks)),
            ):
                latest = await db.scalar(
                    select(func.max(InteractionEvent.created_at)).where(
                        InteractionEvent.play_session_id == sid,
                        InteractionEvent.interaction_type == kind,
                    )
                )
                # 실패한 턴의 시각은 남지 않고(rollback), 확정된 것 중 가장 늦은 이벤트 시각이 남는다
                assert await last_played(sessions, sid) == latest
                assert await event_count(sessions, sid, kind) == expected

    mysql_run(scenario)


# ── 마이그레이션: 기존 행 NULL · 색인 · 되돌리기 ──


def _run(connection, direction: str) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        getattr(script().get_revision(REVISION).module, direction)()


def test_mysql_migration_keeps_existing_rows_null_and_round_trips():
    async def scenario(sessions):
        engine = sessions.kw["bind"]
        async with engine.begin() as connection:
            await connection.run_sync(_run, "downgrade")
            columns = (
                await connection.execute(text("SHOW COLUMNS FROM play_sessions"))
            ).all()
            assert "last_played_at" not in {c[0] for c in columns}
            anonymous_id, sid = str(uuid4()), str(uuid4())
            await connection.execute(
                text(
                    "INSERT INTO anonymous_sessions (id, created_at, expires_at) "
                    "VALUES (:a, '2026-11-10 00:00:00', '2026-11-11 00:00:00')"
                ),
                {"a": anonymous_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO play_sessions (id, anonymous_session_id, case_id, state_json, "
                    "created_at, updated_at, owner_anonymous_session_id) VALUES "
                    "(:s, :a, 'case_001', '{}', '2026-11-10 00:00:00', '2026-11-10 00:00:00', :a)"
                ),
                {"s": sid, "a": anonymous_id},
            )
        async with engine.begin() as connection:
            await connection.run_sync(_run, "upgrade")
            value = await connection.scalar(
                text("SELECT last_played_at FROM play_sessions WHERE id = :s"),
                {"s": sid},
            )
            column = (
                await connection.execute(
                    text(
                        "SELECT COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'play_sessions' "
                        "AND COLUMN_NAME = 'last_played_at'"
                    )
                )
            ).one()
            index = (
                (
                    await connection.execute(
                        text(
                            "SELECT COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
                            "AND TABLE_NAME = 'play_sessions' AND INDEX_NAME = 'ix_play_sessions_owner_anon_last_played' "
                            "ORDER BY SEQ_IN_INDEX"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert value is None  # 추정 시각을 채우지 않는다
        assert tuple(column) == ("datetime(6)", "YES", None)
        assert index == ["owner_anonymous_session_id", "last_played_at"]

    mysql_run(scenario)

"""격리 MySQL 에서 마지막 플레이 시각 백필(GUEST-D2 · `scripts.backfill_last_played_at`)을 본다.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`). 전체 migration 체인을 적용하고 끝나면 표를 지운다.
CLI 는 실제 시계를 쓰므로(시각 옵션 없음) 가상 데이터는 지금 시각 기준 과거 · 미래로 만든다. 모든 id · 값은 가상이다.
"""

import asyncio
import os
import re
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.services import data_retention as retention
from app.services import play_activity_backfill as backfill
from app.services.local_auth import utc_now
from app.services.play_activity import touch_play_session
from scripts import backfill_last_played_at as cli
from scripts import purge_retention_data as purge
from tests.test_admin_api_mysql import mysql_run
from tests.test_fe_integration_contract_mysql import (
    LEGACY_CASE,
    Contract,
    legacy_answer,
    npc_request,
)
from tests.test_hint_balance_mysql import CASE
from tests.test_npc_case_access_mysql import publish_state
from tests.test_npc_general_pack import OFFICIAL
from tests.test_npc_turn import FP

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MIN = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def official_pack_configured(monkeypatch):
    monkeypatch.setattr(settings, "npc_general_pack", OFFICIAL)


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


# ── 가상 데이터 ──


class World:
    def __init__(self, sessions, base: datetime) -> None:
        self.sessions, self.base = sessions, base
        self.ids: dict[str, str] = {}

    async def anonymous(self) -> str:
        anonymous_id = str(uuid4())
        async with self.sessions() as db, db.begin():
            db.add(
                AnonymousSession(
                    id=anonymous_id,
                    created_at=self.base,
                    expires_at=self.base + timedelta(days=14),
                )
            )
        return anonymous_id

    async def member(self) -> str:
        user_id = str(uuid4())
        async with self.sessions() as db, db.begin():
            db.add(
                AppUser(
                    id=user_id,
                    email=f"backfill-{user_id[:8]}@example.invalid",
                    nickname=f"bf{user_id[:6]}",
                    created_at=self.base,
                    updated_at=self.base,
                )
            )
        return user_id

    async def session(
        self,
        name: str,
        *,
        owner: str = "guest",
        created: timedelta = timedelta(0),
        last_played_at: datetime | None = None,
    ) -> str:
        anonymous_id = await self.anonymous()
        user_id = await self.member() if owner == "member" else None
        sid = str(uuid4())
        created_at = self.base + created
        async with self.sessions() as db, db.begin():
            db.add(
                PlaySession(
                    id=sid,
                    anonymous_session_id=anonymous_id,
                    case_id="case_001",
                    state_json={},
                    created_at=created_at,
                    # updated_at 은 일부러 가장 늦게 — 백필이 이 값을 쓰지 않는지 본다
                    updated_at=created_at + timedelta(days=3),
                    owner_user_id=user_id,
                    owner_anonymous_session_id=anonymous_id
                    if owner == "guest"
                    else None,
                    last_played_at=last_played_at,
                )
            )
        self.ids[name] = sid
        return sid

    async def event(
        self,
        name: str,
        at: timedelta,
        kind: str = "submit_answer",
        payload=None,
        result: str = "incorrect",
    ) -> None:
        async with self.sessions() as db, db.begin():
            db.add(
                InteractionEvent(
                    id=str(uuid4()),
                    play_session_id=self.ids[name],
                    client_event_id=str(uuid4()),
                    interaction_type=kind,
                    target_id=None,
                    payload_json=payload if payload is not None else {},
                    result_type=result,
                    response_json={},
                    created_at=self.base + at,
                )
            )

    async def values(self) -> dict[str, datetime | None]:
        async with self.sessions() as db:
            rows = dict(
                (
                    await db.execute(select(PlaySession.id, PlaySession.last_played_at))
                ).all()
            )
        return {name: rows.get(sid) for name, sid in self.ids.items()}


PLAYER = {"trigger": "player_message", "message_sha256": "x"}
AUTO = {"trigger": "auto"}


async def standard_world(sessions) -> tuple[World, dict[str, datetime | None]]:
    """시나리오 회차와 백필 뒤 기대값(None = NULL 유지)."""
    w = World(sessions, utc_now().replace(microsecond=0) - timedelta(days=10))
    b = w.base
    await w.session("created_only")  # 이벤트 없음 → 생성 시각
    await w.session("mixed")
    await w.event("mixed", 1 * MIN)  # 오답
    await w.event(
        "mixed", 2 * MIN, "unlock_hint", result="already_unlocked"
    )  # 힌트 다시 보기
    await w.event(
        "mixed", 3 * MIN, "inspect", result="already_inspected"
    )  # 상태 변화 없음
    await w.event("mixed", 4 * MIN, "npc_turn", PLAYER, "replied")
    await w.event("mixed", 10 * MIN, "npc_turn", AUTO, "no_reply")  # auto 는 빼고 → 4분
    await w.session("trigger_missing")
    await w.event(
        "trigger_missing", 5 * MIN, "npc_turn", {"focus_object_id": None}, "no_reply"
    )
    await w.session("unlisted_type")
    await w.event("unlisted_type", 6 * MIN, "npc_suggestion_shown", {}, "ok")
    await w.session("auto_only")
    await w.event("auto_only", 7 * MIN, "npc_turn", AUTO, "no_reply")
    await w.session("event_before_created", created=5 * MIN)
    await w.event("event_before_created", 1 * MIN)  # 시계 차이 — 생성 시각이 더 늦다
    await w.session("member", owner="member")
    await w.event("member", 8 * MIN)
    await w.session("legacy", owner="legacy")
    await w.event("legacy", 9 * MIN)
    await w.session("already_set", last_played_at=b + 99 * MIN)
    await w.event("already_set", 100 * MIN)
    await w.session("future_event")
    await w.event("future_event", timedelta(days=20))  # 기준 시각 뒤(시계 이상)
    expected = {
        "created_only": b,
        "mixed": b + 4 * MIN,
        "trigger_missing": b + 5 * MIN,
        "unlisted_type": b + 6 * MIN,
        "auto_only": b,
        "event_before_created": b + 5 * MIN,
        "member": b + 8 * MIN,
        "legacy": None,
        "already_set": b + 99 * MIN,
        "future_event": None,
    }
    return w, expected


def no_identifiers(text_: str, w: World) -> None:
    assert not UUID.search(text_)
    for sid in w.ids.values():
        assert sid not in text_
    assert "example.invalid" not in text_ and "message_sha256" not in text_
    # 시각은 기준 시각(now=) 하나뿐 — 회차 시각 값은 나오지 않는다
    assert len(re.findall(r"\d{4}-\d{2}-\d{2}T", text_)) == 1


def field(output: str, name: str) -> int:
    match = re.search(rf"\b{name}=(\d+)", output)
    assert match, name
    return int(match.group(1))


# ── dry-run · execute · 재실행 ──


def test_mysql_cli_dry_run_then_execute_then_repeat(cli_on_test_db, capsys):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w, expected = await standard_world(sessions)
        before = await w.values()

        assert await cli._run(cli.parse_args([])) == cli.EXIT_OK
        dry = capsys.readouterr().out
        assert await w.values() == before  # 바뀐 것 없음
        assert "changed=0" in dry and "status=DRY_RUN" in dry
        assert field(dry, "reviewed") == 10
        assert field(dry, "already_set") == 1
        assert field(dry, "legacy_protected") == 1
        assert field(dry, "kept_null_future") == 1
        assert field(dry, "restorable") == 7
        assert (
            field(dry, "basis_created_at") == 3
        )  # created_only · auto_only · event_before_created
        assert field(dry, "basis_event") == 4
        assert field(dry, "owner_member") == 1 and field(dry, "owner_guest") == 6
        assert field(dry, "conservative_npc_trigger_unknown") == 1
        assert field(dry, "conservative_unlisted_type") == 1
        assert field(dry, "auto_turn_after_value") == 2  # mixed · auto_only
        no_identifiers(dry, w)

        assert (
            await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
            == cli.EXIT_OK
        )
        out = capsys.readouterr()
        assert await w.values() == expected
        assert field(out.out, "expected_restorable") == 7
        assert field(out.out, "updated") == 7
        assert field(out.out, "kept_null") == 1  # future_event(고른 키 중 시각 이상)
        assert field(out.out, "set_concurrently") == 0
        assert "status=OK" in out.out and "[OK]" in out.out
        no_identifiers(out.out + out.err, w)

        assert (
            await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
            == cli.EXIT_OK
        )
        again = capsys.readouterr().out
        assert field(again, "updated") == 0 and field(again, "expected_restorable") == 0
        assert await w.values() == expected  # 멱등

    mysql_run(scenario)


def test_mysql_dry_run_sends_no_writes_or_lock_statements(cli_on_test_db, capsys):
    async def scenario(sessions):
        cli_on_test_db(sessions)
        await standard_world(sessions)
        engine = sessions.kw["bind"].sync_engine
        statements: list[str] = []

        def record(conn, cursor, statement, *args):
            statements.append(statement.upper())

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert await cli._run(cli.parse_args([])) == cli.EXIT_OK
        finally:
            event.remove(engine, "before_cursor_execute", record)
        joined = "\n".join(statements)
        assert "SET TRANSACTION READ ONLY" in joined
        assert not re.search(r"\b(UPDATE|DELETE|INSERT)\b", joined)
        assert "GET_LOCK" not in joined

    mysql_run(scenario)


# ── 앱 기록과 같은 값(정의 일치) ──


def test_mysql_backfill_reproduces_what_the_app_recorded():
    async def scenario(sessions):
        await publish_state(sessions, fingerprint=FP)
        async with Contract(sessions) as api:
            legacy_sid = (await api.start(await api.anonymous(), LEGACY_CASE)).json()[
                "data"
            ]["play_session_id"]
            await api.interact(legacy_sid, str(uuid4()), "틀린 답(가상)")
            await api.interact(legacy_sid, str(uuid4()), legacy_answer())
            await api.interact(
                legacy_sid, str(uuid4()), legacy_answer()
            )  # 해결 뒤 재제출
            await api.hint(
                legacy_sid, 1, puzzle_id="PUZZLE_FIRE_CABINET_LOCK"
            )  # 404 · 행 없음
            pinned_sid = (await api.start(await api.anonymous(), CASE, 1)).json()[
                "data"
            ]["play_session_id"]
            assert (await api.npc(pinned_sid, npc_request())).status_code == 200
            assert (await api.hint(pinned_sid, 1)).status_code == 200
            assert (await api.hint(pinned_sid, 1)).status_code == 200  # 다시 보기
            auto = {
                "client_event_id": str(uuid4()),
                "client_timestamp": "2026-11-03T12:00:00+09:00",
                "trigger": "auto",
            }
            assert (await api.npc(pinned_sid, auto)).status_code == 200  # 마지막은 auto
        ids = [legacy_sid, pinned_sid]
        async with sessions() as db:
            app_values = dict(
                (
                    await db.execute(
                        select(PlaySession.id, PlaySession.last_played_at).where(
                            PlaySession.id.in_(ids)
                        )
                    )
                ).all()
            )
        assert all(app_values.values())
        async with sessions() as db, db.begin():
            await db.execute(
                update(PlaySession)
                .where(PlaySession.id.in_(ids))
                .values(last_played_at=None)
            )
        result = await backfill.run(sessions, utc_now())
        assert (result.updated, result.error_code) == (2, None)
        async with sessions() as db:
            restored = dict(
                (
                    await db.execute(
                        select(PlaySession.id, PlaySession.last_played_at).where(
                            PlaySession.id.in_(ids)
                        )
                    )
                ).all()
            )
        assert restored == app_values

    mysql_run(scenario)


# ── 동시성 ──


def test_mysql_activity_recorded_after_selection_is_not_overwritten(monkeypatch):
    async def scenario(sessions):
        w, _ = await standard_world(sessions)
        app_time = w.base + timedelta(days=2)
        original = backfill._update

        async def app_writes_first(sessions_, ids, now, lock_check, result):
            # 키를 고른 뒤 · UPDATE 전에 앱이 활동을 기록하고 commit 한다
            async with sessions_() as db:
                await touch_play_session(db, w.ids["mixed"], app_time)
                await db.commit()
            return await original(sessions_, ids, now, lock_check, result)

        monkeypatch.setattr(backfill, "_update", app_writes_first)
        result = await backfill.run(sessions, utc_now())
        values = await w.values()
        assert values["mixed"] == app_time
        assert (result.updated, result.set_concurrently) == (6, 1)

    mysql_run(scenario)


def test_mysql_uncommitted_app_activity_makes_backfill_wait_and_skip():
    async def scenario(sessions):
        w, expected = await standard_world(sessions)
        app_time = w.base + timedelta(days=2)
        async with sessions() as holder:
            # 앱이 회차 행 배타 잠금을 쥔 채 아직 commit 전(이 트랜잭션 전에 백필이 스냅숏을 잡았어도)
            await touch_play_session(holder, w.ids["mixed"], app_time)
            task = asyncio.create_task(backfill.run(sessions, utc_now()))
            await asyncio.sleep(0.8)
            assert not task.done()  # 행 잠금 대기
            await holder.commit()
        result = await task
        values = await w.values()
        assert values["mixed"] == app_time  # 최신 값으로 다시 판정 — 덮지 않음
        assert {k: v for k, v in values.items() if k != "mixed"} == {
            k: v for k, v in expected.items() if k != "mixed"
        }
        assert (result.updated, result.set_concurrently) == (6, 1)

    mysql_run(scenario)


def test_mysql_delete_transfer_and_legacy_change_between_select_and_update(
    monkeypatch,
):
    async def scenario(sessions):
        w, expected = await standard_world(sessions)
        member_id = await w.member()
        original = backfill._update

        async def changes_first(sessions_, ids, now, lock_check, result):
            async with sessions_() as db, db.begin():
                # 삭제(파기 · 수동) — 이벤트 먼저(FK RESTRICT)
                await db.execute(
                    delete(InteractionEvent).where(
                        InteractionEvent.play_session_id == w.ids["created_only"]
                    )
                )
                await db.execute(
                    delete(PlaySession).where(PlaySession.id == w.ids["created_only"])
                )
                # 승계(게스트 → 회원) — 값은 같은 정의로 채운다
                await db.execute(
                    update(PlaySession)
                    .where(PlaySession.id == w.ids["mixed"])
                    .values(owner_user_id=member_id, owner_anonymous_session_id=None)
                )
                # 소유자 두 열이 NULL 로(레거시 판정) — 채우지 않는다
                await db.execute(
                    update(PlaySession)
                    .where(PlaySession.id == w.ids["auto_only"])
                    .values(owner_anonymous_session_id=None)
                )
            return await original(sessions_, ids, now, lock_check, result)

        monkeypatch.setattr(backfill, "_update", changes_first)
        result = await backfill.run(sessions, utc_now())
        values = await w.values()
        async with sessions() as db:
            assert await db.get(PlaySession, w.ids["created_only"]) is None  # 삭제됨
        assert values["created_only"] is None
        assert values["mixed"] == expected["mixed"]  # 승계돼도 같은 값
        assert values["auto_only"] is None
        assert result.deleted_concurrently == 1
        assert result.kept_null == 2  # future_event · 레거시로 바뀐 auto_only
        assert result.updated == 5

    mysql_run(scenario)


# ── 배치 ──


@pytest.mark.parametrize(
    ("batch_size", "batches"), [(1, 8), (3, 3), (7, 2), (8, 1), (500, 1)]
)
def test_mysql_batch_boundaries(batch_size, batches):
    async def scenario(sessions):
        w, expected = await standard_world(sessions)
        result = await backfill.run(sessions, utc_now(), batch_size=batch_size)
        # 고르는 키 = NULL · 레거시 아님 = 8(채울 7 + future_event 1)
        assert (result.batches, result.reviewed_keys, result.updated) == (batches, 8, 7)
        assert await w.values() == expected

    mysql_run(scenario)


def test_mysql_batch_error_rolls_back_only_that_batch_and_retries_deadlock(monkeypatch):
    async def scenario(sessions):
        w, _ = await standard_world(sessions)
        engine = sessions.kw["bind"].sync_engine
        seen = {"updates": 0}

        class _Err(Exception):
            def __init__(self, errno):
                super().__init__(errno, "(가상) 오류")

        def fail(conn, cursor, statement, params, context, executemany):
            if (
                statement.lstrip()
                .upper()
                .startswith("UPDATE PLAY_SESSIONS SET LAST_PLAYED_AT=CASE")
            ):
                seen["updates"] += 1
                if seen["updates"] == 2:  # 두 번째 배치 첫 시도: 교착 → 재시도로 성공
                    raise OperationalError(statement, params, _Err(1213))
                if (
                    seen["updates"] == 4
                ):  # 세 번째 배치: 다른 오류 → 그 배치만 롤백 · 멈춤
                    raise OperationalError(statement, params, _Err(1146))

        event.listen(engine, "before_cursor_execute", fail)
        try:
            result = await backfill.run(sessions, utc_now(), batch_size=3)
        finally:
            event.remove(engine, "before_cursor_execute", fail)
        assert result.error_code == "OperationalError"
        assert result.retries == [1213]
        assert result.batches == 2
        nulls = sum(1 for v in (await w.values()).values() if v is None)
        # 두 배치(6 키)는 commit · 남은 키는 NULL 그대로(레거시 · future 포함)
        assert result.updated + result.kept_null == 6
        assert nulls == 10 - 1 - result.updated  # already_set 제외

    mysql_run(scenario)


# ── 실행 잠금 · 확인 실패 ──


def test_mysql_execute_is_refused_while_the_purge_lock_is_held(cli_on_test_db, capsys):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w, _ = await standard_world(sessions)
        before = await w.values()
        lock = purge.LOCK_PREFIX + db_name  # 정기 파기와 같은 이름
        async with sessions() as holder:
            assert (
                await holder.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock})
            ).scalar() == 1
            code = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
            await holder.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock})
        assert code == cli.EXIT_BUSY
        assert await w.values() == before
        assert "진행 중" in capsys.readouterr().err
        async with sessions() as db:
            assert (
                await db.execute(text("SELECT IS_FREE_LOCK(:n)"), {"n": lock})
            ).scalar() == 1

    mysql_run(scenario)


def test_mysql_lock_lost_between_batches_stops_and_exits_4(
    cli_on_test_db, capsys, monkeypatch
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w, _ = await standard_world(sessions)
        lock_name = purge.LOCK_PREFIX + db_name
        captured = {}

        class Captured(purge._RunLock):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                captured["lock"] = self

        monkeypatch.setattr(purge, "_RunLock", Captured)
        original = backfill._classify
        other = sessions()

        async def steal_after_first(sessions_, ids):
            out = await original(sessions_, ids)
            if "stolen" not in captured:
                captured["stolen"] = True
                lock = captured["lock"]
                await lock.db.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name})
                assert (
                    await other.execute(
                        text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name}
                    )
                ).scalar() == 1
            return out

        monkeypatch.setattr(backfill, "_classify", steal_after_first)
        try:
            code = await cli._run(
                cli.parse_args(["--execute", "--confirm", db_name, "--batch-size", "3"])
            )
        finally:
            await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name})
            await other.close()
        out = capsys.readouterr()
        assert code == cli.EXIT_DB_ERROR
        assert "status=PARTIAL" in out.out and "reason=lock_taken" in out.out
        assert "[LOCK] status=LOST reason=lock_taken" in out.err
        assert field(out.out, "batches") == 1
        filled = sum(1 for v in (await w.values()).values() if v is not None)
        assert filled == 1 + field(out.out, "updated")  # already_set + 첫 배치만
        no_identifiers(out.out + out.err, w)

    mysql_run(scenario)


def test_mysql_confirm_mismatch_and_clock_skew_change_nothing(
    cli_on_test_db, capsys, monkeypatch
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        w, _ = await standard_world(sessions)
        before = await w.values()
        assert (
            await cli._run(cli.parse_args(["--execute", "--confirm", db_name + "_x"]))
            == cli.EXIT_USAGE
        )
        assert await cli._run(cli.parse_args(["--confirm", db_name])) == cli.EXIT_USAGE
        monkeypatch.setattr(settings, "db_name", db_name + "_other")  # 접속 DB 와 다름
        assert (
            await cli._run(
                cli.parse_args(["--execute", "--confirm", db_name + "_other"])
            )
            == cli.EXIT_USAGE
        )
        monkeypatch.setattr(settings, "db_name", db_name)
        monkeypatch.setattr(
            retention, "current_time", lambda: utc_now() + timedelta(minutes=10)
        )
        assert (
            await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
            == cli.EXIT_USAGE
        )
        err = capsys.readouterr().err
        assert "확인 실패" in err and "아무것도 바꾸지 않았습니다" in err
        assert await w.values() == before
        async with sessions() as db:
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(PlaySession)
                    .where(PlaySession.last_played_at.is_not(None))
                )
                == 1
            )

    mysql_run(scenario)


def test_mysql_backfill_racing_real_requests_ends_at_the_latest_player_event():
    """실제 API 활동(상호작용 · NPC player_message)과 백필(배치 1)을 동시에 — 요청은 모두 성공하고, 백필은 교착 · 재시도 없이
    끝나며, 끝난 값은 확정된 플레이어 이벤트의 최댓값이다(백필이 앱 값을 덮거나 더 이른 값으로 되돌리지 않는다).

    요청끼리는 한 번에 하나씩 보낸다 — 서로 다른 회차의 동시 요청은 재전송 조회(`FOR UPDATE` 간격 잠금) 때문에 백필이 없어도
    서로 교착할 수 있다(12/02 측정: 100 요청 중 백필 없이 7 · 백필과 함께 11 실패, 단일 비교). 그 기존 문제와 섞지 않으려는 것."""

    async def scenario(sessions):
        await publish_state(sessions, fingerprint=FP)
        async with Contract(sessions) as api:
            legacy = [
                (await api.start(await api.anonymous(), LEGACY_CASE)).json()["data"][
                    "play_session_id"
                ]
                for _ in range(4)
            ]
            pinned = [
                (await api.start(await api.anonymous(), CASE, 1)).json()["data"][
                    "play_session_id"
                ]
                for _ in range(2)
            ]
            ids = legacy + pinned
            for _round in range(5):
                async with sessions() as db, db.begin():
                    await db.execute(
                        update(PlaySession)
                        .where(PlaySession.id.in_(ids))
                        .values(last_played_at=None)
                    )

                async def player_stream():
                    responses = []
                    for i in range(2):
                        for sid in legacy:
                            responses.append(
                                await api.interact(sid, str(uuid4()), f"오답(가상){i}")
                            )
                        for sid in pinned:
                            responses.append(await api.npc(sid, npc_request()))
                    return responses

                result, responses = await asyncio.gather(
                    backfill.run(sessions, utc_now(), batch_size=1), player_stream()
                )
                assert result.error_code is None, result.error_code
                assert result.retries == []  # 백필 쪽 교착 · 잠금 대기 초과 없음
                assert {r.status_code for r in responses} == {200}
                async with sessions() as db:
                    for sid in ids:
                        latest = await db.scalar(
                            select(func.max(InteractionEvent.created_at)).where(
                                InteractionEvent.play_session_id == sid
                            )
                        )
                        value = (await db.get(PlaySession, sid)).last_played_at
                        assert value == latest
                        await db.rollback()

    mysql_run(scenario)


def test_mysql_late_event_from_an_old_app_version_is_corrected_forward_only(
    monkeypatch,
):
    """배포 중 옛 앱(활동 시각을 기록하지 않는 버전)이 백필 값 계산 뒤 이벤트만 남기면 commit 뒤 확인이 앞으로만 고친다."""

    async def scenario(sessions):
        w, expected = await standard_world(sessions)
        original = backfill._classify

        async def old_app_writes_event(sessions_, ids):
            if w.ids["mixed"] in ids:
                await w.event("mixed", 30 * MIN)  # 활동 시각 없이 이벤트만(옛 버전)
            return await original(sessions_, ids)

        monkeypatch.setattr(backfill, "_classify", old_app_writes_event)
        result = await backfill.run(sessions, utc_now())
        values = await w.values()
        assert values["mixed"] == w.base + 30 * MIN
        assert result.corrected_after_update == 1
        assert {k: v for k, v in values.items() if k != "mixed"} == {
            k: v for k, v in expected.items() if k != "mixed"
        }
        # 다시 돌려도 되돌리지 않는다(값이 있는 회차는 대상 아님)
        again = await backfill.run(sessions, utc_now())
        assert (again.updated, again.corrected_after_update) == (0, 0)
        assert (await w.values())["mixed"] == w.base + 30 * MIN

    mysql_run(scenario)


@pytest.mark.parametrize("stop", ["lock_lost", "write_error"])
def test_mysql_correction_stops_after_lock_loss_or_error_and_keeps_committed_count(
    monkeypatch, stop
):
    """옛 앱의 늦은 이벤트 두 회차 — 첫 보정 commit 뒤 잠금을 잃거나 둘째 보정이 실패하면 둘째는 쓰지 않고, 첫 보정 수는 결과에 남는다(R04)."""

    async def scenario(sessions):
        w, expected = await standard_world(sessions)
        original_classify = backfill._classify
        original_one = backfill._correct_one
        state = {"done": 0, "lost": False}

        async def old_app_writes_events(sessions_, ids):
            await w.event("mixed", 30 * MIN)
            await w.event("member", 31 * MIN)
            return await original_classify(sessions_, ids)

        async def correct_one(sessions_, sid, value, lock_check, result):
            if state["done"] == 1 and stop == "write_error":
                monkeypatch.setattr(
                    backfill,
                    "_forward_statement",
                    lambda *_: text("UPDATE no_such_table SET x = 1"),
                )
            out = await original_one(sessions_, sid, value, lock_check, result)
            state["done"] += 1
            state["lost"] = True
            return out

        async def lock_check():
            if state["lost"] and stop == "lock_lost":
                raise retention.RunLockLost("lock_taken")

        monkeypatch.setattr(backfill, "_classify", old_app_writes_events)
        monkeypatch.setattr(backfill, "_correct_one", correct_one)
        result = await backfill.run(sessions, utc_now(), lock_check=lock_check)
        values = await w.values()
        late = {"mixed": w.base + 30 * MIN, "member": w.base + 31 * MIN}
        corrected = [name for name in late if values[name] == late[name]]
        assert len(corrected) == 1  # 하나만 고쳐졌다
        (other,) = set(late) - set(corrected)
        assert (
            values[other] == expected[other]
        )  # 다른 하나는 백필 값 그대로(되돌림 없음)
        assert result.corrected_after_update == 1
        assert result.updated == sum(
            1 for k, v in expected.items() if v is not None and k != "already_set"
        )
        if stop == "lock_lost":
            assert (result.error_code, result.lock_lost) == (
                "RunLockLost",
                "lock_taken",
            )
        else:
            assert result.error_code == "ProgrammingError"
        assert cli._status(result) == "PARTIAL"

    mysql_run(scenario)

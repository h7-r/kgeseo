"""마지막 플레이 시각 백필 CLI · 정의 — DB 없이 보는 것(옵션 · 사용 오류 · SQL 정의 · 출력 형식).

실제 실행 · 동시성 · 잠금은 `test_play_activity_backfill_mysql.py`(격리 MySQL).
"""

import asyncio
import re

import pytest

from app.core.config import settings
from app.services import play_activity_backfill as backfill
from scripts import backfill_last_played_at as cli
from scripts import purge_retention_data as purge


def test_defaults_are_dry_run_and_batch_500():
    args = cli.parse_args([])
    assert (args.execute, args.confirm, args.batch_size) == (False, None, 500)
    assert backfill.DEFAULT_BATCH_SIZE == 500


@pytest.mark.parametrize(
    "argv",
    [
        ["--exec"],  # 줄임 옵션 거부
        ["--conf", "x"],
        ["--batch-size", "0"],
        ["--batch-size", "5001"],
        ["--tasks", "guest_play_purge"],  # 이 CLI 에는 작업 선택이 없다
        ["--now", "2026-01-01"],  # 시각을 바꾸는 옵션은 없다
    ],
)
def test_bad_options_exit_2_without_touching_the_db(argv, capsys):
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "사용 오류" in capsys.readouterr().err


def test_execute_needs_the_exact_db_name_before_connecting(monkeypatch, capsys):
    monkeypatch.setattr(settings, "db_name", "waegok_prod_like")

    def never(*_a, **_k):
        raise AssertionError("DB 에 접속하면 안 된다")

    monkeypatch.setattr(purge, "_reference_time", never)
    for argv in (
        ["--execute"],
        ["--execute", "--confirm", "other"],
        ["--confirm", "x"],
    ):
        assert asyncio.run(cli._run(cli.parse_args(argv))) == cli.EXIT_USAGE
    assert capsys.readouterr().err.count("사용 오류") == 3


def test_exit_codes_and_lock_name_are_the_purge_cli_ones():
    assert (cli.EXIT_OK, cli.EXIT_USAGE, cli.EXIT_BUSY, cli.EXIT_DB_ERROR) == (
        0,
        2,
        3,
        4,
    )
    # 같은 이름의 GET_LOCK 을 쓰도록 정기 파기 CLI 의 잠금 · 접두어를 그대로 가져다 쓴다
    source = open(cli.__file__, encoding="utf-8").read()
    assert "purge.LOCK_PREFIX + configured_db" in source and "purge._RunLock(" in source


def _sql(statement) -> str:
    return re.sub(r"\s+", " ", str(statement))


def test_values_are_read_without_locks_and_exclude_only_auto_turns():
    sql = _sql(backfill._VALUES_SQL)
    assert sql.lstrip().startswith("SELECT p.id, p.created_at, p.last_played_at,")
    assert "FOR UPDATE" not in sql.upper() and "FOR SHARE" not in sql.upper()
    assert "updated_at" not in sql  # 갱신 시각은 활동 근거로 쓰지 않는다
    # auto 만 뺀다 — trigger 가 없으면 '' 로 보고 포함(보수적)
    assert (
        "NOT (e.interaction_type = 'npc_turn' AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT("
        "e.payload_json, '$.trigger')), '') = 'auto')"
    ) in sql


def _compiled(statement) -> str:
    from sqlalchemy.dialects import mysql

    return str(statement.compile(dialect=mysql.dialect()))


def test_update_touches_only_play_sessions_and_rechecks_null_and_legacy():
    from datetime import datetime

    sql = _compiled(backfill._update_statement({"a": datetime(2026, 11, 10)}))
    assert sql.startswith(
        "UPDATE play_sessions SET last_played_at=CASE play_sessions.id"
    )
    assert (
        "interaction_events" not in sql
    )  # DML 안에서 이벤트 표를 읽지 않는다(잠금 없음)
    assert "play_sessions.last_played_at IS NULL" in sql
    assert (
        "(play_sessions.owner_user_id IS NOT NULL OR "
        "play_sessions.owner_anonymous_session_id IS NOT NULL)"
    ) in sql
    forward = _compiled(backfill._forward_statement("a", datetime(2026, 11, 10)))
    assert "play_sessions.last_played_at < " in forward  # 앞으로만


def test_value_is_the_later_of_creation_and_last_player_event():
    from datetime import datetime, timedelta

    created = datetime(2026, 11, 10)
    assert backfill._value(created, None) == created
    assert backfill._value(created, created - timedelta(seconds=1)) == created
    assert backfill._value(
        created, created + timedelta(minutes=3)
    ) == created + timedelta(minutes=3)


def test_connected_types_match_the_http_write_paths():
    from typing import get_args

    from app.schemas import interaction as schema
    from app.services.hint import HINT_INTERACTION_TYPE
    from app.services.npc_turn_service import NPC_TURN_EVENT_TYPE

    interaction_types = {
        get_args(model.model_fields["interaction_type"].annotation)[0]
        for model in (
            schema.SubmitAnswerInteraction,
            schema.CombineCluesInteraction,
            schema.InspectInteraction,
            schema.NavigateInteraction,
            schema.SelectChoiceInteraction,
            schema.CompletePuzzleInteraction,
        )
    }
    assert len(interaction_types) == 6
    assert set(backfill.CONNECTED_TYPES) == interaction_types | {
        HINT_INTERACTION_TYPE,
        NPC_TURN_EVENT_TYPE,
    }


def test_result_line_has_counts_only():
    plan = backfill.BackfillPlan(*range(12))
    result = backfill.BackfillResult(
        expected=plan, updated=3, batches=1, reviewed_keys=4
    )
    line = cli._result_line(result)
    assert "status=OK expected_restorable=4 updated=3 batches=1" in line
    result.error_code, result.lock_lost = "RunLockLost", "lock_taken"
    assert "status=PARTIAL" in cli._result_line(result)
    assert "reason=lock_taken" in cli._result_line(result)
    fields = cli._plan_fields(plan)
    assert set(re.findall(r"(\w+)=", fields)) == set(
        backfill.BackfillPlan.__dataclass_fields__
    )


# ── 앞으로 보정(_correct_forward) — 실행 잠금 · 부분 실패(12/03 3E 독립 검토 R04) ──
# 가짜 세션: 보정 대상 읽기(_VALUES_SQL)는 늦은 이벤트가 있는 회차들을 돌려주고, 보정 쓰기는 `writes` 에 남긴다.


class _Row:
    def __init__(self, sid, last, later):
        self.id, self.last_played_at, self.max_player = sid, last, later
        self.created_at = last


class _FakeDB:
    def __init__(self, world):
        self.world = world

    def begin(self):
        world = self.world

        class _Tx:
            async def __aenter__(self_inner):
                world.begun += 1

            async def __aexit__(self_inner, kind, *_):
                if kind is None:
                    world.committed.extend(world.pending)
                world.pending.clear()

        return _Tx()

    async def execute(self, statement, params=None):
        if statement is backfill._VALUES_SQL:

            class _Result:
                def all(self_inner):
                    return list(self.world.rows)

            return _Result()
        failure = self.world.failures.pop(0) if self.world.failures else None
        if failure is not None:
            raise failure
        self.world.pending.append(statement)

        class _Written:
            rowcount = 1

        return _Written()

    async def rollback(self):
        pass


class _FakeWorld:
    def __init__(self, count, failures=()):
        from datetime import datetime, timedelta

        base = datetime(2026, 11, 1)
        self.rows = [
            _Row(f"s{i}", base, base + timedelta(minutes=i + 1)) for i in range(count)
        ]
        self.failures = list(failures)  # 보정 쓰기 시도마다 하나씩(None = 성공)
        self.pending, self.committed, self.begun = [], [], 0

    def sessions(self):
        world = self

        class _Ctx:
            async def __aenter__(self_inner):
                return _FakeDB(world)

            async def __aexit__(self_inner, *_):
                pass

        return _Ctx()


def _operational(code):
    from sqlalchemy.exc import OperationalError

    return OperationalError("UPDATE", {}, Exception(code, "x"))


NOW_FIXED = __import__("datetime").datetime(2026, 12, 3)


def _correct(world, lock_check):
    result = backfill.BackfillResult(expected=None)

    async def go():
        await backfill._correct_forward(
            world.sessions, [r.id for r in world.rows], NOW_FIXED, lock_check, result
        )

    return result, go


def test_correction_checks_the_run_lock_before_every_write_and_stops_after_loss():
    from app.services import data_retention as retention

    world = _FakeWorld(3)
    checks = []

    async def lock_check():
        checks.append(world.begun)
        if len(checks) == 2:  # 첫 보정 commit 뒤 잠금을 잃었다
            raise retention.RunLockLost("lock_taken")

    result, go = _correct(world, lock_check)
    with pytest.raises(retention.RunLockLost):
        asyncio.run(go())
    assert checks == [0, 1]  # 쓰기 트랜잭션마다 그 앞에서 확인
    assert len(world.committed) == 1 and world.begun == 1  # 잃은 뒤 더 쓰지 않는다
    assert result.corrected_after_update == 1  # commit 한 보정 수는 남는다


def test_correction_failure_keeps_the_count_already_committed():
    world = _FakeWorld(3, failures=[None, _operational(1146)])
    result, go = _correct(world, None)
    with pytest.raises(Exception) as raised:
        asyncio.run(go())
    assert type(raised.value).__name__ == "OperationalError"
    assert result.corrected_after_update == 1 and len(world.committed) == 1


def test_correction_retries_deadlock_and_rechecks_the_lock_each_attempt():
    world = _FakeWorld(1, failures=[_operational(1213), None])
    checks = []

    async def lock_check():
        checks.append(world.begun)

    result, go = _correct(world, lock_check)
    asyncio.run(go())
    assert checks == [0, 1]  # 재시도 전에도 확인
    assert result.retries == [1213] and result.corrected_after_update == 1


def test_run_reports_partial_when_only_corrections_were_committed(monkeypatch):
    from app.services import data_retention as retention

    calls = []

    async def select_ids(sessions, cursor, limit):
        return ["s1"] if not cursor else []

    async def update_none(*_):
        return 0

    async def classify(sessions, ids):
        return 1, 0

    async def correct_one(sessions, sid, value, lock_check, result):
        calls.append(sid)
        if len(calls) == 2:
            raise retention.RunLockLost("lock_taken")
        return 1

    world = _FakeWorld(2)
    monkeypatch.setattr(backfill, "_select_ids", select_ids)
    monkeypatch.setattr(backfill, "_update", update_none)
    monkeypatch.setattr(backfill, "_classify", classify)
    monkeypatch.setattr(backfill, "_correct_one", correct_one)
    result = asyncio.run(backfill.run(world.sessions, NOW_FIXED))
    assert (result.updated, result.corrected_after_update) == (0, 1)
    assert (result.error_code, result.lock_lost) == ("RunLockLost", "lock_taken")
    assert cli._status(result) == "PARTIAL"
    nothing = backfill.BackfillResult(expected=None, error_code="RunLockLost")
    assert cli._status(nothing) == "FAIL"

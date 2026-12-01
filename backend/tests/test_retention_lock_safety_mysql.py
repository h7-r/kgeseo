"""격리 MySQL — 정기 파기 실행 잠금 안정성(STEP 19 · 설계 v0.2 · PM 승인 D1~D7).

- A. 다음 배치의 잠금 확인 전에 잠금을 잃음(연결 KILL · 같은 연결에서 해제 · 해제 뒤 다른 연결이 잡음): 추가 배치 0 · 다음 작업 NOT_RUN ·
  커밋 건수 보존 · 종료 4 · 다시 실행하면 남은 대상만.
- B. 확인 통과 직후 · 배치 실행 중에 잠금 연결 유실: 그 배치 하나는 끝까지 간다(받아들인 위험 D5) · 다음 확인에서 멈춘다.
- 마지막 배치 뒤 유실(D2) · 해제 실패 0/NULL/예외(D3) · 정상 실행의 확인 문장 수 · dry-run 에는 잠금 문장이 없음.

시험 계정은 **자기 연결만** KILL 한다(PROCESSLIST 로 같은 계정 · 같은 격리 스키마인지 확인한 뒤). 전역 권한을 더하지 않는다.
실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`).
"""

import asyncio
import os

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.account_data import LoginThrottle
from app.models.password_reset import PasswordResetVerifyThrottle
from app.services import data_retention as retention
from app.services.local_auth import utc_now
from scripts import purge_retention_data as cli
from tests.test_admin_api_mysql import mysql_run
from tests.test_auth_retention_races_mysql import (
    RACE_LIMIT,
    BatchGate,
    seed_login_rows,
)
from tests.test_data_retention_mysql import (  # noqa: F401 — cli_on_test_db 는 fixture
    DAY,
    add,
    cli_on_test_db,
    fake_hash,
    keys_of,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

LOGIN = retention.TASK_LOGIN_THROTTLE_PURGE
VERIFY = retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE


def lock_name() -> str:
    return cli.LOCK_PREFIX + settings.db_name[: 64 - len(cli.LOCK_PREFIX)]


def argv(db_name: str, tasks=(LOGIN, VERIFY)) -> list[str]:
    return [
        "--execute",
        "--confirm",
        db_name,
        "--tasks",
        ",".join(tasks),
        "--batch-size",
        "1",
    ]


@pytest.fixture
def hooked_lock(monkeypatch):
    """CLI 의 _RunLock 을 감싸 만든 객체를 잡고, 마지막 확인 · 해제 직전에 끼울 동작을 받는다."""
    state = {
        "lock": None,
        "before_final": None,
        "before_release": None,
        "before_check": None,  # async (lock, 몇 번째 확인)
        "fail_sql": None,  # 문장 문자열을 받아 True 면 그 문장을 보내지 않고 오류(연결 · 잠금은 살아 있다)
        "on_fail": None,  # async (lock, 원래 execute) — 오류를 내기 직전
        "checks": 0,
    }

    class Hooked(cli._RunLock):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            state["lock"] = self
            original = self.db.execute

            async def execute(statement, *a, **k):
                rule = state["fail_sql"]
                if rule is not None and rule(str(statement)):
                    if state["on_fail"]:
                        await state["on_fail"](self, original)
                    raise OperationalError(
                        "(simulated)", {}, Exception(2013, "(simulated)")
                    )
                return await original(statement, *a, **k)

            self.db.execute = execute

        async def check(self):
            state["checks"] += 1
            if state["before_check"]:
                await state["before_check"](self, state["checks"])
            await super().check()

        async def final_check(self):
            if state["before_final"]:
                await state["before_final"](self)
            await super().final_check()

        async def release_lock(self):
            if state["before_release"]:
                await state["before_release"](self)
            await super().release_lock()

    monkeypatch.setattr(cli, "_RunLock", Hooked)
    return state


async def holder_of(sessions):
    async with sessions() as db:
        return await db.scalar(text("SELECT IS_USED_LOCK(:n)"), {"n": lock_name()})


async def kill_own_connection(sessions, connection_id: int) -> None:
    """시험이 만든 연결인지(같은 시험 계정 · 같은 격리 스키마 · 이 확인 연결이 아님) 확인한 뒤에만 끊는다."""
    async with sessions() as db:
        me = await db.scalar(text("SELECT CONNECTION_ID()"))
        user, schema = (
            await db.execute(
                text(
                    "SELECT USER, DB FROM information_schema.PROCESSLIST WHERE ID = :id"
                ),
                {"id": connection_id},
            )
        ).one()
        account = await db.scalar(
            text("SELECT SUBSTRING_INDEX(CURRENT_USER(), '@', 1)")
        )
        assert connection_id != me and user == account and schema == settings.db_name
        await db.execute(text(f"KILL CONNECTION {int(connection_id)}"))
    for _ in range(50):
        if await holder_of(sessions) != connection_id:
            return
        await asyncio.sleep(0.1)
    raise AssertionError("killed connection still holds the lock")


async def seed_verify_rows(sessions, count: int) -> set[str]:
    now = utc_now()
    keys = {fake_hash(f"v{i:02d}") for i in range(count)}
    await add(
        sessions,
        *(
            PasswordResetVerifyThrottle(
                key_hash=k, failed_count=2, window_started_at=now - 2 * DAY
            )
            for k in keys
        ),
    )
    return keys


async def all_keys(sessions) -> set[str]:
    return await keys_of(
        sessions, LoginThrottle, LoginThrottle.key_hash
    ) | await keys_of(
        sessions, PasswordResetVerifyThrottle, PasswordResetVerifyThrottle.key_hash
    )


def count_statements(sessions, needle: str):
    seen: list[str] = []
    engine = sessions.kw["bind"].sync_engine

    def record(conn, cursor, statement, parameters, context, many):
        if needle in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return seen, lambda: event.remove(engine, "before_cursor_execute", record)


# ---------------------------------------------------------------- A. 다음 배치 확인 전 유실


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("kill", retention.LOCK_CONNECTION_LOST),
        ("release", retention.LOCK_RELEASED),
        ("taken", retention.LOCK_TAKEN),
    ],
)
def test_lock_lost_before_the_next_batch_runs_nothing_more(
    monkeypatch,
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
    how,
    reason,
):
    gate = BatchGate(monkeypatch)

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        login_doomed, kept = await seed_login_rows(sessions, 6, 2)
        verify_doomed = await seed_verify_rows(sessions, 2)
        gate.arm("A", after=2)
        run_a = asyncio.create_task(cli._run(cli.parse_args(argv(db_name))), name="A")
        await asyncio.wait_for(gate.paused["A"].wait(), RACE_LIMIT)
        lock = hooked_lock["lock"]
        other = None
        if how == "kill":
            await kill_own_connection(sessions, lock.owner_id)
        else:
            # A 가 멈춘 동안 A 의 잠금 세션으로 직접 푼다(시험 전용 — 같은 연결이라 풀린다)
            released = (
                await lock.db.execute(
                    text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()}
                )
            ).scalar()
            assert released == 1
            if how == "taken":
                other = sessions()
                got = (
                    await other.execute(
                        text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name()}
                    )
                ).scalar()
                assert got == 1
        gate.resume["A"].set()
        code = await asyncio.wait_for(run_a, RACE_LIMIT)
        out = capsys.readouterr()
        if other is not None:
            await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()})
            await other.close()
        await sessions.kw["bind"].dispose()

        a_batches = [p for n, p, _ in gate.log if n == "A"]
        assert code == cli.EXIT_DB_ERROR
        assert a_batches == [1, 1]  # 잃은 뒤 배치 0
        assert (
            f"  task={LOGIN} status=PARTIAL targets=6 processed=2 batches=2 "
            f"error=RunLockLost reason={reason}" in out.out
        )
        assert (
            f"  task={VERIFY} status=NOT_RUN targets=2 processed=0 batches=0 reason={reason}"
            in out.out
        )
        assert f"[LOCK] status=LOST reason={reason}" in out.err
        remaining = await all_keys(sessions)
        # 커밋한 2건만 지워졌다 — 남길 행 · 다음 작업의 대상은 그대로
        assert len(login_doomed & remaining) == 4
        assert verify_doomed <= remaining and kept <= remaining
        assert remaining <= login_doomed | verify_doomed | kept
        assert await holder_of(sessions) is None  # 잠금이 남지 않았다(연결 폐기)

        # 다시 실행 — 남은 대상만 처리하고 정상 종료
        again = await cli._run(cli.parse_args(argv(db_name)))
        out = capsys.readouterr()
        assert again == cli.EXIT_OK, out.err
        assert f"  task={LOGIN} status=OK targets=4 processed=4" in out.out
        assert f"  task={VERIFY} status=OK targets=2 processed=2" in out.out
        assert await all_keys(sessions) == kept
        print(
            f"lock lost before next batch how={how}: A_batches={a_batches} exit={code}"
        )

    mysql_run(scenario)


# ---------------------------------------------------------------- B. 배치 실행 중 유실


def test_lock_lost_during_a_batch_lets_only_that_batch_finish(
    monkeypatch,
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
):
    """확인을 통과한 두 번째 배치 안에서 잠금 연결을 끊고 다른 연결이 잠금을 잡는다 — 그 배치는 다른 연결(C_b)로 끝까지 커밋되고(겹친 배치 1),
    다음 확인에서 멈춘다. 그 뒤 배치 · 작업 없음."""
    original = retention._RUNNERS[LOGIN]
    seen = {"calls": 0, "holder_during": None}

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        login_doomed, kept = await seed_login_rows(sessions, 6, 2)
        await seed_verify_rows(sessions, 2)
        other = sessions()

        async def runner(db, now, batch_size):
            seen["calls"] += 1
            if seen["calls"] == 2:
                await kill_own_connection(sessions, hooked_lock["lock"].owner_id)
                got = (
                    await other.execute(
                        text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name()}
                    )
                ).scalar()
                assert got == 1
                seen["holder_during"] = await holder_of(sessions)
            return await original(db, now, batch_size)

        monkeypatch.setitem(retention._RUNNERS, LOGIN, runner)
        code = await asyncio.wait_for(
            cli._run(cli.parse_args(argv(db_name))), RACE_LIMIT
        )
        out = capsys.readouterr()
        await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()})
        await other.close()
        await sessions.kw["bind"].dispose()

        reason = retention.LOCK_CONNECTION_LOST
        assert code == cli.EXIT_DB_ERROR
        assert (
            seen["calls"] == 2
        )  # 진행 중이던 배치만 끝났다 — 세 번째는 시작하지 않았다
        assert seen["holder_during"] not in (
            None,
            hooked_lock["lock"].owner_id,
        )  # 겹친 배치 1
        assert (
            f"  task={LOGIN} status=PARTIAL targets=6 processed=2 batches=2 "
            f"error=RunLockLost reason={reason}" in out.out
        )
        assert f"  task={VERIFY} status=NOT_RUN" in out.out
        assert len(login_doomed & await all_keys(sessions)) == 4
        assert kept <= await all_keys(sessions)
        print(f"lock lost during a batch: runner_calls={seen['calls']} exit={code}")

    mysql_run(scenario)


# ---------------------------------------------------------------- 마지막 배치 뒤 · 해제


def test_lock_lost_after_the_last_batch_keeps_ok_lines(
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        _, kept = await seed_login_rows(sessions, 3, 1)
        await seed_verify_rows(sessions, 1)

        async def kill_before_final(lock):
            await kill_own_connection(sessions, lock.owner_id)

        hooked_lock["before_final"] = kill_before_final
        code = await cli._run(cli.parse_args(argv(db_name)))
        out = capsys.readouterr()
        await sessions.kw["bind"].dispose()
        assert code == cli.EXIT_DB_ERROR
        assert f"  task={LOGIN} status=OK targets=3 processed=3" in out.out
        assert f"  task={VERIFY} status=OK targets=1 processed=1" in out.out
        assert (
            "[LOCK] status=LOST_AFTER_LAST_BATCH reason=lock_connection_lost" in out.err
        )
        assert "다시 실행할 필요는 없습니다" in out.err
        assert await all_keys(sessions) == kept
        assert await holder_of(sessions) is None

    mysql_run(scenario)


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("kill", "release_error"),
        ("already_released", "release_not_held"),
        ("taken", "release_not_owner"),
    ],
)
def test_release_failure_keeps_results_and_exits_4(
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
    how,
    reason,
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        _, kept = await seed_login_rows(sessions, 2, 1)
        await seed_verify_rows(sessions, 1)
        other = sessions()

        async def break_release(lock):
            if how == "kill":
                await kill_own_connection(sessions, lock.owner_id)
                return
            await lock.db.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()})
            if how == "taken":
                got = (
                    await other.execute(
                        text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name()}
                    )
                ).scalar()
                assert got == 1

        hooked_lock["before_release"] = break_release
        code = await cli._run(cli.parse_args(argv(db_name)))
        out = capsys.readouterr()
        await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()})
        await other.close()
        await sessions.kw["bind"].dispose()
        assert code == cli.EXIT_DB_ERROR
        assert f"  task={LOGIN} status=OK targets=2 processed=2" in out.out
        assert f"[LOCK] status=RELEASE_FAILED reason={reason}" in out.err
        assert await all_keys(sessions) == kept
        assert await holder_of(sessions) is None
        owner = hooked_lock["lock"].owner_id
        # 해제를 확인 못 한 연결은 실제로 닫혔다(풀로 돌아가지 않았다)
        assert not await connection_alive(sessions, owner)
        assert owner not in await pooled_connection_ids(sessions)

    mysql_run(scenario)


# ---------------------------------------------------------------- 정상 실행 · dry-run


def test_normal_run_checks_before_every_task_and_batch_attempt(
    cli_on_test_db,  # noqa: F811
    capsys,
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        _, kept = await seed_login_rows(sessions, 2, 1)
        await seed_verify_rows(sessions, 1)
        checks, stop = count_statements(sessions, "IS_USED_LOCK")
        try:
            code = await cli._run(cli.parse_args(argv(db_name)))
        finally:
            stop()
        out = capsys.readouterr()
        assert code == cli.EXIT_OK, out.err
        # 작업 2 시작 + 배치 시도(로그인 3 = 2건 + 빈 조회 1 · 확인 2 = 1건 + 빈 조회 1) + 마지막 1
        assert len(checks) == 2 + 3 + 2 + 1
        assert "[LOCK]" not in out.err
        assert await holder_of(sessions) is None
        assert await all_keys(sessions) == kept

    mysql_run(scenario)


def test_dry_run_sends_no_lock_statements(
    cli_on_test_db,  # noqa: F811
    capsys,
):
    async def scenario(sessions):
        cli_on_test_db(sessions)
        await seed_login_rows(sessions, 1, 1)
        locks, stop = count_statements(sessions, "LOCK(")
        try:
            code = await cli._run(cli.parse_args([]))
        finally:
            stop()
        assert code == cli.EXIT_OK
        assert locks == []
        assert "status=DRY_RUN" in capsys.readouterr().out

    mysql_run(scenario)


# ---------------------------------------------------------------- 잠금 연결의 실제 폐기 · 잠금 해제(연결 수명)


async def connection_alive(sessions, connection_id: int) -> bool:
    async with sessions() as db:
        found = await db.scalar(
            text("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID = :id"),
            {"id": connection_id},
        )
    return bool(found)


async def pooled_connection_ids(sessions, count: int = 6) -> set[int]:
    """풀에서 연결 여러 개를 한꺼번에 꺼내 그 ID 들(버린 연결이 풀에 돌아왔다면 여기 섞인다)."""
    opened = [sessions() for _ in range(count)]
    try:
        return {await db.scalar(text("SELECT CONNECTION_ID()")) for db in opened}
    finally:
        for db in opened:
            await db.close()


async def lock_is_free_for_others(sessions) -> int:
    """다른 연결이 그 잠금을 잡을 수 있는가 — 잡았다가 바로 푼다. 잡은 연결 ID 를 돌려준다."""
    async with sessions() as db:
        got = (
            await db.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name()})
        ).scalar()
        assert got == 1
        me = await db.scalar(text("SELECT CONNECTION_ID()"))
        released = (
            await db.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name()})
        ).scalar()
        assert released == 1
    return me


def test_check_error_on_a_live_lock_connection_discards_it_and_frees_the_lock(
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
):
    """확인 문장만 실패하고 원래 연결 · 잠금은 살아 있는 경우(fail closed): 실행은 멈추고, 그 연결은 풀로 돌아가지 않고 실제로 닫혀
    (PROCESSLIST 에서 사라짐) 서버가 잠금을 푼다 — 다른 연결이 바로 GET_LOCK 에 성공한다. 새 연결은 잠금 주인으로 오인되지 않는다.
    (Session.close · rollback 만으로 GET_LOCK 이 풀린다고 가정하지 않는다 — 풀에 돌아간 연결은 잠금을 계속 쥔다.)"""
    seen = {}

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        login_doomed, kept = await seed_login_rows(sessions, 3, 1)
        await seed_verify_rows(sessions, 1)

        async def break_first_batch_check(lock, call):
            if call != 2:  # 1 = 작업 시작 전, 2 = 첫 배치 시도 전
                return
            seen["owner"] = lock.owner_id
            seen["held_before"] = await holder_of(sessions)
            seen["alive_before"] = await connection_alive(sessions, lock.owner_id)
            hooked_lock["fail_sql"] = lambda sql: "IS_USED_LOCK" in sql

        hooked_lock["before_check"] = break_first_batch_check
        code = await cli._run(cli.parse_args(argv(db_name)))
        out = capsys.readouterr()
        owner = seen["owner"]
        # 실패 직전 잠금 · 연결은 살아 있었다
        assert seen["held_before"] == owner and seen["alive_before"]
        assert code == cli.EXIT_DB_ERROR
        reason = retention.LOCK_CONNECTION_LOST
        assert (
            f"  task={LOGIN} status=FAIL targets=3 processed=0 batches=0 "
            f"error=RunLockLost reason={reason}" in out.out
        )
        assert f"  task={VERIFY} status=NOT_RUN" in out.out
        assert f"[LOCK] status=LOST reason={reason}" in out.err
        # 물리 연결 폐기 · 잠금 해제
        assert not await connection_alive(sessions, owner)
        assert await holder_of(sessions) is None
        assert owner not in await pooled_connection_ids(sessions)
        assert await lock_is_free_for_others(sessions) != owner
        remaining = await all_keys(sessions)
        assert login_doomed <= remaining and kept <= remaining
        print(f"check error on live connection: exit={code} closed=True lock_free=True")

    mysql_run(scenario)


def test_owner_id_failure_after_acquire_starts_nothing_and_frees_the_lock(
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
):
    """GET_LOCK 은 성공했지만 바로 뒤 CONNECTION_ID() 기록이 실패: 파기를 시작하지 않고(ACQUIRE_FAILED · 종료 4) 그 연결을 실제로 닫아 잠금을 푼다."""
    seen = {}

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        login_doomed, kept = await seed_login_rows(sessions, 2, 1)

        async def remember_holder(lock, original):
            seen["holder"] = (
                await original(text("SELECT IS_USED_LOCK(:n)"), {"n": lock_name()})
            ).scalar()

        hooked_lock["fail_sql"] = lambda sql: sql.strip() == "SELECT CONNECTION_ID()"
        hooked_lock["on_fail"] = remember_holder
        code = await cli._run(cli.parse_args(argv(db_name, (LOGIN,))))
        out = capsys.readouterr()
        holder = seen["holder"]
        assert holder is not None  # 실패 순간 이 연결이 잠금을 쥐고 있었다
        assert code == cli.EXIT_DB_ERROR
        assert "[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error" in out.err
        assert "task=" not in out.out  # 아무 작업도 하지 않았다
        assert not await connection_alive(sessions, holder)
        assert await holder_of(sessions) is None
        assert holder not in await pooled_connection_ids(sessions)
        assert await lock_is_free_for_others(sessions) != holder
        assert await all_keys(sessions) == login_doomed | kept

    mysql_run(scenario)


# ---------------------------------------------------------------- 실제 1205 뒤 · 재시도 확인 직전 잠금 유실


def test_lock_lost_right_before_a_real_1205_retry(
    monkeypatch,
    cli_on_test_db,  # noqa: F811
    hooked_lock,
    capsys,
):
    """실제 1205: 다른 트랜잭션이 첫 대상 행을 잠가 첫 배치가 잠금 대기 초과로 롤백된다. 재시도 직전 확인 앞에서 잠금 연결을 끊는다 →
    재시도하지 않음 · 커밋 0(롤백한 배치는 세지 않음) · FAIL · 다음 작업 NOT_RUN · 종료 4 · 대상 행 그대로."""
    retries = []
    original_warning = retention.logger.warning

    def warning(message, *args, **kwargs):
        if "retention batch retry" in message:
            retries.append(args[-1])
        return original_warning(message, *args, **kwargs)

    monkeypatch.setattr(retention.logger, "warning", warning)
    runner_calls = []
    original_runner = retention._RUNNERS[LOGIN]

    async def counting_runner(db, now, batch_size):
        runner_calls.append(1)
        return await original_runner(db, now, batch_size)

    monkeypatch.setitem(retention._RUNNERS, LOGIN, counting_runner)

    async def scenario(sessions):
        engine = create_async_engine(
            os.environ["ADMIN_API_MYSQL_URL"],
            hide_parameters=True,
            connect_args={"init_command": "SET SESSION innodb_lock_wait_timeout = 1"},
        )
        short = async_sessionmaker(engine, expire_on_commit=False)
        try:
            db_name = cli_on_test_db(short)
            login_doomed, kept = await seed_login_rows(sessions, 3, 1)
            await seed_verify_rows(sessions, 1)
            first = sorted(login_doomed)[0]

            async def kill_before_retry_check(lock, call):
                if call == 3:  # 1 = 작업 시작 전, 2 = 시도 1 전, 3 = 재시도(시도 2) 전
                    assert retries == [1205]  # 실제 잠금 대기 초과가 났다
                    await kill_own_connection(sessions, lock.owner_id)

            hooked_lock["before_check"] = kill_before_retry_check
            async with sessions() as holder:
                await holder.execute(
                    text(
                        "SELECT key_hash FROM login_throttles "
                        "WHERE key_hash = :k FOR UPDATE"
                    ),
                    {"k": first},
                )
                code = await asyncio.wait_for(
                    cli._run(cli.parse_args(argv(db_name))), RACE_LIMIT
                )
                await holder.rollback()
            out = capsys.readouterr()
        finally:
            await engine.dispose()
        reason = retention.LOCK_CONNECTION_LOST
        assert retries == [1205] and len(runner_calls) == 1  # 재시도는 시작하지 않았다
        assert code == cli.EXIT_DB_ERROR
        assert (
            f"  task={LOGIN} status=FAIL targets=3 processed=0 batches=0 "
            f"error=RunLockLost reason={reason}" in out.out
        )
        assert f"  task={VERIFY} status=NOT_RUN" in out.out
        assert login_doomed <= await all_keys(sessions)  # 롤백 — 지워진 행 없음
        assert await holder_of(sessions) is None
        print(
            f"real 1205 then lock lost: retries={retries} runner_calls={len(runner_calls)}"
        )

    mysql_run(scenario)

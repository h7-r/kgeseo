"""격리 MySQL 에서 소셜 온보딩 대기 행 정기 파기(`social_onboarding_purge`, STEP 20-2C-3D)를 본다.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`). 서비스에는 가상 기준 시각을, CLI(실제 시계)에는
하루 단위 여유를 둔 데이터를 쓴다. 이메일 · subject · 토큰은 모두 가상 값이다.
"""

import asyncio
import os
import re
import secrets
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.social_onboarding_pending import SocialOnboardingPending
from app.services import data_retention as retention
from app.services import social_onboarding
from app.services import social_onboarding_cleanup as old_cleanup
from app.services.local_auth import utc_now
from scripts import purge_retention_data as cli
from tests.test_admin_api_mysql import mysql_run

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

TASK = retention.TASK_SOCIAL_ONBOARDING_PURGE
NOW = datetime(2026, 12, 20, 3, 0, 0)
DAY, US, MIN = timedelta(days=1), timedelta(microseconds=1), timedelta(minutes=1)
EMAIL_TAG = "onboarding-purge-test"


async def pending(sessions, expires_at, consumed_at=None, token=None) -> str:
    row_id = str(uuid4())
    token = token or secrets.token_urlsafe(32)
    async with sessions() as db, db.begin():
        db.add(
            SocialOnboardingPending(
                id=row_id,
                token_hash=social_onboarding.token_digest(token),
                provider="kakao",
                provider_subject=f"subject-{row_id[:8]}",
                email=f"{EMAIL_TAG}-{row_id[:8]}@example.invalid",
                created_at=expires_at - 10 * MIN,
                expires_at=expires_at,
                consumed_at=consumed_at,
            )
        )
    return row_id


async def ids(sessions) -> set[str]:
    async with sessions() as db:
        return set((await db.scalars(select(SocialOnboardingPending.id))).all())


async def boundary_world(sessions) -> dict[str, str]:
    rows = {
        "valid": await pending(sessions, NOW + 5 * MIN),  # 아직 유효 · 미소비
        "expired_recently": await pending(sessions, NOW - 2 * MIN),
        "before": await pending(sessions, NOW - DAY + US),  # 만료 + 1일 직전
        "exact": await pending(sessions, NOW - DAY),  # 정확히 1일
        "after": await pending(sessions, NOW - DAY - US),
        "consumed_old": await pending(sessions, NOW - 2 * DAY, NOW - 2 * DAY - 3 * MIN),
        "unconsumed_old": await pending(sessions, NOW - 2 * DAY),
        # 소비 시각만 1일을 넘김(만료는 아직 1일 전) — 새 정책은 남기고, 기존 부수 정리는 지운다
        "consumed_early": await pending(sessions, NOW - DAY + 5 * MIN, NOW - DAY - US),
    }
    return rows


PURGED = {"exact", "after", "consumed_old", "unconsumed_old"}


async def run(sessions, now=NOW, batch_size=500) -> retention.TaskResult:
    return await retention.run_task(sessions, TASK, now, batch_size=batch_size)


def test_mysql_boundaries_consumption_and_difference_from_the_incidental_cleanup():
    async def scenario(sessions):
        rows = await boundary_world(sessions)
        async with sessions() as db:
            (item,) = await retention.plan(db, NOW, (TASK,))
            old_targets = await old_cleanup.count_cleanup_targets(db, now=NOW)
        assert item.targets == 4
        # 기존 부수 정리 대상: after · consumed_old · unconsumed_old · consumed_early(정확히 1일 exact 는 아님)
        assert old_targets == 4
        result = await run(sessions)
        assert (result.processed, result.batches, result.error_code) == (4, 1, None)
        assert await ids(sessions) == {rows[k] for k in rows if k not in PURGED}
        # 재실행: 0
        again = await run(sessions)
        assert (again.processed, again.batches) == (0, 0)

    mysql_run(scenario)


@pytest.mark.parametrize(("batch_size", "batches"), [(1, 7), (3, 3), (7, 1), (500, 1)])
def test_mysql_batch_boundaries(batch_size, batches):
    async def scenario(sessions):
        keep = await pending(sessions, NOW + MIN)
        for index in range(7):
            await pending(
                sessions,
                NOW - DAY - index * MIN,
                NOW - DAY - index * MIN - MIN if index % 2 else None,
            )
        result = await run(sessions, batch_size=batch_size)
        assert (result.processed, result.batches) == (7, batches)
        assert await ids(sessions) == {keep}

    mysql_run(scenario)


def test_mysql_other_tables_and_member_data_are_untouched():
    async def scenario(sessions):
        await boundary_world(sessions)
        async with sessions() as db, db.begin():
            db.add(
                AppUser(
                    id=str(uuid4()),
                    email=f"{EMAIL_TAG}-member@example.invalid",
                    nickname="obpurge",
                    created_at=NOW - 90 * DAY,
                    updated_at=NOW - 90 * DAY,
                )
            )
            db.add(
                AnonymousSession(
                    id=str(uuid4()),
                    created_at=NOW - 90 * DAY,
                    expires_at=NOW - 80 * DAY,
                )
            )
        engine = sessions.kw["bind"].sync_engine
        statements: list[str] = []

        def record(conn, cursor, statement, *args):
            statements.append(statement.upper())

        event.listen(engine, "before_cursor_execute", record)
        try:
            result = await run(sessions)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert result.processed == 4
        writes = [
            s
            for s in statements
            if s.lstrip().startswith(("DELETE", "UPDATE", "INSERT"))
        ]
        assert writes and all("SOCIAL_ONBOARDING_PENDINGS" in s for s in writes)
        # 고르기 · 지우기 문장이 개인정보 열을 읽지 않는다
        for s in statements:
            for column in ("EMAIL", "PROVIDER_SUBJECT", "TOKEN_HASH"):
                assert f"SOCIAL_ONBOARDING_PENDINGS.{column}" not in s
        async with sessions() as db:
            assert await db.scalar(select(func.count()).select_from(AppUser)) == 1
            assert (
                await db.scalar(select(func.count()).select_from(AnonymousSession)) == 1
            )

    mysql_run(scenario)


def _fail_on(engine, errno: int, at: int):
    state = {"seen": 0}

    class _Err(Exception):
        def __init__(self) -> None:
            super().__init__(errno, "(가상) 오류")

    def hook(conn, cursor, statement, params, context, executemany):
        if (
            statement.lstrip()
            .upper()
            .startswith("DELETE FROM SOCIAL_ONBOARDING_PENDINGS")
        ):
            state["seen"] += 1
            if state["seen"] == at:
                raise OperationalError(statement, params, _Err())

    event.listen(engine, "before_cursor_execute", hook)
    return state, lambda: event.remove(engine, "before_cursor_execute", hook)


def test_mysql_delete_failure_rolls_back_only_that_batch_and_deadlock_is_retried():
    async def scenario(sessions):
        rows = await boundary_world(sessions)
        engine = sessions.kw["bind"].sync_engine
        # 둘째 배치의 DELETE 가 다른 오류 → 그 배치만 롤백, 첫 배치(2건)는 확정
        _, remove = _fail_on(engine, 1146, at=2)
        try:
            failed = await run(sessions, batch_size=2)
        finally:
            remove()
        assert (failed.processed, failed.batches, failed.error_code) == (
            2,
            1,
            "OperationalError",
        )
        assert len(await ids(sessions)) == len(rows) - 2
        # 교착(1213) 한 번 → 새 트랜잭션에서 다시 해 나머지를 마친다
        state, remove = _fail_on(engine, 1213, at=1)
        try:
            retried = await run(sessions, batch_size=2)
        finally:
            remove()
        assert (
            state["seen"] >= 2 and retried.error_code is None and retried.processed == 2
        )
        assert await ids(sessions) == {rows[k] for k in rows if k not in PURGED}

    mysql_run(scenario)


def test_mysql_purge_racing_onboarding_requests_and_the_incidental_cleanup():
    """가입 진행(유효 행 잠금) · 새 토큰 발급(부수 정리 DELETE 포함) · 기존 정리 CLI 서비스와 동시에 — 모두 성공하고,
    유효 행은 남고, 끝난 상태는 두 조건 중 하나라도 맞는 행이 모두 사라진 것이다."""

    async def scenario(sessions):
        for _round in range(3):
            now = utc_now()
            valid_token = secrets.token_urlsafe(32)
            valid = await pending(sessions, now + 8 * MIN, token=valid_token)
            for index in range(20):
                await pending(sessions, now - DAY - (index + 1) * MIN)
            await pending(
                sessions, now - DAY + 5 * MIN, now - DAY - MIN
            )  # 부수 정리만 지우는 행
            async with sessions() as holder:
                # (가) 가입 완료 경로처럼 유효 행을 잠근 채 — 파기와 기존 정리 서비스(둘 다 기본 키로 지움)는 기다리지 않는다
                locked = await social_onboarding.locked_pending(holder, valid_token)
                assert locked.id == valid
                purge, cleanup = await asyncio.gather(
                    asyncio.wait_for(run(sessions, now=now, batch_size=3), timeout=30),
                    asyncio.wait_for(
                        old_cleanup.cleanup_onboarding_pendings(
                            sessions, batch_size=4, now=now
                        ),
                        timeout=30,
                    ),
                )
                await holder.rollback()
            assert purge.error_code is None and cleanup.error_code is None
            # (나) 새 토큰 발급(부수 정리 DELETE 포함)과 동시에 — 발급 쪽 DELETE 는 OR 조건이라 표를 훑으므로 진행 중 가입이
            #     잠근 행이 있으면 기다린다(기존 동작, 이번 범위 밖) — 그래서 (가) 의 잠금을 푼 뒤에 본다
            for index in range(10):
                await pending(sessions, now - DAY - (index + 30) * MIN)

            async def issue():
                async with sessions() as db:
                    return await social_onboarding.issue_pending(
                        db,
                        "kakao",
                        f"subject-{uuid4().hex[:8]}",
                        f"{EMAIL_TAG}-new@example.invalid",
                        "nick",
                    )

            purge2, issued = await asyncio.gather(
                asyncio.wait_for(run(sessions, now=now, batch_size=3), timeout=30),
                asyncio.wait_for(issue(), timeout=30),
            )
            assert purge2.error_code is None and issued.onboarding_token
            remaining = await ids(sessions)
            assert valid in remaining
            async with sessions() as db:
                left_old = await db.scalar(
                    select(func.count())
                    .select_from(SocialOnboardingPending)
                    .where(retention.social_onboarding_purge_condition(now))
                )
            assert left_old == 0
            async with sessions() as db, db.begin():
                await db.execute(text("DELETE FROM social_onboarding_pendings"))

    mysql_run(scenario)


# ── CLI ──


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


def task_line(out: str, task: str) -> str:
    (line,) = [row for row in out.splitlines() if f"task={task} " in row]
    return line


async def real_clock_rows(sessions) -> set[str]:
    now = utc_now()
    keep = {
        await pending(sessions, now + 5 * MIN),
        await pending(sessions, now - 3 * 60 * MIN),  # 만료 3시간
    }
    for index in range(3):
        await pending(
            sessions,
            now - 2 * DAY - index * MIN,
            now - 2 * DAY - index * MIN - MIN if index else None,
        )
    return keep


def test_mysql_cli_dry_run_execute_repeat_without_personal_data(cli_on_test_db, capsys):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        keep = await real_clock_rows(sessions)
        before = await ids(sessions)
        assert await cli._run(cli.parse_args([])) == cli.EXIT_OK
        dry = capsys.readouterr().out
        assert (
            task_line(dry, TASK) == f"  task={TASK} status=DRY_RUN targets=3 changed=0"
        )
        assert await ids(sessions) == before
        argv = ["--execute", "--confirm", db_name, "--tasks", TASK]
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        out = capsys.readouterr()
        assert task_line(out.out, TASK) == (
            f"  task={TASK} status=OK targets=3 processed=3 batches=1 error=None"
        )
        for task in retention.TASKS[:-1]:
            assert f"task={task} status=NOT_SELECTED changed=0" in out.out
        assert await ids(sessions) == keep
        for text_ in (dry, out.out, out.err):
            assert (
                EMAIL_TAG not in text_
                and "subject-" not in text_
                and "kakao" not in text_
            )
            assert not re.search(r"[0-9a-f]{64}", text_)  # 토큰 해시 없음
            assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", text_)
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        assert "processed=0" in task_line(capsys.readouterr().out, TASK)
        # 확인 가드: DB 이름이 다르면 바꾸지 않는다
        await pending(sessions, utc_now() - 3 * DAY)
        assert (
            await cli._run(
                cli.parse_args(
                    ["--execute", "--confirm", db_name + "_x", "--tasks", TASK]
                )
            )
            == cli.EXIT_USAGE
        )
        assert len(await ids(sessions)) == 3

    mysql_run(scenario)


def test_mysql_cli_busy_lock_and_lock_lost_after_first_batch(
    cli_on_test_db, capsys, monkeypatch
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        now = utc_now()
        for index in range(4):
            await pending(sessions, now - 3 * DAY - index * MIN)
        lock_name = cli.LOCK_PREFIX + db_name
        argv = ["--execute", "--confirm", db_name, "--tasks", TASK, "--batch-size", "1"]
        async with sessions() as holder:
            assert (
                await holder.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock_name})
            ).scalar() == 1
            assert await cli._run(cli.parse_args(argv)) == cli.EXIT_BUSY
            await holder.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name})
        assert len(await ids(sessions)) == 4
        capsys.readouterr()

        captured: dict = {}

        class Captured(cli._RunLock):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                captured["lock"] = self

        monkeypatch.setattr(cli, "_RunLock", Captured)
        original = retention._RUNNERS[TASK]
        other = sessions()

        async def steal_after_first(db, now_, batch_size):
            out = await original(db, now_, batch_size)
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
            return out

        monkeypatch.setitem(retention._RUNNERS, TASK, steal_after_first)
        try:
            code = await cli._run(cli.parse_args(argv))
        finally:
            await other.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock_name})
            await other.close()
        out = capsys.readouterr()
        assert code == cli.EXIT_DB_ERROR
        line = task_line(out.out, TASK)
        assert (
            "status=PARTIAL" in line
            and "processed=1 batches=1" in line
            and "reason=lock_taken" in line
        )
        assert len(await ids(sessions)) == 3

    mysql_run(scenario)

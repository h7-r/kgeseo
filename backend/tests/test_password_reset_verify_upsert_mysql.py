"""격리 MySQL — ② 초기 행 확보 UPSERT(PM · 해랑 11/30)의 실제 의미 · 시간 경계 · 경합.

- 실제 MySQL 에서 대입 순서(failed_count → locked_until → window_started_at)가 뒤 판정을 흐리지 않는지(경계 표)
- HTTP ② 의 시간 경계(24시간 ± 1μs · 잠금 끝 전 · 같음 · 뒤 · 오래된 창 + 걸린 잠금) · 성공 뒤 창 · 19/20번째 실패 · Retry-After
- 경합: UPSERT 커밋 뒤 실제 파기 · 파기 후보 선정 뒤 UPSERT · 걸린 잠금이 동시 요청 · 파기에도 유지 · 재확보가 같은 UPSERT

시각을 고정하는 시험은 `password_reset.utc_now` 만 바꾼다(파기 · DB 시계는 그대로). 가상 회원 · 코드만 쓴다.
실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`).
"""

import asyncio
import os
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, select, text

from app.main import app
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.services import data_retention as retention
from app.services import mailer, password_reset
from app.services.local_auth import utc_now
from app.services.request_rate_limit import (
    SlidingWindowLimiter,
    get_request_rate_limiter,
)
from app.services.user_session import current_user
from tests.test_admin_api_mysql import mysql_run
from tests.test_auth_retention_races_mysql import (
    RACE_LIMIT,
    VERIFY_TASK,
    LookupHook,
    PausingSessions,
)
from tests.test_password_reset_mysql import (
    ORIGIN,
    RACE_CODE,
    VERIFY,
    code_state,
    seed_verify_member,
)
from tests.test_password_reset_verify_upsert import CASES, DAY, US

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def http_state(monkeypatch):
    app.dependency_overrides.pop(current_user, None)
    state = {"limiter": SlidingWindowLimiter()}
    app.dependency_overrides[get_request_rate_limiter] = lambda: state["limiter"]
    monkeypatch.setattr(mailer, "outbox", lambda mail: None)
    yield state
    app.dependency_overrides.pop(get_request_rate_limiter, None)


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
        headers=ORIGIN,
    )


class Clock:
    """② 가 보는 지금 시각만 고정한다(초 단위로 자른 실제 시각에서 시작)."""

    def __init__(self, monkeypatch) -> None:
        self.now = utc_now().replace(microsecond=0)
        monkeypatch.setattr(password_reset, "utc_now", lambda: self.now)


async def seed_throttle(sessions, email, count, started, locked=None) -> None:
    async with sessions() as db, db.begin():
        db.add(
            PasswordResetVerifyThrottle(
                key_hash=password_reset.verify_throttle_key(email),
                failed_count=count,
                window_started_at=started,
                locked_until=locked,
            )
        )


async def throttle(sessions, email):
    async with sessions() as db:
        return (
            await db.execute(
                select(
                    PasswordResetVerifyThrottle.failed_count,
                    PasswordResetVerifyThrottle.window_started_at,
                    PasswordResetVerifyThrottle.locked_until,
                ).where(
                    PasswordResetVerifyThrottle.key_hash
                    == password_reset.verify_throttle_key(email)
                )
            )
        ).one_or_none()


async def verify(email: str, code: str = "000000") -> httpx.Response:
    async with http_client() as http:
        return await http.post(VERIFY, json={"email": email, "code": code})


def new_email(tag: str) -> str:
    return f"{tag}{uuid4().hex[:10]}@example.com"


# ---------------------------------------------------------------- 실제 MySQL 의미(대입 순서)


@pytest.mark.parametrize(("name", "started", "locked", "resets"), CASES)
def test_mysql_upsert_boundaries_with_the_real_assignment_order(
    name, started, locked, resets
):
    async def scenario(sessions):
        now = utc_now().replace(microsecond=0)
        email = new_email("ub")
        before = (7, now + started, None if locked is None else now + locked)
        await seed_throttle(sessions, email, *before)
        key = password_reset.verify_throttle_key(email)
        async with sessions() as db, db.begin():
            await db.execute(password_reset.verify_row_upsert("mysql", key, now))
        assert await throttle(sessions, email) == ((0, now, None) if resets else before)

    mysql_run(scenario)


def test_mysql_upsert_creates_a_missing_row():
    async def scenario(sessions):
        now = utc_now().replace(microsecond=0)
        email = new_email("un")
        key = password_reset.verify_throttle_key(email)
        async with sessions() as db, db.begin():
            await db.execute(password_reset.verify_row_upsert("mysql", key, now))
        assert await throttle(sessions, email) == (0, now, None)

    mysql_run(scenario)


# ---------------------------------------------------------------- HTTP ② 시간 경계 · 정책


# (이름, 창 시작, 잠금 끝(None=NULL), 실패 수, 기대 상태, Retry-After, 뒤 행: "reset" | "count" | "same")
BOUNDARIES = [
    ("day_minus_1us", -DAY + US, None, 7, 401, None, "count"),
    # 11/30 PM 확정: 정확히 24시간이면 새 창(UPSERT). UPSERT 전에는 `now - 창 > 1일` 이 아니라 같은 창에서 8번째로 셌다
    ("exactly_day", -DAY, None, 7, 401, None, "reset"),
    ("day_plus_1us", -DAY - US, None, 7, 401, None, "reset"),
    ("old_lock_ended", -2 * DAY, -US, 20, 401, None, "reset"),
    ("old_lock_ends_now", -2 * DAY, timedelta(0), 20, 401, None, "reset"),
    # 창이 오래됐어도 걸린 잠금은 풀지 않는다(남은 1μs → Retry-After 1, 올림)
    ("old_still_locked", -2 * DAY, US, 20, 429, "1", "same"),
    ("old_locked_long", -3 * DAY, DAY, 20, 429, "86400", "same"),
    ("active_window_locked", -HOUR, 23 * HOUR, 20, 429, "82800", "same"),
]


@pytest.mark.parametrize(
    ("name", "started", "locked", "count", "status", "retry_after", "after"),
    BOUNDARIES,
)
def test_http_verify_window_and_lock_boundaries(
    monkeypatch, name, started, locked, count, status, retry_after, after
):
    clock = Clock(monkeypatch)

    async def scenario(sessions):
        now = clock.now
        email = new_email("hb")
        before = (count, now + started, None if locked is None else now + locked)
        await seed_throttle(sessions, email, *before)
        answer = await verify(email)
        assert answer.status_code == status, answer.status_code
        assert answer.headers.get("retry-after") == retry_after
        row = await throttle(sessions, email)
        expected = {
            "reset": (1, now, None),
            "count": (count + 1, before[1], None),
            "same": before,
        }[after]
        assert row == expected
        print(f"boundary {name}: status={status} retry_after={retry_after} row={after}")

    mysql_run(scenario)


def test_http_success_resets_an_expired_window_and_the_next_failure_counts_in_it(
    monkeypatch,
):
    """성공 요청도 초기 UPSERT 를 지난다 — 창이 끝난 행은 성공 때 새 창(실패 0)이 된다. 그 뒤 첫 실패는 성공 시각에 연 창에서 1.
    (UPSERT 전: 성공은 행을 건드리지 않았고, 첫 실패 때 그 시각으로 새 창을 열었다 — 창 시작이 성공~실패 사이만큼 앞당겨진다.)"""
    clock = Clock(monkeypatch)

    async def scenario(sessions):
        success_at = clock.now
        email = new_email("hs")
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        await seed_throttle(sessions, email, 7, success_at - 2 * DAY)
        ok = await verify(email, RACE_CODE)
        assert ok.status_code == 200
        assert await throttle(sessions, email) == (0, success_at, None)
        assert await code_state(sessions, row_id) == (0, True)

        clock.now = success_at + timedelta(minutes=10)
        failed = await verify(email)
        assert failed.status_code == 401
        assert await throttle(sessions, email) == (1, success_at, None)

    mysql_run(scenario)


def test_http_success_inside_an_active_window_keeps_the_count(monkeypatch):
    clock = Clock(monkeypatch)

    async def scenario(sessions):
        email = new_email("ha")
        await seed_verify_member(sessions, email, password_hash="(test)")
        before = (3, clock.now - HOUR, None)
        await seed_throttle(sessions, email, *before)
        assert (await verify(email, RACE_CODE)).status_code == 200
        assert await throttle(sessions, email) == before

    mysql_run(scenario)


def test_http_19th_and_20th_failures_lock_until_the_window_ends(monkeypatch):
    """19번째는 401, 20번째에 잠긴다(잠금 끝 = 창 시작 + 1일, Retry-After 올림). 잠긴 동안 맞는 코드도 429 · 증표 없음.
    잠금 끝 1μs 전은 429(Retry-After 1), 잠금 끝 정각은 UPSERT 가 새 창으로 되돌려 401 · 실패 1."""
    clock = Clock(monkeypatch)

    async def scenario(sessions):
        start = clock.now
        window = start - HOUR
        lock_end = window + DAY
        email = new_email("hl")
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        await seed_throttle(sessions, email, 18, window)

        nineteenth = await verify(email)
        assert nineteenth.status_code == 401
        assert await throttle(sessions, email) == (19, window, None)
        twentieth = await verify(email)
        assert twentieth.status_code == 429
        assert twentieth.json()["detail"]["code"] == "reset_verify_locked"
        assert twentieth.headers["retry-after"] == str(
            int((lock_end - start).total_seconds())
        )
        assert await throttle(sessions, email) == (20, window, lock_end)

        locked_right = await verify(email, RACE_CODE)
        assert locked_right.status_code == 429
        # 19 · 20번째 틀린 코드가 그 코드의 실패 2 를 남겼고, 잠긴 뒤 맞는 코드는 증표도 · 실패도 쓰지 않았다
        assert await code_state(sessions, row_id) == (2, False)

        clock.now = lock_end - US
        almost = await verify(email)
        assert (almost.status_code, almost.headers.get("retry-after")) == (429, "1")
        assert await throttle(sessions, email) == (20, window, lock_end)

        clock.now = lock_end
        reopened = await verify(email)
        assert reopened.status_code == 401
        assert await throttle(sessions, email) == (1, lock_end, None)

    mysql_run(scenario)


# ---------------------------------------------------------------- 경합(실제 파기 조건 · 강제 삭제 구분)


def test_upsert_commits_first_then_the_real_purge_finds_nothing(monkeypatch):
    """UPSERT 선행: 초기 UPSERT 가 창이 끝난 행을 새 창으로 커밋한 직후 실제 파기가 돈다 — 0 건, ② 는 그 행에서 실패 1."""
    hook = LookupHook(monkeypatch)

    async def scenario(sessions):
        email = new_email("uf")
        await seed_throttle(sessions, email, 7, utc_now() - 2 * DAY)
        purged = []

        async def purge_now(call):
            if call == 1:
                purged.append(
                    await retention.run_task(sessions, VERIFY_TASK, utc_now())
                )

        hook.reset(purge_now)
        answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
        assert answer.status_code == 401
        assert [(p.processed, p.error_code) for p in purged] == [(0, None)]
        assert list(hook.calls.values()) == [1]  # 다시 확보할 일이 없었다
        assert (await throttle(sessions, email))[0] == 1

    mysql_run(scenario)


@pytest.mark.parametrize("batch_size", [1, 500])
def test_purge_picks_the_row_then_the_upsert_refreshes_it(batch_size):
    """파기 후보 선정 뒤 UPSERT 갱신: 파기가 창이 끝난 행을 고른 채 멈춘 동안 ② 가 UPSERT(새 창) · 실패 1 을 커밋한다.
    파기 DELETE 는 조건을 다시 봐 0 건(실패 아님). ② 는 다시 확보하지 않는다."""

    async def scenario(sessions):
        email = new_email("pp")
        await seed_throttle(sessions, email, 7, utc_now() - 2 * DAY)
        pausing = PausingSessions(sessions, "select")
        purge = asyncio.create_task(
            retention.run_task(pausing, VERIFY_TASK, utc_now(), batch_size=batch_size)
        )
        await asyncio.wait_for(pausing.paused.wait(), RACE_LIMIT)
        answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
        pausing.resume.set()
        result = await asyncio.wait_for(purge, RACE_LIMIT)
        assert answer.status_code == 401
        assert (result.processed, result.batches, result.error_code) == (0, 1, None)
        row = await throttle(sessions, email)
        assert row[0] == 1 and row[2] is None

    mysql_run(scenario)


async def wait_until_blocked(sessions, sql_prefix: str) -> bool:
    """시험 계정 자기 연결 중 sql_prefix 로 시작하는 문장이 잠금을 기다리는지(PROCESSLIST — 자기 연결만 보인다). 제한 시간 안에."""
    deadline = asyncio.get_running_loop().time() + RACE_LIMIT
    while asyncio.get_running_loop().time() < deadline:
        async with sessions() as db:
            found = await db.scalar(
                text(
                    "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
                    "WHERE INFO LIKE :p AND COMMAND = 'Query'"
                ),
                {"p": sql_prefix + "%"},
            )
        if found:
            return True
        await asyncio.sleep(0.05)
    return False


def test_purge_picked_before_upsert_waits_for_the_verify_lock_then_skips(monkeypatch):
    """파기 후보 선정 → ② UPSERT 갱신 · 커밋 → ② 가 그 행을 FOR UPDATE 로 쥔 채 실패를 세는 동안 파기 DELETE 가 그 잠금을 기다린다 →
    ② 커밋 뒤 DELETE 가 조건을 다시 보고 0 건. (예전 「파기가 확인 요청의 행 잠금을 기다린다」 시험의 범위를 UPSERT 뒤에도 유지)"""
    original = password_reset._fail_verify
    seen = {}

    async def scenario(sessions):
        email = new_email("pw")
        await seed_throttle(sessions, email, 7, utc_now() - 2 * DAY)
        pausing = PausingSessions(sessions, "select")
        purge = asyncio.create_task(retention.run_task(pausing, VERIFY_TASK, utc_now()))
        await asyncio.wait_for(pausing.paused.wait(), RACE_LIMIT)

        async def fail_with_purge_blocked(throttle_row, db, email_arg, now):
            pausing.resume.set()  # 후보를 고른 파기가 DELETE 로 — 이 요청이 쥔 행 잠금을 기다린다
            seen["blocked"] = await wait_until_blocked(
                sessions, "DELETE FROM password_reset_verify_throttles"
            )
            seen["purge_done_while_held"] = purge.done()
            await original(throttle_row, db, email_arg, now)

        monkeypatch.setattr(password_reset, "_fail_verify", fail_with_purge_blocked)
        answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
        result = await asyncio.wait_for(purge, RACE_LIMIT)
        assert answer.status_code == 401
        assert seen["blocked"] and not seen["purge_done_while_held"]
        assert (result.processed, result.batches, result.error_code) == (0, 1, None)
        row = await throttle(sessions, email)
        assert row[0] == 1 and row[2] is None

    mysql_run(scenario)


def test_active_lock_survives_concurrent_verifies_and_the_purge():
    """오래된 창 + 걸린 잠금(잠금 시간이 길어진 경우를 가정): 동시 ② 다섯(맞는 코드 포함)과 파기가 함께 와도
    모두 429 · 행 세 값 그대로 · 증표 없음 · 파기 0 건."""

    async def scenario(sessions):
        now = utc_now()
        email = new_email("al")
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        before = (20, now - 2 * DAY, now + HOUR)
        await seed_throttle(sessions, email, *before)
        async with http_client() as http:
            outcomes = await asyncio.wait_for(
                asyncio.gather(
                    *(
                        http.post(VERIFY, json={"email": email, "code": code})
                        for code in (
                            RACE_CODE,
                            "000000",
                            RACE_CODE,
                            "111111",
                            RACE_CODE,
                        )
                    ),
                    retention.run_task(sessions, VERIFY_TASK, utc_now()),
                ),
                RACE_LIMIT,
            )
        *answers, purged = outcomes
        assert [a.status_code for a in answers] == [429] * 5
        assert (purged.processed, purged.error_code) == (0, None)
        assert await throttle(sessions, email) == before
        assert await code_state(sessions, row_id) == (0, False)

    mysql_run(scenario)


@pytest.mark.parametrize("deletions", [1, 2])
def test_forced_deletion_retries_with_the_same_upsert(monkeypatch, caplog, deletions):
    """강제 삭제(탈퇴와 같은 무조건 삭제 · 시험 전용)로 행이 사라지면 처음부터 다시 확보한다 — 재확보도 같은 UPSERT 문장 · 같은 값.
    실패 · 증표는 한 번만."""
    caplog.set_level("WARNING", logger=password_reset.__name__)
    # alembic 의 fileConfig 가 같은 프로세스에서 먼저 돌면 이미 만든 로거를 끈다(시험 순서 탓 · test_password_reset 과 같은 처리) — 이 시험 동안만 켠다
    monkeypatch.setattr(password_reset.logger, "disabled", False)
    hook = LookupHook(monkeypatch)

    async def scenario(sessions):
        email = new_email("fd")
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        key = password_reset.verify_throttle_key(email)

        async def delete_first(call):
            if call <= deletions:
                async with sessions() as db, db.begin():
                    row = await db.get(PasswordResetVerifyThrottle, key)
                    await db.delete(row)

        hook.reset(delete_first)
        seen = []
        engine = sessions.kw["bind"].sync_engine

        def record(conn, cursor, statement, parameters, context, many):
            if "ON DUPLICATE KEY UPDATE" in statement:
                seen.append((statement, tuple(parameters)))

        event.listen(engine, "before_cursor_execute", record)
        try:
            answer = await asyncio.wait_for(verify(email, RACE_CODE), RACE_LIMIT)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert answer.status_code == 200
        assert len(seen) == deletions + 1 and len(set(seen)) == 1
        assert list(hook.calls.values()) == [deletions + 1]
        assert await code_state(sessions, row_id) == (0, True)
        assert (await throttle(sessions, email))[0] == 0
        async with sessions() as db:
            tokens = (
                await db.scalars(
                    select(PasswordResetCode.token_hash).where(
                        PasswordResetCode.id == row_id
                    )
                )
            ).all()
        assert len([t for t in tokens if t]) == 1
        # 재확보에 성공했으니 한도 초과 경고는 없다
        assert not [
            r
            for r in caplog.records
            if password_reset.VERIFY_ROW_UNAVAILABLE_EVENT in r.getMessage()
        ]

    mysql_run(scenario)


# ---------------------------------------------------------------- 정확히 24시간: 파기 · UPSERT 같은 조건(PM 11/30 통일)


@pytest.mark.parametrize(("name", "started", "locked", "resets"), CASES)
def test_mysql_purge_and_upsert_select_the_same_rows(name, started, locked, resets):
    """실제 MySQL 에서 같은 기준 시각으로: 파기 조건이 고르는 행 = UPSERT 가 되돌리는 행(경계 ±1μs · 잠금 끝 전 · 같음 · 뒤)."""

    async def scenario(sessions):
        now = utc_now().replace(microsecond=0)
        email = new_email("sc")
        await seed_throttle(
            sessions, email, 4, now + started, None if locked is None else now + locked
        )
        key = (
            PasswordResetVerifyThrottle.key_hash
            == password_reset.verify_throttle_key(email)
        )
        async with sessions() as db:
            purge = await db.scalar(
                select(PasswordResetVerifyThrottle.key_hash).where(
                    key, retention.password_reset_verify_throttle_purge_condition(now)
                )
            )
            upsert = await db.scalar(
                select(PasswordResetVerifyThrottle.key_hash).where(
                    key, password_reset.verify_window_expired(now)
                )
            )
        assert (purge is not None) == (upsert is not None) == resets

    mysql_run(scenario)


EXACT_DAY_LOCKS = [
    # (이름, 잠금 끝(기준 시각에서 · None=NULL), 되돌림 · 파기 대상인가)
    ("lock_null", None, True),
    ("lock_ended", -US, True),
    ("lock_ends_now", timedelta(0), True),
    ("lock_active", US, False),
]


@pytest.mark.parametrize(("lock_name", "lock", "expired"), EXACT_DAY_LOCKS)
@pytest.mark.parametrize("order", ["purge_first", "upsert_first", "picked_then_upsert"])
def test_exactly_one_day_purge_and_upsert_in_each_order(
    monkeypatch, order, lock_name, lock, expired
):
    """창이 정확히 24시간 된 행(실패 5)을 같은 고정 기준 시각으로 파기 · ② 가 다룬다.
    - 파기 선행: 파기 1건 → ② UPSERT 가 새 행 → 401 · 실패 1 · 창 = 기준 시각
    - UPSERT 선행: ② 가 새 창으로 되돌린 직후 파기 → 0건 → 401 · 실패 1 · 갱신된 행 그대로
    - 후보 선정 뒤 UPSERT: 파기가 고른 채 멈춘 동안 ② 가 끝난다 → DELETE 조건 재확인으로 0건
    잠금이 걸린 행(lock_active)은 어느 순서로도 되돌리지도 지우지도 않는다(429 · 행 그대로). 교착 · 중복 키 · 500 없음."""
    clock = Clock(monkeypatch)
    hook = LookupHook(monkeypatch)

    async def scenario(sessions):
        now = clock.now
        email = new_email("ed")
        before = (5, now - DAY, None if lock is None else now + lock)
        await seed_throttle(sessions, email, *before)
        if order == "purge_first":
            result = await retention.run_task(sessions, VERIFY_TASK, now)
            answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
        elif order == "upsert_first":
            results = []

            async def purge_after_upsert(call):
                if call == 1:
                    results.append(await retention.run_task(sessions, VERIFY_TASK, now))

            hook.reset(purge_after_upsert)
            answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
            (result,) = results
        else:
            pausing = PausingSessions(sessions, "select")
            task = asyncio.create_task(retention.run_task(pausing, VERIFY_TASK, now))
            await asyncio.wait_for(pausing.paused.wait(), RACE_LIMIT)
            answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
            pausing.resume.set()
            result = await asyncio.wait_for(task, RACE_LIMIT)
        row = await throttle(sessions, email)
        assert result.error_code is None
        assert answer.status_code < 500
        if not expired:
            assert answer.status_code == 429 and answer.headers["retry-after"] == "1"
            assert row == before
            assert result.processed == 0
        else:
            assert answer.status_code == 401
            assert row == (1, now, None)  # 새 창 · 실패 정확히 1 · 창 시작 = 기준 시각
            assert result.processed == (1 if order == "purge_first" else 0)
            if order == "picked_then_upsert":
                assert result.batches == 1  # 고른 행이 있었지만 재확인에서 빠졌다
        print(
            f"exact-day {order} {lock_name}: status={answer.status_code} "
            f"purged={result.processed} row={'same' if row == before else row[0]}"
        )

    mysql_run(scenario)


# ---------------------------------------------------------------- 시간이 지나 파기 대상이 된 행(해랑 리뷰 11/30) — 실제 파기 · 실제 조건


@pytest.mark.parametrize("member", [False, True], ids=["stranger", "member"])
def test_row_expires_after_the_upsert_and_the_real_purge_deletes_it(
    monkeypatch, caplog, member
):
    """② 의 기준 시각 t 에서는 창이 아직 안 끝났다(t − 1일 + 1초) → 초기 UPSERT 는 행을 그대로 둔다(실패 4 유지). 커밋 뒤 · 잠그기 전에
    실제 정기 파기가 **자기 기준 시각 t' = t + 2초** 로 돌면 그 행은 대상이다 → 실제 DELETE 1건. ② 의 FOR UPDATE 는 빈손 → 되돌리고
    같은 UPSERT(같은 t)로 새 행을 확보 → 401 · 실패 정확히 1 · 창 = t. (같은 기준 시각의 정확히 24시간 경합은 위 exact-day 시험이 따로 본다)"""
    caplog.set_level("WARNING", logger=password_reset.__name__)
    # alembic 의 fileConfig 가 같은 프로세스에서 먼저 돌면 이미 만든 로거를 끈다(시험 순서 탓 · test_password_reset 과 같은 처리) — 이 시험 동안만 켠다
    monkeypatch.setattr(password_reset.logger, "disabled", False)
    clock = Clock(monkeypatch)
    hook = LookupHook(monkeypatch)

    async def scenario(sessions):
        t = clock.now
        purge_now = t + timedelta(seconds=2)
        email = new_email("te")
        row_id = None
        if member:
            _, row_id = await seed_verify_member(
                sessions, email, password_hash="(test)"
            )
        await seed_throttle(sessions, email, 4, t - DAY + timedelta(seconds=1))
        key = password_reset.verify_throttle_key(email)
        purged = []

        async def purge_at_its_own_time(call):
            if call == 1:
                # 초기 UPSERT 는 t 기준으로 행을 두었다(창 미만료) — 파기는 t' 기준으로 그 행을 고른다
                assert (await throttle(sessions, email))[0] == 4
                purged.append(
                    await retention.run_task(sessions, VERIFY_TASK, purge_now)
                )

        hook.reset(purge_at_its_own_time)
        seen = []
        engine = sessions.kw["bind"].sync_engine

        def record(conn, cursor, statement, parameters, context, many):
            if "ON DUPLICATE KEY UPDATE" in statement:
                seen.append((statement, tuple(parameters)))

        event.listen(engine, "before_cursor_execute", record)
        try:
            answer = await asyncio.wait_for(verify(email), RACE_LIMIT)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert answer.status_code == 401
        assert answer.json()["detail"]["code"] == "invalid_reset_code"
        assert [(p.processed, p.error_code) for p in purged] == [
            (1, None)
        ]  # 실제 DELETE 1건
        assert list(hook.calls.values()) == [2]  # 초기 확보 + 재확보 한 번
        # 재확보도 같은 UPSERT · 같은 기준 시각 t(파기의 t' 가 아니다)
        assert len(seen) == 2 and seen[0] == seen[1]
        assert t in seen[0][1] and purge_now not in seen[0][1]
        assert await throttle(sessions, email) == (1, t, None)
        if member:
            assert await code_state(sessions, row_id) == (1, False)
        # 재확보 성공은 경고 대상이 아니다
        assert not [r for r in caplog.records if r.name == password_reset.__name__]
        assert key  # (키 원문은 응답에 없다)
        assert key not in answer.text and email not in answer.text

    mysql_run(scenario)

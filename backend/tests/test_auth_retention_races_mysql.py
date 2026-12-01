"""격리 MySQL 에서 신규 인증 데이터 파기(STEP 18)의 남은 경합을 본다(STEP 18-3, 세진 11/30).

- 실제 HTTP ② `POST /api/v1/auth/password-reset/verify` × 정기 파기 함수(`retention.run_task`) · 탈퇴 — 500 없음 · 실패 수 · 증표 수
- 재설정 코드 파기 × ① 요청 · ③ 완료 · 비밀번호 변경 — 파기 선행 · 요청 선행 · 대상 선정 뒤 삭제 · 옛 행 UPDATE 뒤 파기 · 반복 경합
- CLI 의 `GET_LOCK` — 정상 중복 실행(종료 코드 3 · 변경 0) · 잠금 연결 유실(시험이 만든 자기 연결만 KILL)
- 신규 3종 배치 재시도 — 실제 1205(잠금 대기 초과) · 실제 1213(교착) 유도

경합 지점은 이벤트로 맞추고 모든 대기에 제한 시간을 둔다. 메일은 `mailer.outbox` 로만 받는다(실제 발송 없음).
가상 회원 · 코드 · 증표만 쓴다. 실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`).
결과 수치(반복 횟수 · 시간 · 재시도 · 오류 코드)는 print 로 남긴다 — `pytest -rA` 로 본다.
"""

import asyncio
import logging
import os
import secrets
import time
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.models.account_data import LoginThrottle
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.services import account_withdrawal, local_auth, mailer, password_reset
from app.services import data_retention as retention
from app.services.local_auth import utc_now
from app.services.request_rate_limit import (
    SlidingWindowLimiter,
    get_request_rate_limiter,
)
from app.services.user_session import current_user
from scripts import purge_retention_data as cli
from tests.test_admin_api_mysql import mysql_run
from tests.test_data_retention_mysql import (  # noqa: F401 — cli_on_test_db 는 fixture
    DAY,
    PauseAfterCodeWrite,
    add,
    add_member,
    cli_on_test_db,
    fake_hash,
    keys_of,
    reset_code,
)
from tests.test_password_reset_mysql import (
    COMPLETE,
    NEW_PASSWORD,
    ORIGIN,
    PASSWORD,
    RACE_CODE,
    REQUEST,
    VERIFY,
    SoftBarrier,
    code_state,
    seed_expired_verify_row,
    seed_verify_member,
    verify_row,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

RACE_LIMIT = 30.0  # 초 — 동시성 시험 한 판의 제한 시간
VERIFY_TASK = retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE
CODE_TASK = retention.TASK_PASSWORD_RESET_CODE_PURGE
LOGIN_TASK = retention.TASK_LOGIN_THROTTLE_PURGE
# 업무상 예상한 오류(HTTP 4xx 로 바뀐다). 이 밖의 예외는 500 이 될 오류다
EXPECTED_ERRORS = {
    "InvalidResetCodeError",
    "ResetVerifyLockedError",
    "InvalidResetTokenError",
    "InvalidCurrentPasswordError",
    "SamePasswordError",
    "InvalidPasswordError",
    "NoLocalPasswordError",
    "WithdrawnAccountError",
}


def label(error: BaseException) -> str:
    """오류 종류 + MySQL 오류 번호(있으면). 메시지 · SQL · 값은 싣지 않는다."""
    args = getattr(getattr(error, "orig", None), "args", None)
    code = args[0] if args and isinstance(args[0], int) else None
    return type(error).__name__ if code is None else f"{type(error).__name__}:{code}"


@pytest.fixture(autouse=True)
def http_state(monkeypatch):
    app.dependency_overrides.pop(current_user, None)
    state = {"limiter": SlidingWindowLimiter(), "sent": []}
    app.dependency_overrides[get_request_rate_limiter] = lambda: state["limiter"]
    monkeypatch.setattr(mailer, "outbox", state["sent"].append)
    yield state
    app.dependency_overrides.pop(get_request_rate_limiter, None)


def fresh_limits(state) -> None:
    """한 판마다 요청 빈도 제한을 새로 — 반복 경합이 IP 한도(429)에 걸리지 않게."""
    state["limiter"] = SlidingWindowLimiter()


def http_client() -> httpx.AsyncClient:
    # 처리하지 않은 예외도 응답(500)으로 받는다 — 500 이 났는지를 본다
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
        headers=ORIGIN,
    )


class LookupHook:
    """② 의 회원 조회(초기 UPSERT 커밋 직후) 앞에 action(요청별 호출 차례)을 끼운다. 한 번만 설치한다."""

    def __init__(self, monkeypatch) -> None:
        self.action = None
        self.calls: dict[object, int] = {}
        original = password_reset._member_with_local_password

        async def wrapped(db, email):
            task = asyncio.current_task()
            self.calls[task] = self.calls.get(task, 0) + 1
            if self.action is not None:
                await self.action(self.calls[task])
            return await original(db, email)

        monkeypatch.setattr(password_reset, "_member_with_local_password", wrapped)

    def reset(self, action) -> None:
        self.action, self.calls = action, {}


def record_service_errors(monkeypatch, sink: list, *names: str) -> None:
    """서비스 함수가 던진 예외를 종류 이름으로 남기고 그대로 다시 던진다(라우터 동작은 바뀌지 않는다)."""
    for name in names:
        original = getattr(password_reset, name)

        def make(original=original, name=name):
            async def wrapped(*args, **kwargs):
                try:
                    return await original(*args, **kwargs)
                except Exception as error:
                    sink.append((name, label(error)))
                    raise

            return wrapped

        monkeypatch.setattr(password_reset, name, make())


def unexpected(errors) -> list:
    return [e for e in errors if e[1].split(":")[0] not in EXPECTED_ERRORS]


# ================================================================ ② 실제 HTTP 경합


@pytest.mark.parametrize("member", [False, True], ids=["stranger", "member"])
def test_http_same_email_wrong_codes_with_real_purge_after_initial_insert(
    monkeypatch, http_state, member
):
    """같은 이메일의 틀린 코드 둘이 HTTP 로 동시에. 둘 다 초기 UPSERT(창이 끝난 행 → 새 창)를 커밋한 뒤 실제 파기 함수가 돈다 —
    되돌린 행은 파기 대상이 아니라 0 건. 둘 다 401 · 실패 정확히 2(새 창에서) · 1213/1062 로 인한 500 없음."""
    rounds = 25
    hook = LookupHook(monkeypatch)
    errors: list = []
    record_service_errors(monkeypatch, errors, "verify_reset_code")

    async def scenario(sessions):
        met, statuses, started = [], [], time.perf_counter()
        for index in range(rounds):
            fresh_limits(http_state)
            email = f"hv{index}{uuid4().hex[:8]}@example.com"
            row_id = None
            if member:
                _, row_id = await seed_verify_member(
                    sessions, email, password_hash="(test)"
                )
            await seed_expired_verify_row(sessions, email)
            gate, lock, purged = SoftBarrier(2), asyncio.Lock(), []

            async def purge_once(call, gate=gate, lock=lock, purged=purged):
                if call != 1:
                    return
                await gate.wait()  # 둘 다 초기 UPSERT 를 커밋했다
                async with lock:
                    if not purged:
                        purged.append(
                            await retention.run_task(sessions, VERIFY_TASK, utc_now())
                        )

            hook.reset(purge_once)
            body = {"email": email, "code": "000000"}
            async with http_client() as http:
                answers = await asyncio.wait_for(
                    asyncio.gather(
                        http.post(VERIFY, json=body), http.post(VERIFY, json=body)
                    ),
                    RACE_LIMIT,
                )
            statuses += [a.status_code for a in answers]
            met.append(gate.met)
            assert [a.status_code for a in answers] == [401, 401], [
                a.status_code for a in answers
            ]
            assert all(
                a.json()["detail"]["code"] == "invalid_reset_code" for a in answers
            )
            # UPSERT(11/30): 초기 확보가 창이 끝난 행을 새 창으로 되돌려 실제 파기 조건에서 빠진다 — 0 건 · 실패 아님
            assert [(p.processed, p.error_code) for p in purged] == [(0, None)]
            assert (await verify_row(sessions, email))[0] == 2  # 정확히 두 번
            if member:
                assert await code_state(sessions, row_id) == (2, False)
        elapsed = time.perf_counter() - started
        print(
            f"http verify race member={member}: rounds={rounds} met={sum(met)} "
            f"statuses={sorted(set(statuses))} unexpected={unexpected(errors)} "
            f"elapsed={elapsed:.1f}s"
        )
        assert all(met)  # 경합 시점을 실제로 만들었다
        assert unexpected(errors) == []

    mysql_run(scenario)


def test_http_same_right_code_twice_issues_one_token(monkeypatch, http_state):
    """가입 회원의 맞는 코드 둘이 HTTP 로 동시에(사이에 실제 파기). 증표는 한 번만(200 하나 · 401 하나), 진 쪽은 실패 1."""
    rounds = 25
    hook = LookupHook(monkeypatch)
    errors: list = []
    record_service_errors(monkeypatch, errors, "verify_reset_code")

    async def scenario(sessions):
        started = time.perf_counter()
        for index in range(rounds):
            fresh_limits(http_state)
            email = f"ht{index}{uuid4().hex[:8]}@example.com"
            user_id, row_id = await seed_verify_member(
                sessions, email, password_hash="(test)"
            )
            await seed_expired_verify_row(sessions, email)
            gate, lock, purged = SoftBarrier(2), asyncio.Lock(), []

            async def purge_once(call, gate=gate, lock=lock, purged=purged):
                if call != 1:
                    return
                await gate.wait()
                async with lock:
                    if not purged:
                        purged.append(
                            await retention.run_task(sessions, VERIFY_TASK, utc_now())
                        )

            hook.reset(purge_once)
            body = {"email": email, "code": RACE_CODE}
            async with http_client() as http:
                answers = await asyncio.wait_for(
                    asyncio.gather(
                        http.post(VERIFY, json=body), http.post(VERIFY, json=body)
                    ),
                    RACE_LIMIT,
                )
            assert sorted(a.status_code for a in answers) == [200, 401]
            tokens = [a.json()["reset_token"] for a in answers if a.status_code == 200]
            async with sessions() as db:
                issued = await db.scalar(
                    select(func.count())
                    .select_from(PasswordResetCode)
                    .where(
                        PasswordResetCode.app_user_id == user_id,
                        PasswordResetCode.token_hash.is_not(None),
                    )
                )
                stored = await db.scalar(
                    select(PasswordResetCode.token_hash).where(
                        PasswordResetCode.id == row_id
                    )
                )
            assert issued == 1 and stored == password_reset._sha256(tokens[0])
            assert await code_state(sessions, row_id) == (0, True)
            assert (await verify_row(sessions, email))[0] == 1  # 진 쪽 한 번
            # UPSERT(11/30): 초기 확보가 창이 끝난 행을 새 창으로 되돌려 실제 파기 조건에서 빠진다 — 0 건 · 실패 아님
            assert [(p.processed, p.error_code) for p in purged] == [(0, None)]
        print(
            f"http right-code race: rounds={rounds} unexpected={unexpected(errors)} "
            f"elapsed={time.perf_counter() - started:.1f}s"
        )
        assert unexpected(errors) == []

    mysql_run(scenario)


@pytest.mark.parametrize("correct", [True, False], ids=["right_code", "wrong_code"])
def test_http_verify_during_withdrawal_and_purge_of_the_same_row(
    monkeypatch, http_state, correct
):
    """초기 UPSERT 커밋 직후, 탈퇴(확인 실패 행 · 코드 행 삭제)와 정기 파기가 같은 행을 동시에 지운다.
    HTTP ② 는 「없는 이메일」로 401 · 새 행에 실패 1 · 500 없음. 파기 · 탈퇴 어느 쪽도 실패하지 않는다."""
    rounds = 8
    hook = LookupHook(monkeypatch)
    errors: list = []
    record_service_errors(monkeypatch, errors, "verify_reset_code")
    password_hash = local_auth.hash_password(PASSWORD)

    async def scenario(sessions):
        purge_counts, started = [], time.perf_counter()
        for index in range(rounds):
            fresh_limits(http_state)
            email = f"hw{index}{uuid4().hex[:8]}@example.com"
            user_id, _ = await seed_verify_member(
                sessions, email, password_hash=password_hash
            )
            await seed_expired_verify_row(sessions, email)
            side = {}

            async def withdraw_and_purge(call, side=side, user_id=user_id):
                if call != 1:
                    return

                async def withdraw():
                    async with sessions() as other:
                        await account_withdrawal.withdraw_member(
                            other, user_id, PASSWORD
                        )

                side["withdraw"], side["purge"] = await asyncio.gather(
                    withdraw(),
                    retention.run_task(sessions, VERIFY_TASK, utc_now()),
                    return_exceptions=True,
                )

            hook.reset(withdraw_and_purge)
            async with http_client() as http:
                answer = await asyncio.wait_for(
                    http.post(
                        VERIFY,
                        json={
                            "email": email,
                            "code": RACE_CODE if correct else "000000",
                        },
                    ),
                    RACE_LIMIT,
                )
            assert answer.status_code == 401, answer.status_code
            assert not isinstance(side["withdraw"], Exception), label(side["withdraw"])
            purge = side["purge"]
            assert not isinstance(purge, Exception), label(purge)
            assert purge.error_code is None and purge.processed in (0, 1)
            purge_counts.append(purge.processed)
            assert (await verify_row(sessions, email))[0] == 1
            async with sessions() as db:
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(PasswordResetCode)
                        .where(PasswordResetCode.app_user_id == user_id)
                    )
                    == 0
                )
        print(
            f"http verify x withdrawal x purge correct={correct}: rounds={rounds} "
            f"purge_processed={purge_counts} unexpected={unexpected(errors)} "
            f"elapsed={time.perf_counter() - started:.1f}s"
        )
        assert unexpected(errors) == []

    mysql_run(scenario)


def test_http_verify_row_retry_limit_exceeded_keeps_the_existing_500(
    monkeypatch, http_state, caplog
):
    """시험 전용 강제 초과: 확보할 때마다 그 행을 지운다(실제 파기로는 만들 수 없다 — 다시 넣은 행은 새 창이라 파기 대상이 아니다).
    HTTP 는 기존 내부 오류 경로(500, PM 최종 확인 남음) · 응답에 이메일 · 코드 · 오류 종류 · SQL 이 없다 · 실패 · 증표를 쓰지 않는다."""
    caplog.set_level(logging.WARNING, logger=password_reset.__name__)
    # alembic 의 fileConfig 가 같은 프로세스에서 먼저 돌면 이미 만든 로거를 끈다(시험 순서 탓 · test_password_reset 과 같은 처리) — 이 시험 동안만 켠다
    monkeypatch.setattr(password_reset.logger, "disabled", False)
    hook = LookupHook(monkeypatch)
    errors: list = []
    record_service_errors(monkeypatch, errors, "verify_reset_code")

    async def scenario(sessions):
        email = f"hx{uuid4().hex[:8]}@example.com"
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        key = password_reset.verify_throttle_key(email)

        async def delete_every_time(call):
            async with sessions() as db, db.begin():
                await db.execute(
                    text(
                        "DELETE FROM password_reset_verify_throttles WHERE key_hash=:k"
                    ),
                    {"k": key},
                )

        hook.reset(delete_every_time)
        async with http_client() as http:
            answer = await asyncio.wait_for(
                http.post(VERIFY, json={"email": email, "code": RACE_CODE}), RACE_LIMIT
            )
        assert answer.status_code == 500
        body = answer.text
        for leaked in (email, RACE_CODE, key, "ResetVerifyRow", "SELECT", "INSERT"):
            assert leaked not in body
        assert list(hook.calls.values()) == [password_reset.VERIFY_ROW_ATTEMPTS]
        assert errors == [("verify_reset_code", "ResetVerifyRowUnavailableError")]
        assert await verify_row(sessions, email) is None
        assert await code_state(sessions, row_id) == (0, False)
        # 운영 확인용 경고 한 줄 — 고정 이름 · 시도 횟수만(이메일 · 키 해시 · 코드 · SQL 없음)
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == password_reset.__name__ and r.levelname == "WARNING"
        ]
        assert warnings == [
            f"{password_reset.VERIFY_ROW_UNAVAILABLE_EVENT} attempts="
            f"{password_reset.VERIFY_ROW_ATTEMPTS}"
        ]
        for leaked in (email, RACE_CODE, key, key[:8], "SELECT", "INSERT"):
            assert all(leaked not in w for w in warnings)
        print(f"http verify retry limit: status=500 body={body!r} warning={warnings}")

    mysql_run(scenario)


# ================================================================ 재설정 코드 파기 × ① · ③ · 변경


class PausingSessions:
    """파기 쪽 세션 공장을 감싼다 — 첫 배치의 `after`(select · delete) 문장 직후 멈춘다(트랜잭션은 열린 채)."""

    def __init__(self, sessions, after: str) -> None:
        self.sessions, self.after = sessions, after
        self.paused, self.resume = asyncio.Event(), asyncio.Event()

    def __call__(self):
        return _PausingSession(self, self.sessions())


class _PausingSession:
    def __init__(self, owner: PausingSessions, session) -> None:
        self._owner, self._session = owner, session

    async def __aenter__(self):
        self._db = await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._session.__aexit__(*exc)

    def __getattr__(self, name):
        return getattr(self._db, name)

    async def _maybe_pause(self, kind: str) -> None:
        owner = self._owner
        if owner.after == kind and not owner.paused.is_set():
            owner.paused.set()
            await asyncio.wait_for(owner.resume.wait(), RACE_LIMIT)

    async def scalars(self, statement, *args, **kwargs):
        result = await self._db.scalars(statement, *args, **kwargs)
        await self._maybe_pause("select")
        return result

    async def execute(self, statement, *args, **kwargs):
        result = await self._db.execute(statement, *args, **kwargs)
        if getattr(statement, "is_delete", False):
            await self._maybe_pause("delete")
        return result


class SignalBeforeDelete(PausingSessions):
    """파기 세션 공장 — DELETE 문장을 보내기 직전에 sent 를 켠다(멈추지 않는다)."""

    def __init__(self, sessions) -> None:
        super().__init__(sessions, after="never")
        self.sent = asyncio.Event()

    def __call__(self):
        return _SignalSession(self, self.sessions())


class _SignalSession(_PausingSession):
    async def execute(self, statement, *args, **kwargs):
        if getattr(statement, "is_delete", False):
            self._owner.sent.set()
        return await self._db.execute(statement, *args, **kwargs)


async def seed_reset_member(sessions):
    """비밀번호 회원 · 2일 된 옛 코드 행 3 · 살아 있는 증표 행 1(증표 원문을 돌려준다)."""
    member = await add_member(
        sessions, password_hash=local_auth.hash_password(PASSWORD)
    )
    now = utc_now()
    old = [reset_code(member.id, now - 2 * DAY) for _ in range(3)]
    token = secrets.token_urlsafe(32)
    live = reset_code(
        member.id,
        now - timedelta(minutes=2),
        token_expires_at=now + timedelta(minutes=8),
    )
    live.token_hash = password_reset._sha256(token)
    await add(sessions, *old, live)
    return member, old, live, token


async def password_is(sessions, user_id: str, password: str) -> bool:
    async with sessions() as db:
        stored = await db.scalar(
            select(AuthIdentity.password_hash).where(
                AuthIdentity.app_user_id == user_id, AuthIdentity.provider == "local"
            )
        )
    return local_auth.verify_password(password, stored)


async def used_at_of(sessions, row_id: str):
    async with sessions() as db:
        return await db.scalar(
            select(PasswordResetCode.used_at).where(PasswordResetCode.id == row_id)
        )


@pytest.mark.parametrize("batch_size", [1, 500])
def test_code_purge_holds_delete_locks_then_http_complete_succeeds(
    http_state, batch_size
):
    """파기 선행: 파기가 옛 행 DELETE 잠금을 쥔 채 멈춘 동안 ③ 완료가 HTTP 로 온다. 완료는 기다렸다가 204,
    증표 행은 소비 · 남고 비밀번호가 바뀐다. 파기는 옛 행만 지운다."""

    async def scenario(sessions):
        member, old, live, token = await seed_reset_member(sessions)
        pausing = PausingSessions(sessions, "delete")
        purge = asyncio.create_task(
            retention.run_task(pausing, CODE_TASK, utc_now(), batch_size=batch_size)
        )
        await asyncio.wait_for(pausing.paused.wait(), RACE_LIMIT)
        async with http_client() as http:
            complete = asyncio.create_task(
                http.post(
                    COMPLETE,
                    json={"reset_token": token, "new_password": NEW_PASSWORD},
                )
            )
            await asyncio.sleep(0.5)
            waited = not complete.done()
            pausing.resume.set()
            answer, result = await asyncio.wait_for(
                asyncio.gather(complete, purge), RACE_LIMIT
            )
        assert answer.status_code == 204, answer.status_code
        assert (result.processed, result.error_code) == (3, None)
        assert result.batches == (3 if batch_size == 1 else 1)
        assert await keys_of(sessions, PasswordResetCode, PasswordResetCode.id) == {
            live.id
        }
        assert await used_at_of(sessions, live.id) is not None
        assert await password_is(sessions, member.id, NEW_PASSWORD)
        print(f"purge-first x complete batch={batch_size}: complete_waited={waited}")

    mysql_run(scenario)


@pytest.mark.parametrize("batch_size", [1, 500])
def test_http_complete_holds_rows_then_purge_deletes_only_old_rows(
    http_state, batch_size
):
    """완료 선행: ③ 이 그 회원의 안 쓴 행을 UPDATE(만료) 한 채 멈추면 파기는 기다렸다가, 생성 기준으로 옛 행만 지운다(만료 시각을 고쳤어도)."""

    async def scenario(sessions):
        member, old, live, token = await seed_reset_member(sessions)
        async with sessions() as raw:
            wrapped = PauseAfterCodeWrite(raw)
            api = asyncio.create_task(
                password_reset.complete_password_reset(wrapped, token, NEW_PASSWORD)
            )
            await asyncio.wait_for(wrapped.paused.wait(), RACE_LIMIT)
            purge = asyncio.create_task(
                retention.run_task(
                    sessions, CODE_TASK, utc_now(), batch_size=batch_size
                )
            )
            await asyncio.sleep(0.5)
            waited = not purge.done()
            wrapped.resume.set()
            done, result = await asyncio.wait_for(
                asyncio.gather(api, purge, return_exceptions=True), RACE_LIMIT
            )
        assert done is None, label(done)
        assert not isinstance(result, Exception), label(result)
        assert waited
        assert (result.processed, result.error_code) == (3, None)
        assert await keys_of(sessions, PasswordResetCode, PasswordResetCode.id) == {
            live.id
        }
        assert await used_at_of(sessions, live.id) is not None
        assert await password_is(sessions, member.id, NEW_PASSWORD)

    mysql_run(scenario)


@pytest.mark.parametrize("batch_size", [1, 500])
@pytest.mark.parametrize("api", ["http_request", "http_complete", "change"])
def test_rows_changed_after_purge_picked_them(http_state, batch_size, api):
    """대상 선정 뒤 · DELETE 전에 인증 경로가 같은 옛 행을 바꾼다.
    ① 요청은 그 행을 지운다 → 파기 DELETE 0 건(실패 아님). ③ 완료 · 변경은 만료 시각만 고친다 → 생성 기준이라 그대로 파기된다."""

    async def scenario(sessions):
        member, old, live, token = await seed_reset_member(sessions)
        pausing = PausingSessions(sessions, "select")
        purge = asyncio.create_task(
            retention.run_task(pausing, CODE_TASK, utc_now(), batch_size=batch_size)
        )
        await asyncio.wait_for(pausing.paused.wait(), RACE_LIMIT)
        if api == "change":
            async with sessions() as db:
                user = await db.get(AppUser, member.id)
                await password_reset.change_password(
                    db, user, PASSWORD, NEW_PASSWORD, keep_session_token_hash=None
                )
            status = None
        else:
            async with http_client() as http:
                if api == "http_request":
                    answer = await http.post(REQUEST, json={"email": member.email})
                else:
                    answer = await http.post(
                        COMPLETE,
                        json={"reset_token": token, "new_password": NEW_PASSWORD},
                    )
            status = answer.status_code
        pausing.resume.set()
        result = await asyncio.wait_for(purge, RACE_LIMIT)
        assert result.error_code is None
        remaining = await keys_of(sessions, PasswordResetCode, PasswordResetCode.id)
        assert not ({row.id for row in old} & remaining)  # 옛 행은 어느 쪽이든 사라졌다
        assert live.id in remaining  # 살아 있는 증표 행은 남는다
        if api == "http_request":
            assert status == 200
            assert result.processed == 0  # 요청이 먼저 지웠다
            assert len(remaining) == 2  # 증표 행 + 새 코드 행
            assert len(http_state["sent"]) == 1
        else:
            assert result.processed == 3
            assert await password_is(sessions, member.id, NEW_PASSWORD)
            if api == "http_complete":
                assert status == 204
                assert await used_at_of(sessions, live.id) is not None
        print(
            f"picked-then-changed api={api} batch={batch_size}: status={status} "
            f"processed={result.processed} batches={result.batches}"
        )

    mysql_run(scenario)


def test_repeated_code_purge_races_with_request_complete_and_change(
    monkeypatch, http_state, caplog
):
    """반복 경합: 같은 회원의 HTTP ① · HTTP ③ · 비밀번호 변경 · 파기(batch 1 · 500 번갈아)를 한 판에 동시에.
    5xx · 예상 밖 예외 · 파기 실패를 센다. 살아 있는 증표 행 · 새 코드는 지워지지 않는다."""
    rounds = 100
    errors: list = []
    record_service_errors(
        monkeypatch,
        errors,
        "request_password_reset",
        "complete_password_reset",
        "change_password",
    )
    caplog.set_level(logging.WARNING, logger=retention.__name__)

    async def scenario(sessions):
        member = await add_member(
            sessions, password_hash=local_auth.hash_password(PASSWORD)
        )
        base_hash = local_auth.hash_password(PASSWORD)
        statuses: dict[int, int] = {}
        purge_errors, processed, started = [], 0, time.perf_counter()
        for index in range(rounds):
            fresh_limits(http_state)
            now = utc_now()
            token = secrets.token_urlsafe(32)
            live = reset_code(
                member.id,
                now - timedelta(minutes=1),
                token_expires_at=now + timedelta(minutes=9),
            )
            live.token_hash = password_reset._sha256(token)
            await add(
                sessions,
                *(reset_code(member.id, now - 2 * DAY) for _ in range(4)),
                live,
            )

            async def change():
                async with sessions() as db:
                    user = await db.get(AppUser, member.id)
                    return await password_reset.change_password(
                        db, user, PASSWORD, NEW_PASSWORD, keep_session_token_hash=None
                    )

            async with http_client() as http:
                outcome = await asyncio.wait_for(
                    asyncio.gather(
                        retention.run_task(
                            sessions,
                            CODE_TASK,
                            utc_now(),
                            batch_size=1 if index % 2 else 500,
                        ),
                        http.post(REQUEST, json={"email": member.email}),
                        http.post(
                            COMPLETE,
                            json={"reset_token": token, "new_password": NEW_PASSWORD},
                        ),
                        change(),
                        http.post(REQUEST, json={"email": member.email}),
                        return_exceptions=True,
                    ),
                    RACE_LIMIT,
                )
            result, request_a, complete, changed, request_b = outcome
            for answer in (request_a, complete, request_b):
                assert not isinstance(answer, Exception), label(answer)
                statuses[answer.status_code] = statuses.get(answer.status_code, 0) + 1
            # change() 의 예외는 record_service_errors 가 이미 남겼다
            del changed
            if isinstance(result, Exception):
                purge_errors.append(label(result))
            else:
                processed += result.processed
                if result.error_code:
                    purge_errors.append(result.error_code)
            # 이번 판의 살아 있는 증표 행은 남는다(쓰였든 안 쓰였든 생성 1일 전)
            assert live.id in await keys_of(
                sessions, PasswordResetCode, PasswordResetCode.id
            )
            leftover = await retention.run_task(sessions, CODE_TASK, utc_now())
            assert leftover.error_code is None
            processed += leftover.processed
            # 옛 행은 남지 않았다(파기 · 요청 어느 쪽이 지웠든)
            async with sessions() as db:
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(PasswordResetCode)
                        .where(PasswordResetCode.created_at <= utc_now() - DAY)
                    )
                    == 0
                )
            # 다음 판을 위해 비밀번호를 되돌린다(시험 전용)
            async with sessions() as db, db.begin():
                await db.execute(
                    update(AuthIdentity)
                    .where(AuthIdentity.app_user_id == member.id)
                    .values(password_hash=base_hash)
                )
        elapsed = time.perf_counter() - started
        retries = [m for m in caplog.messages if "retention batch retry" in m]
        print(
            f"code purge race: rounds={rounds} statuses={dict(sorted(statuses.items()))} "
            f"unexpected={unexpected(errors)} purge_errors={purge_errors} "
            f"purge_retries={len(retries)} retry_codes={sorted({m.rsplit('=', 1)[-1] for m in retries})} "
            f"processed={processed} elapsed={elapsed:.1f}s"
        )
        assert all(code < 500 for code in statuses), statuses
        assert unexpected(errors) == [], unexpected(errors)
        assert purge_errors == [], purge_errors
        # 옛 행은 판마다 넷 — 요청이 먼저 지운 몫은 파기 건수에서 빠진다
        assert processed <= rounds * 4

    mysql_run(scenario)


# ================================================================ GET_LOCK


def _lock_name() -> str:
    from app.core.config import settings

    return cli.LOCK_PREFIX + settings.db_name[: 64 - len(cli.LOCK_PREFIX)]


async def seed_login_rows(sessions, doomed: int, kept: int) -> tuple[set, set]:
    now = utc_now()
    old = {fake_hash(f"d{i:02d}") for i in range(doomed)}
    new = {fake_hash(f"k{i:02d}") for i in range(kept)}
    await add(
        sessions,
        *(
            LoginThrottle(key_hash=k, failed_count=3, window_started_at=now - 2 * DAY)
            for k in old
        ),
        *(
            LoginThrottle(
                key_hash=k, failed_count=3, window_started_at=now - timedelta(minutes=5)
            )
            for k in new
        ),
    )
    return old, new


class BatchGate:
    """`retention._run_batch` 를 감싼다 — 작업 이름(asyncio task 이름)별 배치 기록, 정한 배치 뒤 멈춤."""

    def __init__(self, monkeypatch) -> None:
        # (실행, 처리 건수, 그때 잠금을 쥔 연결)
        self.log: list[tuple[str, int, int | None]] = []
        self.pause_after: dict[str, int] = {}
        self.paused: dict[str, asyncio.Event] = {}
        self.resume: dict[str, asyncio.Event] = {}
        self.lock_owner = None  # 배치 직후 IS_USED_LOCK 을 읽는 함수
        original = retention._run_batch

        async def wrapped(sessions, task, runner, now, batch_size, lock_check=None):
            # STEP 19: CLI 는 lock_check 를 넘긴다(배치 시도마다 잠금 확인) — 그대로 전한다
            extra = {"lock_check": lock_check} if lock_check is not None else {}
            out = await original(sessions, task, runner, now, batch_size, **extra)
            name = asyncio.current_task().get_name()
            owner = await self.lock_owner() if self.lock_owner else None
            self.log.append((name, out[1], owner))
            done = sum(1 for n, *_ in self.log if n == name)
            if self.pause_after.get(name) == done:
                self.paused[name].set()
                await asyncio.wait_for(self.resume[name].wait(), RACE_LIMIT)
            return out

        monkeypatch.setattr(retention, "_run_batch", wrapped)

    def arm(self, name: str, after: int) -> None:
        self.pause_after[name] = after
        self.paused[name], self.resume[name] = asyncio.Event(), asyncio.Event()


def test_get_lock_second_run_exits_3_and_changes_nothing(
    monkeypatch,
    cli_on_test_db,  # noqa: F811 — 위에서 가져온 fixture
    capsys,
):
    """작업 A 가 잠금을 쥐고 배치 중일 때 같은 격리 DB 로 작업 B 를 실행 — B 는 종료 코드 3, 실제 변경 0."""
    gate = BatchGate(monkeypatch)

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        doomed, kept = await seed_login_rows(sessions, 6, 2)
        argv = [
            "--execute",
            "--confirm",
            db_name,
            "--tasks",
            LOGIN_TASK,
            "--batch-size",
            "1",
        ]
        gate.arm("A", after=2)
        run_a = asyncio.create_task(cli._run(cli.parse_args(argv)), name="A")
        await asyncio.wait_for(gate.paused["A"].wait(), RACE_LIMIT)
        before = await keys_of(sessions, LoginThrottle, LoginThrottle.key_hash)
        code_b = await asyncio.wait_for(
            asyncio.create_task(cli._run(cli.parse_args(argv)), name="B"), RACE_LIMIT
        )
        after_b = await keys_of(sessions, LoginThrottle, LoginThrottle.key_hash)
        gate.resume["A"].set()
        code_a = await asyncio.wait_for(run_a, RACE_LIMIT)
        out = capsys.readouterr()
        assert code_b == cli.EXIT_BUSY
        assert before == after_b  # B 는 아무것도 바꾸지 않았다
        # B 는 배치를 하나도 하지 않았다
        assert [n for n, *_ in gate.log if n == "B"] == []
        assert code_a == cli.EXIT_OK
        assert (
            f"  task={LOGIN_TASK} status=OK targets=6 processed=6 batches=6 error=None"
            in out.out
        )
        assert "다른 파기 실행이 진행 중입니다" in out.err
        assert await keys_of(sessions, LoginThrottle, LoginThrottle.key_hash) == kept
        print(f"get_lock duplicate: A={code_a} B={code_b} B_changes=0")

    mysql_run(scenario)


def test_get_lock_connection_loss_stops_the_run_before_any_overlap(
    monkeypatch,
    cli_on_test_db,  # noqa: F811 — 위에서 가져온 fixture
    capsys,
):
    """잠금 연결 유실: A 가 배치 1 을 마친 뒤 멈춘 동안 시험이 A 의 잠금 연결(시험 계정 자기 연결)만 KILL 한다. 잠금이 풀리고 B 가 잡는다.
    STEP 19 전에는 A 가 이를 모른 채 B 보유 중에 배치 5개를 더 했다(종료 4 · 결과 줄 없음). 이제 A 는 다음 배치 시도 전 확인에서 잃은 것을 알고
    멈춘다 — B 보유 중 A 의 배치 0 · A 의 커밋 1건 보존 · 종료 4 · [LOCK] LOST · 결과 줄 출력. B 가 남은 대상을 끝낸다. 잘못 지운 행 없음."""
    gate = BatchGate(monkeypatch)

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        name = _lock_name()
        doomed, kept = await seed_login_rows(sessions, 6, 2)

        async def lock_owner():
            async with sessions() as db:
                return await db.scalar(text("SELECT IS_USED_LOCK(:n)"), {"n": name})

        gate.lock_owner = lock_owner
        argv = [
            "--execute",
            "--confirm",
            db_name,
            "--tasks",
            LOGIN_TASK,
            "--batch-size",
            "1",
        ]
        gate.arm("A", after=1)
        run_a = asyncio.create_task(cli._run(cli.parse_args(argv)), name="A")
        await asyncio.wait_for(gate.paused["A"].wait(), RACE_LIMIT)

        holder = await lock_owner()
        async with sessions() as db:
            me = await db.scalar(text("SELECT CONNECTION_ID()"))
            who = (
                await db.execute(
                    text(
                        "SELECT USER, DB FROM information_schema.PROCESSLIST WHERE ID = :id"
                    ),
                    {"id": holder},
                )
            ).one()
            from app.core.config import settings

            # 시험이 만든 연결인지(같은 시험 계정 · 같은 격리 스키마 · 이 확인 연결이 아님) 확인한 뒤에만 끊는다
            assert holder is not None and holder != me
            assert who[1] == settings.db_name
            assert who[0] == (
                await db.scalar(text("SELECT SUBSTRING_INDEX(CURRENT_USER(), '@', 1)"))
            )
            await db.execute(text(f"KILL CONNECTION {int(holder)}"))
        for _ in range(50):
            if await lock_owner() is None:
                break
            await asyncio.sleep(0.1)
        released = await lock_owner() is None

        gate.arm("B", after=1)
        run_b = asyncio.create_task(cli._run(cli.parse_args(argv)), name="B")
        await asyncio.wait_for(gate.paused["B"].wait(), RACE_LIMIT)
        b_holder = await lock_owner()
        gate.resume["A"].set()  # B 가 잠금을 쥔 채 멈춘 동안 A 가 남은 배치를 한다
        code_a = await asyncio.wait_for(run_a, RACE_LIMIT)
        gate.resume["B"].set()
        code_b = await asyncio.wait_for(run_b, RACE_LIMIT)
        out = capsys.readouterr()
        await sessions.kw["bind"].dispose()  # 끊긴 연결을 풀에서 버린다

        a_batches = [(p, o) for n, p, o in gate.log if n == "A"]
        b_batches = [(p, o) for n, p, o in gate.log if n == "B"]
        overlap = [o for p, o in a_batches[1:] if o == b_holder]
        remaining = await keys_of(sessions, LoginThrottle, LoginThrottle.key_hash)
        lines = [line for line in (out.out + out.err).splitlines() if line.strip()]
        print(
            f"get_lock connection loss: killed={holder} released={released} "
            f"B_holder={b_holder} A_exit={code_a} B_exit={code_b} "
            f"A_batches={a_batches} B_batches={b_batches} "
            f"A_batches_while_B_held_lock={len(overlap)}"
        )
        for line in lines:
            print("   cli:", line)
        assert released and b_holder not in (None, holder)
        assert remaining == kept  # 잘못 지운 행 없음 · 대상은 모두 지워졌다
        assert sum(p for p, _ in a_batches + b_batches) == len(doomed)  # 중복 집계 없음
        # STEP 19: A 는 잃은 뒤 배치를 하나도 하지 않았다(B 보유 중 겹침 0) · 커밋한 1건은 결과 줄에 남는다
        assert a_batches == [(1, holder)] and overlap == []
        assert code_a == cli.EXIT_DB_ERROR and code_b == cli.EXIT_OK
        reason = retention.LOCK_CONNECTION_LOST
        assert (
            f"  task={LOGIN_TASK} status=PARTIAL targets=6 processed=1 batches=1 "
            f"error=RunLockLost reason={reason}" in out.out
        )
        assert f"[LOCK] status=LOST reason={reason}" in out.err

    mysql_run(scenario)


# ================================================================ 실제 1205 · 1213 재시도


def short_wait_sessions():
    """잠금 대기 1초짜리 파기 전용 세션(같은 격리 스키마)."""
    engine = create_async_engine(
        os.environ["ADMIN_API_MYSQL_URL"],
        hide_parameters=True,
        connect_args={"init_command": "SET SESSION innodb_lock_wait_timeout = 1"},
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def seed_task_rows(sessions, task: str, doomed: int, kept: int):
    """작업별 대상 행(키 순서가 정해진) · 남길 행. (대상 키 정렬 목록, 남길 키 집합, 표, 키 열)."""
    now = utc_now()
    if task == CODE_TASK:
        member = await add_member(sessions)
        old = [reset_code(member.id, now - 2 * DAY) for _ in range(doomed)]
        new = [reset_code(member.id, now - timedelta(minutes=3)) for _ in range(kept)]
        await add(sessions, *old, *new)
        return (
            sorted(r.id for r in old),
            {r.id for r in new},
            PasswordResetCode,
            PasswordResetCode.id,
        )
    model = LoginThrottle if task == LOGIN_TASK else PasswordResetVerifyThrottle
    old = [fake_hash(f"d{i}") for i in range(doomed)]
    new = [fake_hash(f"k{i:02d}") for i in range(kept)]
    await add(
        sessions,
        *(
            model(key_hash=k, failed_count=2, window_started_at=now - 2 * DAY)
            for k in old
        ),
        *(
            model(
                key_hash=k, failed_count=2, window_started_at=now - timedelta(minutes=5)
            )
            for k in new
        ),
    )
    return sorted(old), set(new), model, model.key_hash


def record_runner(monkeypatch, task: str) -> list:
    """작업 runner 호출마다 넘겨받은 기준 시각을 남긴다(재시도도 처음 시각을 쓰는지)."""
    calls = []
    original = retention._RUNNERS[task]

    async def wrapped(db, now, batch_size):
        calls.append(now)
        return await original(db, now, batch_size)

    monkeypatch.setitem(retention._RUNNERS, task, wrapped)
    return calls


def watch_retries(monkeypatch) -> tuple[list, asyncio.Event]:
    seen, event = [], asyncio.Event()
    original = retention.logger.warning

    def warning(message, *args, **kwargs):
        if "retention batch retry" in message:
            seen.append(args[-1])  # MySQL 오류 번호
            event.set()
        return original(message, *args, **kwargs)

    monkeypatch.setattr(retention.logger, "warning", warning)
    return seen, event


AUTH = [LOGIN_TASK, CODE_TASK, VERIFY_TASK]


@pytest.mark.parametrize("task", AUTH)
def test_real_1205_then_retry_in_a_new_transaction(monkeypatch, task):
    """두 번째 대상 행을 다른 트랜잭션이 잠근다 → 그 배치 DELETE 가 실제 1205 → 롤백 · 새 트랜잭션에서 다시(같은 기준 시각).
    잠금이 풀린 뒤 성공 — 처리 건수는 커밋한 배치만 · 한 번씩."""
    calls = record_runner(monkeypatch, task)
    retries, retried = watch_retries(monkeypatch)

    async def scenario(sessions):
        doomed, kept, model, key = await seed_task_rows(sessions, task, 3, 2)
        engine, short = short_wait_sessions()
        now = utc_now()
        try:
            async with sessions() as holder:
                await holder.execute(
                    select(key).where(key == doomed[1]).with_for_update()
                )
                purge = asyncio.create_task(
                    retention.run_task(short, task, now, batch_size=1)
                )
                await asyncio.wait_for(retried.wait(), RACE_LIMIT)
                # 첫 배치(doomed[0])는 커밋됐고, 실패한 배치는 되돌려졌다
                during = await keys_of(sessions, model, key)
                await holder.rollback()
            result = await asyncio.wait_for(purge, RACE_LIMIT)
        finally:
            await engine.dispose()
        assert doomed[0] not in during and doomed[1] in during
        assert retries == [1205]
        assert (result.processed, result.batches, result.error_code) == (3, 3, None)
        # 배치 3 + 재시도 1 + 빈 조회 1, 모두 처음 기준 시각
        assert set(calls) == {now} and len(calls) == 3 + 1 + 1
        assert await keys_of(sessions, model, key) == kept
        print(
            f"real 1205 retry task={task}: retries={retries} runner_calls={len(calls)}"
        )

    mysql_run(scenario)


@pytest.mark.parametrize("task", AUTH)
@pytest.mark.parametrize("locked_index", [0, 2], ids=["first_row", "last_row"])
def test_real_1205_three_times_reports_partial_or_fail_and_rerun_finishes(
    monkeypatch, task, locked_index
):
    """잠금을 놓지 않으면 같은 배치를 3번(처음 포함) 하고 실패로 보고한다.
    ① batch 500: 한 DELETE 가 잠기지 않은 앞 행들을 지운 뒤 잠긴 행에서 1205 — 배치가 통째로 되돌려져 아무것도 지워지지 않는다(FAIL).
    ② batch 1: 잠긴 행 앞의 배치는 커밋돼 남고(PARTIAL) · 첫 행이 잠겼으면 하나도 못 한다(FAIL).
    잠금이 풀린 뒤 다시 실행하면 남은 대상만 처리한다. 모든 시도가 처음 기준 시각을 쓴다."""
    calls = record_runner(monkeypatch, task)
    retries, _ = watch_retries(monkeypatch)

    async def scenario(sessions):
        doomed, kept, model, key = await seed_task_rows(sessions, task, 3, 1)
        engine, short = short_wait_sessions()
        now = utc_now()
        try:
            async with sessions() as holder:
                await holder.execute(
                    select(key).where(key == doomed[locked_index]).with_for_update()
                )
                whole = await asyncio.wait_for(
                    retention.run_task(short, task, now, batch_size=500), RACE_LIMIT
                )
                after_whole = await keys_of(sessions, model, key)
                result = await asyncio.wait_for(
                    retention.run_task(short, task, now, batch_size=1), RACE_LIMIT
                )
                during = await keys_of(sessions, model, key)
                await holder.rollback()
            used_now = set(calls)
            again = await asyncio.wait_for(
                retention.run_task(short, task, utc_now(), batch_size=1), RACE_LIMIT
            )
        finally:
            await engine.dispose()
        assert retries == [1205] * 4  # 실행마다 재시도 2번(3번째 실패는 그대로 보고)
        assert used_now == {now}
        # ① 잠긴 행 앞을 지운 DELETE 도 통째로 되돌려졌다
        assert (whole.processed, whole.batches, whole.error_code) == (
            0,
            0,
            "OperationalError",
        )
        assert cli._result_status(whole) == "FAIL"
        assert after_whole == set(doomed) | kept
        # ②
        assert result.error_code == "OperationalError"
        assert (result.processed, result.batches) == (locked_index, locked_index)
        assert cli._result_status(result) == ("PARTIAL" if locked_index else "FAIL")
        assert during == set(doomed[locked_index:]) | kept
        assert (again.processed, again.error_code) == (3 - locked_index, None)
        assert await keys_of(sessions, model, key) == kept
        print(
            f"real 1205 limit task={task} locked={locked_index}: "
            f"batch500={cli._result_status(whole)} batch1={cli._result_status(result)} "
            f"processed={result.processed} rerun_processed={again.processed}"
        )

    mysql_run(scenario)


@pytest.mark.parametrize("task", AUTH)
def test_real_1213_deadlock_between_purge_and_another_transaction(monkeypatch, task):
    """실제 교착을 만든다: 다른 트랜잭션 H 가 남길 행 여럿을 고치고(무겁게) 대상 행 k2 를 잠근다. 파기 DELETE(k1, k2)는 k1 을 잡고
    k2 를 기다린다. H 가 k1 을 잠그려 하면 교착 — InnoDB 가 가벼운 쪽(파기)을 희생시키면 파기 배치가 1213 으로 되돌려져 다시 한다.
    어느 쪽이 희생됐는지 그대로 기록한다(모의 시험이 아니다)."""
    retries, _ = watch_retries(monkeypatch)
    calls = record_runner(monkeypatch, task)

    async def scenario(sessions):
        doomed, kept, model, key = await seed_task_rows(sessions, task, 2, 20)
        weight = model.failed_attempts if task == CODE_TASK else model.failed_count
        now = utc_now()
        holder_error = None
        async with sessions() as holder:
            # 키마다 따로 고친다 — IN 목록 하나로 고치면 전체를 훑으며 모든 행(k1 포함)을 잠가 교착이 아니라 그냥 대기가 된다
            for kept_key in sorted(kept):
                await holder.execute(
                    update(model)
                    .where(key == kept_key)
                    .values({weight.key: weight + 1})
                )
            await holder.execute(select(key).where(key == doomed[1]).with_for_update())
            signal = SignalBeforeDelete(sessions)
            purge = asyncio.create_task(retention.run_task(signal, task, now))
            # 파기가 DELETE 를 보낸 뒤 — k1 을 잡고 k2 를 기다릴 때까지
            await asyncio.wait_for(signal.sent.wait(), RACE_LIMIT)
            await asyncio.sleep(0.5)
            purge_blocked = not purge.done()
            try:
                await asyncio.wait_for(
                    holder.execute(
                        select(key).where(key == doomed[0]).with_for_update()
                    ),
                    RACE_LIMIT,
                )
            except OperationalError as error:
                holder_error = label(error)
            await holder.rollback()
        result = await asyncio.wait_for(purge, RACE_LIMIT)
        print(
            f"real 1213 task={task}: purge_blocked={purge_blocked} purge_retries={retries} "
            f"holder_error={holder_error} runner_calls={len(calls)} processed={result.processed}"
        )
        assert result.error_code is None and result.processed == 2
        assert await keys_of(sessions, model, key) == kept
        # 실제 교착(1213)에서 InnoDB 가 가벼운 파기 쪽을 희생시켰고, 파기는 새 트랜잭션에서 다시 해 성공했다(H 는 오류 없음)
        assert purge_blocked
        assert retries == [1213] and holder_error is None
        assert (
            len(calls) == 2
        )  # 교착으로 되돌린 시도 + 다시 한 시도(대상이 batch 하나에 다 든다)

    mysql_run(scenario)

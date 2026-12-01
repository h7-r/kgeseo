"""격리 MySQL 에서 비밀번호 찾기 · 변경(계약 password_reset_v0.1, 11/25)을 실제 요청으로 본다.

의존성을 갈아 끼우지 않고 진짜 가입 · 로그인 쿠키로 부른다. 메일만 `mailer.outbox` 로 받아 본다.
- 찾기: 가입 여부를 드러내지 않음(없는 · 소셜 전용 · 탈퇴 계정도 같은 답, 소셜 전용은 로그인 안내 메일 · 나머지는 메일 없음) · 재발송 대기 · 시간당 한도 ·
  새 코드가 앞 코드를 무효로 · 틀린 코드 5번이면 맞는 코드도 거절 · 만료 · 증표 한 번만 · 규칙 위반이면 증표 유지 ·
  저장되면 모든 세션 끊김 · 로그인 잠금 해제 · 옛 비밀번호 거절 · 원문 코드 · 증표는 DB 에 없음
- 변경: 틀린 지금 비밀번호(실패 집계) · 같은 비밀번호 · 규칙 위반 · 소셜 전용 403 · 이 브라우저 세션은 남고 다른 세션만 끊김 ·
  진행 중이던 찾기 증표 무효
- 탈퇴하면 코드 행이 지워진다
- 변경 · 탈퇴 요청이 스냅숏을 잡은 뒤 커밋된 재설정을 본다 — 옛 비밀번호로 통과하지 않는다(미르 11/27 리뷰)
- 동시 요청(첫 확인 실패 여럿 · 확인 + 탈퇴 · 변경 + 탈퇴)이 500 을 내지 않는다 · 마이그레이션 되돌리기(세진 11/27)

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_ISOLATED=1` · `ADMIN_API_MYSQL_URL` · `ADMIN_API_MYSQL_DATADIR`).
"""

import asyncio
import os
import re
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import Response
from sqlalchemy import delete, func, select, text, update

from app.main import app
from app.models.account_data import LoginThrottle, UserSession
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.services import (
    account_withdrawal,
    local_auth,
    mailer,
    password_reset,
    user_session,
)
from app.services import data_retention as retention
from app.services.local_auth import utc_now
from app.services.request_rate_limit import (
    SlidingWindowLimiter,
    get_request_rate_limiter,
)
from app.services.user_session import current_user
from tests.test_admin_api_mysql import mysql_run
from tests.test_admin_is_test_mysql import _migration

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

ORIGIN = {"Origin": "http://localhost:5173"}
PASSWORD = "Zebra-Moon-2491"
NEW_PASSWORD = "Harbor-Lamp-7316"
REQUEST = "/api/v1/auth/password-reset/request"
VERIFY = "/api/v1/auth/password-reset/verify"
COMPLETE = "/api/v1/auth/password-reset/complete"
CHANGE = "/api/v1/me/password"


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers=ORIGIN,
    )


@pytest.fixture(autouse=True)
def real_auth_and_outbox(monkeypatch):
    # 다른 시험이 남긴 세션 바꿔치기가 있으면 진짜 쿠키 판정을 보지 못한다
    app.dependency_overrides.pop(current_user, None)
    limiter = SlidingWindowLimiter()
    app.dependency_overrides[get_request_rate_limiter] = lambda: limiter
    sent: list[mailer.Mail] = []
    monkeypatch.setattr(mailer, "outbox", sent.append)
    yield sent
    app.dependency_overrides.pop(get_request_rate_limiter, None)


async def register(http: httpx.AsyncClient, email: str, nickname: str) -> None:
    response = await http.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "nickname": nickname,
            "consent": {"terms": True, "privacy": True, "age": True},
        },
    )
    assert response.status_code == 201, response.text


async def login(email: str, password: str) -> httpx.Response:
    async with client() as http:
        return await http.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )


def code_in(mail: mailer.Mail) -> str:
    found = re.findall(r"\b\d{6}\b", mail.text)
    assert len(found) == 1, mail.text
    return found[0]


async def age_codes(sessions, user_id: str, by: timedelta) -> None:
    """재발송 대기를 지나게 한다(시각을 뒤로 민다)."""
    async with sessions() as db:
        await db.execute(
            text(
                "UPDATE password_reset_codes SET created_at = "
                "DATE_SUB(created_at, INTERVAL :sec SECOND) WHERE app_user_id = :user"
            ),
            {"sec": int(by.total_seconds()), "user": user_id},
        )
        await db.commit()


def test_password_reset_flow(real_auth_and_outbox):
    sent = real_auth_and_outbox

    async def scenario(sessions):
        email = f"{uuid4().hex[:10]}@example.com"
        async with client() as member, client() as other_device:
            await register(member, email, "찾기회원")
            assert (
                await other_device.post(
                    "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
                )
            ).status_code == 200
            async with sessions() as db:
                user = await db.scalar(select(AppUser).where(AppUser.email == email))

            # 가입 여부를 드러내지 않는다 — 같은 답, 메일은 가입된 이메일에만
            async with client() as anon:
                known = await anon.post(REQUEST, json={"email": email.upper()})
                unknown = await anon.post(REQUEST, json={"email": "nobody@example.com"})
            assert known.status_code == unknown.status_code == 200
            assert known.json() == unknown.json() == {"status": "accepted"}
            assert known.headers["cache-control"] == "no-store"
            assert [mail.to for mail in sent] == [email]
            first_code = code_in(sent[0])

            # 60초 안 재요청은 같은 답, 메일 없음
            async with client() as anon:
                again = await anon.post(REQUEST, json={"email": email})
            assert again.status_code == 200 and len(sent) == 1

            # 새 코드를 받으면 앞 코드는 못 쓴다
            await age_codes(sessions, user.id, timedelta(seconds=61))
            async with client() as anon:
                assert (
                    await anon.post(REQUEST, json={"email": email})
                ).status_code == 200
                assert len(sent) == 2
                second_code = code_in(sent[1])
                if first_code != second_code:
                    stale = await anon.post(
                        VERIFY, json={"email": email, "code": first_code}
                    )
                    assert stale.status_code == 401
                    assert stale.json()["detail"]["code"] == "invalid_reset_code"

                # 틀린 코드 5번 → 맞는 코드도 거절(새 코드를 받아야 한다). 없는 계정과 같은 답
                wrong = "000000" if second_code != "000000" else "111111"
                for _ in range(5 if first_code == second_code else 4):
                    response = await anon.post(
                        VERIFY, json={"email": email, "code": wrong}
                    )
                    assert response.status_code == 401
                burned = await anon.post(
                    VERIFY, json={"email": email, "code": second_code}
                )
                assert burned.status_code == 401
                nobody = await anon.post(
                    VERIFY, json={"email": "nobody@example.com", "code": second_code}
                )
                assert nobody.status_code == 401 and nobody.json() == burned.json()

            # 만료된 코드
            await age_codes(sessions, user.id, timedelta(seconds=61))
            async with client() as anon:
                await anon.post(REQUEST, json={"email": email})
            expired_code = code_in(sent[-1])
            async with sessions() as db:
                await db.execute(
                    update(PasswordResetCode)
                    .where(PasswordResetCode.app_user_id == user.id)
                    .values(expires_at=utc_now() - timedelta(seconds=1))
                )
                await db.commit()
            async with client() as anon:
                assert (
                    await anon.post(VERIFY, json={"email": email, "code": expired_code})
                ).status_code == 401

            # 로그인 실패로 잠긴 상태에서 찾기를 끝내면 잠금이 풀린다
            for _ in range(5):
                await login(email, "Wrong-Pass-1234")
            assert (await login(email, PASSWORD)).status_code == 429

            # 정상 흐름
            await age_codes(sessions, user.id, timedelta(seconds=61))
            async with client() as anon:
                await anon.post(REQUEST, json={"email": email})
                code = code_in(sent[-1])
                verified = await anon.post(VERIFY, json={"email": email, "code": code})
                assert verified.status_code == 200, verified.text
                token = verified.json()["reset_token"]
                # 같은 코드는 두 번 증표를 주지 않는다
                assert (
                    await anon.post(VERIFY, json={"email": email, "code": code})
                ).status_code == 401
                # 규칙 위반이면 422, 증표는 그대로 쓸 수 있다
                weak = await anon.post(
                    COMPLETE, json={"reset_token": token, "new_password": "short"}
                )
                assert (
                    weak.status_code == 422
                    and weak.json()["detail"]["code"] == "invalid_password"
                )
                done = await anon.post(
                    COMPLETE, json={"reset_token": token, "new_password": NEW_PASSWORD}
                )
                assert done.status_code == 204, done.text
                reused = await anon.post(
                    COMPLETE, json={"reset_token": token, "new_password": NEW_PASSWORD}
                )
                assert reused.status_code == 401
                assert reused.json()["detail"]["code"] == "invalid_reset_token"

            # 모든 기기에서 로그아웃 · 옛 비밀번호 거절 · 새 비밀번호 로그인(잠금도 풀림)
            assert (await member.get("/api/v1/me")).status_code == 401
            assert (await other_device.get("/api/v1/me")).status_code == 401
            assert (await login(email, PASSWORD)).status_code == 401
            assert (await login(email, NEW_PASSWORD)).status_code == 200

            # 원문 코드 · 증표는 DB 에 없다
            async with sessions() as db:
                rows = (await db.scalars(select(PasswordResetCode))).all()
                assert rows and all(len(row.code_hash) == 64 for row in rows)
                stored = " ".join(f"{row.code_hash} {row.token_hash}" for row in rows)
                assert token not in stored and code not in stored

    mysql_run(scenario)


def test_request_social_only_notice_withdrawn_and_hourly_limit(
    real_auth_and_outbox,
):
    sent = real_auth_and_outbox

    async def scenario(sessions):
        social_email = f"s{uuid4().hex[:9]}@example.com"
        social_id = str(uuid4())
        now = utc_now()
        async with sessions() as db:
            social = AppUser(
                id=social_id,
                email=social_email,
                nickname="소셜회원",
                role="user",
                created_at=now,
                updated_at=now,
            )
            db.add(social)
            await db.flush()
            db.add(
                AuthIdentity(
                    id=str(uuid4()),
                    app_user_id=social.id,
                    provider="google",
                    provider_subject="g-1",
                    password_hash=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await db.commit()

        member_email = f"m{uuid4().hex[:9]}@example.com"
        async with client() as member:
            await register(member, member_email, "한도회원")
        async with sessions() as db:
            member_id = await db.scalar(
                select(AppUser.id).where(AppUser.email == member_email)
            )

        async with client() as anon:
            # 소셜 전용 — 코드 대신 「Google 로 로그인」 안내 한 통, 같은 재발송 한도(60초)를 따른다(미르 11/26)
            for _ in range(2):
                assert (
                    await anon.post(REQUEST, json={"email": social_email})
                ).status_code == 200
            assert len(sent) == 1
            notice = sent.pop()
            assert notice.to == social_email
            assert "Google" in notice.text
            assert re.search(r"\b\d{6}\b", notice.text) is None
            async with sessions() as db:
                rows = (
                    await db.scalars(
                        select(PasswordResetCode).where(
                            PasswordResetCode.app_user_id == social_id
                        )
                    )
                ).all()
                # 기록 행은 만들자마자 만료 — 확인(②)에 쓸 수 없다
                assert len(rows) == 1 and rows[0].expires_at <= rows[0].created_at
            assert (
                await anon.post(VERIFY, json={"email": social_email, "code": "000000"})
            ).status_code == 401
            # 시간당 5통
            for _ in range(7):
                assert (
                    await anon.post(REQUEST, json={"email": member_email})
                ).status_code == 200
                await age_codes(sessions, member_id, timedelta(seconds=61))
        assert len(sent) == 5

        # 탈퇴하면 코드 행이 지워지고, 그 이메일로는 메일이 가지 않는다
        async with client() as member:
            assert (
                await member.post(
                    "/api/v1/auth/login",
                    json={"email": member_email, "password": PASSWORD},
                )
            ).status_code == 200
            assert (
                await member.post("/api/v1/me/withdrawal", json={"password": PASSWORD})
            ).status_code == 204
        async with sessions() as db:
            left = await db.scalar(
                select(func.count())
                .select_from(PasswordResetCode)
                .where(PasswordResetCode.app_user_id == member_id)
            )
            assert left == 0
        async with client() as anon:
            assert (
                await anon.post(REQUEST, json={"email": member_email})
            ).status_code == 200
        assert len(sent) == 5

    mysql_run(scenario)


def test_change_password_keeps_this_session_only(real_auth_and_outbox):
    sent = real_auth_and_outbox

    async def scenario(sessions):
        email = f"c{uuid4().hex[:9]}@example.com"
        async with client() as member, client() as other_device:
            await register(member, email, "변경회원")
            assert (
                await other_device.post(
                    "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
                )
            ).status_code == 200

            # 진행 중이던 찾기 증표는 변경 뒤 못 쓴다
            async with client() as anon:
                await anon.post(REQUEST, json={"email": email})
                token = (
                    await anon.post(
                        VERIFY, json={"email": email, "code": code_in(sent[-1])}
                    )
                ).json()["reset_token"]

            wrong = await member.post(
                CHANGE,
                json={
                    "current_password": "Wrong-Pass-1234",
                    "new_password": NEW_PASSWORD,
                },
            )
            assert (
                wrong.status_code == 401
                and wrong.json()["detail"]["code"] == "invalid_password"
            )
            async with sessions() as db:
                failures = await db.scalar(select(func.sum(LoginThrottle.failed_count)))
                assert failures and failures >= 1
            same = await member.post(
                CHANGE, json={"current_password": PASSWORD, "new_password": PASSWORD}
            )
            assert (
                same.status_code == 422
                and same.json()["detail"]["code"] == "same_password"
            )
            weak = await member.post(
                CHANGE, json={"current_password": PASSWORD, "new_password": "short"}
            )
            assert (
                weak.status_code == 422
                and weak.json()["detail"]["code"] == "invalid_password"
            )

            done = await member.post(
                CHANGE,
                json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            )
            assert done.status_code == 204, done.text
            assert (await member.get("/api/v1/me")).status_code == 200
            assert (await other_device.get("/api/v1/me")).status_code == 401
            assert (await login(email, PASSWORD)).status_code == 401
            assert (await login(email, NEW_PASSWORD)).status_code == 200
            async with client() as anon:
                stale = await anon.post(
                    COMPLETE,
                    json={"reset_token": token, "new_password": "Other-River-5821"},
                )
                assert stale.status_code == 401

        # 소셜 전용 회원은 비밀번호가 없다
        now = utc_now()
        async with sessions() as db:
            social = AppUser(
                id=str(uuid4()),
                email=f"g{uuid4().hex[:9]}@example.com",
                nickname="구글회원",
                role="user",
                created_at=now,
                updated_at=now,
            )
            db.add(social)
            await db.flush()
            db.add(
                AuthIdentity(
                    id=str(uuid4()),
                    app_user_id=social.id,
                    provider="google",
                    provider_subject="g-2",
                    password_hash=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.add(
                UserSession(
                    id=str(uuid4()),
                    app_user_id=social.id,
                    token_hash=user_session.hash_session_token("social-token"),
                    created_at=now,
                    expires_at=now + timedelta(days=1),
                )
            )
            await db.commit()
        async with client() as social_client:
            social_client.cookies.set(user_session.SESSION_COOKIE, "social-token")
            refused = await social_client.post(
                CHANGE,
                json={
                    "current_password": "Anything-1234",
                    "new_password": NEW_PASSWORD,
                },
            )
        assert (
            refused.status_code == 403
            and refused.json()["detail"]["code"] == "no_local_password"
        )

    mysql_run(scenario)


def test_hardening_concurrency_daily_caps_token_survival_and_login_race(
    real_auth_and_outbox,
):
    """11/25 검토 반영 — 동시 요청 · 하루 한도 · 남의 요청이 증표를 죽이지 못함 · 재설정과 겹친 로그인."""
    sent = real_auth_and_outbox

    async def scenario(sessions):
        email = f"h{uuid4().hex[:9]}@example.com"
        async with client() as member:
            await register(member, email, "경합회원")
        async with sessions() as db:
            user_id = await db.scalar(select(AppUser.id).where(AppUser.email == email))

        # 같은 이메일로 동시에 여러 번 — 한 통만 간다(잠금 읽기로 센다)
        async with client() as anon:
            answers = await asyncio.gather(
                *(anon.post(REQUEST, json={"email": email}) for _ in range(6))
            )
        assert {answer.status_code for answer in answers} == {200}
        assert len(sent) == 1

        # 증표를 받은 뒤 남이 새 코드를 요청해도 그 증표는 살아 있다
        async with client() as anon:
            token = (
                await anon.post(
                    VERIFY, json={"email": email, "code": code_in(sent[-1])}
                )
            ).json()["reset_token"]
        await age_codes(sessions, user_id, timedelta(seconds=61))
        async with client() as attacker:
            assert (
                await attacker.post(REQUEST, json={"email": email})
            ).status_code == 200
        assert len(sent) == 2

        # 재설정과 겹친 로그인: 옛 해시로 확인한 로그인은 새 비밀번호가 커밋된 뒤 세션을 받지 못한다
        async with sessions() as db:
            old_hash = await local_auth.local_password_hash(db, user_id)
        async with client() as anon:
            done = await anon.post(
                COMPLETE, json={"reset_token": token, "new_password": NEW_PASSWORD}
            )
        assert done.status_code == 204
        async with sessions() as db:
            before = await db.scalar(
                select(func.count())
                .select_from(UserSession)
                .where(UserSession.app_user_id == user_id)
            )
            with pytest.raises(user_session.PasswordChangedDuringLoginError):
                await user_session.start_session(
                    db, Response(), user_id, verified_password_hash=old_hash
                )
            after = await db.scalar(
                select(func.count())
                .select_from(UserSession)
                .where(UserSession.app_user_id == user_id)
            )
        assert before == after

        # 하루 10통 한도(시간당 5통을 넘기도록 한 시간씩 민다)
        for _ in range(12):
            await age_codes(sessions, user_id, timedelta(hours=1, seconds=1))
            async with client() as anon:
                await anon.post(REQUEST, json={"email": email})
        async with sessions() as db:
            recent = await db.scalar(
                select(func.count())
                .select_from(PasswordResetCode)
                .where(
                    PasswordResetCode.app_user_id == user_id,
                    PasswordResetCode.created_at > utc_now() - timedelta(days=1),
                )
            )
        assert recent <= 10

        # 코드 확인 실패는 가입 여부와 상관없이 이메일마다 세고, 하루 20번이면 맞는 코드도 거절한다
        nobody = "nobody-h@example.com"
        async with client() as anon:
            for _ in range(3):
                assert (
                    await anon.post(VERIFY, json={"email": nobody, "code": "123456"})
                ).status_code == 401
        async with sessions() as db:
            row = await db.get(
                PasswordResetVerifyThrottle, password_reset.verify_throttle_key(nobody)
            )
            assert row is not None and row.failed_count == 3

        await age_codes(sessions, user_id, timedelta(days=2))
        async with sessions() as db:
            await db.execute(
                delete(PasswordResetCode).where(
                    PasswordResetCode.app_user_id == user_id
                )
            )
            await db.commit()
        async with client() as anon:
            await anon.post(REQUEST, json={"email": email})
            good = code_in(sent[-1])
            wrong = "000000" if good != "000000" else "111111"
            answers = []
            for _ in range(20):
                answers.append(
                    await anon.post(VERIFY, json={"email": email, "code": wrong})
                )
                # 코드 하나는 5번이면 죽으므로 새 코드를 받아 이어 센다
                await age_codes(sessions, user_id, timedelta(hours=1, seconds=1))
                async with sessions() as db:
                    await db.execute(
                        delete(PasswordResetCode).where(
                            PasswordResetCode.app_user_id == user_id
                        )
                    )
                    await db.commit()
                await anon.post(REQUEST, json={"email": email})
            good = code_in(sent[-1])
            locked = await anon.post(VERIFY, json={"email": email, "code": good})
        # 19번까지는 「코드가 틀림」, 20번째(잠긴 순간)부터는 잠금 안내 — 다음에 할 일을 보인다(미르 11/27)
        assert [a.status_code for a in answers] == [401] * 19 + [429]
        for answer in (answers[-1], locked):
            assert answer.status_code == 429
            detail = answer.json()["detail"]
            assert detail["code"] == "reset_verify_locked"
            assert "내일 다시 시도" in detail["message"]
            assert "고객센터" in detail["message"]
            assert 0 < int(answer.headers["retry-after"]) <= 86400
            assert answer.headers["cache-control"] == "no-store"
        # 로그인 실패 표에는 섞이지 않는다 — 관리자 「로그인 잠김」은 로그인만 센다
        async with sessions() as db:
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(LoginThrottle)
                    .where(
                        LoginThrottle.key_hash
                        == password_reset.verify_throttle_key(email)
                    )
                )
            ) == 0

    mysql_run(scenario)


def test_change_and_withdrawal_see_a_reset_committed_after_their_snapshot(
    real_auth_and_outbox,
):
    """세션 A 가 일반 읽기로 회원 · 수단을 올린 뒤(= current_user) 세션 B 의 재설정이 커밋되면,
    A 의 변경 · 탈퇴는 옛 비밀번호로 통과하지 않는다(미르 11/27 리뷰 — 고치기 전엔 재설정한 비밀번호를 덮어쓰고 옛 비밀번호로 탈퇴됐다)."""
    sent = real_auth_and_outbox
    third_password = "Quiet-River-5820"

    async def reset(email: str, new_password: str) -> None:
        async with client() as anon:
            assert (await anon.post(REQUEST, json={"email": email})).status_code == 200
            token = (
                await anon.post(
                    VERIFY, json={"email": email, "code": code_in(sent[-1])}
                )
            ).json()["reset_token"]
            assert (
                await anon.post(
                    COMPLETE, json={"reset_token": token, "new_password": new_password}
                )
            ).status_code == 204

    async def snapshot_reader(sessions, email: str):
        """current_user 처럼 일반 SELECT 로 회원 · 수단을 올려 이 트랜잭션의 스냅숏을 잡는다."""
        a = sessions()
        user = await a.scalar(select(AppUser).where(AppUser.email == email))
        identity = await a.scalar(
            select(AuthIdentity).where(
                AuthIdentity.app_user_id == user.id,
                AuthIdentity.provider == "local",
            )
        )
        assert identity is not None and identity.password_hash
        return a, user

    async def scenario(sessions):
        email = f"r{uuid4().hex[:9]}@example.com"
        async with client() as member:
            await register(member, email, "겹침회원")

        # ① 변경: A 가 스냅숏을 잡음 → B 가 NEW_PASSWORD 로 재설정 커밋 → A 가 옛 비밀번호로 변경 시도
        a, user = await snapshot_reader(sessions, email)
        user_id = user.id  # 되돌리면 ORM 객체가 만료된다 — 닫은 뒤에도 쓰게 미리 꺼낸다
        try:
            await reset(email, NEW_PASSWORD)
            with pytest.raises(password_reset.InvalidCurrentPasswordError):
                await password_reset.change_password(
                    a, user, PASSWORD, third_password, keep_session_token_hash=None
                )
        finally:
            await a.close()
        assert (await login(email, NEW_PASSWORD)).status_code == 200
        assert (await login(email, third_password)).status_code == 401

        # ② 탈퇴: A 가 스냅숏을 잡음 → B 가 third_password 로 재설정 커밋 → A 가 옛 비밀번호(NEW_PASSWORD)로 탈퇴 시도
        await age_codes(sessions, user_id, timedelta(seconds=61))
        a, user = await snapshot_reader(sessions, email)
        try:
            await reset(email, third_password)
            with pytest.raises(account_withdrawal.WithdrawalRefused) as refused:
                await account_withdrawal.withdraw_member(a, user_id, NEW_PASSWORD)
            assert refused.value.code == "invalid_password"
        finally:
            await a.close()
        async with sessions() as db:
            assert (
                await db.scalar(select(AppUser.deleted_at).where(AppUser.id == user_id))
            ) is None
        assert (await login(email, third_password)).status_code == 200

    mysql_run(scenario)


def test_concurrent_requests_never_answer_500(real_auth_and_outbox):
    """세진 11/27 보강 시험 — 동시 요청에서 교착 · 낡은 행으로 500 이 나던 세 경우와 탈퇴 때 확인 실패 키 삭제.

    ① 같은 이메일의 첫 코드 확인 실패 4개 동시(없는 이메일 · 가입 회원 둘 다) ② 코드 확인과 탈퇴 동시 ③ 비밀번호 변경과 탈퇴 동시.
    """
    # 같은 IP 에서 많이 보내므로 IP 한도는 이 시험에서 끈다(요청마다 새 한도기)
    app.dependency_overrides[get_request_rate_limiter] = lambda: SlidingWindowLimiter()

    async def throttle_count(sessions, email: str) -> int | None:
        async with sessions() as db:
            return await db.scalar(
                select(PasswordResetVerifyThrottle.failed_count).where(
                    PasswordResetVerifyThrottle.key_hash
                    == password_reset.verify_throttle_key(email)
                )
            )

    async def scenario(sessions):
        # ① 첫 실패 동시 — 고치기 전엔 4개 동시 8회 중 7회 교착(1213 → 500)
        for round_index in range(6):
            stranger = f"n{round_index}{uuid4().hex[:8]}@example.com"
            member_email = f"c{round_index}{uuid4().hex[:8]}@example.com"
            async with client() as member:
                await register(member, member_email, f"동시{round_index}회원")
            async with client() as anon:
                assert (
                    await anon.post(REQUEST, json={"email": member_email})
                ).status_code == 200
                for email in (stranger, member_email):
                    answers = await asyncio.gather(
                        *(
                            anon.post(VERIFY, json={"email": email, "code": "000000"})
                            for _ in range(4)
                        )
                    )
                    assert [a.status_code for a in answers] == [401] * 4, [
                        a.text for a in answers
                    ]
                    assert await throttle_count(sessions, email) == 4

        # ② 코드 확인과 탈퇴 동시 · ③ 비밀번호 변경과 탈퇴 동시 — 탈퇴는 끝나고, 다른 쪽은 401 이지 500 이 아니다
        for round_index in range(4):
            email = f"w{round_index}{uuid4().hex[:8]}@example.com"
            async with client() as member:
                await register(member, email, f"탈퇴경합{round_index}")
                assert (
                    await member.post(
                        "/api/v1/auth/login",
                        json={"email": email, "password": PASSWORD},
                    )
                ).status_code == 200
                async with client() as anon:
                    assert (
                        await anon.post(REQUEST, json={"email": email})
                    ).status_code == 200
                    # 탈퇴 전의 확인 실패 하나 — 탈퇴하면 지워져야 한다
                    assert (
                        await anon.post(VERIFY, json={"email": email, "code": "000000"})
                    ).status_code == 401
                    assert await throttle_count(sessions, email) == 1
                    racer = (
                        anon.post(VERIFY, json={"email": email, "code": "000000"})
                        if round_index % 2 == 0
                        else member.post(
                            CHANGE,
                            json={
                                "current_password": PASSWORD,
                                "new_password": NEW_PASSWORD,
                            },
                        )
                    )
                    other, withdrawn = await asyncio.gather(
                        racer,
                        member.post(
                            "/api/v1/me/withdrawal", json={"password": PASSWORD}
                        ),
                    )
            assert other.status_code != 500, other.text
            assert withdrawn.status_code != 500, withdrawn.text
            if withdrawn.status_code != 204:
                # 변경이 먼저 끝나 옛 비밀번호가 틀린 경우만 — 그래도 500 은 아니다
                assert round_index % 2 == 1 and other.status_code == 204, withdrawn.text
                continue
            left = await throttle_count(sessions, email)
            if round_index % 2 == 1:
                # 탈퇴하면 확인 실패 키도 지워진다(코드 행과 함께)
                assert left is None
            else:
                # 겹친 확인이 탈퇴 뒤에 처리되면 그 이메일은 「없는 이메일」이라 실패가 새로 한 줄 남는다(설계대로, 하루 뒤 파기).
                # 탈퇴 전의 실패(1)에 더해지지는 않는다 — 2 가 나오면 지우지 못한 것이다
                assert left in (None, 1)

    mysql_run(scenario)


def test_migration_downgrade_then_upgrade():
    """되돌리기가 MySQL 에서 멈추지 않는다 — 색인을 먼저 지우면 FK 가 쓰는 색인이라 1553 이었다(세진 11/27)."""

    async def scenario(sessions):
        async with sessions() as db:
            connection = await db.connection()
            await connection.run_sync(_migration, "b7e4c2a9d1f3", "downgrade")
            tables = (await connection.execute(text("SHOW TABLES"))).scalars().all()
            assert "password_reset_codes" not in tables
            assert "password_reset_verify_throttles" not in tables
            await connection.run_sync(_migration, "b7e4c2a9d1f3", "upgrade")
            tables = (await connection.execute(text("SHOW TABLES"))).scalars().all()
            assert "password_reset_codes" in tables
            assert "password_reset_verify_throttles" in tables

    mysql_run(scenario)


# ---------------------------------------------------------------- 확인 실패 행이 확인 도중 사라질 때(정기 파기 · 탈퇴, STEP 18)
#
# ② 는 확인 실패 행을 UPSERT 로 먼저 확보해 커밋한 뒤 회원 행 → 그 행을 잠근다(PM · 해랑 11/30 — 예전엔 INSERT IGNORE). UPSERT 는 창이
# 끝난 행을 새 창으로 되돌리므로 그 뒤 실제 정기 파기 조건으로는 지워지지 않는다. 그 사이 탈퇴처럼 조건 없이 지우면 잠금 읽기가 빈손이 된다.
# 회원 조회를 감싸 「초기 UPSERT 커밋 직후」에 삭제를 끼워 넣어 그 순간을 만든다. 시험 전용 강제 삭제(force_delete_verify_row)는 정기 파기가 아니다.
# 수정 뒤에는 다시 확보하는 흐름이 생기므로, 두 요청을 맞추는 장치는 상대가 오지 않으면 SOFT_WAIT 뒤 혼자 지나간다(멈추지 않는다).

RACE_CODE = "246810"
RACE_LIMIT = 30.0  # 초 — 동시성 시험 하나의 전체 제한 시간
SOFT_WAIT = 2.0  # 초


class SoftBarrier:
    """n 개가 모두 오면 함께 지나간다. 다 오지 않으면 SOFT_WAIT 뒤 혼자 지나간다 — 만났는지는 met 에 남긴다."""

    def __init__(self, n: int) -> None:
        self.n, self.arrived, self.met = n, 0, False
        self.event = asyncio.Event()

    async def wait(self) -> None:
        self.arrived += 1
        if self.arrived >= self.n:
            self.met = True
            self.event.set()
        try:
            await asyncio.wait_for(self.event.wait(), SOFT_WAIT)
        except TimeoutError:
            pass


async def seed_verify_member(
    sessions, email: str, *, password_hash: str
) -> tuple[str, str]:
    """비밀번호 회원 하나와 살아 있는 코드(RACE_CODE) 하나. (회원 id, 코드 행 id)."""
    now = utc_now()
    user_id, row_id = str(uuid4()), str(uuid4())
    async with sessions() as db, db.begin():
        db.add(
            AppUser(
                id=user_id,
                email=email,
                nickname=f"경합{uuid4().hex[:6]}",
                role="user",
                is_test=False,
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
        db.add(
            AuthIdentity(
                id=str(uuid4()),
                app_user_id=user_id,
                provider="local",
                provider_subject=email,
                password_hash=password_hash,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            PasswordResetCode(
                id=row_id,
                app_user_id=user_id,
                code_hash=password_reset._code_hash(row_id, RACE_CODE),
                failed_attempts=0,
                created_at=now,
                expires_at=now + password_reset.CODE_LIFETIME,
            )
        )
    return user_id, row_id


async def seed_expired_verify_row(sessions, email: str, failed: int = 3) -> None:
    """창이 끝난(2일 전) 확인 실패 행 — 정기 파기 대상."""
    async with sessions() as db, db.begin():
        db.add(
            PasswordResetVerifyThrottle(
                key_hash=password_reset.verify_throttle_key(email),
                failed_count=failed,
                window_started_at=utc_now() - timedelta(days=2),
                locked_until=None,
            )
        )


async def verify_row(sessions, email: str):
    async with sessions() as db:
        return (
            await db.execute(
                select(
                    PasswordResetVerifyThrottle.failed_count,
                    PasswordResetVerifyThrottle.window_started_at,
                ).where(
                    PasswordResetVerifyThrottle.key_hash
                    == password_reset.verify_throttle_key(email)
                )
            )
        ).one_or_none()


async def code_state(sessions, row_id: str):
    async with sessions() as db:
        return (
            await db.execute(
                select(
                    PasswordResetCode.failed_attempts,
                    PasswordResetCode.token_hash.is_not(None),
                ).where(PasswordResetCode.id == row_id)
            )
        ).one_or_none()


async def purge_verify_row(sessions, email: str, *, force: bool = False) -> int:
    """정기 파기와 같은 조건(키 하나로 좁혀)으로 지운다. force 면 조건 없이(탈퇴처럼) 지운다 — 시험 전용."""
    key = PasswordResetVerifyThrottle.key_hash == password_reset.verify_throttle_key(
        email
    )
    condition = (
        key
        if force
        else (key & retention.password_reset_verify_throttle_purge_condition(utc_now()))
    )
    async with sessions() as db, db.begin():
        return (
            await db.execute(delete(PasswordResetVerifyThrottle).where(condition))
        ).rowcount


async def force_delete_verify_row(sessions, email: str) -> int:
    """시험 전용 강제 DELETE(정기 파기 아님 — 탈퇴처럼 조건 없이). 그 이메일의 해시 키 한 행에만. 지운 행 수."""
    return await purge_verify_row(sessions, email, force=True)


async def real_purge_then_force_delete(sessions, email: str) -> int:
    """초기 UPSERT 커밋 직후: 실제 파기 조건으로는 0 건임을 확인한 뒤(새 창) 강제 DELETE 로 행을 없앤다."""
    assert (
        await purge_verify_row(sessions, email) == 0
    )  # 실제 정기 파기 조건 — UPSERT 가 새 창으로 되돌렸다
    return await force_delete_verify_row(sessions, email)


def hook_member_lookup(monkeypatch, action):
    """② 의 회원 조회(초기 UPSERT 커밋 직후) 앞에 action(요청별 호출 차례)을 끼운다. 요청별 호출 수를 돌려준다."""
    original = password_reset._member_with_local_password
    calls: dict[object, int] = {}

    async def wrapped(db, email):
        task = asyncio.current_task()
        calls[task] = calls.get(task, 0) + 1
        await action(calls[task])
        return await original(db, email)

    monkeypatch.setattr(password_reset, "_member_with_local_password", wrapped)
    return calls


async def verify_outcome(sessions, email: str, code: str):
    """토큰 원문 · 오류 객체 중 하나(삼키지 않고 돌려준다 — 500 이 될 오류도 결과로 본다)."""
    async with sessions() as db:
        try:
            return await password_reset.verify_reset_code(db, email, code)
        except Exception as error:  # noqa: BLE001 — 시험이 종류를 본다
            return error


def is_invalid(outcome) -> bool:
    return isinstance(outcome, password_reset.InvalidResetCodeError)


def test_verify_row_purged_before_the_request_starts_fresh(monkeypatch):
    """파기 선행: 창이 끝난 행을 정기 파기가 먼저 지우면 ② 는 새 행(실패 1)으로 센다."""

    async def scenario(sessions):
        email = f"pf{uuid4().hex[:8]}@example.com"
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")
        await seed_expired_verify_row(sessions, email)
        purged = await retention.run_task(
            sessions, retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE, utc_now()
        )
        assert (purged.processed, purged.error_code) == (1, None)
        assert is_invalid(await verify_outcome(sessions, email, "000000"))
        failed, started = await verify_row(sessions, email)
        assert failed == 1 and started > utc_now() - timedelta(minutes=1)
        assert await code_state(sessions, row_id) == (1, False)

    mysql_run(scenario)


def test_upsert_refreshes_the_window_so_purge_completes_without_waiting(monkeypatch):
    """UPSERT 선행(예전 「파기가 확인 요청의 행 잠금을 기다린다」의 바뀐 모습): 창이 끝난 행(실패 7)을 ② 의 초기 UPSERT 가 새 창으로
    되돌리고 커밋한다. ② 가 그 행을 FOR UPDATE 로 쥔 채 실패를 세는 동안 실제 정기 파기를 돌리면 — 새 창은 후보가 아니어서 그 행 잠금을
    기다리지 않고 끝난다(processed=0 · error 없음). ② 는 갱신된 창에서 실패 정확히 1, 창은 UPSERT 가 연 그대로.
    파기가 후보를 먼저 고른 뒤 UPSERT 가 갱신하는 순서(DELETE 조건 재확인 · 잠금 대기)는
    test_password_reset_verify_upsert_mysql 의 test_purge_picks_the_row_then_the_upsert_refreshes_it ·
    test_purge_picked_before_upsert_waits_for_the_verify_lock_then_skips 가 본다."""
    original = password_reset._fail_verify
    seen = {}

    async def scenario(sessions):
        email = f"vf{uuid4().hex[:8]}@example.com"
        await seed_verify_member(sessions, email, password_hash="(test)")
        await seed_expired_verify_row(sessions, email, failed=7)

        async def fail_while_purge_runs(throttle, db, email_arg, now):
            seen["now"] = now
            # 이 요청은 확인 실패 행을 FOR UPDATE 로 쥐고 있다 — 파기가 그 잠금을 기다린다면 여기서 제한 시간에 걸린다
            seen["purge"] = await asyncio.wait_for(
                retention.run_task(
                    sessions,
                    retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE,
                    utc_now(),
                ),
                RACE_LIMIT,
            )
            seen["row_during"] = await verify_row(sessions, email)
            await original(throttle, db, email_arg, now)

        monkeypatch.setattr(password_reset, "_fail_verify", fail_while_purge_runs)
        outcome = await asyncio.wait_for(
            verify_outcome(sessions, email, "000000"), RACE_LIMIT
        )
        assert is_invalid(outcome)
        purged = seen["purge"]
        assert (purged.processed, purged.error_code) == (0, None)
        # 파기가 도는 동안(② 커밋 전) 이미 UPSERT 가 되돌린 새 창이었다
        assert seen["row_during"] == (0, seen["now"])
        failed, started = await verify_row(sessions, email)
        assert (
            failed == 1 and started == seen["now"]
        )  # 갱신된 창 그대로 · 실패 정확히 1

    mysql_run(scenario)


@pytest.mark.parametrize("member", [True, False], ids=["member", "stranger"])
@pytest.mark.parametrize("correct", [True, False], ids=["right_code", "wrong_code"])
def test_verify_row_force_deleted_after_the_initial_upsert(
    monkeypatch, member, correct
):
    """초기 UPSERT 커밋 뒤 · 잠금 읽기 전에 시험 전용 강제 DELETE 가 행을 지운다(요청 하나 · 정기 파기 아님).
    UPSERT 뒤 행은 새 창이라 실제 파기 조건으로는 지워지지 않음을 먼저 확인한다. 행 유실 → 재확보 경로의 목적은 그대로."""
    clock_calls = []
    real_clock = password_reset.utc_now

    def counting_clock():
        clock_calls.append(1)
        return real_clock()

    async def scenario(sessions):
        email = f"di{uuid4().hex[:8]}@example.com"
        row_id = None
        if member:
            _, row_id = await seed_verify_member(
                sessions, email, password_hash="(test)"
            )
        await seed_expired_verify_row(sessions, email)
        deleted = []

        async def force_delete_first_time(call):
            if call == 1:
                deleted.append(await real_purge_then_force_delete(sessions, email))

        calls = hook_member_lookup(monkeypatch, force_delete_first_time)
        monkeypatch.setattr(password_reset, "utc_now", counting_clock)
        outcome = await asyncio.wait_for(
            verify_outcome(sessions, email, RACE_CODE if correct else "000000"),
            RACE_LIMIT,
        )
        assert deleted == [1]
        row = await verify_row(sessions, email)
        if member and correct:
            assert isinstance(outcome, str), outcome  # 증표 하나
            assert await code_state(sessions, row_id) == (0, True)
        else:
            assert is_invalid(outcome), outcome
            assert row is not None and row[0] == 1  # 실패는 정확히 한 번
            if member:
                assert await code_state(sessions, row_id) == (1, False)
        # 행을 다시 확보했다(초기 단계만 한 번 더) · 기준 시각은 함수 시작 때 하나 그대로
        assert list(calls.values()) == [2]
        assert len(clock_calls) == 1
        if member and correct:
            # 다시 만든 초기 행(count 0)이 남는다
            assert row is not None and row[0] == 0

    mysql_run(scenario)


@pytest.mark.parametrize("member", [True, False], ids=["member", "stranger"])
def test_same_email_verifies_after_the_row_force_deleted_never_500(monkeypatch, member):
    """같은 이메일의 틀린 코드 둘이 동시에: 둘 다 초기 UPSERT 를 커밋한 뒤 시험 전용 강제 DELETE 로 행이 사라지고(정기 파기 아님 —
    실제 파기 조건으로는 0 건임을 먼저 확인), 둘 다 잠금 읽기를 지난 뒤 실패를 센다.

    재확보를 고치기 전에는 없는 키를 잠근 두 트랜잭션이 각자 INSERT 해 교착(1213) · 중복 키가 났다(가입되지 않은 이메일 — 회원 행 잠금이
    없어 둘이 나란히 간다). 지금은 둘 다 401 이고 실패는 정확히 2."""
    original_fail = password_reset._fail_verify
    met = {"lookup": [], "fail": []}

    async def scenario(sessions):
        for round_index in range(3):
            email = f"sv{round_index}{uuid4().hex[:8]}@example.com"
            row_id = None
            if member:
                _, row_id = await seed_verify_member(
                    sessions, email, password_hash="(test)"
                )
            await seed_expired_verify_row(sessions, email)
            lookup_gate, fail_gate = SoftBarrier(2), SoftBarrier(2)
            delete_lock, deleted = asyncio.Lock(), []

            async def force_delete_once_both_upserted(call):
                if call != 1:
                    return
                await lookup_gate.wait()  # 둘 다 초기 UPSERT 커밋을 마쳤다
                async with delete_lock:
                    if not deleted:
                        deleted.append(
                            await real_purge_then_force_delete(sessions, email)
                        )

            async def fail_together(throttle, db, email_arg, now):
                # 둘 다 잠금 읽기를 지났다(고친 뒤엔 행 잠금 때문에 혼자 온다)
                await fail_gate.wait()
                await original_fail(throttle, db, email_arg, now)

            hook_member_lookup(monkeypatch, force_delete_once_both_upserted)
            monkeypatch.setattr(password_reset, "_fail_verify", fail_together)
            outcomes = await asyncio.wait_for(
                asyncio.gather(
                    verify_outcome(sessions, email, "000000"),
                    verify_outcome(sessions, email, "000000"),
                ),
                RACE_LIMIT,
            )
            met["lookup"].append(lookup_gate.met)
            met["fail"].append(fail_gate.met)
            assert deleted == [1]  # 강제 DELETE 한 번(실제 파기는 0 건이었다)
            assert all(is_invalid(o) for o in outcomes), [
                f"{type(o).__name__}:{getattr(getattr(o, 'orig', None), 'args', ('',))[0]}"
                for o in outcomes
            ]
            assert (await verify_row(sessions, email))[0] == 2  # 둘 다 한 번씩만
            if member:
                assert await code_state(sessions, row_id) == (2, False)
        assert all(met["lookup"])  # 경합 시점을 실제로 만들었다

    mysql_run(scenario)


@pytest.mark.parametrize("correct", [True, False], ids=["right_code", "wrong_code"])
def test_withdrawal_removes_the_row_during_verify(monkeypatch, correct):
    """초기 UPSERT 커밋 뒤 탈퇴가 끝나면(확인 실패 행 · 코드 행 삭제) ② 는 「없는 이메일」로 답하고 새 행에 실패 1."""

    async def scenario(sessions):
        email = f"wd{uuid4().hex[:8]}@example.com"
        user_id, _ = await seed_verify_member(
            sessions, email, password_hash=local_auth.hash_password(PASSWORD)
        )
        async with sessions() as db, db.begin():  # 탈퇴 전의 실패 하나(지워져야 한다)
            db.add(
                PasswordResetVerifyThrottle(
                    key_hash=password_reset.verify_throttle_key(email),
                    failed_count=1,
                    window_started_at=utc_now(),
                )
            )

        async def withdraw_first_time(call):
            if call == 1:
                async with sessions() as other:
                    await account_withdrawal.withdraw_member(other, user_id, PASSWORD)

        hook_member_lookup(monkeypatch, withdraw_first_time)
        outcome = await asyncio.wait_for(
            verify_outcome(sessions, email, RACE_CODE if correct else "000000"),
            RACE_LIMIT,
        )
        assert is_invalid(outcome), outcome  # 맞는 코드였어도 증표는 없다
        # 탈퇴 전 실패(1)에 더해지지 않았다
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

    mysql_run(scenario)


@pytest.mark.parametrize("deletions", [2, 3])
def test_verify_row_keeps_vanishing(monkeypatch, deletions):
    """시험 전용: 초기 확보 때마다 행을 지운다. 두 번 지우면 세 번째에 확보하고(두 번째 성공을 가정하지 않는다),
    세 번 다 지우면 한도 초과 — 되돌린 뒤 처리하지 않은 내부 오류로 끝나고(API 는 기존 500 경로) 실패 · 증표는 쓰지 않는다.
    초기 UPSERT 는 따로 커밋되므로 한도 초과 때도 DB 에 쓰기는 있었다 — 남은 행이 없음을 따로 본다."""

    async def scenario(sessions):
        email = f"kv{deletions}{uuid4().hex[:8]}@example.com"
        _, row_id = await seed_verify_member(sessions, email, password_hash="(test)")

        async def delete_each_time(call):
            if call <= deletions:
                assert await purge_verify_row(sessions, email, force=True) == 1

        calls = hook_member_lookup(monkeypatch, delete_each_time)
        outcome = await asyncio.wait_for(
            verify_outcome(sessions, email, RACE_CODE), RACE_LIMIT
        )
        if deletions < password_reset.VERIFY_ROW_ATTEMPTS:
            assert isinstance(outcome, str)
            assert list(calls.values()) == [deletions + 1]
            assert (await verify_row(sessions, email))[0] == 0
            assert await code_state(sessions, row_id) == (0, True)
            return
        assert isinstance(outcome, password_reset.ResetVerifyRowUnavailableError)
        assert list(calls.values()) == [password_reset.VERIFY_ROW_ATTEMPTS]
        # 마지막 초기 행도 지워져 남은 것이 없다
        assert await verify_row(sessions, email) is None
        assert await code_state(sessions, row_id) == (0, False)  # 실패 · 증표 없음

        # API 로는 처리하지 않은 오류 — 기존 내부 오류 경로(500). 새 요청(새 task)이라 끼운 삭제가 처음부터 다시 돈다
        calls.clear()
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=ORIGIN
        ) as http:
            answer = await http.post(VERIFY, json={"email": email, "code": RACE_CODE})
        assert answer.status_code == 500
        assert RACE_CODE not in answer.text and email not in answer.text

    mysql_run(scenario)

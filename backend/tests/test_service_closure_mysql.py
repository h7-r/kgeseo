"""격리 MySQL 에서 시험운영 종료 일괄 파기(STEP 23B-4 · B-V01~B-V05)를 본다.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*` — 격리 인스턴스 · 허용 스키마 · 빈 스키마 확인 뒤 전체
migration 체인 적용, 끝나면 표 삭제). 데이터는 모두 가상 값이다.

[통제된 시계] 시스템 시계는 바꾸지 않는다. DB 쪽은 이 시험 엔진이 연결을 꺼낼 때마다 그 세션에만 `SET SESSION timestamp` 를
걸어 `UTC_TIMESTAMP()` 를 정한다(CLI 의 DB 이름 · 시계 확인과 배치마다의 DB 시계 재확인이 모두 이 값을 본다). 앱 쪽은
`retention.current_time` 을 바꾼다. 같은 훅으로 `innodb_lock_wait_timeout` 도 세션별로 줄인다(실제 1205 재현용).
[결정적 진행] 동시성 시험은 시간 가정 대신 runner · 잠금 함수에 끼운 관문(asyncio.Event)과 주입 실패로 순서를 정한다.
"""

import asyncio
import math
import os
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.account_data import (
    AdminAuditLog,
    GamePlaySave,
    ItemCatalog,
    LoginThrottle,
    UserCharacter,
    UserItem,
    UserSession,
)
from app.models.admin_setting import AdminSetting
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.beta_event import BetaEvent
from app.models.content_review import ContentReview
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.inquiry import Inquiry, InquiryReply
from app.models.interaction_event import InteractionEvent
from app.models.notice import Notice
from app.models.npc_approval_review import NpcApprovalReview, NpcApprovalTarget
from app.models.npc_publication import (
    NpcContentVersion,
    NpcPublicationEvent,
    NpcPublicationState,
)
from app.models.npc_turn_idempotency import NpcTurnRequest, NpcTurnResponseBody
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.models.play_session import PlaySession
from app.models.social_onboarding_pending import SocialOnboardingPending
from app.services import data_retention as retention
from app.services import service_closure as closure
from scripts import backfill_last_played_at as backfill_cli
from scripts import purge_retention_data as retention_cli
from scripts import purge_service_closure as cli
from tests.test_npc_turn_idempotency_mysql import (
    drop_remaining_tables,
    script,
    upgrade_chain,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

CUT = closure.CLOSURE_AT
AFTER = CUT + timedelta(minutes=10)
BEFORE = CUT - timedelta(minutes=10)
T = CUT - timedelta(days=20)  # 시드 시각
EPOCH = datetime(1970, 1, 1)
DIAGNOSTIC_SQL = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "service_closure_free_text_diagnostic_v0.1.sql"
)
MEMBER_STEPS = [s.name for s in closure.STEPS[closure.PHASE_MEMBERS]]
ADMIN_STEPS = [s.name for s in closure.STEPS[closure.PHASE_ADMINS]]
TARGET_TABLES = sorted(
    {t for p in closure.PHASES for s in closure.STEPS[p] for t in s.tables}
)


class Clock:
    """통제된 시계. app: CLI 의 앱 시계, db: 시험 엔진 세션의 UTC_TIMESTAMP(None 이면 실제), lock_wait: 잠금 대기(초)."""

    def __init__(self, app=AFTER, db=AFTER, lock_wait=50):
        self.app, self.db, self.lock_wait = app, db, lock_wait

    def set(self, moment):
        self.app = self.db = moment


def closure_run(scenario, clock: Clock) -> None:
    async def execute():
        url = make_url(os.environ["ADMIN_API_MYSQL_URL"])
        assert url.drivername == "mysql+aiomysql"
        assert url.host in {"127.0.0.1", "localhost"}
        assert url.port is not None and url.port != 3306
        assert url.database and url.database.startswith("test_admin_api_")
        expected = Path(os.environ["ADMIN_API_MYSQL_DATADIR"]).resolve()
        engine = create_async_engine(url, hide_parameters=True)

        @event.listens_for(engine.sync_engine, "checkout")
        def controlled_session(dbapi_connection, record, proxy):
            cursor = dbapi_connection.cursor()
            if clock.db is None:
                cursor.execute("SET SESSION timestamp = DEFAULT")
            else:
                seconds = (clock.db - EPOCH).total_seconds()
                cursor.execute(f"SET SESSION timestamp = {seconds:.6f}")
            cursor.execute(
                f"SET SESSION innodb_lock_wait_timeout = {int(clock.lock_wait)}"
            )
            cursor.close()

        initialized = False
        try:
            async with engine.begin() as connection:
                database, datadir = (
                    await connection.execute(text("SELECT DATABASE(), @@datadir"))
                ).one()
                assert database == url.database
                assert Path(datadir).resolve() == expected
                assert not (await connection.execute(text("SHOW TABLES"))).all(), (
                    "test schema must be empty"
                )
                await connection.run_sync(upgrade_chain)
                initialized = True
                # upgrade_chain 은 revision 을 직접 적용해 alembic_version 을 만들지 않는다 — 운영처럼 head 로 기록해 둔다
                await connection.execute(
                    text(
                        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
                        "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
                    )
                )
                await connection.execute(
                    text("INSERT INTO alembic_version VALUES (:v)"),
                    {"v": script().get_current_head()},
                )
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            await scenario(sessions, engine)
        finally:
            if initialized:
                clock.db = None
                async with engine.begin() as connection:
                    await connection.run_sync(drop_remaining_tables)
            await engine.dispose()

    asyncio.run(execute())


class _KeepEngine:
    async def dispose(self):
        pass  # 시험 엔진은 하네스가 닫는다


@pytest.fixture
def on_test_db(monkeypatch):
    """세 CLI(종료 파기 · 정기 파기 · backfill)가 시험 엔진 · 시험 스키마 · 통제된 앱 시계를 쓰게 한다."""
    import app.db.session as session_module

    def install(sessions, clock: Clock) -> str:
        monkeypatch.setattr(session_module, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(session_module, "engine", _KeepEngine())
        monkeypatch.setattr(
            settings, "db_name", make_url(os.environ["ADMIN_API_MYSQL_URL"]).database
        )
        monkeypatch.setattr(retention, "current_time", lambda: clock.app)
        return settings.db_name

    return install


def lock_name(db: str) -> str:
    return retention_cli.LOCK_PREFIX + db[: 64 - len(retention_cli.LOCK_PREFIX)]


def execute_argv(db, phase="members", batch=None, confirmation=None):
    argv = ["--phase", phase, "--execute", "--confirm", db]
    argv += ["--confirm-phase", confirmation or closure.PHASE_CONFIRMATIONS[phase]]
    return argv + (["--batch-size", str(batch)] if batch else [])


async def run_cli(argv, capsys):
    code = await cli._run(cli.parse_args(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def step_lines(out: str) -> dict[str, dict[str, str]]:
    found = {}
    for line in out.splitlines():
        if line.startswith("  step="):
            tokens = dict(token.split("=", 1) for token in line.split())
            found[tokens.pop("step")] = tokens
    return found


def remaining_lines(out: str) -> dict[str, int]:
    counts = {}
    for line in out.splitlines():
        if line.startswith("[REMAINING]"):
            for token in line.split()[1:]:
                key, value = token.split("=", 1)
                if key != "step":
                    counts[key] = counts.get(key, 0) + int(value)
    return counts


def ints(tokens: dict[str, str]) -> dict[str, int]:
    return {k: int(v) for k, v in tokens.items() if k in TARGET_TABLES}


# ---------------------------------------------------------------- 상태 읽기


async def table_rows(sessions, table: str) -> list[dict]:
    async with sessions() as db:
        result = await db.execute(text(f"SELECT * FROM `{table}`"))
        columns = list(result.keys())
        rows = [dict(zip(columns, row)) for row in result.all()]
    return sorted(rows, key=repr)


async def full_state(sessions) -> dict[str, list[dict]]:
    return {table: await table_rows(sessions, table) for table in closure.ALL_TABLES}


async def counts(sessions) -> dict[str, int]:
    async with sessions() as db:
        return {
            t: await db.scalar(text(f"SELECT COUNT(*) FROM `{t}`"))
            for t in closure.ALL_TABLES
        }


async def scalar(sessions, sql: str, **params):
    async with sessions() as db:
        return await db.scalar(text(sql), params)


async def lock_holder(engine, name: str):
    async with engine.connect() as connection:
        return (
            await connection.execute(text("SELECT IS_USED_LOCK(:n)"), {"n": name})
        ).scalar()


async def kill_lock_owner(engine, name: str) -> None:
    """실행 잠금을 쥔 연결을 끊는다(같은 계정의 자기 연결 — 격리 인스턴스에서만)."""
    owner = await lock_holder(engine, name)
    assert owner is not None
    async with engine.connect() as connection:
        await connection.execute(text(f"KILL {int(owner)}"))


def expect_preserved(before, after, nulled: dict[str, tuple[str, str, set]]):
    """보존 10표는 행 내용까지 같아야 한다. 허용하는 차이는 nulled 의 (키 열, SET NULL 열, 키 집합) 뿐 — 그 열이 NULL 이 된다."""
    for table in closure.PRESERVED_TABLES:
        expected = before[table]
        if table in nulled:
            key, column, keys = nulled[table]
            expected = sorted(
                (
                    {**row, column: None} if row[key] in keys else row
                    for row in expected
                ),
                key=repr,
            )
        assert after[table] == expected, table


async def expect_triggers_hold(sessions) -> None:
    for statement in (
        "DELETE FROM npc_approval_reviews",
        "UPDATE npc_approval_reviews SET reviewer = 'x'",
    ):
        async with sessions() as db:
            with pytest.raises(DBAPIError) as raised:
                await db.execute(text(statement))
            assert raised.value.orig.args[0] == 1644  # SIGNAL 45000(추가 전용)
            await db.rollback()


def injected(code: int) -> OperationalError:
    return OperationalError("(statement hidden)", {}, Exception(code, "(injected)"))


# ---------------------------------------------------------------- 시드(31표 전부, 가상 값)


def uid() -> str:
    return str(uuid4())


def h64() -> str:
    return uuid4().hex + uuid4().hex


class Seeded:
    """시드 행 id 와 기대 건수. 사용자: m1(게스트 승계) · m2(전체 데이터) · w(탈퇴 익명화) · t(테스트) · a1 · a2(관리자)."""


async def seed(sessions) -> Seeded:
    s = Seeded()
    s.ids = {}
    later = T + timedelta(days=14)

    def user(key, role="user", **extra):
        row = AppUser(
            id=uid(),
            email=extra.pop(
                "email", f"closure-{key}-{uuid4().hex[:6]}@example.invalid"
            ),
            nickname=extra.pop("nickname", f"닉{key}{uuid4().hex[:4]}"),
            role=role,
            created_at=T,
            updated_at=T,
            **extra,
        )
        s.ids[key] = row.id
        return row

    users = [
        user("m1", nickname="달빛고양이", email="moon.cat@example.invalid"),
        user("m2", nickname="하늘"),
        user("w", deleted_at=T),
        user("t", is_test=True),
        user(
            "a1", role="admin", nickname="운영자하나", email="ops.one@example.invalid"
        ),
        user("a2", role="admin"),
    ]
    anon = {k: uid() for k in ("g", "t", "m", "l", "x")}
    items = [
        ItemCatalog(
            id=f"closure-item-{n}",
            kind="cosmetic",
            name=f"(가상) 아이템 {n}",
            metadata_json={"n": n},
            created_at=T,
        )
        for n in (1, 2)
    ]
    review1, approval1 = uid(), uid()
    g0 = [
        *users,
        *items,
        *[
            AnonymousSession(id=a, created_at=T, expires_at=later)
            for a in anon.values()
        ],
        LoginThrottle(key_hash=h64(), failed_count=1, window_started_at=T),
        LoginThrottle(key_hash=h64(), failed_count=2, window_started_at=T),
        PasswordResetVerifyThrottle(
            key_hash=h64(), failed_count=1, window_started_at=T
        ),
        PasswordResetVerifyThrottle(
            key_hash=h64(), failed_count=1, window_started_at=T
        ),
        SocialOnboardingPending(
            id=uid(),
            token_hash=h64(),
            provider="google",
            provider_subject=uid(),
            email="onboard@example.invalid",
            created_at=T,
            expires_at=T + timedelta(hours=1),
        ),
        *[
            BetaEvent(
                event_id=uid(),
                received_at=T,
                event_type="stage_enter",
                data={"k": n},
                app_user_id=owner,
            )
            for n, owner in enumerate((s.ids["m1"], None, s.ids["a1"]))
        ],
        *[
            AdminAuditLog(
                admin_user_id=s.ids["a1"],
                action="read_user",
                target_user_id=s.ids["m1"],
                created_at=T,
                client_ip="198.51.100.9",
                user_agent="(가상) UA",
                target_type="user",
                target_id=s.ids["m1"],
            )
            for _ in range(3)
        ],
        NpcContentVersion(
            case_id="naju",
            content_version=1,
            content_fingerprint="sha256:f1",
            registered_at=T,
        ),
        NpcApprovalTarget(target_type="case", target_id="naju", content_version=1),
        ContentReview(
            review_id=review1,
            subject_id="naju",
            subject_version=1,
            gate="G1",
            target_hash="sha256:" + "a" * 64,
            decision="approved",
            reviewer="운영자하나",
            reviewed_at=T,
            reason=None,
            recorded_at=T,
        ),
        NpcApprovalReview(
            review_id=approval1,
            target_type="case",
            target_id="naju",
            content_version=1,
            gate="G1",
            target_hash="sha256:" + "b" * 64,
            decision="approved",
            reviewer="(가상) 승인자",
            reviewed_at=T,
            reason="탈퇴회원X 언급",
            actor=None,
        ),
    ]
    play = {
        "guest": (anon["g"], None, anon["g"]),
        "transferred": (anon["t"], "m1", None),
        "member": (anon["m"], "m2", None),
        "test": (anon["m"], "t", None),
        "admin": (anon["m"], "a1", None),
        "legacy": (anon["l"], None, None),
    }
    s.play = {}
    plays = []
    for key, (anonymous, owner, owner_anon) in play.items():
        row = PlaySession(
            id=uid(),
            anonymous_session_id=anonymous,
            owner_user_id=s.ids[owner] if owner else None,
            owner_anonymous_session_id=owner_anon,
            case_id="naju",
            state_json={},
            created_at=T,
            updated_at=T,
        )
        s.play[key] = row.id
        plays.append(row)
    guest = {"g": uid(), "t": uid(), "x": uid()}
    inquiries = {
        "before": (CUT - timedelta(days=1), s.ids["m1"]),
        "at": (CUT, None),
        "after": (CUT + timedelta(hours=1), None),
    }
    s.inquiry = {}
    inquiry_rows = []
    for key, (created, owner) in inquiries.items():
        row = Inquiry(
            id=uid(),
            number=f"C-{uuid4().hex[:10]}",
            email=f"inquiry-{key}@example.invalid",
            category="etc",
            title=f"(가상) 문의 {key}",
            body="(가상) 본문",
            status="open",
            priority="normal",
            created_at=created,
            updated_at=created,
            app_user_id=owner,
        )
        s.inquiry[key] = row.id
        inquiry_rows.append(row)
    s.notice = {"a1": uid(), "m1": uid(), "none": uid()}
    g1 = [
        *[
            GuestSession(
                id=gid,
                anonymous_session_id=anon[k],
                token_hash=h64(),
                created_at=T,
                expires_at=later,
            )
            for k, gid in guest.items()
        ],
        *plays,
        UserSession(
            id=uid(),
            app_user_id=s.ids["m1"],
            token_hash=h64(),
            created_at=T,
            expires_at=later,
        ),
        UserSession(
            id=uid(),
            app_user_id=s.ids["m2"],
            token_hash=h64(),
            created_at=T,
            expires_at=later,
        ),
        UserSession(
            id=uid(),
            app_user_id=s.ids["a1"],
            token_hash=h64(),
            created_at=T,
            expires_at=later,
        ),
        *[
            GamePlaySave(
                id=uid(),
                app_user_id=s.ids[k],
                slot=1,
                revision=1,
                schema_version=1,
                stage="intro",
                state_json={},
                created_at=T,
                updated_at=T,
            )
            for k in ("m2", "t", "a1")
        ],
        *[
            UserCharacter(
                app_user_id=s.ids[k],
                display_name="(가상)캐릭터",
                appearance_json={},
                updated_at=T,
            )
            for k in ("m2", "a1")
        ],
        *[
            UserItem(
                id=uid(),
                app_user_id=s.ids["m2"],
                item_id=item.id,
                quantity=1,
                source="test",
                acquired_at=T,
            )
            for item in items
        ],
        *[
            AuthIdentity(
                id=uid(),
                app_user_id=s.ids[k],
                provider="local",
                provider_subject=uid(),
                created_at=T,
                updated_at=T,
            )
            for k in ("m1", "m2", "w", "t", "a1", "a2")
        ],
        *[
            PasswordResetCode(
                id=uid(),
                app_user_id=s.ids[k],
                code_hash=h64(),
                failed_attempts=0,
                created_at=T,
                expires_at=T + timedelta(minutes=15),
            )
            for k in ("m1", "a1")
        ],
        *inquiry_rows,
        Notice(
            id=s.notice["a1"],
            category="notice",
            title="달빛고양이 님 당첨",
            body="문의: MOON.CAT@EXAMPLE.INVALID",
            created_at=T,
            updated_at=T,
            created_by=s.ids["a1"],
        ),
        Notice(
            id=s.notice["m1"],
            category="notice",
            title="공지",
            body="오늘 하늘이 맑습니다",
            created_at=T,
            updated_at=T,
            created_by=s.ids["m1"],  # 예전에 관리자였다가 강등된 작성자(가상)
        ),
        Notice(
            id=s.notice["none"],
            category="notice",
            title="(가상) 지운 공지",
            body="외부 연락처 someone@other.invalid",
            created_at=T,
            updated_at=T,
            deleted_at=T,
        ),
        AdminSetting(
            key="maintenance_mode",
            value_json={"on": False, "message": "달빛고양이 문의 확인"},
            updated_at=T,
            updated_by=s.ids["a1"],
        ),
        AdminSetting(key="closure_note", value_json={"on": False}, updated_at=T),
        ContentReview(
            review_id=uid(),
            subject_id="naju",
            subject_version=2,
            gate="G1",
            target_hash="sha256:" + "c" * 64,
            decision="approved",
            reviewer="(가상) 검수자",
            reviewed_at=T,
            reason="(가상) 재검수",
            supersedes=review1,
            recorded_at=T,
        ),
        NpcApprovalReview(
            review_id=uid(),
            target_type="case",
            target_id="naju",
            content_version=1,
            gate="G2",
            target_hash="sha256:" + "d" * 64,
            decision="approved",
            reviewer="(가상) 승인자",
            reviewed_at=T,
            reason=None,
            supersedes=approval1,
            actor="(가상) 실행자",
        ),
        NpcPublicationState(
            case_id="naju",
            content_version=1,
            status="published",
            revision=1,
            updated_at=T,
        ),
        NpcPublicationEvent(
            event_id=uid(),
            case_id="naju",
            content_version=1,
            from_status=None,
            to_status="published",
            reason="(가상)",
            actor="ops.one@example.invalid",
            at=T,
            state_revision=1,
        ),
    ]
    events = {"guest": 2, "member": 2, "admin": 2, "legacy": 2, "transferred": 1}
    s.events = events
    npc_turns = {k: uid() for k in ("guest", "admin")}
    g2 = [
        GuestSessionTransfer(
            id=uid(),
            guest_session_id=guest["t"],
            anonymous_session_id=anon["t"],
            app_user_id=s.ids["m1"],
            play_session_count=1,
            transferred_at=T,
        ),
        *[
            InteractionEvent(
                id=uid(),
                play_session_id=s.play[k],
                client_event_id=uid(),
                interaction_type="inspect",
                payload_json={},
                result_type="ok",
                response_json={},
                created_at=T,
            )
            for k, n in events.items()
            for _ in range(n)
        ],
        *[
            NpcTurnRequest(
                play_session_id=s.play[k],
                turn_request_id=turn,
                request_body_hash="sha256:" + "e" * 64,
                status="completed",
                case_id="naju",
                content_version=1,
                content_fingerprint="sha256:f1",
                created_at=T,
            )
            for k, turn in npc_turns.items()
        ],
        *[
            InquiryReply(
                id=uid(),
                inquiry_id=s.inquiry[k],
                body="(가상) 답변",
                created_at=T,
                admin_user_id=s.ids["a1"],
            )
            for k in ("before", "before", "at", "after")
        ],
    ]
    g3 = [
        NpcTurnResponseBody(
            play_session_id=s.play[k],
            turn_request_id=turn,
            response_json={},
            created_at=T,
        )
        for k, turn in npc_turns.items()
    ]
    for group in (g0, g1, g2, g3):
        async with sessions() as db, db.begin():
            db.add_all(group)
    return s


# 시드 기준 기대 건수(커밋 건수)
EXPECT_MEMBERS = {
    "play_sessions": {
        "interaction_events": 9,
        "npc_turn_response_bodies": 2,
        "npc_turn_requests": 2,
        "play_sessions": 6,
    },
    "guest_session_transfers": {"guest_session_transfers": 1},
    "guest_sessions": {"guest_sessions": 3},
    "anonymous_sessions": {"anonymous_sessions": 5},
    "beta_events": {"beta_events": 3},
    "inquiries": {"inquiry_replies": 4, "inquiries": 3},
    "password_reset_verify_throttles": {"password_reset_verify_throttles": 2},
    "social_onboarding_pendings": {"social_onboarding_pendings": 1},
    "member_accounts": {
        "password_reset_codes": 1,
        "user_sessions": 2,
        "game_play_saves": 2,
        "user_characters": 1,
        "user_items": 2,
        "auth_identities": 4,
        "app_users": 4,
    },
}
# Phase B(관리자 검증)가 쓴 행(세션 1 · 감사 1 · 로그인 집계 1)을 더한 관리자 단계 기대 건수
EXPECT_ADMINS = {
    "admin_accounts": {
        "password_reset_codes": 1,
        "user_sessions": 2,
        "game_play_saves": 1,
        "user_characters": 1,
        "user_items": 0,
        "auth_identities": 2,
        "app_users": 2,
    },
    "login_throttles": {"login_throttles": 3},
    "admin_audit_logs": {"admin_audit_logs": 4},
}
PARENTS = {
    "play_sessions": 6,
    "guest_session_transfers": 1,
    "guest_sessions": 3,
    "anonymous_sessions": 5,
    "beta_events": 3,
    "inquiries": 3,
    "password_reset_verify_throttles": 2,
    "social_onboarding_pendings": 1,
    "member_accounts": 4,
    "admin_accounts": 2,
    "login_throttles": 3,
    "admin_audit_logs": 4,
}
# Phase A 뒤 남아야 하는 관리자 몫(검증에 필요한 계정 · 세션 · 인증 · 감사 · 로그인 집계)
ADMIN_SURVIVORS = {
    "app_users": 2,
    "auth_identities": 2,
    "user_sessions": 1,
    "game_play_saves": 1,
    "user_characters": 1,
    "user_items": 0,
    "password_reset_codes": 1,
    "login_throttles": 2,
    "admin_audit_logs": 3,
}


async def phase_b_writes(sessions, s: Seeded) -> None:
    """관리자 검증(Phase B)이 남기는 쓰기를 흉내 낸다 — 관리자 세션 · 감사 기록 · 로그인 실패 집계."""
    async with sessions() as db, db.begin():
        db.add_all(
            [
                UserSession(
                    id=uid(),
                    app_user_id=s.ids["a1"],
                    token_hash=h64(),
                    created_at=AFTER,
                    expires_at=AFTER + timedelta(days=1),
                ),
                AdminAuditLog(
                    admin_user_id=s.ids["a1"],
                    action="read_stats",
                    created_at=AFTER,
                    client_ip="198.51.100.10",
                    user_agent="(가상) UA",
                ),
                LoginThrottle(key_hash=h64(), failed_count=1, window_started_at=AFTER),
            ]
        )


SECRETS_IN_SEED = (
    "moon.cat@example.invalid",
    "ops.one@example.invalid",
    "달빛고양이",
    "운영자하나",
    "198.51.100.9",
    "(가상) 본문",
    "(가상) 답변",
)


# ================================================================ B-V01 전체 파기 · FK 무결성 · 보존 · 재실행


@pytest.mark.parametrize("batch", [1, 2, 3, 500])
def test_mysql_full_closure_purge_both_phases(on_test_db, capsys, batch):
    clock = Clock(app=BEFORE, db=BEFORE)

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        s = await seed(sessions)
        before = await full_state(sessions)
        assert before["alembic_version"]  # migration 기록도 보존 대상

        # 종료 전 dry-run 둘 — 읽기 전용(31표 행 내용 그대로)
        for phase in closure.PHASES:
            code, out, _ = await run_cli(["--phase", phase], capsys)
            assert code == cli.EXIT_OK
            assert "closure_gate=not_ended execute_ready=no reasons=not_ended" in out
        assert await full_state(sessions) == before
        assert await lock_holder(engine, lock_name(db)) is None

        clock.set(AFTER)
        code, out, _ = await run_cli(["--phase", "members"], capsys)
        assert code == cli.EXIT_OK and "execute_ready=yes" in out
        planned = step_lines(out)
        for step, expected in EXPECT_MEMBERS.items():
            assert ints(planned[step]) == expected, step
        assert await full_state(sessions) == before

        # Phase A
        code, out, err = await run_cli(execute_argv(db, "members", batch), capsys)
        assert code == cli.EXIT_OK, err
        lines = step_lines(out)
        assert list(lines) == MEMBER_STEPS
        for step, expected in EXPECT_MEMBERS.items():
            assert lines[step]["status"] == "OK"
            assert ints(lines[step]) == expected, step
            assert int(lines[step]["batches"]) == math.ceil(PARENTS[step] / batch)
        assert set(remaining_lines(out).values()) == {0}
        after_a = await full_state(sessions)
        left = await counts(sessions)
        for table in TARGET_TABLES:
            assert left[table] == ADMIN_SURVIVORS.get(table, 0), table
        # 남은 계정 부속은 모두 관리자 것(고아 · 회원 행 없음)
        for table in (
            "auth_identities",
            "user_sessions",
            "game_play_saves",
            "user_characters",
            "password_reset_codes",
        ):
            owned = await scalar(
                sessions,
                f"SELECT COUNT(*) FROM `{table}` c JOIN app_users u ON u.id = c.app_user_id "
                "WHERE u.role = 'admin'",
            )
            assert owned == left[table], table
        assert {r["id"] for r in after_a["app_users"]} == {s.ids["a1"], s.ids["a2"]}
        expect_preserved(
            before, after_a, {"notices": ("id", "created_by", {s.notice["m1"]})}
        )
        await expect_triggers_hold(sessions)

        # 멱등 재실행(Phase A)
        code, out, _ = await run_cli(execute_argv(db, "members", batch), capsys)
        assert code == cli.EXIT_OK
        for step, tokens in step_lines(out).items():
            assert tokens["batches"] == "0" and set(ints(tokens).values()) == {0}
        assert await full_state(sessions) == after_a

        # Phase B 쓰기 → Phase C
        await phase_b_writes(sessions, s)
        code, out, _ = await run_cli(["--phase", "admins"], capsys)
        assert "execute_ready=yes" in out
        code, out, err = await run_cli(execute_argv(db, "admins", batch), capsys)
        assert code == cli.EXIT_OK, err
        lines = step_lines(out)
        assert list(lines) == ADMIN_STEPS
        for step, expected in EXPECT_ADMINS.items():
            assert lines[step]["status"] == "OK"
            assert ints(lines[step]) == expected, step
            assert int(lines[step]["batches"]) == math.ceil(PARENTS[step] / batch)
        left = await counts(sessions)
        assert {t: left[t] for t in TARGET_TABLES} == dict.fromkeys(TARGET_TABLES, 0)
        after_c = await full_state(sessions)
        expect_preserved(
            before,
            after_c,
            {
                "notices": ("id", "created_by", {s.notice["m1"], s.notice["a1"]}),
                "admin_settings": ("key", "updated_by", {"maintenance_mode"}),
            },
        )
        await expect_triggers_hold(sessions)

        # 두 단계 모두 재실행해도 0
        for phase in closure.PHASES:
            code, out, _ = await run_cli(execute_argv(db, phase, batch), capsys)
            assert code == cli.EXIT_OK
            assert all(t["batches"] == "0" for t in step_lines(out).values())
        assert await full_state(sessions) == after_c
        assert await lock_holder(engine, lock_name(db)) is None

    closure_run(scenario, clock)


def test_mysql_output_has_no_personal_values(on_test_db, capsys):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        s = await seed(sessions)
        text_out = ""
        for argv in (
            ["--phase", "members"],
            execute_argv(db, "members"),
            execute_argv(db, "admins"),
            ["--phase", "admins"],
        ):
            code, out, err = await run_cli(argv, capsys)
            assert code == cli.EXIT_OK
            text_out += out + err
        for secret in (*SECRETS_IN_SEED, *s.ids.values(), *s.play.values()):
            assert secret not in text_out
        assert "SELECT" not in text_out and "DELETE" not in text_out

    closure_run(scenario, clock)


# ================================================================ B-V02 실행 관문


def test_mysql_gates_refuse_without_any_write(on_test_db, capsys, monkeypatch):
    clock = Clock(app=BEFORE, db=BEFORE)

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)
        before = await full_state(sessions)

        async def refused(argv, *, app, dbclock, needle):
            clock.app, clock.db = app, dbclock
            code, out, err = await run_cli(argv, capsys)
            assert code == cli.EXIT_USAGE, (argv, out, err)
            assert needle in err, (needle, err)
            assert await full_state(sessions) == before
            assert await lock_holder(engine, lock_name(db)) is None

        # DB 확인 문구 · 단계 확인 문구
        await refused(
            execute_argv(db + "_x"), app=AFTER, dbclock=AFTER, needle="--confirm"
        )
        for argv in (
            ["--phase", "members", "--execute", "--confirm", db],
            execute_argv(db, "members", confirmation="admins-final"),
            execute_argv(db, "admins", confirmation="admins"),
            execute_argv(db, "admins", confirmation="members"),
        ):
            with pytest.raises(cli.base.UsageError):
                cli.parse_args(argv)
        # 종료 전 · 경계 1µs 전 · 앱 시계만 지남(DB 는 전)
        for app, dbclock in (
            (BEFORE, BEFORE),
            (CUT - timedelta(microseconds=1), CUT - timedelta(microseconds=1)),
            (CUT, CUT - timedelta(microseconds=1)),
            (CUT + timedelta(minutes=2), CUT - timedelta(minutes=2)),
            (CUT - timedelta(minutes=2), CUT + timedelta(minutes=2)),
        ):
            for phase in closure.PHASES:
                await refused(
                    execute_argv(db, phase),
                    app=app,
                    dbclock=dbclock,
                    needle="not_ended",
                )
        # 강제 종료 · 앞당김 설정이어도 기본 시각 전이면 거부
        monkeypatch.setattr(settings, "service_force_ended", True)
        monkeypatch.setattr(
            settings, "service_ends_at", (BEFORE - timedelta(days=30)).astimezone()
        )
        await refused(execute_argv(db), app=BEFORE, dbclock=BEFORE, needle="not_ended")
        # 시계 차이 5분 초과
        await refused(
            execute_argv(db),
            app=AFTER,
            dbclock=AFTER + timedelta(minutes=6),
            needle="시계",
        )
        # 관리자 단계: 회원 대상이 남아 있으면 거부(잠금은 잡았다가 풀어 둔다)
        await refused(
            execute_argv(db, "admins"),
            app=AFTER,
            dbclock=AFTER,
            needle="phase_a_remaining",
        )
        # 종료 전 dry-run 은 읽기 전용
        clock.set(BEFORE)
        for phase in closure.PHASES:
            code, out, _ = await run_cli(["--phase", phase], capsys)
            assert code == cli.EXIT_OK and "not_ended" in out
        assert await full_state(sessions) == before
        # 정확히 기준 시각(두 시계 모두)은 열린다
        clock.set(CUT)
        code, _, err = await run_cli(execute_argv(db), capsys)
        assert code == cli.EXIT_OK, err

    closure_run(scenario, clock)


def test_mysql_admin_phase_refuses_any_leftover_phase_a_target(on_test_db, capsys):
    """회원 계정이 하나도 없어도 Phase A 대상(게스트 · 분석 · 문의 · 관리자 소유 회차 등)이 남아 있으면 거부한다."""
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        admin = AppUser(
            id=uid(),
            email="only-admin@example.invalid",
            nickname="관리자만",
            role="admin",
            created_at=T,
            updated_at=T,
        )
        async with sessions() as s, s.begin():
            s.add(admin)

        def leftovers():
            anonymous = uid()
            return {
                "beta_events": [
                    BetaEvent(event_id=uid(), received_at=T, event_type="x", data={})
                ],
                "anonymous_sessions": [
                    AnonymousSession(id=anonymous, created_at=T, expires_at=T)
                ],
                "admin_play_session": [
                    AnonymousSession(id=anonymous, created_at=T, expires_at=T),
                    PlaySession(
                        id=uid(),
                        anonymous_session_id=anonymous,
                        owner_user_id=admin.id,
                        case_id="naju",
                        state_json={},
                        created_at=T,
                        updated_at=T,
                    ),
                ],
                "inquiry_after_cutoff": [
                    Inquiry(
                        id=uid(),
                        number=f"L-{uuid4().hex[:8]}",
                        email="late@example.invalid",
                        category="etc",
                        title="late",
                        body="late",
                        status="open",
                        priority="normal",
                        created_at=AFTER,
                        updated_at=AFTER,
                    )
                ],
                "social_onboarding": [
                    SocialOnboardingPending(
                        id=uid(),
                        token_hash=h64(),
                        provider="naver",
                        provider_subject=uid(),
                        email="o@example.invalid",
                        created_at=T,
                        expires_at=T,
                    )
                ],
            }

        for kind, rows in leftovers().items():
            for row in rows:  # 부모부터 따로 넣는다
                async with sessions() as s, s.begin():
                    s.add(row)
            before = await full_state(sessions)
            code, out, err = await run_cli(execute_argv(db, "admins"), capsys)
            assert code == cli.EXIT_USAGE, kind
            assert "phase_a_remaining" in err and "[REMAINING]" in out
            assert await full_state(sessions) == before, kind
            code, _, err = await run_cli(execute_argv(db, "members"), capsys)
            assert code == cli.EXIT_OK, (kind, err)
        assert await scalar(sessions, "SELECT COUNT(*) FROM app_users") == 1
        code, _, err = await run_cli(execute_argv(db, "admins"), capsys)
        assert code == cli.EXIT_OK, err
        assert await scalar(sessions, "SELECT COUNT(*) FROM app_users") == 0

    closure_run(scenario, clock)


# ================================================================ B-V03 잠금 · 실패 복구


class Gate:
    def __init__(self):
        self.reached, self.release = asyncio.Event(), asyncio.Event()

    async def wait(self):
        self.reached.set()
        await self.release.wait()


def wrap_step(monkeypatch, step, around):
    """around(original, db, batch_size, call_number) 로 그 작업의 배치 runner 를 감싼다."""
    original = closure._RUNNERS[step]
    calls = {"n": 0}
    calls["restore"] = lambda: monkeypatch.setitem(closure._RUNNERS, step, original)

    async def runner(db, batch_size):
        calls["n"] += 1
        return await around(original, db, batch_size, calls["n"])

    monkeypatch.setitem(closure._RUNNERS, step, runner)
    return calls


def test_mysql_common_lock_excludes_retention_and_backfill(
    on_test_db, capsys, monkeypatch
):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)
        before = await full_state(sessions)
        name = lock_name(db)

        # 1) 다른 실행이 잠금을 쥐고 있으면 종료 파기는 3 · 무변경
        async with engine.connect() as holder:
            assert (
                await holder.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": name})
            ).scalar() == 1
            for phase in closure.PHASES:
                code, _, _ = await run_cli(execute_argv(db, phase), capsys)
                assert code == cli.EXIT_BUSY
            assert await full_state(sessions) == before
            await holder.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": name})

        # 2) 종료 파기가 쥔 동안 정기 파기 · backfill 은 3
        gate = Gate()

        async def hold(original, session, size, n):
            if n == 1:
                await gate.wait()
            return await original(session, size)

        wrap_step(monkeypatch, "guest_sessions", hold)
        task = asyncio.create_task(cli._run(cli.parse_args(execute_argv(db))))
        await asyncio.wait_for(gate.reached.wait(), 30)
        assert await lock_holder(engine, name) is not None
        retention_code = await retention_cli._run(
            retention_cli.parse_args(
                ["--execute", "--confirm", db, "--tasks", "login_throttle_purge"]
            )
        )
        backfill_code = await backfill_cli._run(
            backfill_cli.parse_args(["--execute", "--confirm", db])
        )
        assert (retention_code, backfill_code) == (
            retention_cli.EXIT_BUSY,
            retention_cli.EXIT_BUSY,
        )
        assert await scalar(sessions, "SELECT COUNT(*) FROM login_throttles") == 2
        gate.release.set()
        assert await task == cli.EXIT_OK
        assert await lock_holder(engine, name) is None

    closure_run(scenario, clock)


@pytest.mark.parametrize(
    "moment", ["before_step", "before_batch", "during_retry", "near_completion"]
)
def test_mysql_lock_loss_stops_and_rerun_recovers(
    on_test_db, capsys, monkeypatch, moment
):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)
        name = lock_name(db)
        original_calls = {"n": 0}

        if moment == "before_step":
            # play_sessions 의 마지막(빈) 배치 뒤 잠금 연결을 끊는다 → 다음 작업 시작 전 확인에서 잃음
            async def around(original, session, size, n):
                result = await original(session, size)
                if result[0] == 0:
                    await kill_lock_owner(engine, name)
                return result

            wrapped = wrap_step(monkeypatch, "play_sessions", around)
            batch = None
        elif moment == "before_batch":

            async def around(original, session, size, n):
                result = await original(session, size)
                if n == 1:
                    await kill_lock_owner(engine, name)
                return result

            wrapped = wrap_step(monkeypatch, "beta_events", around)
            batch = 1
        elif moment == "during_retry":

            async def around(original, session, size, n):
                if n == 1:
                    await kill_lock_owner(engine, name)
                    raise injected(1213)
                original_calls["n"] += 1
                return await original(session, size)

            wrapped = wrap_step(monkeypatch, "beta_events", around)
            batch = None
        else:  # near_completion: 마지막 작업의 마지막 배치 뒤

            async def around(original, session, size, n):
                result = await original(session, size)
                if result[0] == 0:
                    await kill_lock_owner(engine, name)
                return result

            wrapped = wrap_step(monkeypatch, "member_accounts", around)
            batch = None

        code, out, err = await run_cli(execute_argv(db, "members", batch), capsys)
        assert code == cli.EXIT_DB_ERROR
        lines = step_lines(out)
        if moment == "before_step":
            assert lines["play_sessions"]["status"] == "OK"
            assert lines["guest_session_transfers"]["status"] == "NOT_RUN"
            assert (
                lines["guest_session_transfers"]["reason"]
                == retention.LOCK_CONNECTION_LOST
            )
            assert all(lines[s]["status"] == "NOT_RUN" for s in MEMBER_STEPS[1:])
            assert "[LOCK] status=LOST" in err
        elif moment == "before_batch":
            beta = lines["beta_events"]
            assert (beta["status"], beta["beta_events"], beta["batches"]) == (
                "PARTIAL",
                "1",
                "1",
            )
            assert beta["reason"] == retention.LOCK_CONNECTION_LOST
            assert all(lines[s]["status"] == "NOT_RUN" for s in MEMBER_STEPS[5:])
            assert await scalar(sessions, "SELECT COUNT(*) FROM beta_events") == 2
        elif moment == "during_retry":
            beta = lines["beta_events"]
            assert (beta["status"], beta["beta_events"]) == ("FAIL", "0")
            assert beta["reason"] == retention.LOCK_CONNECTION_LOST
            assert original_calls["n"] == 0  # 잃은 뒤 재시도하지 않았다
            assert await scalar(sessions, "SELECT COUNT(*) FROM beta_events") == 3
        else:
            assert {t["status"] for t in lines.values()} == {"OK"}
            assert "LOST_AFTER_LAST_BATCH" in err
            assert remaining_lines(out) and set(remaining_lines(out).values()) == {0}
        assert (
            await lock_holder(engine, name) is None
        )  # 끊긴 연결의 잠금은 서버가 풀었다

        wrapped["restore"]()
        code, out, err = await run_cli(execute_argv(db, "members", batch), capsys)
        assert code == cli.EXIT_OK, err
        assert set(remaining_lines(out).values()) == {0}
        assert (
            await scalar(
                sessions, "SELECT COUNT(*) FROM app_users WHERE role <> 'admin'"
            )
            == 0
        )

    closure_run(scenario, clock)


def test_mysql_real_lock_wait_timeout_is_retried_three_times_then_stops(
    on_test_db, capsys, monkeypatch
):
    clock = Clock(lock_wait=1)

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)

        async def count_calls(original, session, size, n):
            return await original(session, size)

        calls = wrap_step(monkeypatch, "beta_events", count_calls)
        async with engine.connect() as holder:
            await holder.begin()
            await holder.execute(
                text("SELECT id FROM beta_events ORDER BY id LIMIT 1 FOR UPDATE")
            )
            code, out, err = await run_cli(execute_argv(db), capsys)
            await holder.rollback()
        assert code == cli.EXIT_DB_ERROR
        lines = step_lines(out)
        for step in MEMBER_STEPS[:4]:
            assert lines[step]["status"] == "OK"
            assert ints(lines[step]) == EXPECT_MEMBERS[step]
        beta = lines["beta_events"]
        assert (beta["status"], beta["error"], beta["beta_events"]) == (
            "FAIL",
            "OperationalError",
            "0",
        )
        assert (
            calls["n"] == retention.AUTH_BATCH_ATTEMPTS
        )  # 실제 1205 세 번, 더 하지 않음
        assert all(lines[s]["status"] == "NOT_RUN" for s in MEMBER_STEPS[5:])
        assert await scalar(sessions, "SELECT COUNT(*) FROM beta_events") == 3

        code, out, err = await run_cli(execute_argv(db), capsys)
        assert code == cli.EXIT_OK, err
        assert ints(step_lines(out)["beta_events"]) == {"beta_events": 3}
        assert ints(step_lines(out)["play_sessions"]) == dict.fromkeys(
            EXPECT_MEMBERS["play_sessions"], 0
        )

    closure_run(scenario, clock)


def test_mysql_injected_deadlock_is_retried_and_counted_once(
    on_test_db, capsys, monkeypatch
):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)

        async def once(original, session, size, n):
            if n == 1:
                raise injected(1213)
            return await original(session, size)

        wrap_step(monkeypatch, "inquiries", once)
        code, out, err = await run_cli(execute_argv(db), capsys)
        assert code == cli.EXIT_OK, err
        lines = step_lines(out)
        assert ints(lines["inquiries"]) == EXPECT_MEMBERS["inquiries"]
        assert lines["inquiries"]["batches"] == "1"

    closure_run(scenario, clock)


def test_mysql_parent_child_rollback_keeps_committed_batches_only(
    on_test_db, capsys, monkeypatch
):
    """batch 1 · 둘째 회차 배치에서 자식을 지운 뒤 회차 삭제 직전에 실패 → 그 배치(자식 포함)는 통째로 롤백, 첫 배치만 확정."""
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        s = await seed(sessions)
        order = sorted(s.play.items(), key=lambda kv: kv[1])
        first_key, second_key = order[0][0], order[1][0]
        real_delete = closure._delete
        session_deletes = {"n": 0}

        async def failing_delete(session, model, column, keys, condition=None):
            if model is PlaySession:
                session_deletes["n"] += 1
                if session_deletes["n"] == 2:
                    raise injected(1451)  # 재시도하지 않는 오류
            return await real_delete(session, model, column, keys, condition)

        monkeypatch.setattr(closure, "_delete", failing_delete)
        code, out, _ = await run_cli(execute_argv(db, "members", 1), capsys)
        assert code == cli.EXIT_DB_ERROR
        play = step_lines(out)["play_sessions"]
        npc = {"guest": 1, "admin": 1}
        assert (play["status"], play["batches"]) == ("PARTIAL", "1")
        assert ints(play) == {
            "interaction_events": s.events.get(first_key, 0),
            "npc_turn_response_bodies": npc.get(first_key, 0),
            "npc_turn_requests": npc.get(first_key, 0),
            "play_sessions": 1,
        }
        assert all(step_lines(out)[t]["status"] == "NOT_RUN" for t in MEMBER_STEPS[1:])
        second = s.play[second_key]
        assert (
            await scalar(
                sessions, "SELECT COUNT(*) FROM play_sessions WHERE id = :i", i=second
            )
            == 1
        )
        assert await scalar(
            sessions,
            "SELECT COUNT(*) FROM interaction_events WHERE play_session_id = :i",
            i=second,
        ) == s.events.get(second_key, 0)
        assert await scalar(
            sessions,
            "SELECT COUNT(*) FROM npc_turn_requests WHERE play_session_id = :i",
            i=second,
        ) == npc.get(second_key, 0)
        assert await scalar(sessions, "SELECT COUNT(*) FROM play_sessions") == 5

        monkeypatch.setattr(closure, "_delete", real_delete)
        code, out, err = await run_cli(execute_argv(db, "members", 1), capsys)
        assert code == cli.EXIT_OK, err
        play = step_lines(out)["play_sessions"]
        assert int(play["play_sessions"]) == 5 and int(play["batches"]) == 5
        assert int(play["interaction_events"]) == 9 - s.events.get(first_key, 0)

    closure_run(scenario, clock)


# ================================================================ B-V04 동시 쓰기 주체 · 한계


def test_mysql_advisory_lock_does_not_block_ordinary_writes_and_residuals_fail(
    on_test_db, capsys, monkeypatch
):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        await seed(sessions)
        gate = Gate()

        async def hold(original, session, size, n):
            if n == 1:
                await gate.wait()
            return await original(session, size)

        wrapped = wrap_step(
            monkeypatch, "inquiries", hold
        )  # beta_events 작업은 이미 끝났다
        task = asyncio.create_task(cli._run(cli.parse_args(execute_argv(db))))
        await asyncio.wait_for(gate.reached.wait(), 30)
        assert await lock_holder(engine, lock_name(db)) is not None
        started = time.monotonic()
        async with sessions() as other, other.begin():  # 잠금을 모르는 평범한 쓰기
            other.add(
                BetaEvent(event_id=uid(), received_at=AFTER, event_type="late", data={})
            )
        assert time.monotonic() - started < 5  # 기다리지 않았다
        gate.release.set()
        code = await task
        out, err = capsys.readouterr()
        assert code == cli.EXIT_DB_ERROR
        assert "reason=residual_rows" in err
        assert remaining_lines(out)["beta_events"] == 1
        assert {t["status"] for t in step_lines(out).values()} == {"OK"}

        wrapped["restore"]()
        code, out, err = await run_cli(execute_argv(db), capsys)
        assert code == cli.EXIT_OK, err
        assert ints(step_lines(out)["beta_events"]) == {"beta_events": 1}

    closure_run(scenario, clock)


def test_mysql_locked_parent_blocks_new_child_rows(on_test_db, capsys, monkeypatch):
    """부모 회차를 FOR UPDATE 로 잠근 동안 그 회차에 상호작용을 넣으려는 쓰기는 기다리다 1205 — 세지 않고 지워지는 자식이 없다."""
    clock = Clock(lock_wait=1)

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        s = await seed(sessions)
        gate = Gate()
        real_lock = closure._lock

        async def gated_lock(session, key, keys, condition=None):
            locked = await real_lock(session, key, keys, condition)
            if key is PlaySession.id and not gate.reached.is_set():
                await gate.wait()
            return locked

        monkeypatch.setattr(closure, "_lock", gated_lock)
        task = asyncio.create_task(cli._run(cli.parse_args(execute_argv(db))))
        await asyncio.wait_for(gate.reached.wait(), 30)
        with pytest.raises(OperationalError) as raised:
            async with sessions() as other, other.begin():
                other.add(
                    InteractionEvent(
                        id=uid(),
                        play_session_id=s.play["member"],
                        client_event_id=uid(),
                        interaction_type="inspect",
                        payload_json={},
                        result_type="ok",
                        response_json={},
                        created_at=AFTER,
                    )
                )
        assert raised.value.orig.args[0] == 1205
        gate.release.set()
        code = await task
        out, err = capsys.readouterr()
        assert code == cli.EXIT_OK, err
        assert ints(step_lines(out)["play_sessions"]) == EXPECT_MEMBERS["play_sessions"]

    closure_run(scenario, clock)


@pytest.mark.parametrize(
    "kind, gate_step",
    [("play_session", "beta_events"), ("inquiry", "password_reset_verify_throttles")],
)
def test_mysql_account_guard_refuses_users_with_new_references(
    on_test_db, capsys, monkeypatch, kind, gate_step
):
    clock = Clock()

    async def scenario(sessions, engine):
        db = on_test_db(sessions, clock)
        s = await seed(sessions)
        gate = Gate()

        async def hold(original, session, size, n):
            if n == 1:
                await gate.wait()
            return await original(session, size)

        wrapped = wrap_step(monkeypatch, gate_step, hold)
        task = asyncio.create_task(cli._run(cli.parse_args(execute_argv(db))))
        await asyncio.wait_for(gate.reached.wait(), 30)
        if kind == "play_session":
            anonymous = uid()
            for row in (
                AnonymousSession(id=anonymous, created_at=AFTER, expires_at=AFTER),
                PlaySession(
                    id=uid(),
                    anonymous_session_id=anonymous,
                    owner_user_id=s.ids["m1"],
                    case_id="naju",
                    state_json={},
                    created_at=AFTER,
                    updated_at=AFTER,
                ),
            ):
                async with sessions() as other, other.begin():
                    other.add(row)
        else:
            async with sessions() as other, other.begin():
                other.add(
                    Inquiry(
                        id=uid(),
                        number=f"G-{uuid4().hex[:8]}",
                        email="late@example.invalid",
                        category="etc",
                        title="late",
                        body="late",
                        status="open",
                        priority="normal",
                        created_at=AFTER,
                        updated_at=AFTER,
                        app_user_id=s.ids["m1"],
                    )
                )
        gate.release.set()
        code = await task
        out, err = capsys.readouterr()
        assert code == cli.EXIT_DB_ERROR
        accounts = step_lines(out)["member_accounts"]
        assert (accounts["status"], accounts["error"], accounts["app_users"]) == (
            "FAIL",
            "ClosureUnexpectedReference",
            "0",
        )
        # m1 이 속한 배치만 되돌려진 것이 아니라 그 작업이 커밋 0(FAIL) — 회원 4 그대로
        assert (
            await scalar(
                sessions, "SELECT COUNT(*) FROM app_users WHERE role <> 'admin'"
            )
            == 4
        )

        wrapped["restore"]()
        code, out, err = await run_cli(execute_argv(db), capsys)
        assert code == cli.EXIT_OK, err
        assert (
            await scalar(
                sessions, "SELECT COUNT(*) FROM app_users WHERE role <> 'admin'"
            )
            == 0
        )
        assert set(remaining_lines(out).values()) == {0}

    closure_run(scenario, clock)


# ================================================================ B-V05 자유 기술 진단 SQL


def diagnostic_statements() -> list[str]:
    body = "\n".join(
        line
        for line in DIAGNOSTIC_SQL.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    )
    return [part.strip() for part in body.split(";") if part.strip()]


def test_mysql_free_text_diagnostic_counts_only_and_changes_nothing(on_test_db):
    clock = Clock(db=None)

    async def scenario(sessions, engine):
        await seed(sessions)
        before = await full_state(sessions)
        statements = diagnostic_statements()
        assert [s.split()[0].upper() for s in statements] == [
            "SET",
            "START",
            "WITH",
            "ROLLBACK",
        ]
        async with engine.connect() as connection:
            raw = (await connection.get_raw_connection()).driver_connection
            async with raw.cursor() as cursor:
                await cursor.execute(statements[0])
                await cursor.execute(statements[1])
                await cursor.execute(statements[2])
                columns = [d[0] for d in cursor.description]
                rows = await cursor.fetchall()
                await cursor.execute("SHOW WARNINGS")
                warnings = await cursor.fetchall()
                # 같은 트랜잭션에서 쓰기는 거부된다(READ ONLY)
                with pytest.raises(Exception) as raised:
                    await cursor.execute("DELETE FROM notices")
                assert raised.value.args[0] == 1792
                await cursor.execute(statements[3])
                # 실행 시간 제한 힌트가 실제로 적용되는지(WITH … SELECT 꼴, 0.5초)
                started = time.monotonic()
                await cursor.execute(
                    "WITH x AS (SELECT 1 AS a) SELECT /*+ MAX_EXECUTION_TIME(500) */ SLEEP(3) FROM x"
                )
                interrupted = (await cursor.fetchall())[0][0]
                elapsed = time.monotonic() - started
                await cursor.execute("SELECT /*+ NOT_A_HINT(1) */ 1")
                await cursor.fetchall()
                await cursor.execute("SHOW WARNINGS")
                bogus = await cursor.fetchall()
            # SET SESSION TRANSACTION READ ONLY 는 이 연결의 뒤 트랜잭션에도 남는다 — 풀에 돌려주지 않고 버린다
            await connection.invalidate()
        assert warnings == ()
        assert interrupted == 1 and elapsed < 2.5
        assert (
            bogus and bogus[0][1] == 1064
        )  # 잘못된 힌트는 경고로 드러난다(위 경고 0 의 대조군)
        assert columns == [
            "field",
            "rows_total",
            "rows_non_empty",
            "rows_email_pattern",
            "rows_member_email",
            "rows_member_nick_3",
            "rows_member_nick_2",
            "rows_admin_identity",
        ]
        got = {row[0]: tuple(int(v) for v in row[1:]) for row in rows}
        for row in rows:  # 필드 이름(문자열)과 정수 건수뿐
            assert isinstance(row[0], str)
            assert all(isinstance(v, (int, Decimal)) for v in row[1:])
        #                                  total non_empty email member_email nick3 nick2 admin
        assert got == {
            "admin_settings.value_json": (2, 2, 0, 0, 1, 0, 0),
            "content_reviews.reason": (2, 1, 0, 0, 0, 0, 0),
            "content_reviews.reviewer": (2, 2, 0, 0, 0, 0, 1),
            "notices.body": (3, 3, 2, 1, 0, 1, 0),
            "notices.title": (3, 3, 0, 0, 1, 0, 0),
            "npc_approval_reviews.actor": (2, 1, 0, 0, 0, 0, 0),
            "npc_approval_reviews.reason": (2, 1, 0, 0, 0, 0, 0),
            "npc_approval_reviews.reviewer": (2, 2, 0, 0, 0, 0, 0),
            "npc_publication_events.actor": (1, 1, 1, 0, 0, 0, 1),
            "npc_publication_events.reason": (1, 1, 0, 0, 0, 0, 0),
        }
        assert await full_state(sessions) == before

    closure_run(scenario, clock)

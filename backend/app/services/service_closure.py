"""시험운영 종료 일괄 파기 v0.1 (STEP 23B-3 · 내부 서비스 — 운영 CLI `scripts.purge_service_closure` 전용).

설계: `docs/service_closure_purge_design_v0.2.md`(PM 12/04 승인 B-D1~B-D7). HTTP 경로 · 자동 실행 · 타이머 연결은 없다.

[단계] 단계는 둘이고, 각 단계의 작업(step)과 순서는 코드 상수다(인자로 바꿀 수 없다).
- `members`(Phase A): 회원 · 탈퇴 · 테스트 · 게스트 · 플레이 · 저장 · 인증 부속 · 베타 분석 · 문의 전부(B-D1 · B-D2). 관리자 계정은 남긴다.
  관리자 소유 회차 · 레거시(소유자 없는) 회차 · 종료 시각 이후 접수 문의도 지운다.
- `admins`(Phase C): 관리자 계정과 그 부속 · `login_throttles` 전부 · `admin_audit_logs` 전부(B-D3).
- 보존(B-D4): `notices` · `admin_settings` · `item_catalog` · 콘텐츠 · 거버넌스 표 · `alembic_version`. 건드리지 않고 건수만 센다.
  관리자 행을 지우면 `notices.created_by` · `admin_settings.updated_by` 는 FK SET NULL 로 비워진다(의도한 동작).

[배치 = 트랜잭션 하나] 매 배치는 (1) DB 서버 시계가 종료 기준 시각을 지났는지 다시 보고, (2) 부모 키를 기본 키 순으로 고른 뒤,
(3) 부모 행을 `FOR UPDATE` 로 잠그고(이후 그 부모를 가리키는 자식 INSERT 는 FK 확인 때문에 기다린다), (4) 자식 표를 FK 깊은 쪽부터
**명시적으로** 지우고, (5) 부모를 지운다. 표별 건수는 각 DELETE 의 `rowcount` 다 — FK CASCADE 는 안전망일 뿐 건수 근거가 아니다.
잠근 부모 수와 지운 부모 수가 다르면 배치 전체를 되돌린다(`ClosureMismatch`). 고른 키를 하나도 잠그지 못했으면(누군가 먼저 지웠다)
진행이 없으므로 실패로 멈춘다(`ClosureConcurrentChange` — 정숙이 깨졌다는 뜻).
계정 배치는 사용자를 지우기 전에 그 사용자를 가리키는 회차 · 문의 · 이전 기록 · 문의 답변이 남아 있으면 실패한다
(`ClosureUnexpectedReference`) — 사용자 삭제의 SET NULL · CASCADE 가 개인 기록을 「소유자 없는」 행으로 남기거나 세지 않고 지우는 일을 막는다.

[재시도 · 잠금] MySQL 1205 · 1213 만 새 트랜잭션에서 최대 `retention.AUTH_BATCH_ATTEMPTS` 번. CLI 가 넘기는 `lock_check` 를
작업 시작 전과 배치 시도마다(재시도 포함) 트랜잭션을 열기 전에 부른다. 잃으면 `RunLockLost` — 남은 배치 · 작업은 하지 않는다.
[실패] 한 작업이 실패하면 뒤 작업은 시작하지 않는다(순서 의존 — 건너뛰고 진행하지 않는다). 커밋한 배치의 건수는 그대로 돌려준다.
[재실행] 진행 상태를 따로 저장하지 않는다. 같은 단계를 다시 돌리면 남은 행만 지운다(이미 0 이면 0).

[하지 않는 것 — 운영 전제 조건] 이 모듈 · CLI 는 API · 로비 정지, 배포 · 운영 쓰기 동결, Phase B(관리자 검증) 완료, PM 승인을
확인하지 못한다. 공용 advisory lock 은 같은 잠금을 쓰는 CLI(정기 파기 · 활동 시각 backfill)끼리만 막고 앱 쓰기는 막지 않는다.
건수가 변하지 않는다는 것도 쓰기 정숙의 증거가 아니다.

[기록] 표 이름 · 건수 · 배치 수 · 오류 종류 이름 · 고정 사유 코드만. 이메일 · ID · IP · 본문 · 키 해시 · SQL 값은 읽지도 싣지도 않는다
(고르는 것은 기본 키뿐이다).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import SERVICE_ENDS_AT_DEFAULT
from app.models.account_data import (
    AdminAuditLog,
    GamePlaySave,
    LoginThrottle,
    UserCharacter,
    UserItem,
    UserSession,
)
from app.models.anonymous_session import AnonymousSession
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.beta_event import BetaEvent
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.inquiry import Inquiry, InquiryReply
from app.models.interaction_event import InteractionEvent
from app.models.npc_turn_idempotency import NpcTurnRequest, NpcTurnResponseBody
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.models.play_session import PlaySession
from app.models.social_onboarding_pending import SocialOnboardingPending
from app.services import data_retention as retention

logger = logging.getLogger(__name__)

# 종료 파기 기준 시각(UTC naive — 저장 형식). 설정의 SERVICE_ENDS_AT(앞당김) · SERVICE_FORCE_ENDED 는 쓰지 않는다:
# 기본 시각 전 조기 종료는 되돌릴 수 있는 상태라(PM 12/03) 파기 근거가 되지 않는다.
CLOSURE_AT = SERVICE_ENDS_AT_DEFAULT.astimezone(timezone.utc).replace(tzinfo=None)

PHASE_MEMBERS = "members"
PHASE_ADMINS = "admins"
PHASES = (PHASE_MEMBERS, PHASE_ADMINS)
# --execute 때 --confirm-phase 로 정확히 적어야 하는 문구. 실행자의 명시적 확인일 뿐 PM 승인 · 관리자 검증을 인증하지 않는다.
PHASE_CONFIRMATIONS = {PHASE_MEMBERS: "members", PHASE_ADMINS: "admins-final"}
ADMIN_ROLE = "admin"

# 스키마의 표 전부(모델 30 + alembic_version). 실행 끝 · dry-run 에서 모두 센다 — 시험이 모델 메타데이터와 같은지 본다.
ALL_TABLES = (
    "interaction_events",
    "npc_turn_response_bodies",
    "npc_turn_requests",
    "play_sessions",
    "guest_session_transfers",
    "guest_sessions",
    "anonymous_sessions",
    "beta_events",
    "inquiry_replies",
    "inquiries",
    "password_reset_verify_throttles",
    "social_onboarding_pendings",
    "password_reset_codes",
    "user_sessions",
    "game_play_saves",
    "user_characters",
    "user_items",
    "auth_identities",
    "app_users",
    "login_throttles",
    "admin_audit_logs",
    "notices",
    "admin_settings",
    "item_catalog",
    "content_reviews",
    "npc_approval_reviews",
    "npc_approval_targets",
    "npc_content_versions",
    "npc_publication_states",
    "npc_publication_events",
    "alembic_version",
)
# 보존(B-D4). 이 표들에는 DELETE · UPDATE 를 보내지 않는다(관리자 삭제의 FK SET NULL 은 DB 가 한다).
PRESERVED_TABLES = (
    "notices",
    "admin_settings",
    "item_catalog",
    "content_reviews",
    "npc_approval_reviews",
    "npc_approval_targets",
    "npc_content_versions",
    "npc_publication_states",
    "npc_publication_events",
    "alembic_version",
)

# 사용자(계정) 부속 표 — 사용자 배치 안에서 이 순서로 지운다(auth_identities 는 FK NO ACTION 이라 사용자 직전 필수)
_ACCOUNT_CHILDREN = (
    ("password_reset_codes", PasswordResetCode, PasswordResetCode.app_user_id),
    ("user_sessions", UserSession, UserSession.app_user_id),
    ("game_play_saves", GamePlaySave, GamePlaySave.app_user_id),
    ("user_characters", UserCharacter, UserCharacter.app_user_id),
    ("user_items", UserItem, UserItem.app_user_id),
    ("auth_identities", AuthIdentity, AuthIdentity.app_user_id),
)
# 사용자를 지우기 전에 비어 있어야 하는 참조(앞 작업에서 이미 지웠어야 한다). 남아 있으면 쓰기 주체가 있다는 뜻 — 실패로 멈춘다
_ACCOUNT_GUARDS = (
    (PlaySession, PlaySession.owner_user_id),
    (Inquiry, Inquiry.app_user_id),
    (GuestSessionTransfer, GuestSessionTransfer.app_user_id),
    (InquiryReply, InquiryReply.admin_user_id),
)


class ClosureError(SQLAlchemyError):
    """종료 파기 배치를 되돌려야 하는 상태. 종류 이름만 결과에 남긴다(메시지 · 값 없음)."""


class ClosureNotDue(ClosureError):
    """DB 서버 시계가 종료 기준 시각 전이다."""


class ClosureMismatch(ClosureError):
    """잠근 부모 수와 지운 부모 수가 다르다."""


class ClosureConcurrentChange(ClosureError):
    """고른 키를 하나도 잠그지 못했다(다른 주체가 먼저 지웠다) — 진행이 없어 멈춘다."""


class ClosureUnexpectedReference(ClosureError):
    """지울 사용자를 가리키는 기록이 앞 작업 뒤에 남아 있다."""


@dataclass(frozen=True)
class Step:
    name: str
    # 배치 안에서 지우는 순서(자식 → 부모). 결과 건수의 키 · 출력 순서
    tables: tuple[str, ...]


def _user_condition(phase: str):
    return (
        AppUser.role == ADMIN_ROLE
        if phase == PHASE_ADMINS
        else AppUser.role != ADMIN_ROLE
    )


_ACCOUNT_TABLES = (*(name for name, _, _ in _ACCOUNT_CHILDREN), "app_users")

STEPS = {
    PHASE_MEMBERS: (
        Step(
            "play_sessions",
            (
                "interaction_events",
                "npc_turn_response_bodies",
                "npc_turn_requests",
                "play_sessions",
            ),
        ),
        Step("guest_session_transfers", ("guest_session_transfers",)),
        Step("guest_sessions", ("guest_sessions",)),
        Step("anonymous_sessions", ("anonymous_sessions",)),
        Step("beta_events", ("beta_events",)),
        Step("inquiries", ("inquiry_replies", "inquiries")),
        Step("password_reset_verify_throttles", ("password_reset_verify_throttles",)),
        Step("social_onboarding_pendings", ("social_onboarding_pendings",)),
        Step("member_accounts", _ACCOUNT_TABLES),
    ),
    PHASE_ADMINS: (
        Step("admin_accounts", _ACCOUNT_TABLES),
        Step("login_throttles", ("login_throttles",)),
        Step("admin_audit_logs", ("admin_audit_logs",)),
    ),
}


def check_phase(phase: str) -> str:
    if phase not in PHASES:
        raise ValueError("unknown phase")
    return phase


def closure_is_due(now: datetime) -> bool:
    return now >= CLOSURE_AT


def db_clock():
    """DB 서버의 지금 UTC 시각(SQL 식) — 배치마다 다시 본다."""
    return func.utc_timestamp(6)


async def _require_db_due(db: AsyncSession) -> None:
    due = await db.scalar(select(db_clock() >= CLOSURE_AT))
    if not due:
        raise ClosureNotDue()


async def _pick(db: AsyncSession, key, batch_size: int, condition=None) -> list:
    statement = select(key)
    if condition is not None:
        statement = statement.where(condition)
    return list((await db.scalars(statement.order_by(key).limit(batch_size))).all())


async def _lock(db: AsyncSession, key, keys: list, condition=None) -> list:
    statement = select(key).where(key.in_(keys))
    if condition is not None:
        statement = statement.where(condition)
    locked = list((await db.scalars(statement.with_for_update())).all())
    if not locked:
        raise ClosureConcurrentChange()
    return locked


async def _delete(db: AsyncSession, model, column, keys: list, condition=None) -> int:
    statement = delete(model).where(column.in_(keys))
    if condition is not None:
        statement = statement.where(condition)
    result = await db.execute(statement.execution_options(synchronize_session=False))
    return result.rowcount


def _simple_runner(table: str, model, key):
    """FK 로 다른 행이 가리키지 않는(또는 앞 작업에서 비운) 표 하나 — 기본 키를 골라 지운다."""

    async def run(db: AsyncSession, batch_size: int):
        await _require_db_due(db)
        keys = await _pick(db, key, batch_size)
        if not keys:
            return 0, {}
        deleted = await _delete(db, model, key, keys)
        if deleted == 0:
            raise ClosureConcurrentChange()
        return len(keys), {table: deleted}

    return run


async def _purge_play_sessions(db: AsyncSession, batch_size: int):
    await _require_db_due(db)
    keys = await _pick(db, PlaySession.id, batch_size)
    if not keys:
        return 0, {}
    locked = await _lock(db, PlaySession.id, keys)
    counts = {
        "interaction_events": await _delete(
            db, InteractionEvent, InteractionEvent.play_session_id, locked
        ),
        "npc_turn_response_bodies": await _delete(
            db, NpcTurnResponseBody, NpcTurnResponseBody.play_session_id, locked
        ),
        "npc_turn_requests": await _delete(
            db, NpcTurnRequest, NpcTurnRequest.play_session_id, locked
        ),
        "play_sessions": await _delete(db, PlaySession, PlaySession.id, locked),
    }
    if counts["play_sessions"] != len(locked):
        raise ClosureMismatch()
    return len(keys), counts


async def _purge_inquiries(db: AsyncSession, batch_size: int):
    """B-D2: 접수 시각 · 상태와 관계없이 남은 문의 전부. 정기 `inquiry_purge` 계약(기준 시각 전 접수분)은 바꾸지 않는다."""
    await _require_db_due(db)
    keys = await _pick(db, Inquiry.seq, batch_size)
    if not keys:
        return 0, {}
    rows = (
        await db.execute(
            select(Inquiry.seq, Inquiry.id)
            .where(Inquiry.seq.in_(keys))
            .with_for_update()
        )
    ).all()
    if not rows:
        raise ClosureConcurrentChange()
    seqs = [row[0] for row in rows]
    ids = [row[1] for row in rows]
    counts = {
        "inquiry_replies": await _delete(
            db, InquiryReply, InquiryReply.inquiry_id, ids
        ),
        "inquiries": await _delete(db, Inquiry, Inquiry.seq, seqs),
    }
    if counts["inquiries"] != len(seqs):
        raise ClosureMismatch()
    return len(keys), counts


def _account_runner(phase: str):
    condition = _user_condition(phase)

    async def run(db: AsyncSession, batch_size: int):
        await _require_db_due(db)
        keys = await _pick(db, AppUser.id, batch_size, condition)
        if not keys:
            return 0, {}
        locked = await _lock(db, AppUser.id, keys, condition)
        for model, column in _ACCOUNT_GUARDS:
            remaining = await db.scalar(
                select(func.count()).select_from(model).where(column.in_(locked))
            )
            if remaining:
                raise ClosureUnexpectedReference()
        counts = {}
        for table, model, column in _ACCOUNT_CHILDREN:
            counts[table] = await _delete(db, model, column, locked)
        counts["app_users"] = await _delete(db, AppUser, AppUser.id, locked, condition)
        if counts["app_users"] != len(locked):
            raise ClosureMismatch()
        return len(keys), counts

    return run


# 작업 이름 → 배치 runner(db, batch_size) -> (고른 부모 수, {표: 지운 건수}). 시험은 이 표를 바꿔 끼운다
_RUNNERS: dict[str, Callable] = {
    "play_sessions": _purge_play_sessions,
    "guest_session_transfers": _simple_runner(
        "guest_session_transfers", GuestSessionTransfer, GuestSessionTransfer.id
    ),
    "guest_sessions": _simple_runner("guest_sessions", GuestSession, GuestSession.id),
    "anonymous_sessions": _simple_runner(
        "anonymous_sessions", AnonymousSession, AnonymousSession.id
    ),
    "beta_events": _simple_runner("beta_events", BetaEvent, BetaEvent.id),
    "inquiries": _purge_inquiries,
    "password_reset_verify_throttles": _simple_runner(
        "password_reset_verify_throttles",
        PasswordResetVerifyThrottle,
        PasswordResetVerifyThrottle.key_hash,
    ),
    "social_onboarding_pendings": _simple_runner(
        "social_onboarding_pendings",
        SocialOnboardingPending,
        SocialOnboardingPending.id,
    ),
    "member_accounts": _account_runner(PHASE_MEMBERS),
    "admin_accounts": _account_runner(PHASE_ADMINS),
    "login_throttles": _simple_runner(
        "login_throttles", LoginThrottle, LoginThrottle.key_hash
    ),
    "admin_audit_logs": _simple_runner(
        "admin_audit_logs", AdminAuditLog, AdminAuditLog.id
    ),
}


# ---- 계획(읽기 전용) ----


async def _count_all(db: AsyncSession, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def _plan_step(db: AsyncSession, step: Step, phase: str) -> dict[str, int]:
    if step.name in ("member_accounts", "admin_accounts"):
        users = select(AppUser.id).where(_user_condition(phase))
        counts = {}
        for table, model, column in _ACCOUNT_CHILDREN:
            counts[table] = await db.scalar(
                select(func.count()).select_from(model).where(column.in_(users))
            )
        counts["app_users"] = await db.scalar(
            select(func.count()).select_from(AppUser).where(_user_condition(phase))
        )
        return counts
    models = {
        "interaction_events": InteractionEvent,
        "npc_turn_response_bodies": NpcTurnResponseBody,
        "npc_turn_requests": NpcTurnRequest,
        "play_sessions": PlaySession,
        "guest_session_transfers": GuestSessionTransfer,
        "guest_sessions": GuestSession,
        "anonymous_sessions": AnonymousSession,
        "beta_events": BetaEvent,
        "inquiry_replies": InquiryReply,
        "inquiries": Inquiry,
        "password_reset_verify_throttles": PasswordResetVerifyThrottle,
        "social_onboarding_pendings": SocialOnboardingPending,
        "login_throttles": LoginThrottle,
        "admin_audit_logs": AdminAuditLog,
    }
    return {table: await _count_all(db, models[table]) for table in step.tables}


async def _read_only(db: AsyncSession) -> None:
    if db.bind.dialect.name == "mysql":
        # 다음 트랜잭션 하나에만 적용된다 — 이 세션의 첫 문장이어야 한다
        await db.execute(text("SET TRANSACTION READ ONLY"))


async def plan(db: AsyncSession, phase: str) -> list[tuple[str, dict[str, int]]]:
    """단계의 작업별 · 표별 남은 대상 건수(읽기 전용 트랜잭션 하나). 실행 뒤에는 「남은 대상」 확인에도 쓴다."""
    check_phase(phase)
    await _read_only(db)
    result = [(step.name, await _plan_step(db, step, phase)) for step in STEPS[phase]]
    await db.rollback()
    return result


async def count_tables(db: AsyncSession) -> list[tuple[str, int]]:
    """31표 전체 건수(읽기 전용). 표 이름은 코드 상수뿐이다(입력 없음)."""
    await _read_only(db)
    counts = []
    for table in ALL_TABLES:
        counts.append((table, await db.scalar(text(f"SELECT COUNT(*) FROM `{table}`"))))
    await db.rollback()
    return counts


def remaining_total(planned: list[tuple[str, dict[str, int]]]) -> int:
    return sum(sum(counts.values()) for _, counts in planned)


# ---- 실행 ----


@dataclass
class StepResult:
    step: str
    tables: tuple[str, ...]
    started: bool = False
    batches: int = 0
    # 커밋한 배치의 표별 건수만(되돌린 배치는 넣지 않는다)
    deleted: dict[str, int] = field(default_factory=dict)
    error_code: str | None = None
    lock_lost: str | None = None

    @property
    def committed_any(self) -> bool:
        return self.batches > 0 or any(self.deleted.values())

    @property
    def status(self) -> str:
        if not self.started:
            return "NOT_RUN"
        if self.error_code:
            return "PARTIAL" if self.committed_any else "FAIL"
        return "OK"


async def _run_batch(sessions, step: str, runner, batch_size: int, lock_check):
    for attempt in range(1, retention.AUTH_BATCH_ATTEMPTS + 1):
        if lock_check is not None:
            await lock_check()  # 재시도 대상이 아니다 — DB 오류를 잡는 try 밖
        try:
            async with sessions() as db, db.begin():
                return await runner(db, batch_size)
        except OperationalError as error:
            code = retention._mysql_error_code(error)
            if (
                attempt == retention.AUTH_BATCH_ATTEMPTS
                or code not in retention.RETRYABLE_MYSQL_ERRORS
            ):
                raise
            logger.warning(
                "closure batch retry: step=%s attempt=%d error=%s", step, attempt, code
            )
    raise AssertionError("unreachable")  # pragma: no cover


async def _run_step(sessions, step: Step, batch_size: int, lock_check) -> StepResult:
    result = StepResult(step.name, step.tables, started=True)
    result.deleted = dict.fromkeys(step.tables, 0)
    runner = _RUNNERS[step.name]
    try:
        while True:
            picked, counts = await _run_batch(
                sessions, step.name, runner, batch_size, lock_check
            )
            if not picked:
                break
            result.batches += 1
            for table, count in counts.items():
                result.deleted[table] += count
    except retention.RunLockLost as lost:
        result.error_code, result.lock_lost = type(lost).__name__, lost.reason
    except SQLAlchemyError as error:
        result.error_code = type(error).__name__
    logger.info(
        "closure step: step=%s status=%s batches=%d error=%s",
        step.name,
        result.status,
        result.batches,
        result.error_code,
    )
    return result


async def run_phase(
    sessions: async_sessionmaker[AsyncSession],
    phase: str,
    *,
    batch_size: int = retention.DEFAULT_BATCH_SIZE,
    lock_check=None,
) -> list[StepResult]:
    """단계의 작업을 정해진 순서로 한다. 한 작업이 끝나지 않으면(실패 · 일부 · 잠금 유실) 뒤 작업은 NOT_RUN."""
    check_phase(phase)
    retention.check_batch_size(batch_size)
    results: list[StepResult] = []
    stopped: str | None = None  # 잠금 유실 사유(시작 못 한 작업에 붙인다)
    halted = False
    for step in STEPS[phase]:
        if not halted and lock_check is not None:
            try:
                await lock_check()
            except retention.RunLockLost as lost:
                halted, stopped = True, lost.reason
        if halted:
            results.append(StepResult(step.name, step.tables, lock_lost=stopped))
            continue
        result = await _run_step(sessions, step, batch_size, lock_check)
        results.append(result)
        if result.status != "OK":
            halted, stopped = True, result.lock_lost
    return results

"""개인정보 · 보안 데이터 보존 기간 파기 v0.3 (내부 서비스 · 운영 CLI `scripts.purge_retention_data` 전용).

HTTP 경로 · 자동 실행은 없다. 정책은 `docs/contracts/account_withdrawal_v0.2.md` §10(PM 최종 결정 11/25 · 11/26 · 11/30)을 따른다.
시각은 모두 UTC naive(저장 형식 그대로)다. 기준 시각 `now` 는 실행마다 한 번 정해 모든 작업 · 배치에 같이 쓴다
(CLI 는 이 PC 시계와 DB 서버 시계 중 **이른 쪽**을 쓴다 — `scripts.purge_retention_data`).

| 작업 | 대상 | 처리 |
|---|---|---|
| `inquiry_ip` | `inquiries.client_ip` 가 있고 `created_at <= now − 30일` | `client_ip` 만 NULL(축약 보관 없음 · 나머지 열 유지) |
| `audit_log_purge` | `TIMESTAMPADD(YEAR, 1, created_at) <= now` 인 감사 기록(IP · UA 유무 무관) | 행 삭제(WD-09 · `target_id` 도 함께) |
| `inquiry_purge` | `now >= INQUIRY_PURGE_AT` 이고 DB 서버 시계도 그 시각을 지났을 때만 · `created_at < INQUIRY_PURGE_AT` 인 문의 전부(상태 무관) | 행 삭제 · 답변은 FK CASCADE |
| `login_throttle_purge` | `window_started_at < now − 1일` 그리고 (`locked_until IS NULL` 또는 `locked_until < now`) | 행 삭제(이메일 · IP 키 모두) |
| `password_reset_code_purge` | `created_at <= now − 1일`(사용 · 만료 여부 무관) | 행 삭제 |
| `password_reset_verify_throttle_purge` | `window_started_at <= now − 1일` 그리고 (`locked_until IS NULL` 또는 `locked_until <= now`) | 행 삭제 |
| `guest_play_purge`(12/02) | 순수 게스트 회차 `last_played_at <= now − 30일` · 회차 없는 게스트 발급 44일(`app.services.guest_play_purge`) | 회차 · 이벤트 · NPC 행(CASCADE) · 식별자 삭제, 표별 건수 |
| `social_onboarding_purge`(12/02) | `social_onboarding_pendings.expires_at <= now − 1일`(소비 여부 무관) | 행 삭제(기본 키만 고름 · 이메일 · subject · 토큰 해시 미조회) |

- 감사 기록 1년은 달력 기준이다. MySQL `TIMESTAMPADD(YEAR, 1, …)` 은 2/29 를 다음 해 2/28 로 옮긴다(말일 규칙).
  감사 기록 표에는 FK · 트리거가 없어(들어오는 것도 나가는 것도) 행 삭제가 다른 표로 번지지 않는다.
- `inquiry_purge` 는 기준 시각(2027-01-01 00:00 KST) 전이면 건너뛴다(다른 작업은 그대로 한다). DELETE 문장도 DB 서버
  시계(`UTC_TIMESTAMP()`)가 기준 시각을 지났는지 다시 본다 — 넘겨받은 `now` 만 믿지 않는다. 기준 시각 정각 · 이후에
  접수된 문의는 대상이 아니다(2027년 이후 문의 보존 정책은 추후 결정).
- 신규 인증 데이터 3종(11/30 PM 확정)의 경계는 인증 서비스의 판정과 맞춘다. 남기는 행은 서비스가 아직 쓰는 행이고, 지우는 행은
  서비스가 다음 요청 때 어차피 새 집계로 되돌리는 행이다(지워도 로그인 · 재설정 판정이 바뀌지 않는다).
  - 로그인 실패 집계는 15분 창 · 잠금은 길어야 창 시작 + 30분이라 1일 기준이 둘 다 덮는다. 잠금 조건은 방어용이다.
  - 코드 확인 실패 집계는 ② 의 초기 UPSERT 가 `window_started_at <= now − 1일` 그리고 잠금이 없거나 끝났으면(`locked_until <= now`)
    새 창으로 되돌린다(PM · 해랑 11/30). 파기도 같은 조건이다(PM 11/30 통일 — 정확히 1일 · 잠금 끝 = now 포함): 파기가 지우는 행은 ② 도 새 창으로
    되돌리는 행이라, 어느 쪽이 먼저 와도 결과(새 창 · 실패 1)가 같다. 걸린 잠금(`locked_until > now`)은 어느 쪽도 건드리지 않는다.
  - 재설정 코드의 하루 발송 한도는 `created_at > now − 1일` 을 센다 — 정확히 1일 된 행은 이미 세지 않으므로 `<=` 로 지운다.
    코드 · 증표는 길어야 생성 뒤 25분이라 살아 있는 코드 · 증표는 대상이 아니다. API 가 만료 시각을 고친 옛 행도 `created_at` 기준으로 지운다.
  - 보존 기간은 이 모듈의 정책 상수다(인증 서비스 내부 상수를 가져다 쓰지 않는다 — 어긋나지 않는지는 시험이 본다).

[배치] 한 번에 `batch_size` 건씩 따로 트랜잭션으로 처리한다. 대상 키를 잠금 없이 고른 뒤, UPDATE · DELETE 문장이 그 키와
**같은 조건을 다시 확인**한다(그 사이 바뀐 행 · 이미 처리한 행은 건드리지 않는다). 배치가 실패하면 그 배치만 롤백되고, 앞서
커밋한 배치는 남는다 — 결과는 실패(`error_code`)로 보고한다. 여러 번 실행해도 이미 처리한 행은 대상이 아니다(0건).
신규 인증 3종만, 배치가 MySQL 1205(잠금 대기 초과) · 1213(교착)으로 되돌려지면 새 트랜잭션에서 대상을 다시 골라 최대
`AUTH_BATCH_ATTEMPTS` 번까지 한다(되돌린 배치는 남긴 것이 없어 두 번 세지 않는다). 다른 오류 · 마지막 실패는 그대로 실패로 보고한다.
기존 3종은 다시 하지 않는다(동작 그대로).

[실행 잠금 확인 · STEP 19] 실행 잠금(CLI 의 GET_LOCK)은 이 모듈이 모른다. CLI 가 넘기는 `lock_check`(비동기 · 인자 없음)를 각 작업 시작 전과
배치 시도마다(1205 · 1213 재시도 포함) 트랜잭션을 열기 전에 부른다. 잠금을 잃었으면 `RunLockLost` — 그 뒤 배치 · 작업은 시작하지 않고, 이미 커밋한
건수는 그대로 돌려준다. 확인은 재시도 대상이 아니다(DB 오류를 잡는 `try` 밖에서 부른다). `lock_check` 를 넘기지 않으면 예전과 같다.
배치 시작 전 확인이라 확인 직후 잠금을 잃으면 그 배치 하나는 끝까지 간다(받아들인 위험, 운영 문서 §7).

[계획] 대상 건수는 읽기 전용 트랜잭션 하나로 센다. dry-run 은 작업 전부(고르지 않은 작업도 `NOT_SELECTED` 로 건수 표시)를,
execute 는 고른 작업만 센다 — 운영 스케줄이 고른 작업 밖의 표는 조회조차 하지 않는다.

[기록] 결과 · 로그에는 작업 이름 · 건수 · 배치 수 · 오류 종류 이름만 남긴다. 이메일 · 본문 · IP · User-Agent · 키 해시 ·
코드 · 증표는 읽지도 싣지도 않는다(신규 3종은 기본 키만 고른다).
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, literal_column, or_, select, text, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account_data import AdminAuditLog, LoginThrottle
from app.models.inquiry import Inquiry, InquiryReply
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.models.social_onboarding_pending import SocialOnboardingPending
from app.services import guest_play_purge
from app.services.local_auth import utc_now

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 500
MAX_BATCH_SIZE = 5000

INQUIRY_IP_RETENTION = timedelta(days=30)
# 시험운영 종료 파기 기준 시각: 2027-01-01 00:00 KST = 2026-12-31 15:00 UTC(코드 상수 — 실행 옵션으로 바꿀 수 없다)
INQUIRY_PURGE_AT = datetime(2026, 12, 31, 15, 0, 0)

TASK_INQUIRY_IP = "inquiry_ip"
TASK_AUDIT_LOG_PURGE = "audit_log_purge"
TASK_INQUIRY_PURGE = "inquiry_purge"
# 신규 인증 데이터 3종(11/30 PM 확정 — 이름 · 기준을 바꾸면 운영 service 의 --tasks 도 바꿔야 한다)
TASK_LOGIN_THROTTLE_PURGE = "login_throttle_purge"
TASK_PASSWORD_RESET_CODE_PURGE = "password_reset_code_purge"
TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE = "password_reset_verify_throttle_purge"
AUTH_TASKS = (
    TASK_LOGIN_THROTTLE_PURGE,
    TASK_PASSWORD_RESET_CODE_PURGE,
    TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE,
)
# 게스트 플레이 데이터(12/02 STEP 20-2C-3C — `app.services.guest_play_purge`). 기존 6종 뒤에 덧붙인다(순서 · 기존 6종 불변).
# 운영 service 의 --tasks 에 넣기 전에는 스케줄로 돌지 않는다(설계 §13 — 통계 선행 · 배포 · 백필 · dry-run · PM 확인 뒤).
TASK_GUEST_PLAY_PURGE = "guest_play_purge"
# 소셜 온보딩 대기 행(12/02 STEP 20-2C-3D, PM 승인 「expires_at 후 1일」). 여덟째 · 앞 7종 순서 불변. --tasks 에 넣기 전에는 스케줄로 돌지 않는다.
TASK_SOCIAL_ONBOARDING_PURGE = "social_onboarding_purge"
TASKS = (
    TASK_INQUIRY_IP,
    TASK_AUDIT_LOG_PURGE,
    TASK_INQUIRY_PURGE,
    *AUTH_TASKS,
    TASK_GUEST_PLAY_PURGE,
    TASK_SOCIAL_ONBOARDING_PURGE,
)
# 명시해야만 실행하는 작업(12/02 STEP 20-2C-3E): CLI 의 `--execute` 에서 `--tasks` 를 생략하면 이 둘은 돌지 않는다 — 기존 6종만
# (main 의 「생략 = 지금 있는 작업 전부」와 같은 범위). 실제 삭제는 `--tasks guest_play_purge` 처럼 이름을 적어야 한다. dry-run 은 전부 센다.
EXPLICIT_ONLY_TASKS = (TASK_GUEST_PLAY_PURGE, TASK_SOCIAL_ONBOARDING_PURGE)
DEFAULT_EXECUTE_TASKS = tuple(task for task in TASKS if task not in EXPLICIT_ONLY_TASKS)

# 신규 인증 데이터 보존 기간(PM 정책 값 — 인증 서비스의 집계 창 · 한도 기간 이상이어야 한다, 시험으로 확인)
LOGIN_THROTTLE_RETENTION = timedelta(days=1)
PASSWORD_RESET_CODE_RETENTION = timedelta(days=1)
PASSWORD_RESET_VERIFY_THROTTLE_RETENTION = timedelta(days=1)
# 소셜 온보딩 대기 행: 만료 뒤 1일(PM 승인 정책 값 — 온보딩 서비스의 부수 정리 상수 `PENDING_RETENTION` 을 가져다 쓰지 않는다)
SOCIAL_ONBOARDING_PENDING_RETENTION = timedelta(days=1)

# 신규 인증 3종의 배치 재시도: MySQL 잠금 대기 초과 · 교착만, 처음 시도를 포함해 최대 3번
AUTH_BATCH_ATTEMPTS = 3
RETRYABLE_MYSQL_ERRORS = frozenset({1205, 1213})
# 재시도하는 작업: 신규 인증 3종 + 게스트 플레이 파기 + 소셜 온보딩 파기(배치가 다시 골라 재판정하므로 멱등). 기존 3종은 그대로 한 번
RETRYING_TASKS = (*AUTH_TASKS, TASK_GUEST_PLAY_PURGE, TASK_SOCIAL_ONBOARDING_PURGE)

SKIP_BEFORE_PURGE_AT = "before_purge_at"

# 실행 잠금 유실 사유(출력용 고정 코드 — 값 · 메시지 · 연결 ID 는 싣지 않는다)
LOCK_CONNECTION_LOST = "lock_connection_lost"
LOCK_CONNECTION_CHANGED = "lock_connection_changed"
LOCK_RELEASED = "lock_released"
LOCK_TAKEN = "lock_taken"
LOCK_LOST_REASONS = (
    LOCK_CONNECTION_LOST,
    LOCK_CONNECTION_CHANGED,
    LOCK_RELEASED,
    LOCK_TAKEN,
)


class RunLockLost(Exception):
    """실행 잠금을 잃었다 — 이 실행의 남은 배치 · 작업을 하지 않는다. reason 은 `LOCK_LOST_REASONS` 중 하나."""

    def __init__(self, reason: str) -> None:
        if reason not in LOCK_LOST_REASONS:
            raise ValueError("unknown lock-lost reason")
        super().__init__(reason)
        self.reason = reason


# 보유 중이면 그냥 돌아오고, 잃었으면 RunLockLost. 서비스는 잠금 SQL · 연결을 모른다(CLI 가 만든다)
LockCheck = Callable[[], Awaitable[None]]


def current_time() -> datetime:
    """실행 기준 시각(UTC naive). CLI 는 이것만 쓴다 — 시각을 바꾸는 실행 옵션은 두지 않는다."""
    return utc_now()


def inquiry_ip_condition(now: datetime):
    return and_(
        Inquiry.client_ip.is_not(None),
        Inquiry.created_at <= now - INQUIRY_IP_RETENTION,
    )


def audit_log_purge_condition(now: datetime):
    # 달력 기준 1년(MySQL 전용 함수 — 감사 기록 표에는 created_at 인덱스가 없어 어차피 전체를 훑는다).
    # IP · UA 가 모두 NULL 인 행도 만료되면 지운다(행 전체 삭제 · 11/26 PM 결정).
    expires_at = func.timestampadd(literal_column("YEAR"), 1, AdminAuditLog.created_at)
    return expires_at <= now


def db_clock():
    """DB 서버의 지금 UTC 시각(SQL 식). 종료 파기 문장이 이 PC 시계와 따로 다시 확인한다."""
    return func.utc_timestamp(6)


def inquiry_purge_target_condition():
    """종료 파기 대상 문의(접수 시각만). 건수를 셀 때 쓴다 — 종료 시각 전 dry-run 도 미리 볼 수 있게."""
    return Inquiry.created_at < INQUIRY_PURGE_AT


def inquiry_purge_condition():
    """실제로 지울 때의 조건 — 대상 조건에 DB 서버 시계 재확인을 더한다."""
    return and_(inquiry_purge_target_condition(), db_clock() >= INQUIRY_PURGE_AT)


def purge_is_due(now: datetime) -> bool:
    return now >= INQUIRY_PURGE_AT


def login_throttle_purge_condition(now: datetime):
    """집계 창이 1일 넘게 지났고 잠금도 끝난 로그인 실패 집계(이메일 · IP 키 모두)."""
    return and_(
        LoginThrottle.window_started_at < now - LOGIN_THROTTLE_RETENTION,
        or_(LoginThrottle.locked_until.is_(None), LoginThrottle.locked_until < now),
    )


def password_reset_code_purge_condition(now: datetime):
    """생성 후 1일이 지난 재설정 코드 행(사용 · 만료 · 안내 기록 행 모두)."""
    return PasswordResetCode.created_at <= now - PASSWORD_RESET_CODE_RETENTION


def password_reset_verify_throttle_purge_condition(now: datetime):
    """1일 집계 창이 끝났고(정확히 1일 포함) 잠금도 끝난(잠금 끝 = now 포함) 코드 확인 실패 집계.

    ② 의 초기 UPSERT 가 새 창으로 되돌리는 조건(`password_reset.verify_window_expired`)과 같다(PM 11/30 통일 — 같은지는 시험이 본다)."""
    return and_(
        PasswordResetVerifyThrottle.window_started_at
        <= now - PASSWORD_RESET_VERIFY_THROTTLE_RETENTION,
        or_(
            PasswordResetVerifyThrottle.locked_until.is_(None),
            PasswordResetVerifyThrottle.locked_until <= now,
        ),
    )


def social_onboarding_purge_condition(now: datetime):
    """만료 시각 뒤 1일이 지난(정확히 1일 포함) 소셜 온보딩 대기 행 — 소비 여부와 관계없이 같은 기준(PM 승인).

    온보딩 서비스의 부수 정리(`issue_pending` · 별도 정리 CLI `scripts.cleanup_social_onboarding_pendings`: `expires_at < 기준 − 1일` 또는
    `consumed_at < 기준 − 1일`)와는 다른 조건이다 — 그쪽은 바꾸지 않는다. 가입 완료 · 기존 연결은 만료 전 행만 잠그고 쓰므로
    이 대상(만료 + 1일)과 겹치지 않는다."""
    return (
        SocialOnboardingPending.expires_at <= now - SOCIAL_ONBOARDING_PENDING_RETENTION
    )


# 신규 인증 3종 + 소셜 온보딩: (표, 기본 키 열, 조건). 기본 키만 골라 지운다 — 해시 · 이메일 등 다른 열은 읽지 않는다
_AUTH_PURGES = {
    TASK_LOGIN_THROTTLE_PURGE: (
        LoginThrottle,
        LoginThrottle.key_hash,
        login_throttle_purge_condition,
    ),
    TASK_PASSWORD_RESET_CODE_PURGE: (
        PasswordResetCode,
        PasswordResetCode.id,
        password_reset_code_purge_condition,
    ),
    TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE: (
        PasswordResetVerifyThrottle,
        PasswordResetVerifyThrottle.key_hash,
        password_reset_verify_throttle_purge_condition,
    ),
    # 소셜 온보딩 대기 행 — 같은 「기본 키 골라 조건 재확인 DELETE」 러너를 쓴다(이름만 인증 3종과 함께 둔다, AUTH_TASKS 는 그대로)
    TASK_SOCIAL_ONBOARDING_PURGE: (
        SocialOnboardingPending,
        SocialOnboardingPending.id,
        social_onboarding_purge_condition,
    ),
}


@dataclass(frozen=True)
class TaskPlan:
    task: str
    targets: int | None  # 대상 건수(건너뛰는 작업도 센다)
    skipped: str | None = None
    replies: int | None = None  # inquiry_purge: 함께 지워질 답변 수
    # 여러 표를 정리하는 작업(guest_play_purge)만: (이름, 건수) — 표별 예상 · 보호 건수. 기존 6종은 None(출력 그대로)
    details: tuple[tuple[str, int], ...] | None = None


@dataclass(frozen=True)
class TaskResult:
    task: str
    targets: int | None
    processed: int = 0
    batches: int = 0
    skipped: str | None = None
    replies_deleted: int = 0
    # 실패하면 오류 종류 이름만(메시지 · SQL · 값은 싣지 않는다). 실패 전 배치의 처리는 이미 확정됐다.
    error_code: str | None = None
    # 실행 잠금을 잃어 이 작업이 멈췄거나(error_code="RunLockLost") 시작하지 못했으면(error_code=None) 사유 코드
    lock_lost: str | None = None
    # 여러 표를 정리하는 작업만: (이름, 커밋한 배치의 표별 건수) — 기존 6종은 None
    details: tuple[tuple[str, int], ...] | None = None


def check_batch_size(batch_size: int) -> None:
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or not 1 <= batch_size <= MAX_BATCH_SIZE
    ):
        raise ValueError(f"batch_size must be 1-{MAX_BATCH_SIZE}")


async def _count(db: AsyncSession, model, condition) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(condition))


async def _count_purge_replies(db: AsyncSession) -> int:
    doomed = select(Inquiry.id).where(inquiry_purge_target_condition())
    return await db.scalar(
        select(func.count())
        .select_from(InquiryReply)
        .where(InquiryReply.inquiry_id.in_(doomed))
    )


async def _plan_one(db: AsyncSession, task: str, now: datetime) -> TaskPlan:
    if task == TASK_INQUIRY_IP:
        return TaskPlan(task, await _count(db, Inquiry, inquiry_ip_condition(now)))
    if task == TASK_AUDIT_LOG_PURGE:
        return TaskPlan(
            task, await _count(db, AdminAuditLog, audit_log_purge_condition(now))
        )
    if task == TASK_INQUIRY_PURGE:
        # 종료 파기는 실행할 수 없는 때(종료 시각 전)에도 대상 건수를 센다 — 건수와 건너뛴 사유를 따로 보인다
        return TaskPlan(
            task,
            await _count(db, Inquiry, inquiry_purge_target_condition()),
            skipped=None if purge_is_due(now) else SKIP_BEFORE_PURGE_AT,
            replies=await _count_purge_replies(db),
        )
    if task == TASK_GUEST_PLAY_PURGE:
        details = await guest_play_purge.plan_counts(db, now)
        return TaskPlan(task, dict(details)["play_sessions"], details=details)
    model, _, condition = _AUTH_PURGES[task]
    return TaskPlan(task, await _count(db, model, condition(now)))


async def plan(db: AsyncSession, now: datetime, tasks=TASKS) -> list[TaskPlan]:
    """고른 작업(기본 전부)의 대상 건수(읽기만 · 정해진 순서). MySQL 이면 읽기 전용 트랜잭션 하나로 센다.

    고르지 않은 작업의 표는 조회하지 않는다 — execute 는 고른 작업만, dry-run 은 전부를 넘긴다."""
    chosen = check_tasks(tasks)
    if db.bind.dialect.name == "mysql":
        # 다음 트랜잭션 하나에만 적용된다 — 이 세션의 첫 문장이어야 한다
        await db.execute(text("SET TRANSACTION READ ONLY"))
    plans = [await _plan_one(db, task, now) for task in chosen]
    await db.rollback()
    return plans


async def _clear_inquiry_ip(
    db: AsyncSession, now: datetime, batch_size: int
) -> tuple[int, int, int]:
    keys = (
        await db.scalars(
            select(Inquiry.seq)
            .where(inquiry_ip_condition(now))
            .order_by(Inquiry.seq)
            .limit(batch_size)
        )
    ).all()
    if not keys:
        return 0, 0, 0
    result = await db.execute(
        update(Inquiry)
        .where(Inquiry.seq.in_(keys), inquiry_ip_condition(now))
        .values(client_ip=None)
        .execution_options(synchronize_session=False)
    )
    return len(keys), result.rowcount, 0


async def _purge_audit_logs(
    db: AsyncSession, now: datetime, batch_size: int
) -> tuple[int, int, int]:
    keys = (
        await db.scalars(
            select(AdminAuditLog.id)
            .where(audit_log_purge_condition(now))
            .order_by(AdminAuditLog.id)
            .limit(batch_size)
        )
    ).all()
    if not keys:
        return 0, 0, 0
    result = await db.execute(
        delete(AdminAuditLog)
        .where(AdminAuditLog.id.in_(keys), audit_log_purge_condition(now))
        .execution_options(synchronize_session=False)
    )
    return len(keys), result.rowcount, 0


async def _purge_inquiries(
    db: AsyncSession, now: datetime, batch_size: int
) -> tuple[int, int, int]:
    keys = (
        await db.scalars(
            select(Inquiry.seq)
            .where(inquiry_purge_condition())
            .order_by(Inquiry.seq)
            .limit(batch_size)
        )
    ).all()
    if not keys:
        return 0, 0, 0
    # 지울 문의를 기본 키로 잠그고(조건 재확인) 그 답변 수를 센 뒤 지운다. 답변은 FK ON DELETE CASCADE 로 함께 지워진다.
    locked = (
        await db.scalars(
            select(Inquiry.id)
            .where(Inquiry.seq.in_(keys), inquiry_purge_condition())
            .with_for_update()
        )
    ).all()
    if not locked:
        return len(keys), 0, 0
    replies = await db.scalar(
        select(func.count())
        .select_from(InquiryReply)
        .where(InquiryReply.inquiry_id.in_(locked))
    )
    result = await db.execute(
        delete(Inquiry)
        .where(Inquiry.seq.in_(keys), inquiry_purge_condition())
        .execution_options(synchronize_session=False)
    )
    return len(keys), result.rowcount, replies


def _auth_purge_runner(task: str):
    model, key, condition = _AUTH_PURGES[task]

    async def run(
        db: AsyncSession, now: datetime, batch_size: int
    ) -> tuple[int, int, int]:
        keys = (
            await db.scalars(
                select(key).where(condition(now)).order_by(key).limit(batch_size)
            )
        ).all()
        if not keys:
            return 0, 0, 0
        # 고른 뒤 인증 요청이 그 행을 새 집계로 바꿨으면(창 재시작) 조건 재확인에서 빠진다 · 이미 지워졌으면 0 행
        result = await db.execute(
            delete(model)
            .where(key.in_(keys), condition(now))
            .execution_options(synchronize_session=False)
        )
        return len(keys), result.rowcount, 0

    return run


_RUNNERS = {
    TASK_INQUIRY_IP: _clear_inquiry_ip,
    TASK_AUDIT_LOG_PURGE: _purge_audit_logs,
    TASK_INQUIRY_PURGE: _purge_inquiries,
    **{task: _auth_purge_runner(task) for task in AUTH_TASKS},
    # (고른 수, 지운 회차 수, 0, 표별 건수) — 넷째 값은 run_task 가 표별로 더한다
    TASK_GUEST_PLAY_PURGE: guest_play_purge.purge_batch,
    # 소셜 온보딩: 인증 3종과 같은 「기본 키 골라 조건 재확인 DELETE」 러너
    TASK_SOCIAL_ONBOARDING_PURGE: _auth_purge_runner(TASK_SOCIAL_ONBOARDING_PURGE),
}


def _mysql_error_code(error: OperationalError) -> int | None:
    args = getattr(error.orig, "args", None)
    return args[0] if args and isinstance(args[0], int) else None


async def _run_batch(
    sessions: async_sessionmaker[AsyncSession],
    task: str,
    runner,
    now: datetime,
    batch_size: int,
    lock_check: LockCheck | None = None,
) -> tuple[int, int, int]:
    """배치 하나 = 트랜잭션 하나(커밋까지 마친 뒤에 돌려준다). 신규 인증 3종만 1205 · 1213 이면 새 트랜잭션에서 다시 한다.

    시도마다(재시도 포함) 트랜잭션을 열기 전에 실행 잠금을 확인한다 — DB 오류를 잡는 `try` 밖이라 확인 실패(`RunLockLost`)는
    재시도하지 않고 그대로 올라간다."""
    attempts = AUTH_BATCH_ATTEMPTS if task in RETRYING_TASKS else 1
    for attempt in range(1, attempts + 1):
        if lock_check is not None:
            await lock_check()
        try:
            async with sessions() as db, db.begin():
                return await runner(db, now, batch_size)
        except OperationalError as error:
            if (
                attempt == attempts
                or _mysql_error_code(error) not in RETRYABLE_MYSQL_ERRORS
            ):
                raise
            logger.warning(
                "retention batch retry: task=%s attempt=%d error=%s",
                task,
                attempt,
                _mysql_error_code(error),
            )
    raise AssertionError("unreachable")  # pragma: no cover


async def run_task(
    sessions: async_sessionmaker[AsyncSession],
    task: str,
    now: datetime,
    *,
    targets: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    lock_check: LockCheck | None = None,
) -> TaskResult:
    """작업 하나. 일반 DB 오류면 그때까지 커밋한 건수와 오류 종류를 돌려준다(다음 작업은 run_all 이 계속한다).
    실행 잠금을 잃으면 커밋한 건수 그대로 `error_code="RunLockLost"` · `lock_lost=<사유>` 를 돌려준다(남은 배치는 하지 않는다)."""
    check_batch_size(batch_size)
    if task == TASK_INQUIRY_PURGE and not purge_is_due(now):
        return TaskResult(task, targets, skipped=SKIP_BEFORE_PURGE_AT)
    runner = _RUNNERS[task]
    processed = batches = replies = 0
    # 여러 표를 정리하는 작업만 표별 합계를 둔다(커밋한 배치만). 기존 6종은 None — 결과 · 출력 그대로
    totals = (
        dict.fromkeys(guest_play_purge.RESULT_KEYS, 0)
        if task == TASK_GUEST_PLAY_PURGE
        else None
    )

    def _details():
        return None if totals is None else tuple(totals.items())

    try:
        while True:
            # 커밋까지 끝난 배치만 센다(되돌린 배치는 건수에 넣지 않는다)
            # lock_check 를 넘길 때만 인자로 준다 — 넘기지 않는 기존 호출(시험의 대역 포함)은 예전 그대로
            extra = {"lock_check": lock_check} if lock_check is not None else {}
            outcome = await _run_batch(sessions, task, runner, now, batch_size, **extra)
            picked, changed, deleted_replies = outcome[:3]
            if not picked:
                break
            batches += 1
            processed += changed
            replies += deleted_replies
            if totals is not None:
                for key, value in outcome[3].items():
                    totals[key] += value
            if picked < batch_size:
                break
    except RunLockLost as lost:
        logger.error(
            "retention task stopped: task=%s processed=%d batches=%d lock_lost=%s",
            task,
            processed,
            batches,
            lost.reason,
        )
        return TaskResult(
            task,
            targets,
            processed,
            batches,
            None,
            replies,
            type(lost).__name__,
            lock_lost=lost.reason,
            details=_details(),
        )
    except SQLAlchemyError as error:
        code = type(error).__name__
        logger.error(
            "retention task failed: task=%s processed=%d batches=%d error=%s",
            task,
            processed,
            batches,
            code,
        )
        return TaskResult(
            task, targets, processed, batches, None, replies, code, details=_details()
        )
    logger.info(
        "retention task done: task=%s processed=%d batches=%d", task, processed, batches
    )
    return TaskResult(
        task, targets, processed, batches, None, replies, details=_details()
    )


def check_tasks(tasks) -> tuple[str, ...]:
    """고른 작업을 정해진 순서(`TASKS`)로. 모르는 이름 · 중복 · 빈 목록은 ValueError."""
    chosen = tuple(tasks)
    if not chosen or len(set(chosen)) != len(chosen) or not set(chosen) <= set(TASKS):
        raise ValueError("tasks must be a non-empty subset of TASKS without duplicates")
    return tuple(task for task in TASKS if task in chosen)


async def run_all(
    sessions: async_sessionmaker[AsyncSession],
    now: datetime,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    tasks=TASKS,
    lock_check: LockCheck | None = None,
) -> list[TaskResult]:
    """고른 작업(기본 전부)을 차례로 한다. 한 작업이 실패해도 다음 작업은 한다(결과에 실패가 남는다).

    고르지 않은 작업은 결과에 없다 — 운영 스케줄은 검토한 작업만 이름으로 고정해 부른다(후속 PR 의 새 작업이
    배포만으로 자동 실행되지 않게). 대상 건수도 고른 작업만 센다(고르지 않은 표는 조회하지 않는다). 그 계획 단계가
    실패하면 고른 작업 전부가 실패다(작업별 격리 없음 — 기존 계약).

    `lock_check` 를 넘기면 각 작업 시작 전과 배치 시도마다 실행 잠금을 확인한다. 잠금을 잃으면 그 작업은 커밋한 건수까지로 멈추고,
    남은 고른 작업은 실행하지 않는다 — `TaskResult(task, targets, lock_lost=<사유>)`(processed 0 · error_code 없음 = 시작 안 함).
    일반 DB 오류로 끝난 작업 뒤에는 지금처럼 다음 작업을 한다.
    """
    check_batch_size(batch_size)
    chosen = check_tasks(tasks)
    try:
        async with sessions() as db:
            plans = {p.task: p for p in await plan(db, now, chosen)}
    except SQLAlchemyError as error:
        code = type(error).__name__
        logger.error("retention planning failed: error=%s", code)
        return [TaskResult(task, None, error_code=code) for task in chosen]
    results: list[TaskResult] = []
    lost: str | None = None
    for task in chosen:
        targets = plans[task].targets
        if lost is None and lock_check is not None:
            try:
                await lock_check()  # 작업 시작 전 — 계획 뒤 첫 작업 전에도 여기서 본다
            except RunLockLost as error:
                lost = error.reason
        if lost is not None:
            results.append(TaskResult(task, targets, lock_lost=lost))
            continue
        extra = {"lock_check": lock_check} if lock_check is not None else {}
        result = await run_task(
            sessions, task, now, targets=targets, batch_size=batch_size, **extra
        )
        results.append(result)
        lost = result.lock_lost
    return results

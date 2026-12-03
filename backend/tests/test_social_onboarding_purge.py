"""소셜 온보딩 대기 행 정기 파기(`social_onboarding_purge`, STEP 20-2C-3D) — DB 없이 보는 것.

실제 삭제 · 경계 · 동시성은 `test_social_onboarding_purge_mysql.py`(격리 MySQL).
"""

import asyncio
from datetime import datetime, timedelta

from sqlalchemy.dialects import mysql

from app.models.social_onboarding_pending import SocialOnboardingPending
from app.services import data_retention as retention
from app.services import social_onboarding
from app.services import social_onboarding_cleanup as old_cleanup

NOW = datetime(2026, 12, 20, 3, 0, 0)
TASK = "social_onboarding_purge"


def _sql(expression) -> str:
    return str(
        expression.compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def test_registered_as_the_eighth_task_with_retry_and_without_touching_the_others():
    assert retention.TASKS == (
        "inquiry_ip",
        "audit_log_purge",
        "inquiry_purge",
        "login_throttle_purge",
        "password_reset_code_purge",
        "password_reset_verify_throttle_purge",
        "guest_play_purge",
        TASK,
    )
    assert retention.TASK_SOCIAL_ONBOARDING_PURGE == TASK
    assert TASK not in retention.AUTH_TASKS  # 인증 3종 목록 · 순서 그대로
    assert TASK in retention.RETRYING_TASKS
    assert retention.SOCIAL_ONBOARDING_PENDING_RETENTION == timedelta(days=1)
    # 등록한 모든 작업에 러너가 있다(계획만 되고 실행에서 KeyError 나는 일 방지)
    assert set(retention._RUNNERS) == set(retention.TASKS)


def test_condition_is_expires_at_plus_one_day_inclusive_and_ignores_consumption():
    sql = _sql(retention.social_onboarding_purge_condition(NOW))
    assert sql == "social_onboarding_pendings.expires_at <= '2026-12-19 03:00:00'"
    assert "consumed_at" not in sql


def test_existing_incidental_cleanup_condition_is_left_as_it_was():
    # 부수 정리(발급 때 · 별도 CLI)는 `<` 이고 consumed_at 도 본다 — 이번 단계에서 바꾸지 않는다
    sql = _sql(old_cleanup.cleanup_condition(NOW))
    assert "social_onboarding_pendings.expires_at < '2026-12-19 03:00:00'" in sql
    assert "social_onboarding_pendings.consumed_at < '2026-12-19 03:00:00'" in sql
    assert social_onboarding.PENDING_RETENTION == timedelta(days=1)


def _row(expires_at, consumed_at=None):
    return SocialOnboardingPending(expires_at=expires_at, consumed_at=consumed_at)


def _new_policy(row, now=NOW) -> bool:
    return row.expires_at <= now - retention.SOCIAL_ONBOARDING_PENDING_RETENTION


def _old_cleanup(row, now=NOW) -> bool:
    cutoff = now - social_onboarding.PENDING_RETENTION
    return row.expires_at < cutoff or (
        row.consumed_at is not None and row.consumed_at < cutoff
    )


def test_differences_between_the_new_policy_and_the_incidental_cleanup():
    day, us = timedelta(days=1), timedelta(microseconds=1)
    exact = _row(NOW - day)
    # 경계: 정확히 1일 — 새 정책은 지우고(<=) 부수 정리는 남긴다(<)
    assert _new_policy(exact) and not _old_cleanup(exact)
    # 소비 시각이 먼저 1일을 넘긴 행 — 부수 정리는 먼저 지우고 새 정책은 만료 기준까지 기다린다(최대 10분 · 1µs 차이)
    consumed_early = _row(NOW - day + timedelta(minutes=5), NOW - day - us)
    assert not _new_policy(consumed_early) and _old_cleanup(consumed_early)
    # 소비 여부와 관계없이 같은 만료 기준
    assert _new_policy(_row(NOW - 2 * day, NOW - 2 * day - timedelta(minutes=3)))
    assert _new_policy(_row(NOW - 2 * day))
    assert not _new_policy(_row(NOW - day + us))
    assert not _new_policy(_row(NOW + timedelta(minutes=5)))  # 아직 유효


class _RecordingDb:
    class bind:
        class dialect:
            name = "mysql"

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, statement, params=None):
        self.statements.append(str(statement))

    async def scalar(self, statement):
        self.statements.append(str(statement))
        return 0

    async def rollback(self):
        self.statements.append("ROLLBACK")


def test_plan_counts_only_the_onboarding_table_without_personal_columns():
    db = _RecordingDb()
    (item,) = asyncio.run(retention.plan(db, NOW, (TASK,)))
    assert (item.task, item.targets, item.details) == (TASK, 0, None)
    counted = [s for s in db.statements if "social_onboarding_pendings" in s]
    assert len(counted) == 1
    for column in ("email", "provider_subject", "token_hash", "provider"):
        assert f"social_onboarding_pendings.{column}" not in counted[0]

"""게스트 플레이 파기(`guest_play_purge`) — DB 없이 보는 것: 작업 등록 · 출력 형식 · 상태 판정 · 조건 문장.

실제 삭제 · 경계 · 보호 · 동시성은 `test_guest_play_purge_mysql.py`(격리 MySQL).
"""

from datetime import datetime, timedelta

from sqlalchemy.dialects import mysql

from app.services import data_retention as retention
from app.services import guest_play_purge as gp
from scripts import purge_retention_data as cli

NOW = datetime(2026, 12, 20, 3, 0, 0)


def test_task_is_appended_after_the_existing_six_and_retries_like_auth_tasks():
    assert retention.TASKS[6] == retention.TASK_GUEST_PLAY_PURGE == "guest_play_purge"
    assert len(retention.TASKS) == 8  # 3D 가 소셜 온보딩 파기를 여덟째로 덧붙였다
    assert "guest_play_purge" in retention.RETRYING_TASKS
    # 기존 3종은 그대로 한 번만
    assert not set(retention.TASKS[:3]) & set(retention.RETRYING_TASKS)
    assert retention._RUNNERS["guest_play_purge"] is gp.purge_batch


def test_retention_policy_values():
    assert gp.PLAY_RETENTION == timedelta(days=30)
    assert gp.UNPLAYED_GUEST_RETENTION == timedelta(days=44)  # GUEST-D3: 14 + 30
    assert gp.cutoff(NOW) == NOW - timedelta(days=30)


def _sql(expression) -> str:
    return str(
        expression.compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def test_session_target_condition_is_pure_guest_non_null_inclusive_boundary_and_inactive_guest():
    sql = _sql(gp.session_target_condition(NOW))
    for part in (
        "play_sessions.owner_user_id IS NULL",
        "play_sessions.owner_anonymous_session_id IS NOT NULL",
        "play_sessions.last_played_at IS NOT NULL",
        "play_sessions.last_played_at <= '2026-11-20 03:00:00'",  # GUEST-D4 `<=`
        "guest_sessions.revoked_at IS NULL AND guest_sessions.expires_at > '2026-12-20 03:00:00'",
    ):
        assert part in sql
    assert "updated_at" not in sql and "created_at" not in sql


def test_unplayed_guest_condition_uses_issue_plus_44_days_and_no_references():
    sql = _sql(gp.unplayed_guest_condition(NOW))
    assert "guest_sessions.created_at <= '2026-11-06 03:00:00'" in sql
    assert "guest_sessions.expires_at <= '2026-11-20 03:00:00'" in sql
    assert "guest_session_transfers.guest_session_id = guest_sessions.id" in sql
    assert (
        "play_sessions.owner_anonymous_session_id = guest_sessions.anonymous_session_id"
        in sql
    )


def _plan(details=None, task="guest_play_purge"):
    return retention.TaskPlan(task, 3, details=details)


def test_existing_task_lines_are_unchanged_and_guest_line_has_table_counts():
    old = retention.TaskPlan("inquiry_ip", 2)
    assert cli._plan_line(old) == "  task=inquiry_ip status=DRY_RUN targets=2 changed=0"
    line = cli._plan_line(_plan((("play_sessions", 3), ("interaction_events", 9))))
    assert line == (
        "  task=guest_play_purge status=DRY_RUN targets=3 changed=0 "
        "expected_play_sessions=3 expected_interaction_events=9"
    )
    done = retention.TaskResult(
        "guest_play_purge",
        3,
        3,
        1,
        details=(("play_sessions", 3), ("kept_guest_sessions", 1)),
    )
    assert cli._result_line(done) == (
        "  task=guest_play_purge status=OK targets=3 processed=3 batches=1 error=None "
        "play_sessions=3 kept_guest_sessions=1"
    )
    plain = retention.TaskResult("audit_log_purge", 1, 1, 1)
    assert cli._result_line(plain) == (
        "  task=audit_log_purge status=OK targets=1 processed=1 batches=1 error=None"
    )


def test_identifier_only_commit_counts_as_partial_not_fail():
    only_ids = retention.TaskResult(
        "guest_play_purge",
        0,
        0,
        1,
        error_code="OperationalError",
        details=(
            ("play_sessions", 0),
            ("guest_sessions", 2),
            ("kept_guest_sessions", 1),
        ),
    )
    assert cli._result_status(only_ids) == "PARTIAL"
    nothing = retention.TaskResult(
        "guest_play_purge",
        0,
        error_code="OperationalError",
        details=(
            ("play_sessions", 0),
            ("kept_guest_sessions", 4),
        ),  # 남긴 수만으로는 처리가 아니다
    )
    assert cli._result_status(nothing) == "FAIL"


def test_result_and_plan_keys():
    assert gp.RESULT_KEYS[:6] == gp.DELETED_KEYS
    assert set(gp.PLAN_KEYS) == {
        *gp.DELETED_KEYS,
        "protected_null_last_played",
        "protected_null_backfill_missing",
        "protected_recent",
        "protected_active_guest",
    }


def test_each_retention_module_imports_first_without_a_cycle():
    """모듈마다 새 프로세스에서 맨 먼저 가져와도 순환 가져오기가 없다(12/02 3E — 파기 계획이 백필 정의를 가져오며 생긴 순환을 막는다)."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "DB_HOST": "127.0.0.1",
        "DB_PORT": "1",
        "DB_USER": "unit_test_dummy",
        "DB_PASSWORD": "unit_test_dummy",
        "DB_NAME": "unit_test_unreachable",
    }
    for module in (
        "app.services.guest_play_purge",
        "app.services.play_activity",
        "app.services.play_activity_backfill",
        "app.services.data_retention",
        "scripts.purge_retention_data",
        "scripts.backfill_last_played_at",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", f"import {module}"],
            cwd=backend,
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, (module, proc.stderr[-400:])

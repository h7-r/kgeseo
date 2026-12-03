"""회차 마지막 플레이 시각(`play_sessions.last_played_at`, GUEST-D1 · 12/02) — DB 없이 보는 것.

모델 · 마이그레이션(오프라인 SQL) · 기록 함수의 되돌아가지 않음. 실제 요청 경로 · 트랜잭션 · 동시성은
`test_play_activity_mysql.py`(격리 MySQL)가 본다.
"""

import io
from datetime import datetime, timedelta

from alembic.script import ScriptDirectory
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import DATETIME

from alembic import command
from app.models.play_session import PlaySession
from app.services import play_activity
from app.services.play_activity import touch_locked_play_session
from tests.test_play_session_content_pin import alembic_config

REVISION = "4efc37c15f8c"
PREVIOUS = "b7e4c2a9d1f3"
INDEX = "ix_play_sessions_owner_anon_last_played"
T = datetime(2026, 12, 2, 3, 0, 0, 123456)


def test_model_column_is_nullable_datetime6_with_guest_purge_index() -> None:
    column = PlaySession.__table__.c.last_played_at
    assert column.nullable is True
    assert isinstance(column.type, DATETIME) and column.type.fsp == 6
    assert column.server_default is None and column.default is None
    index = {ix.name: ix for ix in PlaySession.__table__.indexes}[INDEX]
    assert [c.name for c in index.columns] == [
        "owner_anonymous_session_id",
        "last_played_at",
    ]
    # 기존 단일 열 색인(FK 용)은 그대로
    assert "ix_play_sessions_owner_anonymous_session_id" in {
        ix.name for ix in PlaySession.__table__.indexes
    }


def test_revision_is_the_single_head_on_top_of_password_reset() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert script.get_heads() == [REVISION]
    assert script.get_revision(REVISION).down_revision == PREVIOUS


def test_offline_sql_adds_nullable_column_and_online_index_without_backfill() -> None:
    up = io.StringIO()
    command.upgrade(alembic_config(up), f"{PREVIOUS}:{REVISION}", sql=True)
    down = io.StringIO()
    command.downgrade(alembic_config(down), f"{REVISION}:{PREVIOUS}", sql=True)
    up_sql, down_sql = up.getvalue(), down.getvalue()

    # NULL 허용(NOT NULL 없음) · 기본값 없음
    assert "ALTER TABLE play_sessions ADD COLUMN last_played_at DATETIME(6);" in up_sql
    assert (
        f"ALTER TABLE play_sessions ADD INDEX {INDEX} "
        "(owner_anonymous_session_id, last_played_at), ALGORITHM=INPLACE, LOCK=NONE"
    ) in up_sql
    # 기존 행은 NULL 그대로 — 추정 시각을 채우는 UPDATE · 기본값이 없다
    body = up_sql.split(f"-- Running upgrade {PREVIOUS} -> {REVISION}")[1]
    assert "UPDATE" not in body.upper().replace("UPDATE ALEMBIC_VERSION", "")
    assert "DEFAULT" not in body.upper()
    assert f"DROP INDEX {INDEX} ON play_sessions" in down_sql
    assert "ALTER TABLE play_sessions DROP COLUMN last_played_at" in down_sql


def test_locked_touch_sets_null_and_only_moves_forward() -> None:
    row = PlaySession(id="s")
    touch_locked_play_session(row, T)
    assert row.last_played_at == T
    touch_locked_play_session(
        row, T - timedelta(microseconds=1)
    )  # 잠금 대기 뒤 늦게 온 이른 시각
    assert row.last_played_at == T
    touch_locked_play_session(row, T)  # 같은 시각
    assert row.last_played_at == T
    touch_locked_play_session(row, T + timedelta(seconds=1))
    assert row.last_played_at == T + timedelta(seconds=1)


def test_unlocked_touch_is_a_conditional_update_on_the_db_value() -> None:
    captured = []

    class Db:
        async def execute(self, statement):
            captured.append(statement)

    import asyncio

    asyncio.run(play_activity.touch_play_session(Db(), "sid", T))
    (statement,) = captured
    sql = str(
        statement.compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert sql.startswith("UPDATE play_sessions SET last_played_at=")
    assert (
        "WHERE play_sessions.id = 'sid' AND (play_sessions.last_played_at IS NULL OR "
        in sql
    )
    assert "play_sessions.last_played_at < '2026-12-02 03:00:00.123456'" in sql
    assert statement.get_execution_options()["synchronize_session"] is False

"""② 초기 행 확보 UPSERT(PM · 해랑 11/30) — DB 없이 문장 모양 · SQLite 의미 · 파기 조건과의 관계를 본다.

실제 MySQL 의미(대입 순서 포함)는 `test_password_reset_verify_upsert_mysql.py`.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session

from app.models.password_reset import PasswordResetVerifyThrottle
from app.services import data_retention as retention
from app.services import password_reset

NOW = datetime(2026, 12, 1, 3, 0, 0)
US = timedelta(microseconds=1)
DAY = password_reset.VERIFY_WINDOW

# (이름, 창 시작(NOW 기준), 잠금 끝(NOW 기준 · None=NULL), 되돌리는가)
CASES = [
    ("day_minus_1us", -DAY + US, None, False),
    ("exactly_day", -DAY, None, True),
    ("day_plus_1us", -DAY - US, None, True),
    ("old_lock_ended", -2 * DAY, -US, True),
    ("old_lock_ends_now", -2 * DAY, timedelta(0), True),
    ("old_still_locked", -2 * DAY, US, False),
    ("old_locked_long", -3 * DAY, DAY, False),
    ("active_window_locked", -timedelta(hours=1), timedelta(hours=23), False),
    ("active_window", -timedelta(minutes=5), None, False),
]


def test_mysql_assignment_order_keeps_condition_columns_last():
    sql = str(
        password_reset.verify_row_upsert("mysql", "k", NOW).compile(
            dialect=mysql.dialect()
        )
    )
    tail = sql.split("ON DUPLICATE KEY UPDATE", 1)[1]
    positions = [
        tail.index(f" {col} = CASE")
        for col in ("failed_count", "locked_until", "window_started_at")
    ]
    assert positions == sorted(positions)
    assert tail.count("CASE WHEN") == 3  # 세 열 모두 같은 조건으로만 바뀐다
    assert sql.startswith("INSERT INTO password_reset_verify_throttles")
    assert "IGNORE" not in sql


def test_unknown_dialect_is_refused():
    with pytest.raises(NotImplementedError):
        password_reset.verify_row_upsert("postgresql", "k", NOW)


@pytest.fixture
def sqlite_db():
    engine = create_engine("sqlite://")
    PasswordResetVerifyThrottle.__table__.create(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def _row(db, key):
    return db.execute(
        select(
            PasswordResetVerifyThrottle.failed_count,
            PasswordResetVerifyThrottle.window_started_at,
            PasswordResetVerifyThrottle.locked_until,
        ).where(PasswordResetVerifyThrottle.key_hash == key)
    ).one()


@pytest.mark.parametrize(("name", "started", "locked", "resets"), CASES)
def test_sqlite_upsert_resets_only_expired_unlocked_rows(
    sqlite_db, name, started, locked, resets
):
    before = (7, NOW + started, None if locked is None else NOW + locked)
    sqlite_db.add(
        PasswordResetVerifyThrottle(
            key_hash=name,
            failed_count=before[0],
            window_started_at=before[1],
            locked_until=before[2],
        )
    )
    sqlite_db.commit()
    sqlite_db.execute(password_reset.verify_row_upsert("sqlite", name, NOW))
    sqlite_db.commit()
    assert _row(sqlite_db, name) == ((0, NOW, None) if resets else before)


def test_sqlite_upsert_creates_a_missing_row(sqlite_db):
    sqlite_db.execute(password_reset.verify_row_upsert("sqlite", "new", NOW))
    sqlite_db.commit()
    assert _row(sqlite_db, "new") == (0, NOW, None)


@pytest.mark.parametrize(("name", "started", "locked", "resets"), CASES)
def test_purge_and_upsert_use_the_same_condition(
    sqlite_db, name, started, locked, resets
):
    """PM 11/30 통일: 코드 확인 실패 집계의 파기 조건 = ② 초기 UPSERT 의 되돌림 조건(정확히 1일 · 잠금 끝 = now 포함).
    파기가 지우는 행은 ② 도 새 창으로 되돌리는 행이고, 걸린 잠금은 둘 다 건드리지 않는다. UPSERT 를 마친 행은 같은 기준 시각의 파기 대상이 아니다."""
    sqlite_db.add(
        PasswordResetVerifyThrottle(
            key_hash=name,
            failed_count=3,
            window_started_at=NOW + started,
            locked_until=None if locked is None else NOW + locked,
        )
    )
    sqlite_db.commit()

    def matches(condition) -> bool:
        return (
            sqlite_db.scalar(
                select(PasswordResetVerifyThrottle.key_hash).where(
                    PasswordResetVerifyThrottle.key_hash == name, condition
                )
            )
            is not None
        )

    purge = matches(retention.password_reset_verify_throttle_purge_condition(NOW))
    upsert = matches(password_reset.verify_window_expired(NOW))
    assert purge == upsert == resets
    sqlite_db.execute(password_reset.verify_row_upsert("sqlite", name, NOW))
    sqlite_db.commit()
    assert not matches(retention.password_reset_verify_throttle_purge_condition(NOW))


# ---------------------------------------------------------------- Python 판정 · 실패 집계의 방어적 초기화(해랑 리뷰 11/30)


def _row_obj(count, started, locked):
    return PasswordResetVerifyThrottle(
        key_hash="k", failed_count=count, window_started_at=started, locked_until=locked
    )


@pytest.mark.parametrize(("name", "started", "locked", "resets"), CASES)
def test_python_predicate_matches_the_upsert_and_purge_conditions(
    sqlite_db, name, started, locked, resets
):
    """세 판정(Python `_window_ended_and_unlocked` · SQL UPSERT 조건 · SQL 파기 조건)이 경계값마다 같다."""
    row = _row_obj(3, NOW + started, None if locked is None else NOW + locked)
    assert password_reset._window_ended_and_unlocked(row, NOW) == resets
    sqlite_db.add(
        PasswordResetVerifyThrottle(
            key_hash=name,
            failed_count=3,
            window_started_at=row.window_started_at,
            locked_until=row.locked_until,
        )
    )
    sqlite_db.commit()
    key = PasswordResetVerifyThrottle.key_hash == name
    for condition in (
        password_reset.verify_window_expired(NOW),
        retention.password_reset_verify_throttle_purge_condition(NOW),
    ):
        hit = sqlite_db.scalar(
            select(PasswordResetVerifyThrottle.key_hash).where(key, condition)
        )
        assert (hit is not None) == resets


def test_defensive_reset_uses_the_same_condition_and_warns(monkeypatch, caplog):
    """지금 흐름에서는 닿지 않는 방어 분기 — 닿으면 새 창 · 실패 1 로 세고 경고 한 줄(값 · 키 없음)."""
    caplog.set_level("WARNING", logger=password_reset.__name__)
    # alembic 의 fileConfig 가 같은 프로세스에서 먼저 돌면 이미 만든 로거를 끈다(시험 순서 탓 · test_password_reset 과 같은 처리) — 이 시험 동안만 켠다
    monkeypatch.setattr(password_reset.logger, "disabled", False)
    row = _row_obj(7, NOW - DAY, None)  # 정확히 1일 · 잠금 없음 → 되돌림 대상
    password_reset._count_verify_failure(row, NOW)
    assert (row.failed_count, row.window_started_at, row.locked_until) == (1, NOW, None)
    assert [r.getMessage() for r in caplog.records] == [
        "password_reset_verify_window_reset_after_upsert"
    ]


@pytest.mark.parametrize(
    ("started", "locked"),
    [(-DAY + US, None), (-timedelta(hours=1), None)],
    ids=["day_minus_1us", "active_window"],
)
def test_active_window_counts_without_reset_or_warning(
    monkeypatch, caplog, started, locked
):
    caplog.set_level("WARNING", logger=password_reset.__name__)
    # alembic 의 fileConfig 가 같은 프로세스에서 먼저 돌면 이미 만든 로거를 끈다(시험 순서 탓 · test_password_reset 과 같은 처리) — 이 시험 동안만 켠다
    monkeypatch.setattr(password_reset.logger, "disabled", False)
    row = _row_obj(4, NOW + started, locked)
    password_reset._count_verify_failure(row, NOW)
    assert (row.failed_count, row.window_started_at, row.locked_until) == (
        5,
        NOW + started,
        None,
    )
    assert caplog.records == []


def test_old_window_with_an_active_lock_is_never_reset_or_shortened():
    """(지금 흐름에서는 `_is_locked` 가 먼저 거절하는 상태) 오래된 창 + 걸린 잠금: 되돌리지 않고, 20번째 실패도 잠금을 줄이지 않는다."""
    long_lock = NOW + 2 * DAY
    row = _row_obj(19, NOW - 3 * DAY, long_lock)
    password_reset._count_verify_failure(row, NOW)
    assert row.window_started_at == NOW - 3 * DAY  # 창 그대로
    assert row.failed_count == 20
    assert row.locked_until == long_lock  # 창 시작 + 1일(과거)로 줄지 않았다


def test_twentieth_failure_locks_until_window_end_with_positive_retry_after():
    window = NOW - timedelta(hours=1)
    row = _row_obj(18, window, None)
    password_reset._count_verify_failure(row, NOW)
    assert (row.failed_count, row.locked_until) == (19, None)
    password_reset._count_verify_failure(row, NOW)
    assert (row.failed_count, row.locked_until) == (20, window + DAY)
    assert password_reset._is_locked(row, NOW)
    assert password_reset._locked_error(row, NOW).retry_after_sec == 23 * 3600
    # 잠금 끝 1μs 전 — 올림으로 1초(0 이 되지 않는다), 정각 — 잠기지 않는다
    assert password_reset._locked_error(row, window + DAY - US).retry_after_sec == 1
    assert not password_reset._is_locked(row, window + DAY)
    assert not password_reset._is_locked(row, window + DAY + US)

"""보존 기간 파기(1차) 단위 테스트 — CLI 안전 장치 · 출력 · 조건 경계(SQLite).

실제 배치 · 트랜잭션 · 감사 기록 달력 1년(MySQL 함수) · CASCADE 는 tests/test_data_retention_mysql.py 가 격리 MySQL 로 본다.
데이터는 모두 가상 값이다.
"""

import asyncio
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import DateTime, create_engine, literal, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import Base
from app.models.app_user import AppUser
from app.models.inquiry import Inquiry, InquiryReply
from app.services import data_retention as retention
from scripts import purge_retention_data as cli

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 13, 3, 0, 0)  # 가상 기준 시각(UTC naive)
SECRET = "secret-value-that-must-not-print"


# ---------------------------------------------------------------- 정책 상수 · 경계


def test_purge_at_is_new_year_kst_in_utc():
    expected = datetime(2027, 1, 1, 0, 0, tzinfo=KST).astimezone(timezone.utc)
    assert retention.INQUIRY_PURGE_AT == expected.replace(tzinfo=None)
    assert retention.INQUIRY_PURGE_AT == datetime(2026, 12, 31, 15, 0, 0)


@pytest.mark.parametrize(
    ("now", "due"),
    [
        (datetime(2026, 12, 31, 14, 59, 59, 999999), False),
        (datetime(2026, 12, 31, 15, 0, 0), True),  # 정각부터
        (datetime(2027, 1, 5), True),
        (datetime(2026, 11, 26), False),
    ],
)
def test_purge_is_due_only_from_the_purge_instant(now, due):
    assert retention.purge_is_due(now) is due


def test_inquiry_ip_retention_is_thirty_days():
    assert retention.INQUIRY_IP_RETENTION == timedelta(days=30)


@pytest.fixture
def sqlite():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[AppUser.__table__, Inquiry.__table__, InquiryReply.__table__],
    )
    with Session(engine) as session:
        yield session


def _inquiry(seq: int, created_at: datetime, ip: str | None = "198.51.100.7"):
    return Inquiry(
        seq=seq,
        id=str(uuid4()),
        number=f"Q-{seq}",
        email=f"user{seq}@example.invalid",
        category="etc",
        title="(가상) 제목",
        body="(가상) 본문",
        status="open",
        priority="normal",
        client_ip=ip,
        created_at=created_at,
        updated_at=created_at,
    )


def test_inquiry_ip_condition_boundaries(sqlite):
    cutoff = NOW - timedelta(days=30)
    rows = {
        1: cutoff + timedelta(microseconds=1),  # 30일 미만 → 유지
        2: cutoff,  # 정확히 30일 → 파기
        3: cutoff - timedelta(days=1),  # 30일 초과 → 파기
    }
    sqlite.add_all(_inquiry(seq, at) for seq, at in rows.items())
    sqlite.add(_inquiry(4, cutoff - timedelta(days=5), ip=None))  # 이미 NULL → 제외
    sqlite.commit()
    picked = sqlite.scalars(
        select(Inquiry.seq).where(retention.inquiry_ip_condition(NOW))
    ).all()
    assert sorted(picked) == [2, 3]


@pytest.fixture
def db_clock_at(monkeypatch):
    """종료 파기 문장이 다시 보는 DB 서버 시계를 가상 값으로(SQLite 에는 UTC_TIMESTAMP 가 없다)."""

    def install(moment: datetime):
        monkeypatch.setattr(retention, "db_clock", lambda: literal(moment, DateTime()))

    return install


def test_inquiry_purge_condition_boundaries(sqlite, db_clock_at):
    at = retention.INQUIRY_PURGE_AT
    db_clock_at(at)
    sqlite.add_all(
        [
            _inquiry(1, at - timedelta(microseconds=1)),  # 직전 → 파기
            _inquiry(2, at),  # 정각 → 보존(정책 미정)
            _inquiry(3, at + timedelta(hours=1)),  # 이후 → 보존
            _inquiry(4, datetime(2026, 11, 13)),
        ]
    )
    sqlite.commit()
    picked = sqlite.scalars(
        select(Inquiry.seq).where(retention.inquiry_purge_condition())
    ).all()
    assert sorted(picked) == [1, 4]
    # DB 서버 시계가 아직 종료 시각 전이면 넘겨받은 시각과 상관없이 문장이 아무것도 고르지 않는다
    db_clock_at(at - timedelta(microseconds=1))
    assert (
        sqlite.scalars(
            select(Inquiry.seq).where(retention.inquiry_purge_condition())
        ).all()
        == []
    )


@pytest.mark.parametrize("size", [0, -1, retention.MAX_BATCH_SIZE + 1, True, 1.5])
def test_batch_size_bounds_are_enforced(size):
    with pytest.raises(ValueError):
        retention.check_batch_size(size)


@pytest.mark.parametrize("size", [1, retention.MAX_BATCH_SIZE])
def test_batch_size_edges_are_accepted(size):
    retention.check_batch_size(size)


def test_run_task_skips_purge_before_the_instant_without_opening_db():
    result = asyncio.run(
        retention.run_task(
            _boom_sessions,
            retention.TASK_INQUIRY_PURGE,
            retention.INQUIRY_PURGE_AT - timedelta(seconds=1),
        )
    )
    assert (result.skipped, result.processed, result.error_code) == (
        retention.SKIP_BEFORE_PURGE_AT,
        0,
        None,
    )


# ---------------------------------------------------------------- CLI 안전 장치


def _boom_sessions():
    raise AssertionError("DB session must not be opened")


class _Engine:
    disposed = 0

    async def dispose(self):
        _Engine.disposed += 1


class _Row:
    def __init__(self, values):
        self.values = values

    def one(self):
        return self.values

    def scalar(self):
        return self.values[0]


LOCK_OWNER = 4242  # 가짜 잠금 연결 ID(출력에 나오면 안 된다)


class _FakeLockConnection:
    def __init__(self, lock_state):
        self.lock_state = lock_state

    async def invalidate(self):
        self.lock_state.setdefault("events", []).append("invalidate")
        if isinstance(self.lock_state.get("invalidate_error"), Exception):
            raise self.lock_state["invalidate_error"]


class _IdentitySession:
    """`SELECT DATABASE(), UTC_TIMESTAMP(6)` 와 실행 잠금(GET_LOCK · CONNECTION_ID · IS_USED_LOCK · RELEASE_LOCK)에만 답하는 가짜 세션.

    lock_state: get(GET_LOCK 반환) · release(RELEASE_LOCK 반환 — 예외면 던진다) · checks(확인마다 돌려줄 (보유자, 지금 연결) 또는 예외 목록 —
    다 쓰면 보유 중) · owner(CONNECTION_ID 반환 또는 예외) · log(get/release 기록) · events(check · invalidate · close 기록)."""

    def __init__(self, database, server_now, lock_state=None):
        self.database, self.server_now = database, server_now
        self.lock_state = (
            lock_state if lock_state is not None else {"get": 1, "log": []}
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def connection(self):
        return _FakeLockConnection(self.lock_state)

    def _answer(self, key, default):
        value = self.lock_state.get(key, default)
        if isinstance(value, Exception):
            raise value
        return value

    async def execute(self, statement, params=None):
        sql = str(statement)
        state = self.lock_state
        if "IS_USED_LOCK" in sql:
            state.setdefault("events", []).append("check")
            queued = state.setdefault("checks", [])
            answer = queued.pop(0) if queued else (LOCK_OWNER, LOCK_OWNER)
            if isinstance(answer, Exception):
                raise answer
            return _Row(answer)
        if "CONNECTION_ID()" in sql:
            return _Row((self._answer("owner", LOCK_OWNER),))
        if "GET_LOCK" in sql or "RELEASE_LOCK" in sql:
            kind = "get" if "GET_LOCK" in sql else "release"
            state["log"].append((kind, params["name"]))
            if kind == "get":
                return _Row((self._answer("get", 1),))
            return _Row((self._answer("release", 1),))
        assert "SELECT DATABASE(), UTC_TIMESTAMP(6)" in sql
        return _Row((self.database, self.server_now))

    async def rollback(self):
        pass

    async def close(self):
        self.lock_state.setdefault("events", []).append("close")
        if isinstance(self.lock_state.get("close_error"), Exception):
            raise self.lock_state["close_error"]


class _FailingSession(_IdentitySession):
    def __init__(self, error):
        self.error = error

    async def execute(self, statement, params=None):
        raise self.error


@pytest.fixture
def harness(monkeypatch):
    """CLI 가 쓰는 DB · 시계 · 서비스를 가짜로 바꾸고 호출을 기록한다."""
    import app.db.session as session_module

    calls: dict[str, list] = {"plan": [], "run_all": [], "clock": [], "tasks": []}
    state = {
        "database": settings.db_name,
        "server_now": NOW,
        "app_now": NOW,
        "results": None,
        "lock": {"get": 1, "log": []},
    }

    def sessions():
        if isinstance(state["server_now"], Exception):
            return _FailingSession(state["server_now"])
        return _IdentitySession(state["database"], state["server_now"], state["lock"])

    def clock():
        calls["clock"].append(state["app_now"])
        return state["app_now"]

    async def fake_plan(db, now):
        calls["plan"].append(now)
        return [
            retention.TaskPlan(retention.TASK_INQUIRY_IP, 3),
            retention.TaskPlan(retention.TASK_AUDIT_LOG_PURGE, 0),
            retention.TaskPlan(
                retention.TASK_INQUIRY_PURGE,
                2,
                skipped=retention.SKIP_BEFORE_PURGE_AT,
                replies=5,
            ),
        ]

    async def fake_run_all(sessions_arg, now, *, batch_size, tasks, lock_check=None):
        calls["run_all"].append((now, batch_size))
        calls["tasks"].append(tasks)
        calls.setdefault("lock_check", []).append(lock_check)
        return state["results"] or [
            retention.TaskResult(retention.TASK_INQUIRY_IP, 3, 3, 1),
            retention.TaskResult(retention.TASK_AUDIT_LOG_PURGE, 0, 0, 0),
            retention.TaskResult(
                retention.TASK_INQUIRY_PURGE,
                None,
                skipped=retention.SKIP_BEFORE_PURGE_AT,
            ),
        ]

    monkeypatch.setattr(session_module, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(session_module, "engine", _Engine())
    monkeypatch.setattr(retention, "current_time", clock)
    monkeypatch.setattr(retention, "plan", fake_plan)
    monkeypatch.setattr(retention, "run_all", fake_run_all)
    return calls, state


@pytest.fixture
def no_db(monkeypatch):
    import app.db.session as session_module

    monkeypatch.setattr(session_module, "AsyncSessionLocal", _boom_sessions)
    monkeypatch.setattr(session_module, "engine", _Engine())


@pytest.mark.parametrize(
    "argv",
    [
        ["--execute"],
        ["--execute", "--confirm", ""],
        ["--execute", "--confirm", f"{settings.db_name}-mismatch"],
        ["--execute", "--confirm", settings.db_name.upper() + "X"],
        ["--confirm", settings.db_name],  # --execute 없이 확인 값만
    ],
)
def test_missing_or_wrong_confirm_stops_before_opening_db(no_db, argv, capsys):
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "사용 오류" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--now", "2027-01-02T00:00:00"],  # 시각을 바꾸는 옵션은 없다
        ["--exec"],  # 줄임 옵션 거부
        ["--execute", "--conf", "x"],
        ["--batch-size", "0"],
        ["--batch-size", str(retention.MAX_BATCH_SIZE + 1)],
        ["--batch-size", "abc"],
        ["--unknown"],
    ],
)
def test_bad_options_stop_before_opening_db(no_db, argv, capsys):
    assert cli.main(argv) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert "사용 오류" in err and "2027-01-02" not in err


def test_connected_db_that_differs_from_settings_changes_nothing(harness, capsys):
    calls, state = harness
    state["database"] = "some_other_db"
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_USAGE
    assert calls["plan"] == [] and calls["run_all"] == []
    assert "확인 실패" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("skew", "code"),
    [
        (cli.MAX_CLOCK_SKEW + timedelta(seconds=1), cli.EXIT_USAGE),
        (-(cli.MAX_CLOCK_SKEW + timedelta(seconds=1)), cli.EXIT_USAGE),
        (cli.MAX_CLOCK_SKEW, cli.EXIT_OK),
    ],
)
def test_clock_skew_against_db_server_blocks_execution(harness, skew, code, capsys):
    calls, state = harness
    state["server_now"] = NOW + skew
    assert cli.main(["--execute", "--confirm", settings.db_name]) == code
    assert len(calls["run_all"]) == (1 if code == cli.EXIT_OK else 0)


AT = retention.INQUIRY_PURGE_AT
SEC = timedelta(seconds=1)


@pytest.mark.parametrize(
    ("app_now", "server_now", "due"),
    [
        (AT - 2 * SEC, AT - SEC, False),  # 둘 다 종료 시각 전
        (AT + SEC, AT - SEC, False),  # 이 PC 시계만 지남
        (AT - SEC, AT + SEC, False),  # DB 서버 시계만 지남
        (AT, AT, True),  # 둘 다 정각
        (AT + 2 * SEC, AT + SEC, True),  # 둘 다 지남
    ],
)
def test_purge_opens_only_when_both_clocks_reached_the_instant(
    harness, app_now, server_now, due
):
    calls, state = harness
    state["app_now"], state["server_now"] = app_now, server_now
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_OK
    [(now, _)] = calls["run_all"]
    # 기준 시각은 두 시계 중 이른 쪽 하나 — 정기 파기도 같은 값을 쓴다
    assert now == min(app_now, server_now)
    assert retention.purge_is_due(now) is due


@pytest.mark.parametrize("server_now", [None, "2027-01-01 00:00:00"])
def test_unreadable_db_clock_changes_nothing(harness, server_now, capsys):
    calls, state = harness
    state["server_now"] = server_now
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_USAGE
    assert calls["plan"] == [] and calls["run_all"] == []
    assert "확인 실패" in capsys.readouterr().err


def test_failed_clock_query_changes_nothing_and_hides_details(harness, capsys):
    calls, state = harness
    state["server_now"] = OperationalError(
        f"SELECT ... '{SECRET}'", {"p": SECRET}, Exception(SECRET)
    )
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_USAGE
    captured = capsys.readouterr()
    assert calls["plan"] == [] and calls["run_all"] == []
    assert "확인 실패" in captured.err and "OperationalError" in captured.err
    assert SECRET not in captured.out + captured.err


def test_dry_run_counts_only_and_uses_one_fixed_time(harness, capsys):
    calls, _ = harness
    assert cli.main([]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert calls["run_all"] == []
    assert calls["plan"] == [NOW] and calls["clock"] == [NOW]
    assert f"[DRY-RUN] db={settings.db_name} now=2026-12-13T03:00:00Z" in out
    lines = out.splitlines()
    assert "  task=inquiry_ip status=DRY_RUN targets=3 changed=0" in lines
    assert "  task=audit_log_purge status=DRY_RUN targets=0 changed=0" in lines  # 0건
    # 종료 시각 전: 대상 건수(문의 · 답변 따로)와 건너뛴 사유를 함께, 변경은 0
    assert (
        "  task=inquiry_purge status=SKIPPED targets=2 replies=5 changed=0 "
        "reason=before_purge_at purge_at=2026-12-31T15:00:00Z"
    ) in lines
    assert "[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)" in lines


def test_execute_passes_the_fixed_time_and_batch_size(harness, capsys):
    calls, _ = harness
    argv = ["--execute", "--confirm", settings.db_name, "--batch-size", "7"]
    assert cli.main(argv) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert calls["run_all"] == [(NOW, 7)] and calls["clock"] == [NOW]
    assert "task=inquiry_ip status=OK targets=3 processed=3 batches=1" in out
    assert "[OK]" in out


def test_partial_and_total_failures_are_told_apart(harness, capsys):
    _, state = harness
    state["results"] = [
        # 앞 묶음 4건은 확정된 뒤 실패 → 부분 실패
        retention.TaskResult(
            retention.TASK_INQUIRY_IP, 10, 4, 2, error_code="OperationalError"
        ),
        # 하나도 처리하지 못하고 실패 → 실패
        retention.TaskResult(
            retention.TASK_AUDIT_LOG_PURGE, 3, 0, 0, error_code="OperationalError"
        ),
        retention.TaskResult(
            retention.TASK_INQUIRY_PURGE, 2, skipped=retention.SKIP_BEFORE_PURGE_AT
        ),
    ]
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_DB_ERROR
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert (
        "  task=inquiry_ip status=PARTIAL targets=10 processed=4 batches=2 "
        "error=OperationalError"
    ) in lines
    assert (
        "  task=audit_log_purge status=FAIL targets=3 processed=0 batches=0 "
        "error=OperationalError"
    ) in lines
    assert (
        "  task=inquiry_purge status=SKIPPED targets=2 changed=0 "
        "reason=before_purge_at purge_at=2026-12-31T15:00:00Z"
    ) in lines
    assert "[OK]" not in captured.out
    assert (
        "[FAIL] 실패한 작업: inquiry_ip(PARTIAL), audit_log_purge(FAIL)" in captured.err
    )


def test_dry_run_db_error_prints_only_the_error_type(harness, monkeypatch, capsys):
    async def failing_plan(db, now):
        raise OperationalError(
            f"SELECT ... '{SECRET}'", {"p": SECRET}, Exception(SECRET)
        )

    monkeypatch.setattr(retention, "plan", failing_plan)
    assert cli.main([]) == cli.EXIT_DB_ERROR
    captured = capsys.readouterr()
    assert "[FAIL] DB 오류: OperationalError" in captured.err
    assert SECRET not in captured.out + captured.err


def test_db_error_prints_only_the_error_type(harness, monkeypatch, capsys):
    async def failing_run_all(*args, **kwargs):
        raise OperationalError(
            f"UPDATE ... '{SECRET}'", {"p": SECRET}, Exception(SECRET)
        )

    monkeypatch.setattr(retention, "run_all", failing_run_all)
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_DB_ERROR
    captured = capsys.readouterr()
    assert "[FAIL] DB 오류: OperationalError" in captured.err
    assert SECRET not in captured.out + captured.err


def test_cli_has_no_time_option_in_help(capsys):
    with pytest.raises(SystemExit):
        cli.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--now" not in out and "--execute" in out and "--confirm" in out


# ---------------------------------------------------------------- 작업 고정(--tasks) · 실행 잠금


def test_check_tasks_returns_canonical_order_and_rejects_bad_lists():
    assert retention.check_tasks(["inquiry_purge", "inquiry_ip"]) == (
        retention.TASK_INQUIRY_IP,
        retention.TASK_INQUIRY_PURGE,
    )
    for bad in ([], ["inquiry_ip", "inquiry_ip"], ["password_reset_codes"]):
        with pytest.raises(ValueError):
            retention.check_tasks(bad)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "inquiry_ip,inquiry_ip",
        "inquiry_ip,login_throttles",  # 아직 없는 작업 이름
        "audit_ip_ua",  # 옛 작업 이름
        ",",
    ],
)
def test_bad_task_lists_stop_before_opening_db(no_db, value, capsys):
    argv = ["--execute", "--confirm", settings.db_name, "--tasks", value]
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "--tasks" in capsys.readouterr().err


def test_execute_runs_only_the_pinned_tasks(harness, capsys):
    calls, state = harness
    state["results"] = [retention.TaskResult(retention.TASK_INQUIRY_IP, 3, 3, 1)]
    argv = ["--execute", "--confirm", settings.db_name, "--tasks", " inquiry_ip "]
    assert cli.main(argv) == cli.EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert calls["tasks"] == [(retention.TASK_INQUIRY_IP,)]
    assert "  task=audit_log_purge status=NOT_SELECTED changed=0" in lines
    assert "  task=inquiry_purge status=NOT_SELECTED changed=0" in lines


def test_execute_without_tasks_runs_every_current_task(harness, capsys):
    calls, _ = harness
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_OK
    # 기존 6종 전부(main 과 같은 범위). 신규 파기 2종은 이름을 적어야만 실행한다(12/02 STEP 20-2C-3E)
    assert calls["tasks"] == [retention.TASKS[:6]] == [retention.DEFAULT_EXECUTE_TASKS]
    lines = capsys.readouterr().out.splitlines()
    for task in retention.EXPLICIT_ONLY_TASKS:
        assert (
            f"  task={task} status=NOT_SELECTED changed=0 reason=explicit_tasks_required"
            in lines
        )
    assert sum("NOT_SELECTED" in line for line in lines) == 2


def test_new_purge_tasks_run_only_when_named(harness, capsys):
    calls, _ = harness
    argv = ["--execute", "--confirm", settings.db_name, "--tasks", "guest_play_purge"]
    assert cli.main(argv) == cli.EXIT_OK
    assert calls["tasks"] == [(retention.TASK_GUEST_PLAY_PURGE,)]
    capsys.readouterr()
    # dry-run 은 생략해도 8종 전부 센다(바꾸지 않는다)
    assert cli.parse_args([]).tasks == retention.TASKS


def test_dry_run_still_counts_tasks_that_are_not_selected(harness, capsys):
    calls, _ = harness
    assert cli.main(["--tasks", "inquiry_ip"]) == cli.EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert calls["run_all"] == []
    assert "  task=inquiry_ip status=DRY_RUN targets=3 changed=0" in lines
    # 고르지 않은 작업도 대상 건수는 보인다 — 스케줄에 넣기 전에 PM 이 검토할 수 있게
    assert "  task=audit_log_purge status=NOT_SELECTED targets=0 changed=0" in lines
    assert (
        "  task=inquiry_purge status=NOT_SELECTED targets=2 replies=5 changed=0"
        in lines
    )


def test_execute_takes_and_releases_the_db_lock(harness):
    calls, state = harness
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_OK
    lock = cli.LOCK_PREFIX + settings.db_name
    assert state["lock"]["log"] == [("get", lock), ("release", lock)]
    assert len(lock) <= 64


def test_busy_lock_stops_execution_without_changes(harness, capsys):
    """GET_LOCK = 0 — 다른 실행이 잡고 있다: 종료 코드 3 · 아무것도 바꾸지 않음 · 연결은 정상 반납."""
    calls, state = harness
    state["lock"]["get"] = 0
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_BUSY
    assert calls["run_all"] == []
    assert "다른 파기 실행이 진행 중" in capsys.readouterr().err
    assert "invalidate" not in state["lock"].get("events", [])


def test_lock_acquire_error_is_exit_4_not_busy(harness, capsys):
    """GET_LOCK = NULL — 다른 실행 때문이 아니라 획득 오류(PM 승인 D7, 예전 종료 코드 3): 종료 코드 4 · ACQUIRE_FAILED ·
    아무것도 바꾸지 않음 · 잠금을 쥐었는지 확신할 수 없는 연결은 버린다."""
    calls, state = harness
    state["lock"]["get"] = None
    assert cli.main(["--execute", "--confirm", settings.db_name]) == cli.EXIT_DB_ERROR
    err = capsys.readouterr().err
    assert calls["run_all"] == []
    assert "[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error" in err
    assert "다른 파기 실행이 진행 중" not in err
    assert state["lock"]["events"] == ["invalidate", "close"]


def test_dry_run_does_not_take_the_lock(harness):
    _, state = harness
    assert cli.main([]) == cli.EXIT_OK
    assert state["lock"]["log"] == []


def test_lock_name_fits_mysql_limit_for_long_db_names(harness, monkeypatch):
    _, state = harness
    long_name = "d" * 64
    monkeypatch.setattr(settings, "db_name", long_name)
    state["database"] = long_name
    assert cli.main(["--execute", "--confirm", long_name]) == cli.EXIT_OK
    assert all(len(name) <= 64 for _, name in state["lock"]["log"])


# ---------------------------------------------------------------- 신규 인증 데이터 3종(11/30 PM 확정)


def test_auth_tasks_follow_the_existing_three_in_order():
    assert retention.TASKS == (
        "inquiry_ip",
        "audit_log_purge",
        "inquiry_purge",
        "login_throttle_purge",
        "password_reset_code_purge",
        "password_reset_verify_throttle_purge",
        # 게스트 플레이 파기(12/02 STEP 20-2C-3C) — 기존 6종 뒤에 덧붙임(앞 6종 · 순서 불변)
        "guest_play_purge",
        # 소셜 온보딩 대기 행 파기(12/02 STEP 20-2C-3D) — 여덟째(앞 7종 · 순서 불변)
        "social_onboarding_purge",
    )
    assert retention.AUTH_TASKS == retention.TASKS[3:6]
    # 운영 --tasks 문자열로 거꾸로 나열해도 순서는 TASKS 그대로
    assert retention.check_tasks(reversed(retention.TASKS)) == retention.TASKS


def test_auth_retention_policy_values_cover_the_auth_service_windows():
    """보존 기간은 파기 서비스의 정책 상수다. 인증 서비스 내부 값은 시험에서만 대조한다(제품 코드는 가져다 쓰지 않는다)."""
    from app.services import password_reset, user_session

    day = timedelta(days=1)
    assert retention.LOGIN_THROTTLE_RETENTION == day
    assert retention.PASSWORD_RESET_CODE_RETENTION == day
    assert retention.PASSWORD_RESET_VERIFY_THROTTLE_RETENTION == day
    # 로그인 실패: 창(15분) + 잠금(실패 순간 + 15분) — 잠금은 창 시작 뒤 최대 30분에 끝난다
    assert retention.LOGIN_THROTTLE_RETENTION >= 2 * user_session.THROTTLE_WINDOW
    # 코드 확인 실패: 1일 창 · 잠금은 창 시작 + 1일
    assert (
        retention.PASSWORD_RESET_VERIFY_THROTTLE_RETENTION
        == password_reset.VERIFY_WINDOW
    )
    # 재설정 코드: 하루 발송 한도가 세는 기간(1일) · 요청 때 지우는 기간 이상, 코드 + 증표 수명보다 길다
    assert retention.PASSWORD_RESET_CODE_RETENTION >= password_reset.ROW_RETENTION
    assert retention.PASSWORD_RESET_CODE_RETENTION > (
        password_reset.CODE_LIFETIME + password_reset.TOKEN_LIFETIME
    )
    # 재시도할 MySQL 오류는 로그인 실패 기록과 같은 두 가지
    assert retention.RETRYABLE_MYSQL_ERRORS == user_session.RETRYABLE_MYSQL_ERRORS
    assert retention.AUTH_BATCH_ATTEMPTS == 3


@pytest.fixture
def auth_sqlite():
    from app.models.account_data import LoginThrottle
    from app.models.password_reset import (
        PasswordResetCode,
        PasswordResetVerifyThrottle,
    )

    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            AppUser.__table__,
            LoginThrottle.__table__,
            PasswordResetCode.__table__,
            PasswordResetVerifyThrottle.__table__,
        ],
    )
    with Session(engine) as session:
        yield session


US = timedelta(microseconds=1)
DAY = timedelta(days=1)

# (이름, window_started_at, locked_until, 지우는가)
THROTTLE_BOUNDARIES = [
    ("day_minus_1us", NOW - DAY + US, None, False),  # 아직 1일 안 지남
    ("exactly_day", NOW - DAY, None, False),  # 정확히 1일 — 「넘게」가 아니다
    ("day_plus_1us", NOW - DAY - US, None, True),
    ("old_unlocked_null", NOW - 3 * DAY, None, True),
    ("old_lock_ended", NOW - 3 * DAY, NOW - US, True),
    ("old_lock_ends_now", NOW - 3 * DAY, NOW, False),  # 잠금 만료 = now → 남긴다(`<`)
    ("old_still_locked", NOW - 3 * DAY, NOW + US, False),  # 창은 지났지만 잠김
    (
        "recent_locked",
        NOW - timedelta(minutes=5),
        NOW + timedelta(minutes=10),
        False,
    ),
]


# 코드 확인 실패 집계만: PM 11/30 통일로 ② 의 UPSERT 와 같은 경계(정확히 1일 · 잠금 끝 = now 포함)를 지운다.
# 로그인 실패 집계는 기존 경계(`<` · `<`) 그대로다. 위 표의 「지우는가」는 로그인 기준이다
VERIFY_INCLUSIVE = {"exactly_day", "old_lock_ends_now"}


def _pad(name: str, width: int) -> str:
    return f"{name:<{width}}"[:width]


@pytest.mark.parametrize("table", ["login", "verify"])
def test_auth_throttle_purge_condition_boundaries(auth_sqlite, table):
    from app.models.account_data import LoginThrottle
    from app.models.password_reset import PasswordResetVerifyThrottle

    model, condition = {
        "login": (LoginThrottle, retention.login_throttle_purge_condition),
        "verify": (
            PasswordResetVerifyThrottle,
            retention.password_reset_verify_throttle_purge_condition,
        ),
    }[table]
    for name, started, locked, _ in THROTTLE_BOUNDARIES:
        auth_sqlite.add(
            model(
                key_hash=_pad(name, 64),
                failed_count=3,
                window_started_at=started,
                locked_until=locked,
            )
        )
    auth_sqlite.commit()
    picked = auth_sqlite.scalars(select(model.key_hash).where(condition(NOW))).all()
    assert sorted(k.strip() for k in picked) == sorted(
        name
        for name, *_, doomed in THROTTLE_BOUNDARIES
        if doomed or (table == "verify" and name in VERIFY_INCLUSIVE)
    )


def test_password_reset_code_purge_condition_boundaries(auth_sqlite):
    from app.models.password_reset import PasswordResetCode

    user_id = str(uuid4())
    minutes = timedelta(minutes=1)
    rows = {
        # 이름: (created_at, expires_at, token_expires_at, used_at, 지우는가)
        "day_minus_1us": (NOW - DAY + US, NOW - DAY + 15 * minutes, None, None, False),
        "exactly_day": (NOW - DAY, NOW - DAY + 15 * minutes, None, None, True),
        "day_plus_1us": (NOW - DAY - US, NOW - DAY, None, None, True),
        # 사용 완료 · 만료 행도 생성 기준으로만 본다
        "used": (NOW - 2 * DAY, NOW - 2 * DAY, NOW - 2 * DAY, NOW - 2 * DAY, True),
        # API 가 만료 시각을 나중에 고친 옛 행(비밀번호 변경 · 완료) — 그래도 생성 기준이라 지운다
        "old_expiry_touched": (NOW - 2 * DAY, NOW + US, NOW + US, None, True),
        # 살아 있는 코드 · 증표
        "live_code": (NOW - 3 * minutes, NOW + 12 * minutes, None, None, False),
        "live_token": (
            NOW - 20 * minutes,
            NOW - 5 * minutes,
            NOW + 5 * minutes,
            None,
            False,
        ),
    }
    for name, (created, expires, token_expires, used, _) in rows.items():
        auth_sqlite.add(
            PasswordResetCode(
                id=_pad(name, 36),
                app_user_id=user_id,
                code_hash="0" * 64,
                failed_attempts=0,
                created_at=created,
                expires_at=expires,
                token_hash=None if token_expires is None else _pad(name, 64),
                token_expires_at=token_expires,
                used_at=used,
            )
        )
    auth_sqlite.commit()
    picked = auth_sqlite.scalars(
        select(PasswordResetCode.id).where(
            retention.password_reset_code_purge_condition(NOW)
        )
    ).all()
    assert sorted(i.strip() for i in picked) == sorted(
        name for name, row in rows.items() if row[-1]
    )


class _RecordingPlanDb:
    """plan() 이 실행하는 문장을 기록하는 가짜 MySQL 세션(건수는 모두 0)."""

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


AUTH_TABLES = (
    "login_throttles",
    "password_reset_codes",
    "password_reset_verify_throttles",
)
OLD_TABLES = ("admin_audit_logs", "inquiries", "inquiry_replies")


def _touched(statements, tables):
    return sorted({t for t in tables for s in statements if re.search(rf"\b{t}\b", s)})


@pytest.mark.parametrize(
    ("tasks", "touched_auth", "touched_old"),
    [
        (retention.TASKS[:3], [], list(OLD_TABLES)),
        (retention.AUTH_TASKS, list(AUTH_TABLES), []),
        (retention.TASKS, list(AUTH_TABLES), list(OLD_TABLES)),
        ((retention.TASK_PASSWORD_RESET_CODE_PURGE,), ["password_reset_codes"], []),
    ],
)
def test_plan_reads_only_the_tables_of_the_given_tasks(
    tasks, touched_auth, touched_old
):
    db = _RecordingPlanDb()
    plans = asyncio.run(retention.plan(db, NOW, tasks))
    assert [p.task for p in plans] == list(retention.check_tasks(tasks))
    assert db.statements[0] == "SET TRANSACTION READ ONLY"
    assert db.statements[-1] == "ROLLBACK"
    assert _touched(db.statements, AUTH_TABLES) == touched_auth
    assert _touched(db.statements, OLD_TABLES) == touched_old


def test_plan_without_tasks_still_counts_all_six():
    db = _RecordingPlanDb()
    plans = asyncio.run(retention.plan(db, NOW))
    assert [p.task for p in plans] == list(retention.TASKS)


def test_run_all_plans_only_the_chosen_tasks(monkeypatch):
    seen = {}

    async def fake_plan(db, now, tasks=retention.TASKS):
        seen["tasks"] = tasks
        return [retention.TaskPlan(task, 0) for task in tasks]

    async def fake_run_task(sessions, task, now, *, targets=None, batch_size=500):
        return retention.TaskResult(task, targets)

    monkeypatch.setattr(retention, "plan", fake_plan)
    monkeypatch.setattr(retention, "run_task", fake_run_task)

    class _Plain:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    results = asyncio.run(
        retention.run_all(lambda: _Plain(), NOW, tasks=retention.TASKS[:3])
    )
    assert seen["tasks"] == retention.TASKS[:3]
    assert [r.task for r in results] == list(retention.TASKS[:3])


# ---------------------------------------------------------------- 신규 3종 배치 재시도


def _mysql_error(code: int) -> OperationalError:
    return OperationalError("(statement hidden)", {}, Exception(code, "(message)"))


class _BatchSessions:
    """배치 트랜잭션을 흉내 낸다. commit_errors 에 넣은 오류는 그 차례의 커밋에서 난다(그 배치는 되돌려진다)."""

    def __init__(self, commit_errors=()):
        self.commit_errors = list(commit_errors)
        self.commits = 0
        self.rollbacks = 0

    def __call__(self):
        outer = self

        class _Tx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                if exc_type is not None:
                    outer.rollbacks += 1
                    return False
                error = outer.commit_errors.pop(0) if outer.commit_errors else None
                if error is not None:
                    outer.rollbacks += 1
                    raise error
                outer.commits += 1
                return False

        class _Db:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def begin(self):
                return _Tx()

        return _Db()


def _scripted_runner(monkeypatch, task, script):
    """script: 배치 시도마다 (picked, changed) 또는 던질 오류."""
    calls = []

    async def runner(db, now, batch_size):
        calls.append(now)
        step = script[len(calls) - 1]
        if isinstance(step, Exception):
            raise step
        return (*step, 0)

    monkeypatch.setitem(retention._RUNNERS, task, runner)
    return calls


@pytest.mark.parametrize("task", retention.AUTH_TASKS)
@pytest.mark.parametrize("code", [1205, 1213])
def test_auth_batch_retries_lock_errors_and_counts_once(monkeypatch, task, code):
    calls = _scripted_runner(monkeypatch, task, [_mysql_error(code), (2, 2)])
    sessions = _BatchSessions()
    result = asyncio.run(retention.run_task(sessions, task, NOW, batch_size=5))
    assert (result.processed, result.batches, result.error_code) == (2, 1, None)
    assert len(calls) == 2 and set(calls) == {NOW}  # 같은 기준 시각으로 다시 고른다
    assert (sessions.commits, sessions.rollbacks) == (1, 1)


def test_auth_batch_counts_only_after_its_commit_succeeds(monkeypatch):
    task = retention.TASK_LOGIN_THROTTLE_PURGE
    calls = _scripted_runner(monkeypatch, task, [(3, 3), (3, 3)])
    # 첫 시도는 DELETE 까지 했지만 커밋에서 교착 → 되돌려졌으니 세지 않는다
    sessions = _BatchSessions(commit_errors=[_mysql_error(1213)])
    result = asyncio.run(retention.run_task(sessions, task, NOW, batch_size=5))
    assert (result.processed, result.batches, result.error_code) == (3, 1, None)
    assert len(calls) == 2


def test_auth_batch_gives_up_after_three_attempts(monkeypatch):
    task = retention.TASK_PASSWORD_RESET_CODE_PURGE
    calls = _scripted_runner(monkeypatch, task, [(5, 5), *[_mysql_error(1213)] * 3])
    result = asyncio.run(retention.run_task(_BatchSessions(), task, NOW, batch_size=5))
    # 앞 배치(5)는 확정 · 둘째 배치는 세 번 다 실패 → PARTIAL(기존 계약)
    assert (result.processed, result.batches, result.error_code) == (
        5,
        1,
        "OperationalError",
    )
    assert len(calls) == 4
    assert cli._result_status(result) == "PARTIAL"


def test_auth_batch_failing_from_the_start_is_fail(monkeypatch):
    task = retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE
    calls = _scripted_runner(monkeypatch, task, [_mysql_error(1205)] * 3)
    result = asyncio.run(retention.run_task(_BatchSessions(), task, NOW))
    assert (result.processed, result.error_code) == (0, "OperationalError")
    assert len(calls) == 3
    assert cli._result_status(result) == "FAIL"


@pytest.mark.parametrize("code", [1062, 2013, 1146])
def test_auth_batch_does_not_retry_other_errors(monkeypatch, code):
    task = retention.TASK_LOGIN_THROTTLE_PURGE
    calls = _scripted_runner(monkeypatch, task, [_mysql_error(code), (1, 1)])
    result = asyncio.run(retention.run_task(_BatchSessions(), task, NOW))
    assert result.error_code == "OperationalError" and len(calls) == 1


@pytest.mark.parametrize("task", retention.TASKS[:2])
def test_existing_tasks_keep_no_retry(monkeypatch, task):
    calls = _scripted_runner(monkeypatch, task, [_mysql_error(1213), (1, 1)])
    result = asyncio.run(retention.run_task(_BatchSessions(), task, NOW))
    assert (result.processed, result.error_code) == (0, "OperationalError")
    assert len(calls) == 1

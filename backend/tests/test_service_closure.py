"""시험운영 종료 일괄 파기(STEP 23B-3) — DB 없는 단위 시험.

- 서비스: 기준 시각 · 31표 허용 목록 · 단계 분할 · FK 순서(모델 메타데이터 기준) · 배치 runner 의 문장 순서 · 건수 · 실패 판정 ·
  단계 실행(실패 뒤 NOT_RUN · 일부 · 잠금 유실 · 1205/1213 재시도).
- CLI: 사용 규칙 · DB 확인 · 두 시계 · 종료 전 거부(강제 종료 · 앞당김 포함) · dry-run 읽기 전용 · admins 전제 · 잠금 · 종료 코드 · 집계 출력.
실제 MySQL(FK · 잠금 유실 · 동시 쓰기 · 재개)은 STEP 23B-4.
"""

import asyncio
import importlib
import pkgutil
from datetime import datetime, timedelta

import pytest
from sqlalchemy import Delete
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError, SQLAlchemyError

import app.models as models_package
from app.core.config import settings
from app.db.base import Base
from app.services import data_retention as retention
from app.services import service_closure as closure
from scripts import purge_service_closure as cli
from tests.test_data_retention import (
    LOCK_OWNER,
    SECRET,
    _boom_sessions,
    _Engine,
    _FailingSession,
    _IdentitySession,
    _mysql_error,
)

AFTER = closure.CLOSURE_AT + timedelta(minutes=10)
BEFORE = closure.CLOSURE_AT - timedelta(seconds=1)
MEMBERS, ADMINS = closure.PHASE_MEMBERS, closure.PHASE_ADMINS
LOST = retention.RunLockLost


# ---------------------------------------------------------------- 기준 시각 · 표 목록


def test_closure_instant_is_the_default_end_and_the_inquiry_purge_instant():
    assert closure.CLOSURE_AT == datetime(2026, 12, 31, 15, 0, 0)
    assert closure.CLOSURE_AT == retention.INQUIRY_PURGE_AT


@pytest.mark.parametrize(
    "now, due",
    [
        (closure.CLOSURE_AT - timedelta(microseconds=1), False),
        (closure.CLOSURE_AT, True),
        (datetime(2027, 3, 1), True),
    ],
)
def test_closure_is_due_only_from_the_default_instant(now, due):
    assert closure.closure_is_due(now) is due


def _metadata_tables() -> set[str]:
    for module in pkgutil.iter_modules(models_package.__path__):
        importlib.import_module(f"app.models.{module.name}")
    return set(Base.metadata.tables)


def _phase_order(phase: str) -> list[str]:
    return [t for step in closure.STEPS[phase] for t in step.tables]


def test_all_tables_is_every_model_table_plus_alembic_version():
    assert len(closure.ALL_TABLES) == 31 == len(set(closure.ALL_TABLES))
    assert set(closure.ALL_TABLES) == _metadata_tables() | {"alembic_version"}


def test_targets_and_preserved_tables_partition_the_schema():
    targets = set(_phase_order(MEMBERS)) | set(_phase_order(ADMINS))
    preserved = set(closure.PRESERVED_TABLES)
    assert not targets & preserved
    assert targets | preserved == set(closure.ALL_TABLES)
    # 승인 정책: 감사 기록 · 로그인 집계는 관리자 단계에만(B-D3), 계정 부속은 두 단계 모두
    assert "admin_audit_logs" in _phase_order(ADMINS)
    assert "admin_audit_logs" not in _phase_order(MEMBERS)
    assert "login_throttles" in _phase_order(ADMINS)
    assert "inquiries" in _phase_order(MEMBERS)


def test_step_names_are_unique_and_every_step_has_a_runner():
    names = [s.name for phase in closure.PHASES for s in closure.STEPS[phase]]
    assert len(names) == len(set(names))
    assert set(names) == set(closure._RUNNERS)


@pytest.mark.parametrize("phase", closure.PHASES)
def test_children_are_deleted_before_their_parents(phase):
    _metadata_tables()
    order = _phase_order(phase)
    for table in Base.metadata.tables.values():
        if table.name not in order:
            continue
        for fk in table.foreign_keys:
            parent = fk.column.table.name
            if parent in order and parent != table.name:
                assert order.index(table.name) < order.index(parent), (
                    table.name,
                    parent,
                )


def test_preserved_tables_only_reference_targets_with_set_null():
    _metadata_tables()
    targets = set(_phase_order(MEMBERS)) | set(_phase_order(ADMINS))
    for name in closure.PRESERVED_TABLES:
        table = Base.metadata.tables.get(name)
        for fk in table.foreign_keys if table is not None else ():
            if fk.column.table.name in targets:
                assert fk.ondelete == "SET NULL", (name, fk.column.table.name)


def test_member_tables_referencing_users_precede_the_account_step():
    """사용자 삭제의 SET NULL · CASCADE 에 맡기지 않는다 — 회차 · 문의 · 이전 기록은 계정 작업 전에 지운다."""
    order = [s.name for s in closure.STEPS[MEMBERS]]
    for step in ("play_sessions", "inquiries", "guest_session_transfers"):
        assert order.index(step) < order.index("member_accounts")
    assert order[-1] == "member_accounts"
    assert [s.name for s in closure.STEPS[ADMINS]] == [
        "admin_accounts",
        "login_throttles",
        "admin_audit_logs",
    ]


# ---------------------------------------------------------------- 배치 runner(가짜 세션 · 문장 기록)


class _Result:
    def __init__(self, rowcount=0, rows=()):
        self.rowcount, self.rows = rowcount, list(rows)

    def all(self):
        return self.rows


class RecordingDb:
    """runner 가 보내는 문장을 MySQL 로 컴파일해 기록한다. picks: 차례로 돌려줄 scalars 결과. rowcounts: 표별 DELETE 건수."""

    def __init__(self, picks, rowcounts=None, due=True, guard=0, rows=None):
        self.picks, self.rowcounts = list(picks), rowcounts or {}
        self.due, self.guard, self.rows = due, guard, rows
        self.log: list[str] = []
        self.deleted: list[str] = []

    def _sql(self, statement) -> str:
        sql = str(statement.compile(dialect=mysql.dialect()))
        self.log.append(sql)
        return sql

    async def scalar(self, statement):
        sql = self._sql(statement)
        if "utc_timestamp" in sql.lower():
            return self.due
        return self.guard

    async def scalars(self, statement):
        self._sql(statement)
        return _Result(rows=self.picks.pop(0))

    async def execute(self, statement):
        sql = self._sql(statement)
        if isinstance(statement, Delete):
            name = statement.table.name
            self.deleted.append(name)
            return _Result(rowcount=self.rowcounts.get(name, 1))
        assert "FOR UPDATE" in sql
        return _Result(rows=self.rows)


def run_runner(name, db, batch_size=10):
    return asyncio.run(closure._RUNNERS[name](db, batch_size))


def test_play_session_batch_locks_then_deletes_children_explicitly():
    db = RecordingDb(
        [["s1", "s2"], ["s1", "s2"]],
        {
            "interaction_events": 5,
            "npc_turn_response_bodies": 1,
            "npc_turn_requests": 2,
            "play_sessions": 2,
        },
    )
    picked, counts = run_runner("play_sessions", db)
    assert picked == 2
    assert counts == {
        "interaction_events": 5,
        "npc_turn_response_bodies": 1,
        "npc_turn_requests": 2,
        "play_sessions": 2,
    }
    assert db.deleted == list(counts)
    assert "FOR UPDATE" in db.log[2] and "utc_timestamp" in db.log[0].lower()


def test_play_session_batch_counts_legacy_and_admin_sessions_without_owner_filter():
    db = RecordingDb([["s1"], ["s1"]], {"play_sessions": 1})
    run_runner("play_sessions", db)
    pick = db.log[1]
    assert "owner_user_id" not in pick and "owner_anonymous_session_id" not in pick


def test_parent_count_mismatch_rolls_the_batch_back():
    db = RecordingDb([["s1", "s2"], ["s1", "s2"]], {"play_sessions": 1})
    with pytest.raises(closure.ClosureMismatch):
        run_runner("play_sessions", db)


def test_nothing_locked_is_a_concurrent_change_not_an_endless_loop():
    db = RecordingDb([["s1"], []])
    with pytest.raises(closure.ClosureConcurrentChange):
        run_runner("play_sessions", db)
    assert db.deleted == []


def test_every_batch_rechecks_the_db_clock():
    db = RecordingDb([["s1"]], due=False)
    with pytest.raises(closure.ClosureNotDue):
        run_runner("play_sessions", db)
    assert db.deleted == []


def test_empty_pick_ends_the_step():
    db = RecordingDb([[]])
    assert run_runner("beta_events", db) == (0, {})


def test_simple_runner_with_zero_deleted_stops():
    db = RecordingDb([[1, 2]], {"beta_events": 0})
    with pytest.raises(closure.ClosureConcurrentChange):
        run_runner("beta_events", db)


def test_inquiry_batch_deletes_all_statuses_and_dates_with_replies_first():
    db = RecordingDb(
        [[1, 2]], {"inquiry_replies": 3, "inquiries": 2}, rows=[(1, "a"), (2, "b")]
    )
    picked, counts = run_runner("inquiries", db)
    assert (picked, counts) == (2, {"inquiry_replies": 3, "inquiries": 2})
    assert db.deleted == ["inquiry_replies", "inquiries"]
    pick = db.log[1]
    assert "created_at" not in pick and "status" not in pick  # B-D2: 남은 문의 전부


@pytest.mark.parametrize(
    "step, role_sql",
    [("member_accounts", "`role` !="), ("admin_accounts", "`role` =")],
)
def test_account_batch_order_and_role_condition(step, role_sql):
    tables = closure._ACCOUNT_TABLES
    db = RecordingDb([["u1"], ["u1"]], dict.fromkeys(tables, 1))
    picked, counts = run_runner(step, db)
    assert picked == 1 and counts == dict.fromkeys(tables, 1)
    assert db.deleted == list(tables)
    assert db.deleted[-2:] == ["auth_identities", "app_users"]
    assert role_sql in db.log[1] and role_sql in db.log[-1]


@pytest.mark.parametrize("step", ["member_accounts", "admin_accounts"])
def test_account_batch_refuses_users_still_referenced(step):
    db = RecordingDb([["u1"], ["u1"]], guard=1)
    with pytest.raises(closure.ClosureUnexpectedReference):
        run_runner(step, db)
    assert db.deleted == []


def test_runner_statements_never_touch_preserved_tables():
    db = RecordingDb([["u1"], ["u1"]], dict.fromkeys(closure._ACCOUNT_TABLES, 1))
    run_runner("admin_accounts", db)
    for sql in db.log:
        for name in closure.PRESERVED_TABLES:
            assert f"`{name}`" not in sql and f" {name} " not in sql


# ---------------------------------------------------------------- 단계 실행


class _Sessions:
    def __call__(self):
        class _Db:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def begin(self):
                return self

        return _Db()


def script(monkeypatch, plan_by_step, log=None):
    """plan_by_step: 작업 → 배치 시도마다 (picked, counts) 또는 던질 오류. 없으면 바로 끝(0)."""
    for name in closure._RUNNERS:
        steps = list(plan_by_step.get(name, [(0, {})]))

        async def runner(db, batch_size, steps=steps, name=name):
            if log is not None:
                log.append(name)
            item = steps.pop(0) if steps else (0, {})
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setitem(closure._RUNNERS, name, runner)


class Lock:
    def __init__(self, answers=()):
        self.answers, self.lost, self.calls = list(answers), None, 0

    async def __call__(self):
        self.calls += 1
        if self.lost:
            raise LOST(self.lost)
        answer = self.answers.pop(0) if self.answers else None
        if answer:
            self.lost = answer
            raise LOST(answer)


def run_phase(phase, lock=None, batch_size=2):
    return asyncio.run(
        closure.run_phase(_Sessions(), phase, batch_size=batch_size, lock_check=lock)
    )


def statuses(results):
    return {r.step: r.status for r in results}


def test_phase_runs_every_step_in_order_and_sums_committed_counts(monkeypatch):
    log = []
    script(
        monkeypatch,
        {"beta_events": [(2, {"beta_events": 2}), (1, {"beta_events": 1}), (0, {})]},
        log,
    )
    results = run_phase(MEMBERS)
    assert [r.step for r in results] == [s.name for s in closure.STEPS[MEMBERS]]
    assert set(statuses(results).values()) == {"OK"}
    beta = next(r for r in results if r.step == "beta_events")
    assert (beta.batches, beta.deleted) == (2, {"beta_events": 3})


def test_failure_stops_later_steps(monkeypatch):
    script(monkeypatch, {"guest_sessions": [_mysql_error(1451)]})
    results = statuses(run_phase(MEMBERS))
    assert results["play_sessions"] == "OK"
    assert results["guest_sessions"] == "FAIL"
    assert results["anonymous_sessions"] == "NOT_RUN"
    assert results["member_accounts"] == "NOT_RUN"


def test_partial_keeps_committed_counts(monkeypatch):
    script(
        monkeypatch,
        {"beta_events": [(2, {"beta_events": 2}), closure.ClosureMismatch()]},
    )
    results = run_phase(MEMBERS)
    beta = next(r for r in results if r.step == "beta_events")
    assert (beta.status, beta.deleted, beta.error_code) == (
        "PARTIAL",
        {"beta_events": 2},
        "ClosureMismatch",
    )
    assert statuses(results)["inquiries"] == "NOT_RUN"


@pytest.mark.parametrize("code", [1205, 1213])
def test_lock_wait_and_deadlock_are_retried_and_counted_once(monkeypatch, code):
    script(
        monkeypatch,
        {
            "admin_audit_logs": [
                _mysql_error(code),
                (1, {"admin_audit_logs": 1}),
                (0, {}),
            ]
        },
    )
    result = run_phase(ADMINS)[-1]
    assert (result.status, result.deleted["admin_audit_logs"], result.batches) == (
        "OK",
        1,
        1,
    )


def test_retries_are_bounded(monkeypatch):
    errors = [_mysql_error(1213)] * retention.AUTH_BATCH_ATTEMPTS
    script(monkeypatch, {"login_throttles": errors})
    results = statuses(run_phase(ADMINS))
    assert results == {
        "admin_accounts": "OK",
        "login_throttles": "FAIL",
        "admin_audit_logs": "NOT_RUN",
    }


def test_lock_lost_before_the_first_step_runs_nothing(monkeypatch):
    log = []
    script(monkeypatch, {}, log)
    results = run_phase(ADMINS, Lock([retention.LOCK_TAKEN]))
    assert log == []
    assert {r.status for r in results} == {"NOT_RUN"}
    assert {r.lock_lost for r in results} == {retention.LOCK_TAKEN}


def test_lock_lost_mid_step_stops_with_partial_and_reason(monkeypatch):
    script(
        monkeypatch, {"admin_accounts": [(1, {"app_users": 1}), (1, {"app_users": 1})]}
    )
    # 확인 순서: 작업 전 · 배치 1 · 배치 2(잃음)
    results = run_phase(ADMINS, Lock([None, None, retention.LOCK_RELEASED]))
    first = results[0]
    assert (first.status, first.deleted["app_users"], first.lock_lost) == (
        "PARTIAL",
        1,
        retention.LOCK_RELEASED,
    )
    assert [r.status for r in results[1:]] == ["NOT_RUN", "NOT_RUN"]


def test_lock_is_checked_before_every_batch_attempt(monkeypatch):
    script(monkeypatch, {"login_throttles": [_mysql_error(1205), (1, {}), (0, {})]})
    lock = Lock()
    run_phase(ADMINS, lock)
    # 작업 3 + admin_accounts 배치 1 + login_throttles 시도 3 + admin_audit_logs 배치 1
    assert lock.calls == 3 + 1 + 3 + 1


def test_unknown_phase_and_bad_batch_size_are_refused():
    with pytest.raises(ValueError):
        run_phase("everything")
    with pytest.raises(ValueError):
        run_phase(MEMBERS, batch_size=retention.MAX_BATCH_SIZE + 1)


# ---------------------------------------------------------------- CLI


@pytest.fixture
def harness(monkeypatch):
    import app.db.session as session_module

    state = {
        "database": settings.db_name,
        "server_now": AFTER,
        "app_now": AFTER,
        "lock": {"get": 1, "log": []},
        "remaining": {MEMBERS: 0, ADMINS: 0},
        "after": {MEMBERS: 0, ADMINS: 0},
        "results": None,
        "plan_error": None,
    }
    calls = {"run_phase": [], "plan": []}

    def sessions():
        if isinstance(state["server_now"], Exception):
            return _FailingSession(state["server_now"])
        return _IdentitySession(state["database"], state["server_now"], state["lock"])

    async def fake_plan(db, phase):
        if state["plan_error"]:
            raise state["plan_error"]
        calls["plan"].append(phase)
        key = "after" if calls["run_phase"] else "remaining"
        return [
            (step.name, {t: (state[key][phase] if i == 0 else 0) for t in step.tables})
            for i, step in enumerate(closure.STEPS[phase])
        ]

    async def fake_count_tables(db):
        return [(t, 7) for t in closure.ALL_TABLES]

    async def fake_run_phase(sessions_arg, phase, *, batch_size, lock_check):
        calls["run_phase"].append((phase, batch_size, lock_check))
        if state["results"] is not None:
            return state["results"]
        return [
            closure.StepResult(s.name, s.tables, True, 1, dict.fromkeys(s.tables, 1))
            for s in closure.STEPS[phase]
        ]

    monkeypatch.setattr(session_module, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(session_module, "engine", _Engine())
    monkeypatch.setattr(retention, "current_time", lambda: state["app_now"])
    monkeypatch.setattr(closure, "plan", fake_plan)
    monkeypatch.setattr(closure, "count_tables", fake_count_tables)
    monkeypatch.setattr(closure, "run_phase", fake_run_phase)
    return state, calls


def execute_argv(phase=MEMBERS, confirmation=None):
    return [
        "--phase",
        phase,
        "--execute",
        "--confirm",
        settings.db_name,
        "--confirm-phase",
        confirmation or closure.PHASE_CONFIRMATIONS[phase],
    ]


def run_cli(argv, capsys):
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def no_db(monkeypatch):
    import app.db.session as session_module

    monkeypatch.setattr(session_module, "AsyncSessionLocal", _boom_sessions)
    monkeypatch.setattr(session_module, "engine", _Engine())


@pytest.mark.parametrize(
    "argv",
    [
        [],  # --phase 필수
        ["--phase", "all"],
        ["--phase", "members", "--confirm", settings.db_name],
        ["--phase", "members", "--confirm-phase", "members"],
        ["--phase", "members", "--execute", "--confirm", settings.db_name],
        execute_argv(MEMBERS, "admins-final"),
        execute_argv(ADMINS, "admins"),
        execute_argv(ADMINS, "members"),
        ["--phase", "members", "--exec"],
        ["--phase", "members", "--batch-size", "0"],
        ["--phase", "members", "--now", "2027-01-02T00:00:00"],
    ],
)
def test_usage_errors_stop_before_opening_db(no_db, argv, capsys):
    code, out, err = run_cli(argv, capsys)
    assert code == cli.EXIT_USAGE
    assert "사용 오류" in err and out == ""


@pytest.mark.parametrize(
    "confirm", ["", f"{settings.db_name}-x", settings.db_name.upper() + "X"]
)
def test_wrong_database_confirmation_stops_before_opening_db(no_db, confirm, capsys):
    argv = execute_argv()
    argv[argv.index("--confirm") + 1] = confirm
    assert run_cli(argv, capsys)[0] == cli.EXIT_USAGE


def test_connected_database_must_match(harness, capsys):
    state, calls = harness
    state["database"] = "other_db"
    code, _, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_USAGE and calls["run_phase"] == []
    assert state["lock"]["log"] == []


def test_clock_skew_is_refused(harness, capsys):
    state, calls = harness
    state["server_now"] = AFTER + timedelta(minutes=6)
    assert run_cli(execute_argv(), capsys)[0] == cli.EXIT_USAGE
    assert calls["run_phase"] == []


@pytest.mark.parametrize(
    "app_now, server_now",
    [
        (BEFORE, BEFORE),
        (closure.CLOSURE_AT + timedelta(minutes=2), BEFORE),
        (BEFORE, BEFORE + timedelta(minutes=3)),
    ],
)
@pytest.mark.parametrize("phase", closure.PHASES)
def test_execute_before_the_default_instant_is_refused_without_lock(
    harness, capsys, monkeypatch, app_now, server_now, phase
):
    state, calls = harness
    state["app_now"], state["server_now"] = app_now, server_now
    # 앞당김 · 강제 종료로는 열리지 않는다
    monkeypatch.setattr(settings, "service_force_ended", True)
    monkeypatch.setattr(settings, "service_ends_at", datetime(2026, 12, 1).astimezone())
    code, out, err = run_cli(execute_argv(phase), capsys)
    assert code == cli.EXIT_USAGE
    assert "reason=not_ended" in err
    assert calls["run_phase"] == [] and state["lock"]["log"] == []


def test_dry_run_before_the_instant_is_read_only_and_says_not_ready(harness, capsys):
    state, calls = harness
    state["app_now"] = state["server_now"] = BEFORE
    state["remaining"][MEMBERS] = 4
    code, out, err = run_cli(["--phase", "members"], capsys)
    assert code == cli.EXIT_OK
    assert "closure_gate=not_ended execute_ready=no reasons=not_ended" in out
    assert "step=play_sessions status=DRY_RUN interaction_events=4" in out
    assert "[TABLES]" in out and "changed_total=0" in out and "[NOTE]" in out
    assert calls["run_phase"] == [] and state["lock"]["log"] == []


def test_admin_dry_run_reports_remaining_member_targets(harness, capsys):
    state, _ = harness
    state["remaining"][MEMBERS] = 1
    code, out, _ = run_cli(["--phase", "admins"], capsys)
    assert code == cli.EXIT_OK
    assert "closure_gate=open execute_ready=no reasons=phase_a_remaining" in out


def test_dry_run_after_the_instant_with_nothing_blocking_is_ready(harness, capsys):
    code, out, _ = run_cli(["--phase", "admins"], capsys)
    assert code == cli.EXIT_OK and "execute_ready=yes" in out


@pytest.mark.parametrize("phase", closure.PHASES)
def test_execute_takes_the_shared_lock_runs_and_reports(harness, capsys, phase):
    state, calls = harness
    code, out, err = run_cli(execute_argv(phase), capsys)
    assert code == cli.EXIT_OK, err
    name = "kgeseo_retention_purge:" + settings.db_name
    assert state["lock"]["log"] == [("get", name), ("release", name)]
    ((ran_phase, _, lock_check),) = calls["run_phase"]
    assert ran_phase == phase and lock_check is not None
    assert f"[OK] phase={phase}" in out
    assert "[REMAINING]" in out and "[TABLES]" in out
    assert "[NOTE]" in out


def test_admin_phase_refuses_when_member_targets_remain(harness, capsys):
    state, calls = harness
    state["remaining"][MEMBERS] = 2
    code, out, err = run_cli(execute_argv(ADMINS), capsys)
    assert code == cli.EXIT_USAGE
    assert "reason=phase_a_remaining" in err
    assert calls["run_phase"] == []
    assert [kind for kind, _ in state["lock"]["log"]] == ["get", "release"]


def test_busy_lock_changes_nothing(harness, capsys):
    state, calls = harness
    state["lock"]["get"] = 0
    assert run_cli(execute_argv(), capsys)[0] == cli.EXIT_BUSY
    assert calls["run_phase"] == []


def test_lock_acquire_error_is_exit_4(harness, capsys):
    state, calls = harness
    state["lock"]["get"] = None
    assert run_cli(execute_argv(), capsys)[0] == cli.EXIT_DB_ERROR
    assert calls["run_phase"] == []


@pytest.mark.parametrize("failed", ["FAIL", "PARTIAL", "NOT_RUN"])
def test_unfinished_steps_exit_4_with_lines(harness, capsys, failed):
    state, _ = harness
    steps = closure.STEPS[MEMBERS]
    bad = closure.StepResult(
        steps[1].name, steps[1].tables, started=failed != "NOT_RUN"
    )
    if failed != "NOT_RUN":
        bad.error_code = "OperationalError"
        bad.batches = 1 if failed == "PARTIAL" else 0
    state["results"] = [
        closure.StepResult(steps[0].name, steps[0].tables, True, 1, {}),
        bad,
    ]
    code, out, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_DB_ERROR
    assert f"step={steps[1].name} status={failed}" in out
    assert "[FAIL]" in err and "[OK]" not in out


def test_residual_targets_after_a_clean_run_exit_4(harness, capsys):
    state, _ = harness
    state["after"][MEMBERS] = 1
    code, out, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_DB_ERROR
    assert "reason=residual_rows" in err and "[OK]" not in out


def test_lock_lost_after_the_last_batch_is_exit_4(harness, capsys):
    state, _ = harness
    state["lock"]["checks"] = [(None, LOCK_OWNER)]
    code, _, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_DB_ERROR
    assert "LOST_AFTER_LAST_BATCH" in err


def test_release_failure_is_exit_4(harness, capsys):
    state, _ = harness
    state["lock"]["release"] = 0
    code, _, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_DB_ERROR and "RELEASE_FAILED" in err


def test_db_errors_print_only_the_error_kind(harness, capsys):
    state, _ = harness
    state["plan_error"] = OperationalError(SECRET, {"email": SECRET}, Exception(SECRET))
    code, out, err = run_cli(["--phase", "members"], capsys)
    assert code == cli.EXIT_DB_ERROR
    assert "OperationalError" in err
    assert SECRET not in out + err


def test_output_is_aggregate_only(harness, capsys):
    state, _ = harness
    code, out, err = run_cli(execute_argv(), capsys)
    assert code == cli.EXIT_OK
    text = out + err
    assert str(LOCK_OWNER) not in text and SECRET not in text
    assert "@" not in text and "SELECT" not in text and "DELETE" not in text
    for line in out.splitlines():
        if line.startswith("  step="):
            for token in line.split()[2:]:
                key, value = token.split("=", 1)
                assert key in closure.ALL_TABLES or key in (
                    "batches",
                    "error",
                    "reason",
                )
                assert value.isdigit() or key in ("error", "reason")


def test_service_errors_are_sqlalchemy_errors_so_steps_report_them():
    for kind in (
        closure.ClosureNotDue,
        closure.ClosureMismatch,
        closure.ClosureConcurrentChange,
        closure.ClosureUnexpectedReference,
    ):
        assert issubclass(kind, SQLAlchemyError)

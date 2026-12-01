"""정기 파기 실행 잠금 안정성(STEP 19 · 설계 retention_lock_safety_design_v0.2 · PM 승인 D1~D7) — DB 없는 단위 시험.

- 서비스: `lock_check` 를 넘기면 각 작업 시작 전 · 배치 시도마다(1205 · 1213 재시도 포함) 확인하고, 잃으면 남은 배치 · 작업을 하지 않는다
  (커밋한 건수 보존 · 시작 못 한 작업은 lock_lost 만). 넘기지 않으면 예전 그대로.
- CLI: GET_LOCK 1/0/NULL/예외 · 잠금 연결 ID 기록 · 확인(보유 · NULL · 다른 보유자 · 연결 변경 · 오류) · 마지막 확인 · RELEASE_LOCK 1/0/NULL/예외 ·
  잠금을 쥐었을 수 있는 연결 폐기(invalidate) · 정리 실패가 결과를 가리지 않음 · 출력 민감정보 없음.
CLI 시험은 진짜 `run_all` 을 가짜 배치 세션 · 스크립트 runner 로 돌린다(CLI 와 서비스가 함께 맞물리는지).
실제 MySQL(연결 KILL) 시험은 `test_retention_lock_safety_mysql.py`.
"""

import asyncio

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.services import data_retention as retention
from scripts import purge_retention_data as cli
from tests.test_data_retention import (  # noqa: F401 — harness 는 fixture
    LOCK_OWNER,
    NOW,
    SECRET,
    _BatchSessions,
    _mysql_error,
    _scripted_runner,
    harness,
)

REAL_RUN_ALL = retention.run_all
LOGIN, CODE, VERIFY = retention.AUTH_TASKS
LOST = retention.RunLockLost


class ScriptedLock:
    """확인마다 차례로 답한다: None = 보유 중, 사유 문자열 = 잃음(그 뒤로는 같은 사유로 계속 잃음 — CLI 와 같게)."""

    def __init__(self, answers, log):
        self.answers, self.log, self.lost = list(answers), log, None

    async def __call__(self):
        self.log.append("check")
        if self.lost:
            raise LOST(self.lost)
        answer = self.answers.pop(0) if self.answers else None
        if answer:
            self.lost = answer
            raise LOST(answer)


def fake_plan(monkeypatch, targets=None):
    async def plan(db, now, tasks=retention.TASKS):
        return [
            retention.TaskPlan(t, (targets or {}).get(t, 5))
            for t in retention.check_tasks(tasks)
        ]

    monkeypatch.setattr(retention, "plan", plan)


def scripted(monkeypatch, task, script, log):
    calls = _scripted_runner(monkeypatch, task, script)
    original = retention._RUNNERS[task]

    async def runner(db, now, batch_size):
        log.append(f"batch:{task}")
        return await original(db, now, batch_size)

    monkeypatch.setitem(retention._RUNNERS, task, runner)
    return calls


def run(tasks, lock_check, batch_size=1, sessions=None):
    return asyncio.run(
        retention.run_all(
            sessions or _BatchSessions(),
            NOW,
            batch_size=batch_size,
            tasks=tasks,
            lock_check=lock_check,
        )
    )


def view(results):
    return [
        (r.task, r.processed, r.batches, r.error_code, r.lock_lost) for r in results
    ]


# ================================================================ 서비스


def test_service_without_lock_check_is_unchanged(monkeypatch):
    """lock_check 를 넘기지 않으면 예전과 같은 결과(확인 없음)."""
    log = []
    fake_plan(monkeypatch)
    scripted(monkeypatch, LOGIN, [(1, 1), (1, 1), (0, 0)], log)
    scripted(monkeypatch, CODE, [(0, 0)], log)
    without = run((LOGIN, CODE), None)
    scripted(monkeypatch, LOGIN, [(1, 1), (1, 1), (0, 0)], log)
    scripted(monkeypatch, CODE, [(0, 0)], log)
    with_ok = run((LOGIN, CODE), ScriptedLock([], log))
    assert (
        view(without)
        == view(with_ok)
        == [
            (LOGIN, 2, 2, None, None),
            (CODE, 0, 0, None, None),
        ]
    )


def test_check_runs_before_each_task_and_each_batch_attempt(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    scripted(monkeypatch, LOGIN, [_mysql_error(1205), (1, 1), (0, 0)], log)
    scripted(monkeypatch, CODE, [(0, 0)], log)
    results = run((LOGIN, CODE), ScriptedLock([], log))
    assert view(results) == [(LOGIN, 1, 1, None, None), (CODE, 0, 0, None, None)]
    # 작업 시작 전 → 시도 1(1205) 전 → 재시도 전 → 다음 배치 전 → 다음 작업 시작 전 → 그 배치 전
    assert log == [
        "check",
        "check",
        f"batch:{LOGIN}",
        "check",
        f"batch:{LOGIN}",
        "check",
        f"batch:{LOGIN}",
        "check",
        "check",
        f"batch:{CODE}",
    ]


def test_lost_before_the_first_task_runs_nothing(monkeypatch):
    log = []
    fake_plan(monkeypatch, {LOGIN: 3, CODE: 0, VERIFY: 1})
    scripted(monkeypatch, LOGIN, [(1, 1)], log)
    results = run(
        retention.AUTH_TASKS, ScriptedLock([retention.LOCK_CONNECTION_LOST], log)
    )
    assert view(results) == [
        (t, 0, 0, None, retention.LOCK_CONNECTION_LOST) for t in retention.AUTH_TASKS
    ]
    assert [r.targets for r in results] == [3, 0, 1]  # 대상 건수는 계획 그대로
    assert f"batch:{LOGIN}" not in log
    assert (
        log.count("check") == 1
    )  # 잃은 뒤에는 묻지 않는다(다음 작업도 확인 없이 NOT_RUN)


def test_lost_after_some_batches_keeps_committed_counts(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    calls = scripted(monkeypatch, LOGIN, [(1, 1), (1, 0), (1, 1)], log)
    # 작업 시작 · 배치1 · 배치2 는 보유, 배치3 전에 잃음
    results = run(
        retention.AUTH_TASKS,
        ScriptedLock([None, None, None, retention.LOCK_TAKEN], log),
    )
    assert view(results) == [
        (
            LOGIN,
            1,
            2,
            "RunLockLost",
            retention.LOCK_TAKEN,
        ),  # processed 1 · 배치 2(0건 배치도 센다)
        (CODE, 0, 0, None, retention.LOCK_TAKEN),
        (VERIFY, 0, 0, None, retention.LOCK_TAKEN),
    ]
    assert len(calls) == 2  # 세 번째 배치는 시작하지 않았다


def test_lost_at_the_first_batch_check_is_fail_not_not_run(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    scripted(monkeypatch, LOGIN, [(1, 1)], log)
    results = run((LOGIN, CODE), ScriptedLock([None, retention.LOCK_RELEASED], log))
    assert view(results) == [
        (LOGIN, 0, 0, "RunLockLost", retention.LOCK_RELEASED),
        (CODE, 0, 0, None, retention.LOCK_RELEASED),
    ]
    assert cli._result_status(results[0]) == "FAIL"
    assert cli._result_status(results[1]) == "NOT_RUN"


def test_lost_between_tasks_keeps_the_finished_task(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    scripted(monkeypatch, LOGIN, [(1, 1), (0, 0)], log)
    results = run(
        retention.AUTH_TASKS,
        ScriptedLock([None, None, None, retention.LOCK_CONNECTION_CHANGED], log),
    )
    assert view(results) == [
        (LOGIN, 1, 1, None, None),
        (CODE, 0, 0, None, retention.LOCK_CONNECTION_CHANGED),
        (VERIFY, 0, 0, None, retention.LOCK_CONNECTION_CHANGED),
    ]
    assert cli._result_status(results[0]) == "OK"


def test_lost_before_a_1205_retry_does_not_retry(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    calls = scripted(monkeypatch, LOGIN, [_mysql_error(1213), (1, 1)], log)
    sessions = _BatchSessions()
    results = run(
        (LOGIN,),
        ScriptedLock([None, None, retention.LOCK_TAKEN], log),
        sessions=sessions,
    )
    assert view(results) == [(LOGIN, 0, 0, "RunLockLost", retention.LOCK_TAKEN)]
    assert (
        len(calls) == 1 and sessions.rollbacks == 1
    )  # 되돌린 시도 하나뿐 · 재시도 없음


def test_lock_check_errors_are_never_retried_as_batch_errors(monkeypatch):
    """(계약 밖의 확인 함수) DB 오류(1205)를 그대로 던져도 배치 재시도로 다루지 않는다 — 확인은 재시도 `try` 밖이다.
    CLI 의 확인은 DB 오류를 모두 잠금 유실로 바꾸므로 실제로는 RunLockLost 만 나온다(CLI 시험 check_1205)."""
    log = []
    fake_plan(monkeypatch)
    calls = scripted(monkeypatch, LOGIN, [(1, 1)], log)
    attempts = []

    async def broken_check():
        attempts.append(1)
        if len(attempts) == 2:  # 첫 배치 전
            raise _mysql_error(1205)

    (result,) = run((LOGIN,), broken_check)
    assert (
        len(attempts) == 2 and calls == []
    )  # 배치를 한 번도 하지 않았다 — 재시도도 없다
    assert (result.error_code, result.processed, result.lock_lost) == (
        "OperationalError",
        0,
        None,
    )


def test_general_db_error_still_continues_to_the_next_task(monkeypatch):
    log = []
    fake_plan(monkeypatch)
    scripted(monkeypatch, LOGIN, [(1, 1), _mysql_error(1146)], log)  # 재시도 대상 아님
    scripted(monkeypatch, CODE, [(1, 1), (0, 0)], log)
    results = run((LOGIN, CODE), ScriptedLock([], log))
    assert view(results) == [
        (LOGIN, 1, 1, "OperationalError", None),
        (CODE, 1, 1, None, None),
    ]


def test_unknown_lock_reason_is_refused():
    with pytest.raises(ValueError):
        retention.RunLockLost("someone@example.com")


# ================================================================ CLI(진짜 run_all + 가짜 잠금 세션)


@pytest.fixture
def cli_run(harness, monkeypatch, capsys):  # noqa: F811 — 가져온 fixture
    """harness(가짜 DB · 시계)에 진짜 run_all 을 가짜 배치 세션으로 돌린다. 돌려준다: (실행 함수, 잠금 상태, run_all 기록)."""
    calls, state = harness
    fake_plan(monkeypatch)
    log: list[str] = []

    async def real_run_all(sessions_arg, now, *, batch_size, tasks, lock_check=None):
        calls.setdefault("lock_check", []).append(lock_check)
        return await REAL_RUN_ALL(
            _BatchSessions(),
            now,
            batch_size=batch_size,
            tasks=tasks,
            lock_check=lock_check,
        )

    monkeypatch.setattr(retention, "run_all", real_run_all)

    def go(script_by_task, tasks=retention.AUTH_TASKS):
        for task in tasks:
            scripted(monkeypatch, task, script_by_task.get(task, [(0, 0)]), log)
        argv = ["--execute", "--confirm", settings.db_name, "--batch-size", "1"]
        argv += ["--tasks", ",".join(tasks)]
        code = cli.main(argv)
        out = capsys.readouterr()
        return code, out.out, out.err, log

    return go, state["lock"], calls


def lines_of(text):
    return [line for line in text.splitlines() if line.strip()]


def test_cli_normal_run_checks_every_batch_and_releases(cli_run):
    go, lock, calls = cli_run
    code, out, err, log = go({LOGIN: [(1, 1), (0, 0)]})
    assert code == cli.EXIT_OK
    assert "[OK] 파기를 마쳤습니다." in out and "[LOCK]" not in err
    name = cli.LOCK_PREFIX + settings.db_name
    assert lock["log"] == [("get", name), ("release", name)]
    # 작업 3 시작 전 + 배치 시도 4(로그인 2 · 나머지 1씩) + 마지막 1
    assert lock["events"].count("check") == 3 + 4 + 1
    assert lock["events"][-1] == "close" and "invalidate" not in lock["events"]
    assert calls["lock_check"][0] is not None


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ((None, LOCK_OWNER), retention.LOCK_RELEASED),
        ((LOCK_OWNER + 1, LOCK_OWNER), retention.LOCK_TAKEN),
        ((LOCK_OWNER, LOCK_OWNER + 7), retention.LOCK_CONNECTION_CHANGED),
        (_mysql_error(2013), retention.LOCK_CONNECTION_LOST),
        (
            _mysql_error(1205),
            retention.LOCK_CONNECTION_LOST,
        ),  # 확인 오류는 재시도 대상이 아니다
    ],
    ids=[
        "null_holder",
        "other_holder",
        "connection_changed",
        "lost_2013",
        "check_1205",
    ],
)
def test_cli_lock_lost_mid_run_stops_and_keeps_counts(cli_run, answer, reason):
    """작업 시작 · 배치1 · 배치2 확인은 보유, 배치3 확인에서 잃음 → 로그인 PARTIAL(2건 보존) · 나머지 NOT_RUN · 종료 4 ·
    해제를 보내지 않음 · 다시 잡지 않음 · 확인도 더 하지 않음 · 연결 폐기."""
    go, lock, _ = cli_run
    lock["checks"] = [(LOCK_OWNER, LOCK_OWNER)] * 3 + [answer]
    code, out, err, log = go({LOGIN: [(1, 1), (1, 1), (1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    lines = lines_of(out)
    assert (
        f"  task={LOGIN} status=PARTIAL targets=5 processed=2 batches=2 "
        f"error=RunLockLost reason={reason}" in lines
    )
    assert (
        f"  task={CODE} status=NOT_RUN targets=5 processed=0 batches=0 reason={reason}"
        in lines
    )
    assert (
        f"  task={VERIFY} status=NOT_RUN targets=5 processed=0 batches=0 reason={reason}"
        in lines
    )
    assert "  task=inquiry_ip status=NOT_SELECTED changed=0" in lines
    assert f"[LOCK] status=LOST reason={reason}" in err
    assert "[FAIL] 잠금 유실로 중단" in err
    assert log.count(f"batch:{LOGIN}") == 2  # 세 번째 배치는 시작하지 않았다
    assert (
        lock["events"].count("check") == 4
    )  # 잃은 뒤에는 묻지 않는다(마지막 확인 · 재시도 없음)
    assert [kind for kind, _ in lock["log"]] == ["get"]  # 해제 없음 · 재획득 없음
    assert lock["events"][-2:] == ["invalidate", "close"]


def test_cli_lost_before_the_first_task(cli_run):
    go, lock, _ = cli_run
    lock["checks"] = [(None, LOCK_OWNER)]
    code, out, err, log = go({LOGIN: [(1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    for task in retention.AUTH_TASKS:
        assert f"  task={task} status=NOT_RUN" in out
    assert not [entry for entry in log if entry.startswith("batch:")]


def test_cli_lost_after_the_last_batch_keeps_ok_lines_and_says_done(cli_run):
    """모든 작업이 OK 로 끝난 뒤 마지막 확인에서 처음 잃음(D2): 작업 줄은 OK 그대로 · LOST_AFTER_LAST_BATCH · 다시 실행 불필요 안내 · 종료 4."""
    go, lock, _ = cli_run
    # 로그인 시작 · 배치 2 · 코드 시작 · 배치 1 · 확인 시작 · 배치 1 = 7번 보유, 마지막 확인에서 NULL
    lock["checks"] = [(LOCK_OWNER, LOCK_OWNER)] * 7 + [(None, LOCK_OWNER)]
    code, out, err, _ = go({LOGIN: [(1, 1), (0, 0)]})
    assert code == cli.EXIT_DB_ERROR
    assert f"  task={LOGIN} status=OK targets=5 processed=1 batches=1 error=None" in out
    assert "status=NOT_RUN" not in out
    assert "[LOCK] status=LOST_AFTER_LAST_BATCH reason=lock_released" in err
    assert "다시 실행할 필요는 없습니다" in err
    assert [kind for kind, _ in lock["log"]] == ["get"]
    assert "invalidate" in lock["events"]


def test_cli_lost_after_the_last_batch_with_a_failed_task_does_not_claim_done(cli_run):
    go, lock, _ = cli_run
    # 로그인 시작 · 배치 1(일반 오류) · 코드 2 · 확인 2 = 6번 보유, 마지막 확인에서 NULL
    lock["checks"] = [(LOCK_OWNER, LOCK_OWNER)] * 6 + [(None, LOCK_OWNER)]
    code, out, err, _ = go({LOGIN: [_mysql_error(1146)]})
    assert code == cli.EXIT_DB_ERROR
    assert f"  task={LOGIN} status=FAIL" in out
    assert "LOST_AFTER_LAST_BATCH" in err
    assert "다시 실행할 필요는 없습니다" not in err
    assert "끝나지 않은 작업이 있습니다" in err


@pytest.mark.parametrize(
    ("release", "reason"),
    [
        (0, "release_not_owner"),
        (None, "release_not_held"),
        (_mysql_error(2013), "release_error"),
    ],
    ids=["zero", "null", "error"],
)
def test_cli_release_failure_keeps_results_and_exits_4(cli_run, release, reason):
    go, lock, _ = cli_run
    lock["release"] = release
    code, out, err, _ = go({LOGIN: [(1, 1), (0, 0)]})
    assert code == cli.EXIT_DB_ERROR
    assert f"  task={LOGIN} status=OK targets=5 processed=1 batches=1 error=None" in out
    assert f"[LOCK] status=RELEASE_FAILED reason={reason}" in err
    assert "다시 실행할 필요는 없습니다" in err
    assert lock["events"][-2:] == [
        "invalidate",
        "close",
    ]  # 해제를 확인 못 한 연결은 버린다


def test_cli_cleanup_failures_do_not_hide_results(cli_run, monkeypatch):
    go, lock, _ = cli_run
    import app.db.session as session_module

    class _BadEngine:
        async def dispose(self):
            raise RuntimeError(SECRET)

    monkeypatch.setattr(session_module, "engine", _BadEngine())
    lock["close_error"] = RuntimeError(SECRET)
    code, out, err, _ = go({LOGIN: [(1, 1), (0, 0)]})
    assert code == cli.EXIT_OK  # 해제는 정상(1) — 정리 실패는 결과를 바꾸지 않는다
    assert f"  task={LOGIN} status=OK" in out and "[OK] 파기를 마쳤습니다." in out
    assert "[CLEANUP] status=FAILED step=lock_session_close" in err
    assert "[CLEANUP] status=FAILED step=engine_dispose" in err
    assert SECRET not in out + err


def test_cli_release_failure_with_invalidate_failure_does_not_claim_disposal(cli_run):
    """작업은 정상 완료 · RELEASE_LOCK 실패(NULL) · 잠금 연결 폐기(invalidate)도 실패(PM 리뷰 12/01): 종료 4 · 작업 줄 · 확정 건수 그대로 ·
    RELEASE_FAILED 사유 유지 · [CLEANUP] 줄 · 「폐기하지 못했다 · 해제는 아직 확인되지 않았다」 안내. 「연결은 버렸습니다」 라고 단정하지 않는다."""
    go, lock, _ = cli_run
    lock["release"] = None
    lock["invalidate_error"] = RuntimeError(SECRET)
    code, out, err, _ = go({LOGIN: [(1, 1), (0, 0)]})
    assert code == cli.EXIT_DB_ERROR
    assert f"  task={LOGIN} status=OK targets=5 processed=1 batches=1 error=None" in out
    assert f"  task={CODE} status=OK" in out and f"  task={VERIFY} status=OK" in out
    assert "[LOCK] status=RELEASE_FAILED reason=release_not_held" in err
    assert "[CLEANUP] status=FAILED step=lock_connection_invalidate" in err
    assert "잠금 연결을 폐기하지 못했습니다" in err
    assert "잠금 해제는 아직 확인되지 않았습니다" in err
    assert "연결은 버렸습니다" not in err
    assert lock["events"][-2:] == [
        "invalidate",
        "close",
    ]  # 폐기를 시도했다(그리고 실패)
    for leaked in (SECRET, str(LOCK_OWNER)):
        assert leaked not in out + err


def test_cli_invalidate_failure_after_loss_keeps_reason_and_results(cli_run):
    go, lock, _ = cli_run
    lock["checks"] = [(LOCK_OWNER, LOCK_OWNER)] * 2 + [(LOCK_OWNER + 1, LOCK_OWNER)]
    lock["invalidate_error"] = RuntimeError(SECRET)
    code, out, err, _ = go({LOGIN: [(1, 1), (1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    assert f"  task={LOGIN} status=PARTIAL targets=5 processed=1 batches=1" in out
    assert "[LOCK] status=LOST reason=lock_taken" in err
    assert "[CLEANUP] status=FAILED step=lock_connection_invalidate" in err
    assert SECRET not in out + err


@pytest.mark.parametrize("owner", [_mysql_error(2013), "x"], ids=["error", "not_int"])
def test_cli_owner_id_failure_starts_nothing(cli_run, owner):
    go, lock, calls = cli_run
    lock["owner"] = owner
    code, out, err, log = go({LOGIN: [(1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    assert "[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error" in err
    assert "lock_check" not in calls or calls["lock_check"] == []
    assert not [entry for entry in log if entry.startswith("batch:")]
    assert lock["events"][-2:] == ["invalidate", "close"]


def test_cli_get_lock_exception_is_exit_4_without_changes(cli_run):
    go, lock, calls = cli_run
    lock["get"] = _mysql_error(2013)
    code, _, err, log = go({LOGIN: [(1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    assert "ACQUIRE_FAILED" in err and "error=OperationalError" in err
    assert not [entry for entry in log if entry.startswith("batch:")]


def test_cli_output_has_no_connection_ids_or_sql_text(cli_run):
    go, lock, _ = cli_run
    lock["checks"] = [
        (LOCK_OWNER, LOCK_OWNER),
        OperationalError(
            f"SELECT IS_USED_LOCK('{SECRET}')", {"p": SECRET}, Exception(SECRET)
        ),
    ]
    code, out, err, _ = go({LOGIN: [(1, 1)]})
    assert code == cli.EXIT_DB_ERROR
    text = out + err
    for leaked in (SECRET, str(LOCK_OWNER), "IS_USED_LOCK", "CONNECTION_ID", "@"):
        assert leaked not in text


def test_cli_dry_run_takes_no_lock_and_checks_nothing(harness, capsys):  # noqa: F811
    _, state = harness
    assert cli.main([]) == cli.EXIT_OK
    assert state["lock"]["log"] == []
    assert "check" not in state["lock"].get("events", [])

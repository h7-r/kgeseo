"""시험운영 종료 일괄 파기(STEP 23B-3). 운영자가 단계별로 한 번씩 실행하는 내부 작업 — 서버 시작 · HTTP · 타이머에 연결하지 않는다.

    python -m scripts.purge_service_closure --phase members                    # 대상 · 31표 건수만(읽기 전용)
    python -m scripts.purge_service_closure --phase members --execute \\
        --confirm <DB 이름> --confirm-phase members                            # Phase A: 회원 · 게스트 · 플레이 · 문의 등
    python -m scripts.purge_service_closure --phase admins --execute \\
        --confirm <DB 이름> --confirm-phase admins-final                       # Phase C: 관리자 · 로그인 집계 · 감사 기록

작업 · 순서 · 조건은 `app.services.service_closure`(설계 `docs/service_closure_purge_design_v0.2.md`)와 같다.

- 기본은 dry-run: 읽기 전용 트랜잭션으로 작업별 · 표별 대상 건수와 31표 전체 건수만 센다(모든 줄 changed=0). 종료 기준 시각
  (2027-01-01 00:00 KST) 전에도 돌릴 수 있다 — `closure_gate=not_ended` 와 `execute_ready=no reasons=...` 를 함께 낸다(종료 코드 0,
  실행 가능하다는 뜻이 아니다).
- --execute 에는 --confirm(DB 이름)과 --confirm-phase(members · admins-final)를 정확히 적어야 한다. 설정의 DB 이름 · 실제 접속 DB ·
  확인 값이 모두 같아야 하고, 이 PC 시계와 DB 서버 시계가 5분 넘게 다르면 시작하지 않는다(종료 코드 2).
- 실행은 두 시계 중 **이른 쪽**이 종료 기준 시각을 지나야 한다. SERVICE_ENDS_AT 앞당김 · SERVICE_FORCE_ENDED 로는 열리지 않는다
  (종료 코드 2 · 잠금 전 거부 · 바꾸지 않음). 배치마다 DB 서버 시계를 다시 본다.
- 정기 파기 · 활동 시각 backfill 과 같은 DB 잠금(`GET_LOCK`)을 잡고 한다. 다른 실행이 잡고 있으면 종료 코드 3. 잠금 연결에서 작업 시작 전 ·
  배치 시도마다 · 끝에 다시 확인하고, 잃으면 남은 배치 · 작업을 하지 않는다(종료 코드 4).
- admins 는 잠금을 잡은 뒤 members 대상이 모두 0 인지 다시 센다. 남아 있으면 아무것도 바꾸지 않고 종료 코드 2.
- 한 작업이 끝나지 않으면(FAIL · PARTIAL) 뒤 작업은 NOT_RUN. 같은 명령을 다시 실행하면 남은 행만 지운다.
- 실행 끝에 단계 대상의 남은 건수와 31표 전체 건수를 낸다. 대상이 남아 있으면 종료 코드 4(`reason=residual_rows`).
- 출력: DB 이름 · 기준 시각 · 단계 · 작업 · 표 이름 · 건수 · 배치 수 · 오류 종류 이름 · 고정 사유 코드만.

**이 명령이 확인하지 못하는 것(운영 전제 조건 — 설계 §4 체크리스트)**: waegok-api · waegok-lobby 정지와 프로세스 종료, 같은 계정
연결 확인, 배포 · 운영 CLI · 직접 DB 쓰기 · 타이머 동결, Phase B(관리자 검증) 완료 기록, PM 승인. --confirm-phase 는 실행자의 확인
문구일 뿐 이를 인증하지 않는다. DB 잠금은 앱 쓰기를 막지 않는다.

종료 코드: 0 = 정상(dry-run · 단계 완료), 2 = 사용 · 확인 · 종료 전 · 단계 조건 거부(바꾸지 않음), 3 = 다른 실행 중(바꾸지 않음),
4 = DB 오류 · 잠금 문제 · FAIL · PARTIAL · NOT_RUN · 남은 대상(앞 배치는 이미 확정 — 작업 줄 참고).
"""

import argparse
import asyncio
import sys

from app.services import data_retention as retention
from app.services import service_closure as closure
from scripts import purge_retention_data as base

EXIT_OK = base.EXIT_OK
EXIT_USAGE = base.EXIT_USAGE
EXIT_BUSY = base.EXIT_BUSY
EXIT_DB_ERROR = base.EXIT_DB_ERROR

OPERATIONAL_NOTE = "[NOTE] 운영 전제 조건(API · 로비 정지 · 동결 · Phase B 기록 · PM 승인)은 이 명령이 확인하지 않습니다 — 설계 §4 체크리스트."


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = base._Parser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--phase", required=True, choices=closure.PHASES)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", default=None, help="--execute 때 대상 DB 이름")
    parser.add_argument(
        "--confirm-phase",
        default=None,
        help="--execute 때 단계 확인 문구: "
        + " · ".join(closure.PHASE_CONFIRMATIONS.values()),
    )
    parser.add_argument("--batch-size", type=int, default=retention.DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    try:
        retention.check_batch_size(args.batch_size)
    except ValueError:
        raise base.UsageError(
            f"--batch-size 는 1~{retention.MAX_BATCH_SIZE} 이어야 합니다."
        ) from None
    if not args.execute and (
        args.confirm is not None or args.confirm_phase is not None
    ):
        raise base.UsageError(
            "--confirm · --confirm-phase 는 --execute 와 함께만 씁니다."
        )
    if args.execute and args.confirm_phase != closure.PHASE_CONFIRMATIONS[args.phase]:
        raise base.UsageError(
            "--execute 에는 --confirm-phase 로 이 단계의 확인 문구를 정확히 적어야 합니다."
        )
    return args


def _table_counts(counts) -> str:
    return " ".join(f"{table}={count}" for table, count in counts)


def _plan_lines(planned, prefix: str) -> list[str]:
    return [
        f"  step={name} status={prefix} {_table_counts(counts.items())}"
        for name, counts in planned
    ]


def _result_line(item: closure.StepResult) -> str:
    line = (
        f"  step={item.step} status={item.status} batches={item.batches} "
        f"{_table_counts((t, item.deleted.get(t, 0)) for t in item.tables)}"
    )
    if item.error_code:
        line += f" error={item.error_code}"
    if item.lock_lost:
        line += f" reason={item.lock_lost}"
    return line


def _residual_lines(remaining, tables) -> list[str]:
    lines = [
        f"[REMAINING] {_table_counts(counts.items())} step={name}"
        for name, counts in remaining
    ]
    lines.append(f"[TABLES] {_table_counts(tables)}")
    return lines


async def _read(sessions, phase: str):
    async with sessions() as db:
        planned = await closure.plan(db, phase)
    async with sessions() as db:
        tables = await closure.count_tables(db)
    return planned, tables


async def _members_remaining(sessions):
    async with sessions() as db:
        return await closure.plan(db, closure.PHASE_MEMBERS)


async def _dry_run(sessions, args, due: bool) -> int:
    planned, tables = await _read(sessions, args.phase)
    reasons = [] if due else ["not_ended"]
    if args.phase == closure.PHASE_ADMINS:
        members = await _members_remaining(sessions)
        if closure.remaining_total(members):
            reasons.append("phase_a_remaining")
    print(
        f"closure_gate={'open' if due else 'not_ended'} "
        f"execute_ready={'no reasons=' + ','.join(reasons) if reasons else 'yes'}"
    )
    for line in _plan_lines(planned, "DRY_RUN"):
        print(line)
    print(f"[TABLES] {_table_counts(tables)}")
    print("[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)")
    print(OPERATIONAL_NOTE)
    return EXIT_OK


async def _run(args: argparse.Namespace) -> int:
    from app.core.config import settings
    from app.db import session as session_module

    configured_db = settings.db_name
    if args.execute and args.confirm != configured_db:
        print(
            "사용 오류: --execute 에는 --confirm 으로 지금 설정의 DB 이름을 정확히 적어야 합니다.",
            file=sys.stderr,
        )
        return EXIT_USAGE

    app_now = retention.current_time()
    sessions = session_module.AsyncSessionLocal
    mode = "EXECUTE" if args.execute else "DRY-RUN"
    lock: base._RunLock | None = None
    results: list[closure.StepResult] | None = None
    after = None  # (단계 남은 대상, 31표 건수)
    cleanup: list[str] = []
    unexpected: str | None = None
    try:
        try:
            now = await base._reference_time(sessions, configured_db, app_now)
        except base.CheckFailed as refusal:
            print(f"확인 실패: {refusal} 아무것도 바꾸지 않았습니다.", file=sys.stderr)
            return EXIT_USAGE
        due = closure.closure_is_due(now)
        print(
            f"[{mode}] phase={args.phase} db={configured_db} now={base._iso(now)} "
            f"closure_at={base._iso(closure.CLOSURE_AT)}"
        )
        if not args.execute:
            return await _dry_run(sessions, args, due)
        if not due:
            print(
                "[REFUSED] reason=not_ended — 두 시계가 모두 종료 기준 시각을 지나야 합니다. 아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_USAGE
        lock = base._RunLock(
            sessions(), base.LOCK_PREFIX + configured_db[: 64 - len(base.LOCK_PREFIX)]
        )
        try:
            got = await lock.acquire()
        except Exception as error:
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={base.LOCK_ACQUIRE_ERROR} error={type(error).__name__} — "
                "실행 잠금을 얻지 못했습니다. 아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_DB_ERROR
        if got == 0:
            print(
                "다른 파기 실행이 진행 중입니다(DB 잠금). 아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_BUSY
        if got != 1:
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={base.LOCK_ACQUIRE_ERROR} — 실행 잠금을 얻지 못했습니다. "
                "아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_DB_ERROR
        if args.phase == closure.PHASE_ADMINS:
            members = await _members_remaining(sessions)
            if closure.remaining_total(members):
                for name, counts in members:
                    print(f"[REMAINING] {_table_counts(counts.items())} step={name}")
                print(
                    "[REFUSED] reason=phase_a_remaining — members 대상이 남아 있습니다. 아무것도 바꾸지 않았습니다.",
                    file=sys.stderr,
                )
                await lock.release_lock()
                if lock.release:
                    print(
                        f"[LOCK] status=RELEASE_FAILED reason={lock.release}",
                        file=sys.stderr,
                    )
                return EXIT_USAGE
        print(OPERATIONAL_NOTE)
        results = await closure.run_phase(
            sessions, args.phase, batch_size=args.batch_size, lock_check=lock.check
        )
        after = await _read(sessions, args.phase)
        await lock.final_check()
        await lock.release_lock()
    except Exception as error:
        # 메시지에는 SQL · 값 · 접속 정보가 섞일 수 있어 종류 이름만 낸다
        print(f"[FAIL] DB 오류: {type(error).__name__}", file=sys.stderr)
        if results is None:
            return EXIT_DB_ERROR
        unexpected = type(error).__name__
    finally:
        if lock is not None:
            cleanup += await lock.close()
        try:
            await session_module.engine.dispose()
        except Exception:
            cleanup.append("engine_dispose")
        for step in cleanup:
            print(f"[CLEANUP] status=FAILED step={step}", file=sys.stderr)

    for item in results:
        print(_result_line(item))
    if after is not None:
        for line in _residual_lines(*after):
            print(line)
    failed = [f"{item.step}({item.status})" for item in results if item.status != "OK"]
    for line in base._lock_lines(lock, finished=not failed, cleanup=cleanup):
        print(line, file=sys.stderr)
    if failed:
        reason = (
            "잠금 유실로 중단"
            if lock.lost and not lock.final_lost
            else "끝나지 않은 작업"
        )
        print(
            f"[FAIL] {reason}: {', '.join(failed)} — 원인을 해소하고 전제 조건을 다시 확인한 뒤 같은 명령을 다시 실행합니다.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if lock.lost or lock.release:
        print(
            "[FAIL] 실행 잠금 문제(위 [LOCK] 줄) — 작업 처리는 끝났습니다.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if unexpected or after is None:
        print(
            "[FAIL] 결과를 받은 뒤 오류가 났습니다 — 작업 줄을 확인하세요.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if closure.remaining_total(after[0]):
        print(
            "[FAIL] reason=residual_rows — 단계 대상이 남아 있습니다(쓰기 주체가 있는지 확인).",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    print(f"[OK] phase={args.phase} 파기를 마쳤습니다.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except base.UsageError as error:
        print(f"사용 오류: {error}", file=sys.stderr)
        return EXIT_USAGE
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

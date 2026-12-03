"""기존 회차의 마지막 플레이 시각 백필(GUEST-D2). 운영자가 명시적으로 실행하는 내부 작업 — 서버 시작 · HTTP 에는 연결하지 않는다.

    python -m scripts.backfill_last_played_at                              # 예상 건수만(읽기 전용)
    python -m scripts.backfill_last_played_at --execute --confirm <DB 이름>  # 실제로 채운다

값 · 대상 · 보호 · 동시성은 `app.services.play_activity_backfill` 머리말과 같다. 운영 실행은 PM 담당이다(설계 §13 2단계).

- 기본은 확인(dry-run): 읽기 전용 트랜잭션 하나로 검토 · 복원 가능 · 근거 유형 · 보호 · 제외 건수만 센다(changed=0).
- --execute 에는 --confirm 으로 DB 이름을 한 번 더 적어야 한다. 설정의 DB 이름 · 실제로 접속한 DB · 확인 값이 모두 같아야 하고,
  다르면 아무것도 바꾸지 않고 종료 코드 2. 기준 시각 · 시계 확인(5분)은 정기 파기 CLI(`scripts.purge_retention_data`)와 같다.
- --execute 는 **정기 파기와 같은 실행 잠금**(`GET_LOCK`, 같은 이름)을 잡는다 — 파기 · 백필은 동시에 돌지 않는다. 다른 실행이 쥐고
  있으면 종료 코드 3. 잠금 획득 · 확인 · 유실 · 해제 처리와 `[LOCK]` 줄은 정기 파기 CLI 의 것을 그대로 쓴다(배치 시도 · 보정 쓰기
  시도마다 확인, 잃으면 남은 배치 · 보정을 하지 않고 종료 코드 4 — 이미 commit 한 배치 · 보정은 그대로 · 건수에 남는다).
- execute 도 시작할 때 예상 건수를 세어 `expected_*` 로 함께 보인다 — 실제 결과(updated 등)와 다를 수 있다(그 사이 앱 활동 · 승계).
- 다시 실행해도 안전하다: 값이 있는 회차는 대상이 아니다(updated=0).
- 출력에는 DB 이름 · 기준 시각 · 건수 · 배치 수 · 오류 종류 이름 · 고정 사유 코드만 나온다(회차 · 회원 · 익명 id, 시각 값, payload 없음).
- 종료 코드: 0 = 정상, 2 = 잘못된 사용 · 확인 실패(바꾸지 않음), 3 = 다른 실행 중(바꾸지 않음), 4 = DB 오류 · 잠금 오류
  (status=PARTIAL · FAIL 과 updated 를 본다 — 다시 실행하면 남은 회차만 채운다).
"""

import argparse
import asyncio
import sys

from app.services import data_retention as retention
from app.services import play_activity_backfill as backfill
from scripts import purge_retention_data as purge
from scripts.purge_retention_data import (
    EXIT_BUSY,
    EXIT_DB_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    CheckFailed,
    UsageError,
)

TASK = "last_played_at_backfill"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = purge._Parser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument(
        "--execute", action="store_true", help="실제로 채운다(없으면 건수만)"
    )
    parser.add_argument("--confirm", default=None, help="--execute 때 대상 DB 이름")
    parser.add_argument("--batch-size", type=int, default=backfill.DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    try:
        retention.check_batch_size(args.batch_size)
    except ValueError:
        raise UsageError(
            f"--batch-size 는 1~{retention.MAX_BATCH_SIZE} 이어야 합니다."
        ) from None
    return args


def _plan_fields(item: backfill.BackfillPlan, prefix: str = "") -> str:
    return " ".join(
        f"{prefix}{name}={getattr(item, name)}"
        for name in (
            "reviewed",
            "already_set",
            "legacy_protected",
            "kept_null_future",
            "restorable",
            "basis_created_at",
            "basis_event",
            "owner_guest",
            "owner_member",
            "conservative_npc_trigger_unknown",
            "conservative_unlisted_type",
            "auto_turn_after_value",
        )
    )


def _status(result: backfill.BackfillResult) -> str:
    # 채움(updated)이든 앞으로 보정(corrected_after_update)이든 commit 한 쓰기가 하나라도 있으면 PARTIAL(12/03 R04)
    if result.error_code:
        return "PARTIAL" if result.updated or result.corrected_after_update else "FAIL"
    return "OK"


def _result_line(result: backfill.BackfillResult) -> str:
    expected = (
        f"expected_restorable={result.expected.restorable} "
        if result.expected is not None
        else ""
    )
    retries = f" retries={len(result.retries)}" if result.retries else ""
    return (
        f"  task={TASK} status={_status(result)} {expected}updated={result.updated} "
        f"batches={result.batches} reviewed_keys={result.reviewed_keys} kept_null={result.kept_null} "
        f"set_concurrently={result.set_concurrently} deleted_concurrently={result.deleted_concurrently} "
        f"corrected_after_update={result.corrected_after_update} error={result.error_code}"
        + (f" reason={result.lock_lost}" if result.lock_lost else "")
        + retries
    )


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
    if not args.execute and args.confirm is not None:
        print("사용 오류: --confirm 은 --execute 와 함께만 씁니다.", file=sys.stderr)
        return EXIT_USAGE

    app_now = retention.current_time()
    sessions = session_module.AsyncSessionLocal
    mode = "EXECUTE" if args.execute else "DRY-RUN"
    lock: purge._RunLock | None = None
    result: backfill.BackfillResult | None = None
    cleanup: list[str] = []
    unexpected: str | None = None
    try:
        try:
            now = await purge._reference_time(sessions, configured_db, app_now)
        except CheckFailed as refusal:
            print(f"확인 실패: {refusal} 아무것도 바꾸지 않았습니다.", file=sys.stderr)
            return EXIT_USAGE
        print(f"[{mode}] db={configured_db} now={purge._iso(now)} task={TASK}")
        if not args.execute:
            async with sessions() as db:
                item = await backfill.plan(db, now)
            print(f"  task={TASK} status=DRY_RUN {_plan_fields(item)} changed=0")
            print("[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)")
            print("채우려면 --execute --confirm <DB 이름>.")
            return EXIT_OK
        lock = purge._RunLock(
            sessions(), purge.LOCK_PREFIX + configured_db[: 64 - len(purge.LOCK_PREFIX)]
        )
        try:
            got = await lock.acquire()
        except Exception as error:
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={purge.LOCK_ACQUIRE_ERROR} error={type(error).__name__} — "
                "실행 잠금을 얻지 못했습니다. 아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_DB_ERROR
        if got == 0:
            print(
                "다른 파기 · 백필 실행이 진행 중입니다(DB 잠금). 아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_BUSY
        if got != 1:
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={purge.LOCK_ACQUIRE_ERROR} — 실행 잠금을 얻지 못했습니다. "
                "아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_DB_ERROR
        await lock.check()  # 예상 건수를 세기 전에도 잠금을 쥐고 있는지
        async with sessions() as db:
            expected = await backfill.plan(db, now)
        print(f"  task={TASK} status=PLANNED {_plan_fields(expected, 'expected_')}")
        result = await backfill.run(
            sessions,
            now,
            batch_size=args.batch_size,
            lock_check=lock.check,
            expected=expected,
        )
        await lock.final_check()
        await lock.release_lock()
    except retention.RunLockLost:
        # 예상 건수 전 확인에서 잃음 — 아무것도 바꾸지 않았다
        result = backfill.BackfillResult(
            expected=None, error_code="RunLockLost", lock_lost=lock.lost
        )
    except Exception as error:
        print(f"[FAIL] DB 오류: {type(error).__name__}", file=sys.stderr)
        if result is None:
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
    print(_result_line(result))
    finished = result.error_code is None
    for line in purge._lock_lines(lock, finished=finished, cleanup=cleanup):
        print(line, file=sys.stderr)
    if not finished:
        reason = "잠금 유실로 중단" if result.lock_lost else "DB 오류로 중단"
        print(
            f"[FAIL] {reason}: {TASK}({_status(result)}) — 다시 실행하면 남은 회차만 채웁니다.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if lock.lost or lock.release:
        print(
            "[FAIL] 실행 잠금 문제(위 [LOCK] 줄) — 백필 처리는 끝났습니다.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if unexpected:
        print("[FAIL] 결과를 받은 뒤 오류가 났습니다(위 종류 이름).", file=sys.stderr)
        return EXIT_DB_ERROR
    print("[OK] 백필을 마쳤습니다.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except UsageError as error:
        print(f"사용 오류: {error}", file=sys.stderr)
        return EXIT_USAGE
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

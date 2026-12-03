"""보존 기간이 지난 개인정보 · 보안 데이터 파기. 운영자가 명시적으로 실행하는 내부 작업 — 서버 시작 · HTTP 에는 연결하지 않는다.

    python -m scripts.purge_retention_data                                     # 대상 건수만(읽기 전용 · 작업 8종 전부)
    python -m scripts.purge_retention_data --execute --confirm <DB 이름>        # 파기(기존 6종 — 신규 2종은 --tasks 로 이름을 적어야)
    python -m scripts.purge_retention_data --execute --confirm <DB 이름> \\
        --tasks inquiry_ip,audit_log_purge,inquiry_purge                        # 고른 작업만(운영 스케줄은 이 꼴)

대상 DB 는 앱 설정(.env 의 DB_*)이다. 작업 · 조건은 `app.services.data_retention` 과 같다(문의 IP 30일 · 감사 기록 행
1년 · 시험운영 종료 문의 파기 · 로그인 실패 집계 · 비밀번호 재설정 코드 · 코드 확인 실패 집계 각 1일). 운영 설정 · 실제 실행은 PM 담당이다.

- 기본은 확인(dry-run): 읽기 전용 트랜잭션으로 작업 전부의 대상 건수(종료 파기는 문의 · 답변 따로)만 센다. 모든 줄에 changed=0.
  실행할 수 없는 작업(종료 시각 전 종료 파기)은 status=SKIPPED 와 사유를 대상 건수와 따로 보인다.
- --execute 에는 --confirm 으로 DB 이름을 한 번 더 적어야 한다. 설정의 DB 이름 · 실제로 접속한 DB(`SELECT DATABASE()`) ·
  확인 값이 모두 같아야 하고, 하나라도 다르면 아무것도 바꾸지 않고 종료 코드 2.
- 기준 시각은 시작할 때 한 번 정한다: 이 PC 시계(UTC)와 DB 서버 시계(`UTC_TIMESTAMP()`) 중 **이른 쪽**. 모든 작업이 이
  값 하나를 쓰므로, 종료 파기는 두 시계가 모두 종료 시각을 지나야 열린다(종료 파기 DELETE 는 DB 서버 시계를 한 번 더 본다).
  시각을 바꾸는 옵션은 없다. DB 서버 시계를 못 읽거나, 두 시계가 5분 넘게 다르면 시작하지 않는다(종료 코드 2).
- 신규 파기 작업 `guest_play_purge` · `social_onboarding_purge`(12/02)는 **명시해야만 실행**한다: `--execute` 에서 `--tasks` 를 생략하면
  기존 6종만 돌고 두 작업은 status=NOT_SELECTED reason=explicit_tasks_required 로 건너뛴다(main 의 생략 범위와 같음). dry-run 은 8종 전부 센다.
- --tasks 로 실행할 작업을 이름으로 고정한다(쉼표로 구분 · 모르는 이름 · 중복이면 종료 코드 2). 고르지 않은 작업은 dry-run 에서
  status=NOT_SELECTED 로 건수만 보이고, --execute 에서는 건수도 세지 않고(그 표를 조회하지 않는다) 실행하지 않는다. 운영 스케줄은
  반드시 --tasks 로 검토한 작업만 부른다 — 후속 PR 이 새 작업을 더해도 배포만으로 자동 실행되지 않는다.
- --execute 는 DB 잠금(`GET_LOCK`, 대상 DB 별 이름)을 잡고 한다. 다른 실행(스케줄 · 수동)이 잡고 있으면 바로 끝낸다(종료 코드 3).
  잠금을 얻다 오류가 나면(`GET_LOCK` = NULL · 예외) 아무것도 바꾸지 않고 종료 코드 4(`[LOCK] status=ACQUIRE_FAILED`).
  잠금을 쥔 연결에서 각 작업 시작 전 · 배치 시도마다 · 모든 작업 뒤 잠금을 아직 쥐고 있는지 본다(STEP 19). 잃었으면 남은 배치 · 작업을 하지 않고
  (시작 못 한 작업은 status=NOT_RUN) 종료 코드 4 와 `[LOCK]` 줄로 알린다. 다시 잡지 않는다. 이미 커밋한 배치의 건수는 작업 줄에 그대로 나온다.
  잠금 해제가 확인되지 않으면(`RELEASE_LOCK` 0 · NULL · 예외) 작업 줄은 그대로 내고 종료 코드 4(`[LOCK] status=RELEASE_FAILED`).
- 출력에는 DB 이름 · 기준 시각 · 작업 이름 · 건수 · 배치 수 · 오류 종류 이름 · 고정 사유 코드만 나온다(본문 · 이메일 · IP · UA · 키 해시 ·
  접속 정보 · SQL 오류 원문 · 연결 ID 는 없다).
- 종료 코드: 0 = 정상(확인만 · 파기 · 대상 없음), 2 = 잘못된 사용 · 확인 실패(바꾸지 않음), 3 = 다른 실행이 진행 중(바꾸지 않음),
  4 = DB 오류 · 잠금 오류(실패한 배치는 롤백 · 그 전 배치는 이미 확정 — 작업 줄의 status=PARTIAL(일부 처리) · FAIL(처리 0) ·
  NOT_RUN(시작 안 함) 과 processed 를 보고, `[LOCK]` 줄로 잠금 문제를 본다. 대응은 운영 문서 §7).
"""

import argparse
import asyncio
import sys
from datetime import datetime, timedelta

from sqlalchemy import text

from app.services import data_retention as retention

MAX_CLOCK_SKEW = timedelta(minutes=5)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BUSY = 3
EXIT_DB_ERROR = 4

LOCK_PREFIX = "kgeseo_retention_purge:"  # MySQL 잠금 이름은 64자까지


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    # argparse 기본(종료 코드 2)과 같되, 잘못 넣은 값은 되풀이하지 않는다
    def error(self, message: str):
        raise UsageError("알 수 없는 옵션이거나 값이 잘못되었습니다.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    # 줄임 옵션(--exec · --conf 등)을 받지 않는다 — 파기 명령은 정확히 적은 것만 받는다
    parser = _Parser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument(
        "--execute", action="store_true", help="실제로 파기한다(없으면 건수만 센다)"
    )
    parser.add_argument("--confirm", default=None, help="--execute 때 대상 DB 이름")
    parser.add_argument("--batch-size", type=int, default=retention.DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--tasks",
        default=None,
        help=(
            "실행할 작업(쉼표 구분). 없으면 dry-run 은 전부, --execute 는 기존 6종만 — "
            f"{','.join(retention.EXPLICIT_ONLY_TASKS)} 는 이름을 적어야 실행: {','.join(retention.TASKS)}"
        ),
    )
    args = parser.parse_args(argv)
    try:
        retention.check_batch_size(args.batch_size)
    except ValueError:
        raise UsageError(
            f"--batch-size 는 1~{retention.MAX_BATCH_SIZE} 이어야 합니다."
        ) from None
    if args.tasks is None:
        # 생략: dry-run 은 전부 세고, execute 는 기존 6종만(신규 파기 작업은 이름을 적어야 실행 — EXPLICIT_ONLY_TASKS)
        args.tasks = (
            retention.DEFAULT_EXECUTE_TASKS if args.execute else retention.TASKS
        )
    else:
        try:
            args.tasks = retention.check_tasks(
                name.strip() for name in args.tasks.split(",")
            )
        except ValueError:
            raise UsageError(
                f"--tasks 는 {','.join(retention.TASKS)} 중에서 겹치지 않게 고릅니다."
            ) from None
    return args


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds") + "Z"


def _counts(targets: int | None, replies: int | None) -> str:
    text = f"targets={'-' if targets is None else targets}"
    return text if replies is None else f"{text} replies={replies}"


def _skip_note(skipped: str) -> str:
    return f"reason={skipped} purge_at={_iso(retention.INQUIRY_PURGE_AT)}"


def _plan_line(item: retention.TaskPlan, selected: bool = True) -> str:
    """dry-run 한 줄 — 대상 건수(문의 종료 파기는 답변 수도) · 실제 변경 0 · 건너뛰면 사유 · 고르지 않았으면 NOT_SELECTED."""
    if not selected:
        status, note = "NOT_SELECTED", ""
    elif item.skipped:
        status, note = "SKIPPED", f" {_skip_note(item.skipped)}"
    else:
        status, note = "DRY_RUN", ""
    return (
        f"  task={item.task} status={status} {_counts(item.targets, item.replies)} "
        f"changed=0{note}{_details(item.details, 'expected_')}"
    )


def _details(details, prefix: str = "") -> str:
    """여러 표를 정리하는 작업(guest_play_purge)만 표별 건수를 덧붙인다. 기존 6종은 빈 문자열(줄 그대로)."""
    if not details:
        return ""
    return "".join(f" {prefix}{name}={count}" for name, count in details)


def _committed_any(item: retention.TaskResult) -> bool:
    return bool(
        item.processed
        or item.replies_deleted
        or any(
            count for name, count in item.details or () if not name.startswith("kept_")
        )
    )


def _result_status(item: retention.TaskResult) -> str:
    if item.skipped:
        return "SKIPPED"
    if item.lock_lost and not item.error_code:
        # 실행 잠금을 잃어 시작하지 못한 고른 작업
        return "NOT_RUN"
    if item.error_code:
        # 앞 묶음이 이미 확정됐으면 부분 실패, 하나도 못 했으면 실패
        return "PARTIAL" if _committed_any(item) else "FAIL"
    return "OK"


def _result_line(item: retention.TaskResult) -> str:
    status = _result_status(item)
    if item.skipped:
        return (
            f"  task={item.task} status={status} {_counts(item.targets, None)} "
            f"changed=0 {_skip_note(item.skipped)}"
        )
    if status == "NOT_RUN":
        return (
            f"  task={item.task} status={status} {_counts(item.targets, None)} "
            f"processed=0 batches=0 reason={item.lock_lost}"
        )
    extra = (
        f" replies_deleted={item.replies_deleted}"
        if item.task == retention.TASK_INQUIRY_PURGE
        else ""
    )
    return (
        f"  task={item.task} status={status} {_counts(item.targets, None)} "
        f"processed={item.processed} batches={item.batches}{extra} error={item.error_code}"
        + (f" reason={item.lock_lost}" if item.lock_lost else "")
        + _details(item.details)
    )


class CheckFailed(Exception):
    """실제 변경 전 확인(접속 DB · 시계)이 통과하지 못했다. 메시지에는 값을 싣지 않는다."""


async def _reference_time(sessions, configured_db: str, app_now: datetime) -> datetime:
    """실제 접속한 DB 이름 · 서버 시계를 확인하고 실행 기준 시각(두 시계 중 이른 쪽)을 돌려준다."""
    try:
        async with sessions() as db:
            database, server_now = (
                await db.execute(text("SELECT DATABASE(), UTC_TIMESTAMP(6)"))
            ).one()
            await db.rollback()
    except Exception as error:
        raise CheckFailed(
            f"접속한 DB 와 DB 서버 시계를 읽지 못했습니다({type(error).__name__})."
        ) from None
    if database != configured_db:
        raise CheckFailed("접속한 DB 가 설정의 DB 이름과 다릅니다.")
    if not isinstance(server_now, datetime):
        raise CheckFailed("DB 서버 시계를 읽지 못했습니다.")
    if abs(server_now - app_now) > MAX_CLOCK_SKEW:
        raise CheckFailed(
            "이 PC 시계와 DB 서버 시계가 5분 넘게 다릅니다. 시계를 확인한 뒤 다시 실행하세요."
        )
    # 이른 쪽을 쓴다 — 어느 한 시계만 종료 시각을 지났으면 종료 파기는 열리지 않고, 정기 파기도 늦은 쪽 기준이 된다
    return min(app_now, server_now)


# 실행 잠금 획득 · 해제 결과(출력용 고정 코드). 유실 사유는 retention.LOCK_LOST_REASONS
LOCK_ACQUIRE_ERROR = "lock_acquire_error"
RELEASE_NOT_OWNER = "release_not_owner"
RELEASE_NOT_HELD = "release_not_held"
RELEASE_ERROR = "release_error"


class _RunLock:
    """--execute 의 실행 잠금(STEP 19). 잠금 세션 하나 · 그 연결 하나에서만 획득 · 확인 · 해제한다.

    - 획득 직후 그 연결의 `CONNECTION_ID()` 를 기억하고, 확인마다 `IS_USED_LOCK` 과 지금 연결 ID 를 같은 세션에서 읽는다.
    - 잃었다고 판정하면(첫 사유를 그대로 유지) 다시 잡지 않고, 그 세션으로 문장을 더 보내지 않으며(해제도 보내지 않는다), 확인을 다시 하지 않는다.
    - 정상 해제(`RELEASE_LOCK` = 1)를 확인하지 못한 연결은 잠금을 쥐고 있을 수 있으므로 풀에 돌려주지 않고 버린다(invalidate).
      `pool_pre_ping` 은 풀에서 꺼낼 때만 보는 기능이라, 실행 중인 연결의 복구를 기대하지 않는다.
    """

    def __init__(self, db, name: str) -> None:
        self.db, self.name = db, name
        self.connection = None  # 잠금을 잡은 연결(AsyncConnection)
        self.owner_id: int | None = None
        self.lost: str | None = None  # 처음 판정한 유실 사유 — 바뀌지 않는다
        self.final_lost = False  # 모든 작업 뒤 마지막 확인에서 처음 알았는가
        self.release: str | None = (
            None  # 해제 실패 사유(정상이거나 보내지 않았으면 None)
        )
        self.discard = False  # 연결을 풀에 돌려주지 않고 버릴 것인가

    async def acquire(self) -> int | None:
        """`GET_LOCK` 반환값 그대로(1 · 0 · None). 1 이면 같은 연결의 ID 를 기억한다 — 못 읽으면 예외(파기를 시작하지 않는다)."""
        self.connection = await self.db.connection()
        self.discard = (
            True  # 결과를 확인하기 전까지는 잠금을 쥐었을 수 있는 연결로 본다
        )
        got = (
            await self.db.execute(
                text("SELECT GET_LOCK(:name, 0)"), {"name": self.name}
            )
        ).scalar()
        if got == 0:
            self.discard = False  # 아무것도 쥐지 않았다 — 연결은 정상
        if got != 1:
            return got
        owner = (await self.db.execute(text("SELECT CONNECTION_ID()"))).scalar()
        if not isinstance(owner, int) or isinstance(owner, bool):
            raise CheckFailed("잠금 연결을 확인하지 못했습니다.")
        self.owner_id = owner
        return 1

    def _lose(self, reason: str):
        if self.lost is None:
            self.lost = reason
        raise retention.RunLockLost(self.lost)

    async def check(self) -> None:
        """아직 이 연결이 잠금을 쥐고 있으면 그냥 돌아온다. 아니면 RunLockLost(사유). 잃은 뒤에는 DB 에 묻지 않는다."""
        if self.lost is not None:
            raise retention.RunLockLost(self.lost)
        try:
            holder, current = (
                await self.db.execute(
                    text("SELECT IS_USED_LOCK(:name), CONNECTION_ID()"),
                    {"name": self.name},
                )
            ).one()
        except Exception:
            # 확인할 수 없으면 잃은 것으로 본다(fail closed) — 원래 연결이 살아 잠금을 쥐고 있을 수도 있어 연결은 버린다
            self._lose(retention.LOCK_CONNECTION_LOST)
        if current != self.owner_id:
            self._lose(retention.LOCK_CONNECTION_CHANGED)
        if holder is None:
            self._lose(retention.LOCK_RELEASED)
        if holder != self.owner_id:
            self._lose(retention.LOCK_TAKEN)

    async def final_check(self) -> None:
        """모든 작업 뒤 해제 전 마지막 확인 — 여기서 처음 잃은 것을 알면 final_lost(작업 결과는 바꾸지 않는다)."""
        if self.lost is not None:
            return
        try:
            await self.check()
        except retention.RunLockLost:
            self.final_lost = True

    async def release_lock(self) -> None:
        """잃지 않았을 때만 같은 연결에서 해제한다. 1 이 아니면(0 · NULL · 예외) 사유만 남긴다 — 예외를 밖으로 내지 않는다."""
        if self.lost is not None:
            return
        try:
            got = (
                await self.db.execute(
                    text("SELECT RELEASE_LOCK(:name)"), {"name": self.name}
                )
            ).scalar()
        except Exception:
            self.release = RELEASE_ERROR
            return
        if got == 1:
            self.discard = False  # 정상 해제를 확인했다 — 연결을 풀에 돌려줘도 된다
        elif got == 0:
            self.release = RELEASE_NOT_OWNER
        else:
            self.release = RELEASE_NOT_HELD

    async def close(self) -> list[str]:
        """잠금 세션을 닫는다. 버릴 연결은 먼저 invalidate. 실패한 단계 이름만 돌려준다(결과 · 사유를 가리지 않게)."""
        problems: list[str] = []
        if self.discard and self.connection is not None:
            try:
                await self.connection.invalidate()
            except Exception:
                problems.append("lock_connection_invalidate")
        try:
            await self.db.close()
        except Exception:
            problems.append("lock_session_close")
        return problems


def _lock_lines(
    lock: _RunLock, finished: bool, cleanup: list[str] | tuple[str, ...] = ()
) -> list[str]:
    """실행 수준 잠금 줄(작업 줄과 따로). finished: 고른 작업이 모두 OK · SKIPPED 로 끝났는가.
    cleanup: `_RunLock.close()` 등이 돌려준 정리 실패 단계 — 잠금 연결 폐기에 실패했으면 「버렸다」고 말하지 않는다."""
    lines = []
    done = "고른 작업의 처리는 모두 끝났습니다(작업 줄 참고) — 다시 실행할 필요는 없습니다."
    not_done = "끝나지 않은 작업이 있습니다(작업 줄의 PARTIAL · FAIL · NOT_RUN)."
    if lock.final_lost:
        lines.append(
            f"[LOCK] status=LOST_AFTER_LAST_BATCH reason={lock.lost} — 모든 작업 뒤 확인에서 실행 잠금을 잃은 것을 알았습니다. "
            "마지막 배치 동안 다른 실행과 겹쳤을 수 있으니 다른 실행이 있었는지 확인하세요. "
            + (done if finished else not_done)
        )
    elif lock.lost:
        lines.append(
            f"[LOCK] status=LOST reason={lock.lost} — 실행 잠금을 잃어 남은 배치 · 작업을 하지 않았습니다. "
            "이미 커밋한 배치는 작업 줄의 건수 그대로입니다."
        )
    if lock.release:
        if "lock_connection_invalidate" in cleanup:
            # 폐기 실패 — 잠금이 풀렸다고 단정하지 않는다(PM 리뷰 12/01)
            connection = (
                "(잠금 연결을 폐기하지 못했습니다 — [CLEANUP] 줄 참고. 잠금 해제는 아직 확인되지 않았습니다. "
                "스크립트가 끝나 물리적 연결이 닫히면 서버가 그 잠금을 해제합니다)"
            )
        else:
            connection = "(연결은 버렸습니다 — 끊긴 연결의 잠금은 서버가 풉니다)"
        lines.append(
            f"[LOCK] status=RELEASE_FAILED reason={lock.release} — 잠금 해제를 확인하지 못했습니다"
            + connection
            + ". "
            + (done if finished else not_done)
        )
    return lines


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
    lock: _RunLock | None = None
    results: list[retention.TaskResult] | None = None
    cleanup: list[str] = []
    unexpected: str | None = (
        None  # 결과를 받은 뒤 난 예기치 못한 오류(종류 이름) — 결과는 그대로 내고 종료 4
    )
    try:
        try:
            # 실행 기준 시각 — 여기서 한 번만 정한다
            now = await _reference_time(sessions, configured_db, app_now)
        except CheckFailed as refusal:
            print(f"확인 실패: {refusal} 아무것도 바꾸지 않았습니다.", file=sys.stderr)
            return EXIT_USAGE
        print(f"[{mode}] db={configured_db} now={_iso(now)}")
        if not args.execute:
            async with sessions() as db:
                plans = await retention.plan(db, now)
            for item in plans:
                print(_plan_line(item, selected=item.task in args.tasks))
            print("[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)")
            print("파기하려면 --execute --confirm <DB 이름>.")
            return EXIT_OK
        lock = _RunLock(
            sessions(), LOCK_PREFIX + configured_db[: 64 - len(LOCK_PREFIX)]
        )
        try:
            got = await lock.acquire()
        except Exception as error:
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={LOCK_ACQUIRE_ERROR} error={type(error).__name__} — "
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
            # NULL — 다른 실행 때문이 아니라 잠금을 얻다 오류가 났다(D7)
            print(
                f"[LOCK] status=ACQUIRE_FAILED reason={LOCK_ACQUIRE_ERROR} — 실행 잠금을 얻지 못했습니다. "
                "아무것도 바꾸지 않았습니다.",
                file=sys.stderr,
            )
            return EXIT_DB_ERROR
        results = await retention.run_all(
            sessions,
            now,
            batch_size=args.batch_size,
            tasks=args.tasks,
            lock_check=lock.check,
        )
        await lock.final_check()
        await lock.release_lock()
    # 메시지에는 SQL · 값 · 접속 정보가 섞일 수 있어 종류 이름만 낸다
    except Exception as error:
        print(f"[FAIL] DB 오류: {type(error).__name__}", file=sys.stderr)
        if results is None:
            return EXIT_DB_ERROR
        unexpected = type(error).__name__
    finally:
        # 정리 실패가 결과 · 유실 사유를 가리지 않게 — 실패한 단계 이름만 모은다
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
    for task in retention.TASKS:
        if task not in args.tasks:
            note = (
                " reason=explicit_tasks_required"
                if task in retention.EXPLICIT_ONLY_TASKS
                else ""
            )
            print(f"  task={task} status=NOT_SELECTED changed=0{note}")
    failed = [
        f"{item.task}({_result_status(item)})"
        for item in results
        if _result_status(item) in ("PARTIAL", "FAIL", "NOT_RUN")
    ]
    for line in _lock_lines(lock, finished=not failed, cleanup=cleanup):
        print(line, file=sys.stderr)
    if failed:
        reason = (
            "잠금 유실로 중단" if lock.lost and not lock.final_lost else "실패한 작업"
        )
        print(f"[FAIL] {reason}: {', '.join(failed)}", file=sys.stderr)
        return EXIT_DB_ERROR
    if lock.lost or lock.release:
        print(
            "[FAIL] 실행 잠금 문제(위 [LOCK] 줄) — 작업 처리는 끝났습니다.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    if unexpected:
        print(
            "[FAIL] 결과를 받은 뒤 오류가 났습니다(위 종류 이름) — 작업 줄을 확인하세요.",
            file=sys.stderr,
        )
        return EXIT_DB_ERROR
    print("[OK] 파기를 마쳤습니다.")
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

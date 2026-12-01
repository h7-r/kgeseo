# 정기 파기 GET_LOCK 연결 유실 안정성 개선 — 설계 v0.2 (STEP 19-1 보완, 세진 12/01)

- 기준: `main` @ `cfe77edc`(PR #224 병합 커밋, 12/01 10:35 KST — 병합 트리는 #224 의 `001d0074` 와 같다) 위의 브랜치 `feat/SJ-retention-lock-safety`.
- 범위: `scripts/purge_retention_data.py`(CLI) · `app/services/data_retention.py`(서비스)의 **실행 잠금 획득 · 보유 확인 · 해제**와 **잠금 유실 시 중단 · 보고**.
  파기 조건 · 인증 정책 · 운영 타이머 · 마이그레이션은 바꾸지 않는다.
- 결정: **A안(비동기 `lock_check` callback)** 확정. CLI 가 잠금 연결 · 잠금 SQL 을 관리하고, 서비스는 callback 으로 계속해도 되는지만 묻는다.
- §0 의 D1~D7 은 **미르 PM 승인 완료(12/01)** — STEP 19-2 에서 구현했다.
- v0.1 → v0.2: 반환값 표(§4.1) · 연결 신원과 pool_pre_ping(§4.3) · `lock_lost` 타입과 결과 보존(§6.3) · 실행 수준 결과 분리(§6.4) ·
  남는 위험 표현(§9.3) · 시험 A/B(§9.2) · 조회 비용(§9.4) · 운영 대응 문구(§10).

## 배경 — 운영 반영 상태(PM 보고 12/01)

- #224 병합 · 배포 뒤 12/01 10:41 KST 수동 실행: `login_throttle_purge` dry-run 37 / 삭제 37 · `password_reset_code_purge` 2 / 2 ·
  `password_reset_verify_throttle_purge` 2 / 2 · 모두 OK · 각 1배치 · 오류 없음.
- 운영 타이머(매일 04:10 KST)의 `--tasks` 가 **6종 전부**로 늘었다 — 이제 정기 실행 하나가 같은 잠금 아래 6종을 차례로 한다(실행 시간 · 잠금 보유 시간이 늘어
  잠금 연결 유실의 영향 범위도 커진다). 첫 자동 실행(12/02 04:10 KST) 결과는 아직 확인 전이다.
- 이 설계가 다루는 잠금 구조는 #224 · 병합 뒤 main 에서 바뀌지 않았다(§1 의 호출 관계 · 연결 수명 그대로).

## 0. 결정 사항(미르 PM 승인 12/01)

| # | 사항 | 결정 |
|---|---|---|
| D1 | 잠금 유실로 시작하지 못한 고른 작업 | 새 상태 `NOT_RUN` |
| D2 | 모든 작업을 마친 뒤 마지막 확인에서 잠금 유실 | 종료 코드 4(작업 줄은 원래 상태 그대로) |
| D3 | `RELEASE_LOCK` 실패(반환 0 · NULL · 예외) | 종료 코드 4(작업 줄은 원래 상태 그대로) |
| D4 | 이미 끝난 작업의 결과 · 커밋 건수 | 그대로 유지 · 출력 |
| D5 | 확인 통과 직후 유실로 생기는 배치 하나의 겹침 가능성 | 받아들인다(§9.3) |
| D6 | 중단 뒤 다시 실행 | 자동 재실행 없음. 원인 확인 · dry-run 뒤 운영자 판단(§10) |
| D7 | `GET_LOCK` = NULL(획득 오류) | 예전 종료 코드 3 → **4** · `[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error`(「다른 실행 진행 중」이 아니다). 기존 시험 기대값 · 운영 문서 종료 코드 표 변경 승인 |

## 1. 지금 구조(main cfe77edc = #224 001d0074 와 같은 코드)

### 1.1 호출 관계
```
CLI main → _run(args)
 ├─ _reference_time(sessions, db, app_now)          세션 S0: SELECT DATABASE(), UTC_TIMESTAMP(6) → rollback → 닫음
 ├─ (dry-run) retention.plan(S1, now)               세션 S1: 읽기 전용 트랜잭션 → rollback → 닫음 · 잠금 없음
 └─ (execute)
     async with sessions() as lock_db:              세션 L(잠금 세션)
       got = SELECT GET_LOCK(name, 0)               → L 의 autobegin 트랜잭션이 연결 C_L 을 쥔다(끝날 때까지)
       got != 1(0 · NULL 모두) → "다른 파기 실행이 진행 중" · EXIT_BUSY(3)
       try:
         retention.run_all(sessions, now, batch_size, tasks)
           ├─ plan(S_p, now, chosen)                고른 작업만 COUNT(읽기 전용) — 실패하면 고른 작업 전부 FAIL
           └─ for task in chosen: run_task(...)
                 while True: _run_batch(...)
                     for attempt in 1..(3 if 신규 인증 3종 else 1):
                       async with sessions() as db, db.begin():   세션 S_b · 연결 C_b(풀) · 배치 하나 = 트랜잭션 하나
                         runner(db, now, batch_size)              키 SELECT(잠금 없음) → UPDATE/DELETE(키 + 조건 재확인) → 커밋
                       OperationalError 1205/1213 → 다음 시도(신규 3종만) · 그 밖 → raise
                 except SQLAlchemyError → TaskResult(error_code=종류명) · 커밋한 건수 유지 · 다음 task 계속
       finally:
         L: SELECT RELEASE_LOCK(name)(반환값을 보지 않는다) → L.rollback()
     except Exception → "[FAIL] DB 오류: <종류>" · EXIT_DB_ERROR(4)   ← 결과 줄 출력 전
   finally: engine.dispose()
 결과 줄 · NOT_SELECTED 줄 · 실패 있으면 4, 아니면 0
```

### 1.2 연결 수명
| 세션 | 연결 | 수명 |
|---|---|---|
| 잠금 세션 L | C_L 하나 | `GET_LOCK` 이 연 트랜잭션이 RELEASE · rollback 까지 C_L 을 붙잡는다. 그동안 L 로 다른 문장을 보내지 않는다 |
| 계획 S_p · 배치 S_b | 풀에서 매번 꺼냄 | 배치마다 새 세션 · 트랜잭션 |

## 2. 재현된 문제와 원인(STEP 18, 격리 MySQL)

| 관찰 | 코드상 원인 |
|---|---|
| A 의 C_L 을 KILL → 잠금이 풀리고 B 가 GET_LOCK 성공 | `GET_LOCK` 은 연결에 묶인다(MySQL) |
| B 가 잠금을 쥔 동안 A 가 배치 5개를 더 함 | 잠금 확인이 어디에도 없다 · 배치는 C_b 로 하므로 C_L 이 죽어도 계속 |
| 잘못된 삭제는 관찰되지 않음 · 처리 합계 정확 | 배치 DML 의 키 + 조건 재확인(시험한 상황의 관찰 — 보장 아님) |
| A 종료 코드 4 · 결과 줄 없음 | `finally` 의 `RELEASE_LOCK` 예외가 바깥 `except` 로 → 결과 출력 전 `return 4` |

## 3. 요구사항
배치마다(재시도 포함) 잠금 보유 확인 · 유실 감지 · 남은 배치 · 작업 중단(자동 재획득 없음) · 커밋 건수 보존 · 종료 코드 4 + 사유 ·
일반 DB 오류는 지금처럼 다음 작업 계속 · 실제 MySQL 유실 · 중복 실행 시험.

## 4. 잠금 획득 · 확인 · 해제

### 4.1 반환값과 처리
| 문장 | 결과 | 뜻(MySQL) | 처리 |
|---|---|---|---|
| `SELECT GET_LOCK(:name, 0)` | 1 | 획득 | `SELECT CONNECTION_ID()` 를 **같은 세션 L** 에서 읽어 `owner_id` 로 기억 → 실행 |
| | 0 | 다른 연결이 보유(대기 0초 만료) | 지금 그대로 종료 3 · 「다른 파기 실행이 진행 중」 · 아무것도 바꾸지 않음 |
| | NULL | 획득 중 오류(서버가 스레드를 끊음 · 메모리 부족 등) | 지금: 0 과 같게 종료 3. 제안(D7): 종료 4 · `[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error` · 아무것도 바꾸지 않음 |
| | 예외 | 연결 오류 등 | 지금 그대로 바깥 처리(종료 4 · 종류 이름만) · 아무것도 바꾸지 않음 |
| `SELECT CONNECTION_ID()`(획득 직후) | 예외 | 획득 직후 연결 오류 | 잠금도 연결과 함께 사라졌다 → 실행하지 않고 종료 4 · `reason=lock_connection_lost` |
| `SELECT IS_USED_LOCK(:name), CONNECTION_ID()`(확인) | `(owner_id, owner_id)` | 보유 중 | 계속 |
| | `(NULL, *)` | 아무도 보유하지 않음 | 유실 `lock_released` |
| | `(다른 id, *)` | 다른 연결이 보유 | 유실 `lock_taken` |
| | `(*, owner_id 아님)` | 이 세션의 연결이 바뀜 | 유실 `lock_connection_changed` |
| | 예외 | C_L 끊김 등 | 유실 `lock_connection_lost` |
| `SELECT RELEASE_LOCK(:name)` | 1 | 이 연결이 쥔 잠금을 풀었다 | 정상 |
| | 0 | 잠금은 있으나 이 연결의 것이 아님 | 해제 실패 `release_not_owner`(D3 → 4) |
| | NULL | 그런 잠금이 없음(이미 풀림) | 해제 실패 `release_not_held`(D3 → 4) |
| | 예외 | 연결 오류 | 해제 실패 `release_error`(D3 → 4) |

- 사유 판정 순서(확인): 예외 → 연결 변경 → NULL → 다른 보유자. 사유 코드는 위 표의 고정 문자열뿐(값 · 메시지 · 연결 ID 는 출력하지 않는다).
- 이미 유실을 판정했으면 **`RELEASE_LOCK` 을 보내지 않는다**(원래 연결이 아니거나 죽은 연결이다). 해제 시도도 실패도 없으므로 `[LOCK]` 줄은 유실 사유 하나만.

### 4.2 유실 뒤 금지 사항
- 다시 `GET_LOCK` 하지 않는다(자동 재획득 없음) · L 을 rollback 해 다시 쓰지 않는다 · 새 세션으로 확인하지 않는다.
- 원래 연결(owner_id)이 아닌 연결에서 잠금을 「보유 중」으로 보거나 `RELEASE_LOCK` 하지 않는다.
- 잠금 확인은 배치 재시도(1205 · 1213) 대상이 아니다: 확인 함수 안의 DB 예외는 그 자리에서 `RunLockLost` 로 바뀌고, 서비스는 확인을
  `OperationalError` 를 잡는 `try` **밖에서** 부른다 → 재시도 루프가 확인 실패를 다시 하지 않는다.

### 4.3 연결 신원 · `pool_pre_ping`
- `pool_pre_ping=True`(app/db/session.py)는 **풀에서 연결을 꺼낼 때** 살아 있는지 보는 기능이다. 이미 꺼내 쓰는 연결(열린 트랜잭션의 C_L)이 끊기면
  다음 문장이 `OperationalError`(2013 · 2006 등)로 실패할 뿐, 그 자리에서 자동 재연결되지 않는다 — 이 설계는 실행 중 자동 재연결을 가정하지 않는다.
- 다만 L 을 rollback · 닫은 뒤 다시 쓰면 풀에서 **새 연결**(pre_ping 통과)을 받는다. 그 연결은 잠금 주인이 아니다 → `owner_id` 비교로 걸러낸다
  (`lock_connection_changed`). 지금 설계는 L 을 rollback 하지 않으므로 방어용이다.

## 5. 서비스 구조 — A안
서비스에는 「확인 함수」와 「유실 예외」만 더한다. 잠금 SQL · 연결 · 연결 ID 는 CLI 안 `_RunLock` 에만 있다.
서비스가 CLI 를 모르고, `lock_check` 를 넘기지 않는 기존 호출(시험 · 직접 호출)은 지금과 똑같다.

## 6. 설계

### 6.1 서비스(`app/services/data_retention.py`)
```python
LOCK_LOST_REASONS = ("lock_released", "lock_taken", "lock_connection_changed", "lock_connection_lost")

class RunLockLost(Exception):
    """실행 잠금을 잃었다 — 이 실행의 남은 배치 · 작업을 하지 않는다. reason 은 LOCK_LOST_REASONS 중 하나."""
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason

LockCheck = Callable[[], Awaitable[None]]   # 보유 중이면 그냥 돌아오고, 아니면 RunLockLost

@dataclass(frozen=True)
class TaskResult:
    ...                                 # 기존 필드 그대로
    lock_lost: str | None = None        # 이 작업이 잠금 유실로 멈췄거나 시작하지 못했으면 사유 코드(LOCK_LOST_REASONS), 아니면 None

async def run_all(sessions, now, *, batch_size=..., tasks=TASKS, lock_check: LockCheck | None = None) -> list[TaskResult]
async def run_task(sessions, task, now, *, targets=None, batch_size=..., lock_check: LockCheck | None = None) -> TaskResult
async def _run_batch(sessions, task, runner, now, batch_size, lock_check: LockCheck | None = None)
```
- `_run_batch`: 시도마다(1205 · 1213 재시도 포함) **트랜잭션을 열기 전, `try` 밖에서** `await lock_check()`.
- `run_task`: `RunLockLost` 를 잡아 그때까지 커밋한 `processed` · `batches` · `replies_deleted` 그대로 + `error_code="RunLockLost"` · `lock_lost=e.reason` 을 돌려준다.
  `SQLAlchemyError` 처리는 지금 그대로(다음 작업 계속).
- `run_all`: 계획 뒤 **각 작업 시작 전** `lock_check()`. 유실(작업 시작 전 확인 실패이거나 앞 작업이 `lock_lost` 로 끝남)이면 그 뒤의 고른 작업은 실행하지 않고
  `TaskResult(task, targets, lock_lost=reason)`(processed 0 · batches 0 · error_code None)로 돌려준다 = `NOT_RUN`.
  - 종료 시각 전이라 원래 `SKIPPED` 였을 `inquiry_purge` 도 유실 뒤라면 `NOT_RUN` 이다(실행 여부를 판단하지 않았다). `NOT_SELECTED` 는 고르지 않은 작업 그대로.
- 계획(읽기 전용) 앞에는 확인을 넣지 않는다 — 쓰기가 없고 첫 작업 시작 전에 확인한다.

### 6.2 CLI(`scripts/purge_retention_data.py`)
```python
class _RunLock:   # CLI 안에만 · 상태는 이 객체 하나
    name: str
    owner_id: int | None          # 획득 직후 CONNECTION_ID()
    lost: str | None              # 처음 판정한 유실 사유 — 한 번 정하면 바뀌지 않는다(첫 사유 유지)
    final_lost: bool              # 모든 작업 뒤 마지막 확인에서 처음 유실을 알았는가
    release: str | None           # 해제 결과: None(정상 또는 보내지 않음) · release_not_owner · release_not_held · release_error
    async def acquire(self) -> int | None      # GET_LOCK 반환값 그대로(1 · 0 · None) — 1 이면 owner_id 기록
    async def check(self) -> None              # §4.1 확인 — 유실이면 lost 를 (비었을 때만) 정하고 RunLockLost(lost)
    async def release_lock(self) -> None       # lost 가 있으면 보내지 않음 · 결과는 release 에만(lost 를 덮지 않음)
```
- 순서: `acquire` → `run_all(..., lock_check=lock.check)` → (모든 작업 뒤) `check()` 한 번 더 → `release_lock()` → **결과 줄 모두 출력** → `[LOCK]` 줄 → 종료 코드.
- 해제 예외는 `release` 에 기록만 하고 밖으로 내보내지 않는다 → 결과 줄이 가려지지 않는다.

### 6.3 작업 결과 판정(CLI `_result_status` 확장)
| 조건 | 상태 |
|---|---|
| `skipped` 있음 | `SKIPPED`(정책상 건너뜀 — 지금 그대로) |
| `lock_lost` 있음 · `error_code` 없음 | `NOT_RUN`(시작 안 함) |
| `error_code` 있음(`RunLockLost` 포함) · processed 또는 replies_deleted > 0 | `PARTIAL`(커밋한 배치 있음) |
| `error_code` 있음 · 둘 다 0 | `FAIL` |
| 그 밖 | `OK` |
- 마지막 확인 유실(D2) · 해제 실패(D3)는 **작업 결과를 바꾸지 않는다** — 그 작업들은 원래 상태(OK 등) 그대로 출력.

### 6.4 실행 수준 결과(작업 결과와 분리)
| 실행 결과 | 조건 | 종료 코드 |
|---|---|---|
| 정상 | 작업 실패 없음 · 유실 없음 · 해제 정상 | 0 |
| 작업 실패 | 작업 하나 이상 PARTIAL/FAIL(일반 DB 오류) | 4(지금 그대로) |
| 잠금 유실로 중단 | 실행 중 `lost` | 4 |
| 마지막 확인 유실 | 모든 작업 뒤 처음 `lost`(D2) | 4 |
| 해제 실패 | `release` 기록(D3) | 4 |
- 여러 개가 겹치면 `[LOCK]` 줄을 각각 낸다(유실 사유 · 해제 결과). 해제 실패가 유실 사유를 덮지 않는다(유실이면 해제를 보내지 않으므로 둘이 함께 나오지 않는다).

## 7. 출력 예시(`--tasks` 신규 3종, batch 1 — 값은 예시)

정상 완료(지금과 같음)
```
[EXECUTE] db=waegok now=2026-12-02T19:10:00Z
  task=login_throttle_purge status=OK targets=3 processed=3 batches=3 error=None
  task=password_reset_code_purge status=OK targets=0 processed=0 batches=0 error=None
  task=password_reset_verify_throttle_purge status=OK targets=1 processed=1 batches=1 error=None
  task=inquiry_ip status=NOT_SELECTED changed=0            (나머지 NOT_SELECTED 줄 생략)
[OK] 파기를 마쳤습니다.                                                     exit 0
```
다른 실행이 잠금 보유(GET_LOCK 0 — 지금과 같음)
```
다른 파기 실행이 진행 중입니다(DB 잠금). 아무것도 바꾸지 않았습니다.             (stderr) exit 3
```
획득 오류(GET_LOCK NULL — D7 제안. 승인 전에는 위 「종료 3」과 같다)
```
[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error — 잠금을 얻지 못했습니다. 아무것도 바꾸지 않았습니다.   (stderr) exit 4
```
첫 배치 전 유실(첫 작업 시작 전 확인)
```
  task=login_throttle_purge status=NOT_RUN targets=3 processed=0 batches=0 reason=lock_connection_lost
  task=password_reset_code_purge status=NOT_RUN targets=0 processed=0 batches=0 reason=lock_connection_lost
  task=password_reset_verify_throttle_purge status=NOT_RUN targets=1 processed=0 batches=0 reason=lock_connection_lost
[LOCK] status=LOST reason=lock_connection_lost — 실행 잠금을 잃어 남은 작업을 하지 않았습니다.   (stderr)
[FAIL] 잠금 유실로 중단: login_throttle_purge(NOT_RUN), password_reset_code_purge(NOT_RUN), password_reset_verify_throttle_purge(NOT_RUN)   exit 4
```
일부 배치 커밋 뒤 유실(재시도 전 유실도 같은 모양 — 그 시도는 시작하지 않는다)
```
  task=login_throttle_purge status=PARTIAL targets=3 processed=1 batches=1 error=RunLockLost reason=lock_taken
  task=password_reset_code_purge status=NOT_RUN targets=0 processed=0 batches=0 reason=lock_taken
  task=password_reset_verify_throttle_purge status=NOT_RUN targets=1 processed=0 batches=0 reason=lock_taken
[LOCK] status=LOST reason=lock_taken — ...                                                              exit 4
```
첫 배치 확인에서 유실(그 작업은 시작했으나 커밋 0)
```
  task=login_throttle_purge status=FAIL targets=3 processed=0 batches=0 error=RunLockLost reason=lock_released
  ...NOT_RUN...                                                                                         exit 4
```
작업 사이 유실
```
  task=login_throttle_purge status=OK targets=3 processed=3 batches=3 error=None
  task=password_reset_code_purge status=NOT_RUN ... reason=lock_released
  task=password_reset_verify_throttle_purge status=NOT_RUN ... reason=lock_released
[LOCK] status=LOST reason=lock_released — ...                                                           exit 4
```
모든 작업 뒤 마지막 확인에서 유실(D2)
```
  task=... status=OK ...                      (작업 줄 원래 상태 그대로)
[LOCK] status=LOST_AFTER_LAST_BATCH reason=lock_connection_lost — 작업은 끝났지만 마지막 배치 동안 다른 실행과 겹쳤을 수 있습니다.   exit 4
```
마지막 확인은 통과 · 해제만 실패(D3)
```
  task=... status=OK ...
[LOCK] status=RELEASE_FAILED reason=release_error — 잠금 해제를 확인하지 못했습니다(연결이 끊겼다면 서버가 이미 풀었습니다).   exit 4
```
- 출력: DB 이름 · 기준 시각 · 작업 이름 · 건수 · 상태 · 사유 코드 · 오류 종류 이름만. 이메일 · IP · 해시 · 코드 · 증표 · SQL 오류 원문 · 연결 ID · 접속 정보 없음.

## 8. 예상 변경 파일 · 인터페이스
| 파일 | 변경 |
|---|---|
| `backend/app/services/data_retention.py` | `RunLockLost` · `LockCheck` · `LOCK_LOST_REASONS` · `TaskResult.lock_lost` · 세 함수의 `lock_check=None` · 중단 처리 |
| `backend/scripts/purge_retention_data.py` | `_RunLock`(획득 · 확인 · 해제 반환값) · 결과 출력과 해제 분리 · `NOT_RUN` · `[LOCK]` 줄 · 실행 수준 종료 코드 |
| `backend/docs/data_retention_operations.md` | 종료 코드 4 의 새 모양 · `[LOCK]` 줄 · 대응 절차(§10) · 알려진 한계 갱신 |
| `backend/tests/test_data_retention.py` | 가짜 세션이 `CONNECTION_ID()` · `IS_USED_LOCK` 과 RELEASE 반환값에 답하게 · 가짜 `run_all` 이 `lock_check` 를 받게(기계적) · 새 단위 시험 · (D7 승인 시) NULL 획득 기대값 |
| `backend/tests/test_auth_retention_races_mysql.py` | `test_get_lock_connection_loss_*` 를 새 동작으로(A 중단 · B 보유 중 A 배치 0) |
| (신규) `backend/tests/test_retention_lock_safety_mysql.py` | 실제 MySQL 유실 · 중복 실행 시험(§9.2) |
기존 함수 시그니처는 키워드 인자 추가뿐(기본값 None). 반환 타입 그대로(`TaskResult` 필드 하나 추가 · 기본값 있음).

## 9. 시험 · 위험

### 9.1 단위(가짜 세션 · DB 없음)
- 획득: 1 → 실행 · 0 → 3 · NULL → (D7 결정대로) · 예외 → 4 · 획득 직후 `CONNECTION_ID()` 예외 → 실행 안 함 4.
- 확인: 보유 · NULL → `lock_released` · 다른 id → `lock_taken` · 연결 id 변경 → `lock_connection_changed` · 예외 → `lock_connection_lost`(그 뒤 L 로 문장 없음 · 재시도 없음).
- 해제: 1 정상 · 0 → `release_not_owner` · NULL → `release_not_held` · 예외 → `release_error` · 유실 뒤에는 해제 문장 없음 · 해제 실패가 첫 유실 사유를 덮지 않음.
- 서비스: 첫 작업 전 유실 → 전부 NOT_RUN · n 번째 배치 전 유실 → PARTIAL/FAIL(processed · replies_deleted 보존) · 1205/1213 재시도 전 유실 → 재시도 안 함 ·
  확인 예외가 재시도 루프에 잡히지 않음 · 작업 사이 유실 · 일반 DB 오류 작업 뒤 다음 작업 계속 · `lock_check=None` 회귀.
- CLI: 결과 줄은 해제 실패에도 모두 출력 · 마지막 확인 유실 · `[LOCK]` 줄 · 실행 수준 종료 코드 · dry-run 은 잠금 · 확인 없음 · 출력 민감정보 없음.

- **GET_LOCK = NULL**(12/01 합의): 모의 반환값 기반 단위 시험(`tests/test_retention_lock_safety.py` · `tests/test_data_retention.py::test_lock_acquire_error_is_exit_4_not_busy`)으로
  종료 코드 4 · `[LOCK] status=ACQUIRE_FAILED` 출력 · 실제 파기 미실행 · 연결 폐기를 검증한다. 실제 MySQL 에서 NULL 이 나오는 상황(서버 내부 오류 ·
  스레드 종료 등)은 재현하지 않는다 — MySQL 내부 장애 자체가 아니라 애플리케이션의 오류 대응을 검증하는 것이 목적이다.

### 9.2 실제 MySQL(격리 3308 · `ADMIN_API_MYSQL_*` · 시험 계정이 **자기 연결만** KILL — 전역 권한 추가 없음)
- **A. 다음 배치 확인 전에 C_L 유실**: 배치 n 커밋 뒤 멈춘 사이 KILL → 다음 확인에서 감지 → **추가 배치 0 · 다음 작업 없음** · 커밋 건수 출력 · 종료 4.
  B 가 잡은 경우(`lock_taken`) · 아무도 안 잡은 경우(`lock_released`) · 연결 오류(`lock_connection_lost`) 각각.
- **B. 확인 통과 직후 · 현재 배치 실행 중 C_L 유실**: 확인 뒤 배치 안(runner 안)에서 KILL → **그 배치 하나는 끝까지 실행 · 커밋될 수 있음** →
  다음 확인에서 감지 → 그 뒤 배치 · 작업 없음 · 커밋된 결과 보존 · 종료 4. 그 배치 동안 B 가 잡으면 겹친 배치 수 = 정확히 1 임을 기록.
- 정상 유지(확인이 배치마다 돈다) · 정상 중복 실행(3 · 변경 0) · 1205 재시도 직전 유실 · 작업 사이 유실 · 마지막 배치 뒤 유실(D2) · 해제만 실패(D3) ·
  중단 뒤 재실행(남은 대상 처리 — §10 의 「같은 대상」 단정 없이) · dry-run · 기존 CLI 시험 그대로.

### 9.3 남는 위험(받아들이는 창, D5)
- 확인은 배치 **시작 전**이다. 확인 통과 → 배치 트랜잭션(다른 연결 C_b) 사이 · 배치 도중에 C_L 이 끊기면 **그 배치 하나는 끝까지 간다**.
  그동안 다른 실행이 잠금을 잡으면 그 배치와 겹칠 수 있다. 다음 확인에서 멈추므로 겹침은 실행당 배치 하나로 줄어들지만 **0 은 아니다** —
  배치 시작 전 확인만으로 모든 중복 실행을 막을 수는 없다.
- 한 배치가 고르는 **대상 행**은 `batch_size`(기본 500) 이하다. 그러나 지워지는 행 전체가 그 이하인 것은 아니다 — `inquiry_purge` 는 문의를 지우면
  FK `ON DELETE CASCADE` 로 답변 행이 함께 지워진다(문의 500건 배치의 실제 삭제 행은 답변 수만큼 더 많다).
- 그 배치의 안전성은 지금처럼 DML 의 키 + 조건 재확인에 기댄다 — 시험한 상황에서 잘못된 삭제는 없었지만 모든 동시 실행의 보장으로 주장하지 않는다.
- 배치 트랜잭션 안(커밋 직전)에서 한 번 더 확인해도 C_L 과 C_b 가 다른 연결이라 창을 0 으로 만들지 못한다. 없애려면 배치를 잠금 연결에서 하거나
  행 단위 설계가 필요하다 — 이번 범위 밖.

### 9.4 확인 비용
- 확인 문장 `SELECT IS_USED_LOCK(:name), CONNECTION_ID()` 는 표를 읽지 않는 함수 호출이다(잠금 · 디스크 I/O 없음). 비용은 왕복 1회.
- 실행 하나의 추가 문장 수 ≈ `획득 직후 1` + `작업 수(시작 전)` + `배치 시도 수` + `마지막 1`. 예: 신규 3종 대상 1,200건 · batch 500 →
  배치 3+3+3 이하(빈 조회 포함) + 작업 3 + 2 → 대략 15회 이하. 기본 batch 에서 배치 DML 대비 부담은 작다. batch 1 같은 작은 값에서는 행 수만큼 늘어난다.
- 부수 효과: 확인이 C_L 을 주기적으로 쓰므로 긴 실행에서 `wait_timeout` 으로 끊길 가능성이 줄어든다.

## 10. 운영 대응 문구(종료 코드 4 — `docs/data_retention_operations.md` 에 넣을 안)
1. 출력의 `[LOCK]` 줄(사유)과 작업별 줄(`status` · `processed` · `batches`)을 확인한다.
2. DB 연결 상태와 다른 파기 실행(정기 타이머 · 수동)이 진행 중인지 확인한다 — 겹쳐 실행 중이면 끝날 때까지 기다린다.
3. 문제가 풀린 뒤 dry-run 으로 남은 대상 건수를 본다.
4. 운영자 판단으로 필요한 작업만 `--tasks` 로 다시 실행한다(자동 재실행 없음).
- 이미 커밋된 배치는 롤백되지 않는다(지운 행 · NULL 로 바꾼 값은 백업 복구 외에는 되돌릴 수 없다).
- 다시 실행하면 새 기준 시각을 쓴다 — 앞 실행이 처리하지 못한 대상과 정확히 같다고 단정하지 않는다(그 사이 보존 기간이 지난 행이 더해질 수 있다).

## 11. 구현 메모(STEP 19-2)
- 서비스는 `lock_check` 가 있을 때만 `run_task` · `_run_batch` 에 넘긴다 — 넘기지 않는 기존 호출 · 대역(시험)은 예전 시그니처 그대로 동작한다.
- CLI `_RunLock`: 획득 전에 잠금 세션의 연결(AsyncConnection)을 잡아 두고, 정상 해제(1)를 확인하지 못한 경우(NULL 획득 · 예외 · 유실 · 해제 실패 ·
  확인 오류) 그 연결을 `invalidate()` 해 풀에 돌려주지 않는다(서버가 연결과 함께 잠금을 푼다). 세션 종료 · 연결 폐기 · `engine.dispose` 실패는
  `[CLEANUP] status=FAILED step=...`(정보용)로만 내고 결과 줄 · 유실 사유 · 종료 코드를 바꾸지 않는다.
- 결과를 받은 뒤의 예기치 못한 오류도 결과 줄을 먼저 다 내고 종료 4.

## 12. 남은 확인
- D1~D7 승인 완료(12/01). 실제 MySQL 시험 · 전체 회귀는 STEP 19-3.
- 작업 기준은 main `cfe77edc`(#224 병합) — STEP 19 PR 은 main 을 base 로 한다. PR 전에 main 이 더 바뀌었는지 다시 본다.
- 운영 첫 자동 실행(12/02 04:10) 결과는 이 설계와 별개로 PM 이 확인한다 — 종료 코드 · 작업 줄에 이상이 있으면 이 설계의 시험 계획에 반영한다.

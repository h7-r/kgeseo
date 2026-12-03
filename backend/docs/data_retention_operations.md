# 보존 기간 파기 운영 절차 v0.3 (문의 IP · 감사 기록 · 종료일 문의 + 신규 인증 데이터 3종)

- 작성: 세진 11/26(v0.1 #213) · 11/26 운영 등록 값 반영(v0.2) · 11/30 신규 인증 데이터 3종 추가(v0.3, STEP 18). 정책:
  `docs/contracts/account_withdrawal_v0.2.md` §10(PM 최종 결정 11/25 · 11/26 · 11/30).
- **v0.3 운영 반영 전 상태**: 신규 3종은 코드에만 더해졌다. 운영 service 의 `--tasks` 는 기존 3종 그대로라 **배포만으로는 돌지 않는다** —
  PM 이 운영 dry-run 을 확인한 뒤 `--tasks` 에 더한다(§9). 이 문서의 운영 값(§2 · §5)은 11/26 PM 보고 그대로다.
- 코드: `scripts/purge_retention_data.py`(CLI) · `app/services/data_retention.py`(조건 · 배치).
- **운영 상태(PM 운영 확인 보고 11/26 — 이 문서 작성자가 운영 서버에서 직접 확인한 것은 아니다)**: #213 병합 · 운영 배포 완료, systemd
  service · timer 등록, 운영 시험 실행 정상 종료. 첫 정기 실행 예정 2026-11-27 04:10 KST.
- **v0.4(12/02 STEP 20-2C-3C~3E, 운영 반영 전)**: 작업 ⑦ `guest_play_purge` · ⑧ `social_onboarding_purge` 를 코드에 더했다. 둘 다 **명시 실행 전용**이라
  `--execute` 에서 `--tasks` 를 생략해도 돌지 않고(기존 6종만 — 이전과 같은 범위), 운영 service 의 `--tasks` 는 바꾸지 않았다. 반영 절차는 §10.
  마이그레이션 `4efc37c15f8c`(`play_sessions.last_played_at` + 색인)와 백필 CLI `scripts.backfill_last_played_at` 이 함께 들어간다.
- 운영 등록 · 실제 실행 · 설정 변경은 PM 담당이다. 이 1차는 비밀번호 찾기 기능 · 새 마이그레이션 없이 단독으로 운영된다(후속 작업은 §9).

## 1. 작업

| 작업(`--tasks` 이름) | 대상 | 처리 |
|---|---|---|
| `inquiry_ip` | 접수 후 30일이 지난 문의의 `client_ip` | `client_ip` 만 NULL(축약 없음 · 나머지 유지) |
| `audit_log_purge` | 수집 후 달력 1년이 지난 관리자 감사 기록 | 행 전체 삭제(`target_id` 포함) |
| `inquiry_purge` | 2027-01-01 00:00 KST **전에** 접수된 문의 전부(상태 무관) | 행 삭제 · 답변은 FK CASCADE. 종료 시각 전에는 건너뛴다 |
| `login_throttle_purge` | 로그인 실패 집계(`login_throttles`, 이메일 · IP 키) 중 `window_started_at < 기준 − 1일` 그리고 잠금이 없거나 끝난(`locked_until < 기준`) 행 | 행 삭제 |
| `password_reset_code_purge` | 비밀번호 재설정 코드(`password_reset_codes`) 중 `created_at <= 기준 − 1일` 인 행(사용 · 만료 여부 무관) | 행 삭제 |
| `password_reset_verify_throttle_purge` | 코드 확인 실패 집계(`password_reset_verify_throttles`) 중 `window_started_at <= 기준 − 1일` 그리고 잠금이 없거나 끝난(`locked_until <= 기준`) 행 | 행 삭제 |
| `guest_play_purge`(v0.4 · 명시 실행 전용) | 순수 게스트 회차 중 `last_played_at <= 기준 − 30일`(NULL · 레거시 · 회원 · 승계 · 유효 게스트 제외), 회차 없는 게스트는 발급 + 44일 | 회차 · 이벤트 · NPC 요청/본문(CASCADE) 삭제, 남은 참조 · 승계가 없을 때 게스트 · 익명 식별자 삭제. 표별 건수 출력. 상세: 설계 `guest_data_retention_design_v0.1.md` §8-1 |
| `social_onboarding_purge`(v0.4 · 명시 실행 전용) | 소셜 온보딩 대기 행 중 `expires_at <= 기준 − 1일`(소비 여부 무관) | 행 삭제(설계 §10-1) |

- 매일 실행한다. 종료 시각 전에는 `inquiry_purge` 만 `SKIPPED`(대상 건수는 보인다)이고, 다른 작업은 그대로 한다.
- 이미 처리한 행은 다시 대상이 되지 않는다(같은 명령을 다시 실행해도 0건).
- 신규 3종(11/30 PM 확정)은 인증 서비스가 아직 쓰는 행을 남긴다. 로그인 실패 집계는 정확히 1일 된 창 · 잠금 끝 = 기준인 행을 남긴다(다음 날
  지운다). 코드 확인 실패 집계는 비밀번호 찾기 ②가 새 창으로 되돌리는 조건과 같게 정확히 1일 · 잠금 끝 = 기준인 행도 지운다(PM 11/30 통일 —
  ②의 판정은 어느 쪽이 먼저든 같다). 걸린 잠금은 두 집계 모두 지우지 않는다. 재설정 코드는 정확히 1일 된 행부터 지운다(하루 발송 한도가 더 세지 않는 행). 살아 있는 코드 · 증표는
  길어야 생성 뒤 25분이라 대상이 아니다. 지운 행은 인증 서비스가 다음 요청 때 어차피 새 집계로 되돌리는 행이라 로그인 · 재설정 판정이 바뀌지 않는다.
- 신규 3종만: 배치가 MySQL 1205(잠금 대기 초과) · 1213(교착)으로 되돌려지면 새 트랜잭션에서 대상을 다시 골라 최대 3번까지 한다(로그
  `retention batch retry: task=… attempt=… error=…`). 기존 3종은 다시 하지 않는다(v0.2 그대로).
- `--execute` 는 **고른 작업의 표만** 센다 · 지운다. 운영 스케줄(기존 3종)은 신규 인증 표를 조회하지 않는다. dry-run 은 고르지 않은 작업도 센다(§4).

## 2. 운영 환경(PM 확정 · 11/26)

| 항목 | 값 |
|---|---|
| 운영 DB | `waegok`(RDS MySQL 8.4) |
| 운영 모드 | `APP_ENV=production` |
| 실행 계정 | `waegok` |
| 작업 경로 | `/srv/waegok/current/backend` (`current` 는 `/srv/waegok/releases/<커밋>` 을 가리키는 심볼릭 링크) |
| Python | `/srv/waegok/current/venv/bin/python`(3.13) |
| 환경변수 | `/srv/waegok/.env` — systemd `EnvironmentFile=` 로 읽는다 |
| 운영 API 서비스 | `waegok-api` |
| 로그 | journald(30일 보존) |
| RDS 자동 백업 | 매일 03:00~03:30 KST |
| 정기 파기 | 매일 **04:10 KST**(백업 뒤) · `Persistent=true` |

- ⚠ **`.env` 를 셸에서 `source` · `set -a` 로 읽지 않는다.** `CORS_ORIGINS` 의 JSON 배열 따옴표가 셸에서 깨져 설정 로딩이 실패할 수 있다(PM 확인).
  정기 실행 · 수동 실행 모두 systemd 의 `EnvironmentFile=` 로 읽는다(§4 · §5).
- 비밀번호 · 접속 URL · 인증정보는 명령 · 유닛 파일 · 로그에 넣지 않는다. CLI 는 DB 이름 · 기준 시각 · 작업 · 건수 · 오류 종류 이름만 출력한다.
- `current` 링크는 실행이 시작될 때 해석된다. 배포로 링크가 바뀌면 **다음 실행부터** 새 코드가 돈다(실행 중인 프로세스는 시작한 코드로 끝난다 — 추정).

## 3. 실행 전 확인(새로 등록하거나 다시 등록할 때)

1. `deploy-backend` 가 성공했고 운영 코드에 `scripts/purge_retention_data.py` 가 있는지.
2. DB revision: `alembic current` 가 `alembic heads` 와 같은지(1차는 마이그레이션 없음).
3. 서버 시계와 DB 서버 시계: CLI 가 직접 비교한다(5분 넘게 다르면 실행하지 않는다). `timedatectl` 로 NTP 동기화도 본다.
4. RDS 자동 백업이 켜져 있는지 — 삭제는 백업 복구 외에는 되돌릴 수 없다.
5. **운영 dry-run 결과를 PM 이 먼저 확인**한다(§4). 스케줄은 그 뒤에 등록 · 변경한다.

## 4. 수동 실행(root)

### dry-run — PM 이 실제로 쓴 명령(11/26)

```bash
systemd-run --wait --pipe --quiet \
  -p User=waegok \
  -p EnvironmentFile=/srv/waegok/.env \
  -p WorkingDirectory=/srv/waegok/current/backend \
  /srv/waegok/current/venv/bin/python \
  -m scripts.purge_retention_data
```

- 옵션을 주지 않으면 **dry-run**(읽기 전용 · 건수만)이다. `--dry-run` 이라는 옵션은 없다. CLI 옵션은 `--execute` · `--confirm` ·
  `--batch-size` · `--tasks` 넷뿐이다.
- (선택) 스케줄과 같은 작업 범위로 보고 싶으면 끝에 `--tasks inquiry_ip,audit_log_purge,inquiry_purge` 를 붙인다. 고르지 않은 작업은
  `status=NOT_SELECTED` 로 건수만 보인다 — 위 PM 명령과는 다른 예시다.

**운영 dry-run 결과(PM 운영 확인 보고 11/26)**: `inquiry_ip` 0건 · `audit_log_purge` 0건 · `inquiry_purge` 문의 1건 · 답변 1건,
`status=SKIPPED`(`purge_at` 전).

### 실제 파기를 손으로 한 번 돌릴 때

정기 실행과 같은 설정(유닛 파일)을 그대로 쓴다:

```bash
systemctl start waegok-retention-purge.service      # oneshot — 끝날 때까지 기다린다
journalctl -u waegok-retention-purge.service -n 15 --no-pager
systemctl show waegok-retention-purge.service -p Result -p ExecMainStatus
```

### dry-run 출력 읽기

```text
[DRY-RUN] db=waegok now=2026-11-26T09:00:01Z
  task=inquiry_ip status=DRY_RUN targets=0 changed=0
  task=audit_log_purge status=DRY_RUN targets=0 changed=0
  task=inquiry_purge status=SKIPPED targets=1 replies=1 changed=0 reason=before_purge_at purge_at=2026-12-31T15:00:00Z
[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)
```

(형식 예시 — 건수는 위 PM 보고와 같게 적었고 시각은 예시다.)

- `targets` = 지금 실행하면 처리될 건수(종료 파기는 문의 수, `replies` = 함께 지워질 답변 수). `changed=0` = 바꾸지 않았다.
- `SKIPPED` = 실행할 수 없는 때(종료 시각 전) — 건수는 미리 보기. `NOT_SELECTED` = `--tasks` 로 고르지 않은 작업.

## 5. 등록된 systemd 설정(PM 등록 · 11/26)

`/etc/systemd/system/waegok-retention-purge.service`:

```ini
[Unit]
Description=waegok retention purge (inquiry IP / audit log / inquiry)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=waegok
EnvironmentFile=/srv/waegok/.env
Environment=PYTHONPATH=/srv/waegok/current/backend
WorkingDirectory=/srv/waegok/current/backend
ExecStart=/srv/waegok/current/venv/bin/python -m scripts.purge_retention_data --execute --confirm waegok --tasks inquiry_ip,audit_log_purge,inquiry_purge
NoNewPrivileges=true
PrivateTmp=true
```

`/etc/systemd/system/waegok-retention-purge.timer`:

```ini
[Unit]
Description=Daily waegok retention purge at 04:10 KST

[Timer]
OnCalendar=*-*-* 04:10:00 Asia/Seoul
Persistent=true

[Install]
WantedBy=timers.target
```

- `OnCalendar` 는 PM 이 전한 메시지에서 별표 일부가 빠져 보였다. 매일 실행 표현은 위와 같고, 전달 중 서식 문제로 본다(추정 — 서버 파일을 직접
  읽지 않았다). 서버에서 `systemctl cat waegok-retention-purge.timer` 로 한 번 확인한다.
- 자동 실행은 dry-run 이 아니라 `--execute --confirm waegok` 실제 파기다. 작업 범위는 `--tasks` 로 고정돼 있다(§9).
- **`Persistent=true`**: 서버가 꺼져 있었거나 타이머가 멈춰 있던 동안 04:10 을 놓쳤으면, 다음에 켜질 때(타이머가 다시 동작할 때) **한 번** 바로
  실행한다(놓친 횟수만큼 여러 번 하지는 않는다). 오래 멈췄다가 다시 켜면 그 자리에서 실제 파기가 한 번 돈다 — 다시 켜기 전에 dry-run 을 본다.
- 겹침: `Type=oneshot` 유닛은 이미 돌고 있으면 또 띄우지 않는다. 그 밖의 경로(수동 `systemd-run --execute` 등)와 겹치면 CLI 의 DB 잠금이
  늦게 온 쪽을 종료 코드 3 으로 끝낸다(§7).

## 6. 등록 · 확인 · 중지

```bash
# 등록(또는 파일을 고친 뒤)
systemd-analyze verify /etc/systemd/system/waegok-retention-purge.service /etc/systemd/system/waegok-retention-purge.timer
systemd-analyze calendar '*-*-* 04:10:00 Asia/Seoul'     # 다음 실행 시각이 KST 04:10 인지
systemctl daemon-reload
systemctl enable --now waegok-retention-purge.timer

# 확인
systemctl list-timers waegok-retention-purge.timer --no-pager     # NEXT · LAST
journalctl -u waegok-retention-purge.service -n 15 --no-pager       # 마지막 실행 출력
journalctl -u waegok-retention-purge.service --since today --no-pager
systemctl show waegok-retention-purge.service -p Result -p ExecMainStatus -p ExecMainExitTimestamp
```

- `ExecMainStatus` 가 CLI 종료 코드다. 0 이 아니면 유닛이 `failed` 가 된다.

**타이머 중지와 실행 중인 파기 중단은 다르다**:

```bash
# 앞으로의 정기 실행만 멈춤(지금 돌고 있는 실행은 그대로 끝난다) · 다시 켜기
systemctl disable --now waegok-retention-purge.timer
systemctl enable --now waegok-retention-purge.timer     # Persistent=true — 놓친 실행이 있으면 바로 한 번 돈다
# 지금 돌고 있는 파기를 중단
systemctl stop waegok-retention-purge.service
# 등록 해제
systemctl disable --now waegok-retention-purge.timer
rm /etc/systemd/system/waegok-retention-purge.timer /etc/systemd/system/waegok-retention-purge.service
systemctl daemon-reload
```

- 실행 중 중단하면 진행 중인 배치는 롤백되지만, **이미 커밋된 배치는 되돌아가지 않는다**(NULL 로 바꾼 IP · 지운 행은 백업 복구 외에는 복구되지 않는다).

**cron(대안 — 실제 운영 방식이 아니다)**: timer 를 쓰는 동안에는 등록하지 않는다. 쓰게 되면 셸에서 `.env` 를 읽지 않도록 위 service 를 부르는
방식으로만 한다(예: `/etc/cron.d/` 에 `CRON_TZ=Asia/Seoul` 과 `10 4 * * * root systemctl start waegok-retention-purge.service` — cron 종류에
따라 `CRON_TZ` 지원 확인).

## 7. 실패 대응

지금 운영(12/01 PM 보고 기준): 정기 파기 6종이 매일 04:10 KST 타이머로 한 실행 · 한 잠금 아래 차례로 돈다. **자동 실패 알림은 없다** — 결과는
systemd journal(`journalctl -u waegok-retention-purge.service`)에서 본다. 자동 실패 알림은 후속 과제다(이 문서 범위 밖).

| 종료 코드 | 뜻 | 대응 |
|---|---|---|
| 0 | 정상(대상 없음 · `SKIPPED` 포함) | 없음 |
| 2 | 사용 · 확인 실패 — **바꾸지 않음** | 「사용 오류」 · 「확인 실패」 줄: `--confirm` · DB 이름 · `--tasks` · 시계(5분 · DB 시계 읽기) 확인 |
| 3 | 다른 실행이 DB 잠금을 잡고 있음(`GET_LOCK` = 0) — **바꾸지 않음** | 겹친 실행(정기 · 수동)이 끝났는지 로그로 본다. 필요하면 다시 실행 |
| 4 | DB 오류 · 실행 잠금 오류 | 아래 「종료 코드 4 대응」 |

### 작업 줄의 상태(`--execute`)
| 상태 | 뜻 |
|---|---|
| `OK` | 그 작업을 끝까지 했다(대상 없음 포함) |
| `PARTIAL` | 커밋한 배치가 있고(processed · 답변 삭제 > 0) 그 뒤 멈췄다 — 일반 DB 오류(`error=<종류>`) 또는 잠금 유실(`error=RunLockLost reason=<사유>`) |
| `FAIL` | 바꾼 행 없이 멈췄다(같은 두 경우) |
| `NOT_RUN` | **실행 잠금을 잃어 시작하지 않은** 고른 작업(`reason=<사유>`) — 대상 건수만 보인다 |
| `SKIPPED` | 정책상 건너뜀(종료 시각 전 `inquiry_purge`) |
| `NOT_SELECTED` | `--tasks` 로 고르지 않은 작업. `reason=explicit_tasks_required` 는 명시 실행 전용 작업(⑦ ⑧)이라 이름을 적어야 돈다는 뜻 |
- 일반 DB 오류로 멈춘 작업 뒤에도 다음 작업은 한다. **잠금 유실만** 실행 전체를 멈춘다.
- 이미 커밋한 배치의 건수(`processed` · `batches` · `replies_deleted`)는 그대로 나온다 — 커밋한 배치는 롤백되지 않는다.

### 실행 잠금 줄(`[LOCK]`, stderr — 작업 줄과 따로)
| 줄 | 뜻 | 데이터 처리 |
|---|---|---|
| `[LOCK] status=ACQUIRE_FAILED reason=lock_acquire_error` | 잠금을 얻다 오류(`GET_LOCK` = NULL · 예외 · 잠금 연결 확인 실패) — 예전에는 NULL 도 종료 3 이었다(PM 승인 D7) | 아무것도 바꾸지 않음 |
| `[LOCK] status=LOST reason=<사유>` | 실행 중(작업 시작 전 · 배치 시도 전 확인) 잠금을 잃었다 — 남은 배치 · 작업을 하지 않았다 | 작업 줄의 커밋 건수까지 |
| `[LOCK] status=LOST_AFTER_LAST_BATCH reason=<사유>` | 모든 작업 뒤 마지막 확인에서 처음 잃은 것을 알았다(D2) | 작업 줄 그대로(모두 OK 면 처리는 끝났다) |
| `[LOCK] status=RELEASE_FAILED reason=<사유>` | 해제를 확인하지 못했다(D3): `release_not_owner`(0) · `release_not_held`(NULL) · `release_error`(예외) | 작업 줄 그대로 |
| `[CLEANUP] status=FAILED step=<단계>` | 잠금 세션 · 연결 정리 실패(정보용 — 종료 코드를 바꾸지 않는다) | 작업 줄 그대로 |
- 유실 사유: `lock_connection_lost`(잠금 연결 오류 · 끊김) · `lock_connection_changed`(잠금 세션의 연결이 바뀜) · `lock_released`(아무도 쥐지 않음) ·
  `lock_taken`(다른 연결이 쥠). 잃은 뒤에는 다시 잡지 않고, 그 연결로 해제도 보내지 않으며, 잠금을 쥐었을 수 있는 연결은 풀에 돌려주지 않고 버린다.
- 출력에는 고정 사유 코드 · 오류 종류 이름만 나온다(이메일 · IP · 키 해시 · 코드 · 증표 · 접속 정보 · SQL 오류 원문 · 연결 ID 없음).

### 종료 코드 4 대응(D6)
1. journal 에서 `[LOCK]` · `[FAIL]` 줄의 사유를 본다.
2. 작업별 상태와 확정 건수(`status` · `processed` · `batches`)를 본다.
3. DB 연결 상태와, 다른 파기 실행(정기 타이머 · 수동)이 진행 중이었는지 본다 — 진행 중이면 끝날 때까지 기다린다.
4. 필요하면 dry-run 으로 남은 대상 건수를 본다.
5. 운영자 판단으로 필요한 작업만 `--tasks` 로 수동 재실행하거나, 다음 자동 실행(04:10)에 맡긴다. 자동 재실행은 없다.
- **모든 작업이 OK 로 끝났고 잠금 관리만 문제였으면**(`LOST_AFTER_LAST_BATCH` · `RELEASE_FAILED` 와 작업 줄이 모두 OK/SKIPPED) 데이터 처리는 끝났다 —
  다시 실행할 필요가 없다(출력도 그렇게 안내한다). 다른 실행과 겹쳤는지만 확인한다.
- 다시 실행하면 **새 기준 시각**을 쓴다 — 앞 실행이 처리하지 못한 대상과 정확히 같다고 단정하지 않는다(그 사이 보존 기간이 지난 행이 더해질 수 있다).

### 남는 동시 실행 위험(PM 수용 D5)
- 잠금 확인은 각 작업 시작 전 · 배치 시도 전에 한다. **확인 통과 직후** 잠금 연결이 끊기면 이미 시작한 그 배치 하나는 끝까지 간다 — 그동안 다른 실행이
  잠금을 잡았다면 그 배치와 겹칠 수 있다. 이번 개선이 보장하는 것은 **잠금 유실을 알아챈 뒤 추가 배치 · 작업을 시작하지 않는 것**이다.
- 겹친 배치는 지금처럼 각 DML 의 조건 재확인에 기댄다: 배치는 고른 키로만, 바꾸기 직전에 보존 조건을 다시 확인하므로 이미 지워졌거나 조건에서 벗어난 행은
  다시 지우지 않는다. 다만 두 실행의 기준 시각 · 대상이 다를 수 있어 **두 번째 실행의 처리 건수가 늘 0 이라고 보장하지 않는다**.
- 한 배치가 고르는 대상 행은 `batch_size`(기본 500) 이하지만, `inquiry_purge` 는 문의를 지우면 답변이 FK `ON DELETE CASCADE` 로 함께 지워져 **실제 삭제
  행 수는 batch_size 를 넘을 수 있다**.
- 확인 비용: 배치 시도마다 잠금 연결에서 `SELECT IS_USED_LOCK(...), CONNECTION_ID()` 한 번(표를 읽지 않는 함수 호출 · 왕복 1회). 실행당 대략
  「작업 수 + 배치 시도 수 + 2」회.

### 기록 — STEP 18-3 재현(개선 전)과 STEP 19 개선
- 개선 전(격리 MySQL, 11/30): A 의 잠금 연결만 끊자 B 가 잠금을 잡았고, A 는 이를 모른 채 B 보유 중 배치 5개를 더 했다(실제 동시 실행). A 는 끝에서 끊긴
  연결로 해제하다 실패해 종료 4 · 결과 줄 없음. 그 시험에서 잘못 지운 행은 없었다(시험한 상황의 관찰 — 모든 상황의 보장이 아니다).
- 개선 뒤(STEP 19, 설계 `docs/retention_lock_safety_design_v0.2.md`): A 는 다음 배치 시도 전 확인에서 멈추고(B 보유 중 A 의 배치 0) 커밋한 건수와
  `[LOCK] status=LOST` 를 낸다. 시험: `tests/test_retention_lock_safety.py`(단위) · `tests/test_retention_lock_safety_mysql.py` ·
  `tests/test_auth_retention_races_mysql.py::test_get_lock_connection_loss_stops_the_run_before_any_overlap`(격리 MySQL).

## 8. 시험운영 종료일 파기

- 기준 시각(서버 시계와 DB 서버 시계 중 이른 쪽)이 2027-01-01 00:00 KST(= 2026-12-31 15:00 UTC) 이후인 첫 실행. DELETE 문장도 DB 서버
  시계를 다시 본다. 정각 · 이후 접수된 문의는 지우지 않는다(2027년 이후 보존 정책은 추후 결정).
- 04:10 KST 타이머면 **2027-01-01 04:10 KST 실행이 첫 종료 파기**다. 그 전 12월 중 미처리 문의는 운영 담당이 처리한다.

## 9. 신규 인증 데이터 3종 운영 반영(v0.3 · PM 수행)

> **12/01 반영 완료(PM 보고)**: #224 병합 · 배포 뒤 10:41 KST 수동 실행(신규 3종 각 OK · 1배치 · 오류 없음), 타이머의 `--tasks` 를 6종 전부로 늘렸다.
> 첫 자동 실행은 12/02 04:10 KST. 아래 9-1~9-4 는 그때의 절차 기록이다.

- 같은 CLI 에 작업 3개가 더해졌다(`login_throttle_purge` · `password_reset_code_purge` · `password_reset_verify_throttle_purge`). `main` 병합은 자동
  배포라 `current` 아래 코드가 바뀐다. **service 의 `--tasks` 가 기존 3종으로 고정돼 있으므로 신규 3종은 배포만으로 돌지 않는다.**
  `--tasks` 를 지우면 신규 작업이 다음 실행부터 바로 돈다 — 지우지 않는다. 새 마이그레이션은 없다(표는 #216 의 `b7e4c2a9d1f3` 와 그 전부터 있다).
- 개발 쪽은 운영 타이머 · service · DB 를 바꾸지 않는다. 아래는 PM 이 한다.

### 9-1. 신규 3종만 점검하는 dry-run

```bash
systemd-run --wait --pipe --quiet \
  -p User=waegok \
  -p EnvironmentFile=/srv/waegok/.env \
  -p WorkingDirectory=/srv/waegok/current/backend \
  /srv/waegok/current/venv/bin/python \
  -m scripts.purge_retention_data \
  --tasks login_throttle_purge,password_reset_code_purge,password_reset_verify_throttle_purge
```

### 9-2. 전체 6종 점검 dry-run

§4 의 PM 명령 그대로(옵션 없이) — 6줄이 모두 `DRY_RUN`(종료 시각 전 `inquiry_purge` 는 `SKIPPED`)으로 나온다.

### 9-3. 결과 판독

```text
[DRY-RUN] db=waegok now=2026-12-01T09:00:01Z
  task=inquiry_ip status=NOT_SELECTED targets=0 changed=0
  task=audit_log_purge status=NOT_SELECTED targets=0 changed=0
  task=inquiry_purge status=NOT_SELECTED targets=1 replies=1 changed=0
  task=login_throttle_purge status=DRY_RUN targets=12 changed=0
  task=password_reset_code_purge status=DRY_RUN targets=3 changed=0
  task=password_reset_verify_throttle_purge status=DRY_RUN targets=1 changed=0
[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)
```

(9-1 의 형식 예시 — 건수 · 시각은 지어낸 예시다. 운영 값이 아니다.)

- 종료 코드 0 · 마지막 줄 `changed_total=0` · 모든 줄 `changed=0` 이면 읽기만 했다.
- 신규 3종 `targets` = 첫 실행에서 지울 건수. **`login_throttle_purge` 는 첫 실행에 그동안 쌓인 IP 키 행이 한꺼번에 나올 수 있다**(IP 키를 지우는
  경로가 지금까지 없었다). 건수가 기대보다 크면 바로 켜지 말고 세진에게 공유한다(건수만 — 키 · 이메일은 출력에 없다).
- `password_reset_code_purge` 는 생성 1일이 지난 코드 행 수다(요청할 때 그 회원의 옛 행은 이미 지워지므로 대개 작다). `password_reset_verify_throttle_purge`
  는 1일 창이 끝난 확인 실패 집계 수다(가입되지 않은 이메일로 온 확인도 행을 남긴다 — 설계대로).
- 종료 2(확인 실패 · 사용 오류) · 4(DB 오류)면 켜지 않는다. 오류 종류 이름만 공유한다.

### 9-4. 운영 반영 순서

1. 신규 PR 의 `deploy-backend` 성공 확인 · `alembic current` = `alembic heads`(이번 PR 은 마이그레이션 없음).
2. 9-1 dry-run 으로 신규 3종 `targets` 확인 → 9-2 로 6종 전체 확인(기존 3종 건수가 평소와 같은지).
3. service 의 `ExecStart` 끝 `--tasks` 에 신규 3개 이름을 **덧붙인다**(기존 3개는 그대로):
   `--tasks inquiry_ip,audit_log_purge,inquiry_purge,login_throttle_purge,password_reset_code_purge,password_reset_verify_throttle_purge`
4. `systemd-analyze verify …service` → `systemctl daemon-reload`(timer 는 그대로 04:10 KST).
5. 다음 04:10 실행 뒤 `journalctl -u waegok-retention-purge.service -n 15 --no-pager` — 6줄 모두 `status=OK`(또는 `inquiry_purge` `SKIPPED`) ·
   `[OK] 파기를 마쳤습니다.` · `ExecMainStatus=0`. `retention batch retry` 줄은 재시도가 있었다는 뜻(성공했으면 문제 아님).
6. 되돌리기: `--tasks` 에서 신규 3개 이름만 빼고 `daemon-reload`(이미 지운 행은 백업 복구 외에는 되돌릴 수 없다).

- 예전 · 모르는 이름이 `--tasks` 에 있으면 실행하지 않는다(종료 2) — 작업 이름을 바꾸는 후속 PR 은 service 도 함께 고쳐야 한다.

## 10. 게스트 플레이 · 소셜 온보딩 파기 운영 반영(v0.4 · 미반영 · PM 수행)

**승인 구분**: PM 의 「첫 게스트 파기 전 통계 선행 조건 충족」(12/02) 확인은 **실제 삭제 승인이 아니다**. 실제 파기 실행 · timer 추가는 아래 순서의
각 단계 확인과 PM 의 별도 승인 뒤에만 한다.

| 순서 | 할 일 | 확인 |
|---|---|---|
| 1 | PR 병합 · `deploy-backend` 성공 | `alembic current` = `4efc37c15f8c`. **운영 MySQL 8.4.11 의 DDL 동작(INSTANT 선택 · `ALGORITHM=INPLACE, LOCK=NONE` 수락 · 메타데이터 잠금 대기)은 직접 검증하지 않았다**(격리 시험은 8.0.46). 배포는 긴 트랜잭션이 없는 때. 부분 적용(열만 추가 · 색인 실패) 대응은 설계 §13-1 — 열 삭제를 무조건 쓰지 않는다 |
| 2 | **모든 앱 인스턴스**가 새 버전인지 확인 · 새 활동의 `last_played_at` 기록 확인(건수만) | 옛 인스턴스가 남아 있으면 백필하지 않는다 |
| 3 | 백필 dry-run `python -m scripts.backfill_last_played_at` → PM 승인 → `--execute --confirm waegok` | dry-run 의 `restorable` · `kept_null_future`, 실행 뒤 `updated` · 재실행 `updated=0` |
| 4 | 파기 dry-run `python -m scripts.purge_retention_data --tasks guest_play_purge,social_onboarding_purge` | ⑦ 줄의 `expected_<표>=` · `expected_protected_*=`. **`expected_protected_null_backfill_missing=0`** 이어야 한다(0 이 아니면 백필 누락 — 진행하지 않는다). ⑧ 줄의 `targets` |
| 5 | PM 승인 뒤 수동 한 번: `--execute --confirm waegok --tasks guest_play_purge,social_onboarding_purge` | ⑦ 줄의 `play_sessions=` 등 표별 건수가 4 의 예상과 같은지(사이에 플레이가 있으면 줄어든다), `status=OK` |
| 6 | service `--tasks` 끝에 두 이름을 덧붙임(기존 이름 그대로) · `daemon-reload` | 다음 04:10 실행 뒤 journal 의 8줄 모두 `OK`(또는 `SKIPPED`) |
| 되돌리기 | `--tasks` 에서 두 이름만 빼고 `daemon-reload` | 이미 지운 행은 백업 외에는 되돌릴 수 없다 |

- 백필과 파기는 같은 실행 잠금(`GET_LOCK`)을 쓴다 — 동시에 실행하면 늦은 쪽이 종료 코드 3 으로 아무것도 바꾸지 않는다.
- ⑦ 결과의 `kept_*` 는 배치마다 센 「남긴 식별자」 수다(오류 아님, 고유 행 수 아님).

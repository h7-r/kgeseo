"""격리 MySQL 에서 보존 기간 파기(1차)를 본다 — 배치 · 트랜잭션 · 경계 · CASCADE · CLI 확인 장치.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_*`). 전체 migration 체인을 적용하고, 끝나면 표를
지운다. 서비스 함수에는 가상 기준 시각을 넣어 경계를 본다(운영 CLI 에는 시각을 바꾸는 옵션이 없다). 데이터는 모두 가상 값이다.
"""

import asyncio
import os
import re
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import DateTime, event, func, literal, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.models.account_data import AdminAuditLog, LoginThrottle
from app.models.app_user import AppUser
from app.models.auth_identity import AuthIdentity
from app.models.inquiry import Inquiry, InquiryReply
from app.models.password_reset import PasswordResetCode, PasswordResetVerifyThrottle
from app.services import data_retention as retention
from app.services import local_auth, password_reset
from app.services.local_auth import utc_now
from scripts import purge_retention_data as cli
from tests.test_admin_api_mysql import mysql_run

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

US = timedelta(microseconds=1)
NOW = datetime(2026, 12, 13, 3, 0, 0)  # 가상 기준 시각(UTC naive)
PURGE_AT = retention.INQUIRY_PURGE_AT
IP = "198.51.100.23"  # 문서용 주소 대역(가상)
UA = "Mozilla/5.0 (retention-test-agent)"
EMAIL_TAG = "retention-test"
PASSWORD = "Zebra-Moon-2491"  # 가상 비밀번호(시험 전용)
NEW_PASSWORD = "Harbor-Lamp-7316"


def inquiry(
    created_at: datetime, *, ip: str | None = IP, status: str = "open"
) -> Inquiry:
    key = uuid4().hex[:10]
    return Inquiry(
        id=str(uuid4()),
        number=f"T-{key}",
        email=f"{EMAIL_TAG}-{key}@example.invalid",
        category="etc",
        title=f"(가상) 제목 {key}",
        body=f"(가상) 본문 {key}",
        status=status,
        priority="normal",
        client_ip=ip,
        created_at=created_at,
        updated_at=created_at,
        answered_at=created_at if status != "open" else None,
    )


def reply(parent: Inquiry) -> InquiryReply:
    return InquiryReply(
        id=str(uuid4()),
        inquiry_id=parent.id,
        body="(가상) 답변",
        created_at=parent.created_at + timedelta(minutes=5),
    )


def audit(
    created_at: datetime, *, ip: str | None = IP, ua: str | None = UA
) -> AdminAuditLog:
    return AdminAuditLog(
        admin_user_id=str(uuid4()),
        action="read_inquiry",
        target_user_id=str(uuid4()),
        created_at=created_at,
        client_ip=ip,
        user_agent=ua,
        target_type="inquiry",
        target_id=str(uuid4()),
    )


async def add(sessions, *rows) -> None:
    async with sessions() as db, db.begin():
        db.add_all(rows)


async def snapshot(sessions, model, *columns):
    async with sessions() as db:
        rows = await db.execute(select(*columns).order_by(columns[0]))
        return [tuple(row) for row in rows]


INQUIRY_COLUMNS = (
    Inquiry.id,
    Inquiry.number,
    Inquiry.email,
    Inquiry.title,
    Inquiry.body,
    Inquiry.status,
    Inquiry.priority,
    Inquiry.client_ip,
    Inquiry.created_at,
    Inquiry.updated_at,
    Inquiry.answered_at,
)
AUDIT_COLUMNS = (
    AdminAuditLog.id,
    AdminAuditLog.admin_user_id,
    AdminAuditLog.action,
    AdminAuditLog.target_user_id,
    AdminAuditLog.created_at,
    AdminAuditLog.client_ip,
    AdminAuditLog.user_agent,
    AdminAuditLog.target_type,
    AdminAuditLog.target_id,
)


async def ips(sessions) -> dict[str, str | None]:
    async with sessions() as db:
        return dict((await db.execute(select(Inquiry.id, Inquiry.client_ip))).all())


async def count(sessions, model) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(model))


# ---------------------------------------------------------------- 문의 접수 IP 30일


def test_mysql_inquiry_ip_is_cleared_from_exactly_thirty_days():
    async def scenario(sessions):
        cutoff = NOW - timedelta(days=30)
        young = inquiry(cutoff + US)  # 30일 미만
        exact = inquiry(cutoff)  # 정확히 30일
        old = inquiry(cutoff - timedelta(days=3), status="closed")
        already = inquiry(cutoff - timedelta(days=9), ip=None)
        await add(sessions, young, exact, old, already)
        await add(sessions, reply(old))
        before = await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS)

        result = await retention.run_task(sessions, retention.TASK_INQUIRY_IP, NOW)
        again = await retention.run_task(sessions, retention.TASK_INQUIRY_IP, NOW)

        assert (result.processed, result.batches, result.error_code) == (2, 1, None)
        assert (again.processed, again.batches) == (0, 0)
        assert await ips(sessions) == {
            young.id: IP,
            exact.id: None,
            old.id: None,
            already.id: None,
        }
        after = await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS)
        # client_ip(INQUIRY_COLUMNS[7]) 말고는 모두 그대로 — 이메일 · 본문 · 상태 · 시각
        strip = lambda rows: [row[:7] + row[8:] for row in rows]  # noqa: E731
        assert strip(after) == strip(before)
        assert await count(sessions, InquiryReply) == 1

    mysql_run(scenario)


@pytest.mark.parametrize(
    ("targets", "batch_size", "batches"),
    [(5, 2, 3), (4, 2, 2), (1, 1, 1), (3, 5, 1)],
)
def test_mysql_inquiry_ip_batch_boundaries(targets, batch_size, batches):
    async def scenario(sessions):
        old = NOW - timedelta(days=40)
        await add(sessions, *(inquiry(old) for _ in range(targets)), inquiry(NOW))
        result = await retention.run_task(
            sessions, retention.TASK_INQUIRY_IP, NOW, batch_size=batch_size
        )
        assert (result.processed, result.batches, result.error_code) == (
            targets,
            batches,
            None,
        )
        assert sum(ip is not None for ip in (await ips(sessions)).values()) == 1

    mysql_run(scenario)


def test_mysql_failed_batch_rolls_back_only_itself_and_is_reported():
    async def scenario(sessions):
        old = NOW - timedelta(days=40)
        await add(sessions, *(inquiry(old) for _ in range(5)))
        engine = sessions.kw["bind"].sync_engine
        seen = {"updates": 0}

        def fail_second_update(conn, cursor, statement, parameters, context, many):
            if statement.lstrip().upper().startswith("UPDATE INQUIRIES"):
                seen["updates"] += 1
                if seen["updates"] == 2:
                    raise OperationalError("(simulated)", None, Exception("simulated"))

        event.listen(engine, "before_cursor_execute", fail_second_update)
        try:
            result = await retention.run_task(
                sessions, retention.TASK_INQUIRY_IP, NOW, batch_size=2
            )
        finally:
            event.remove(engine, "before_cursor_execute", fail_second_update)

        assert (result.processed, result.batches, result.error_code) == (
            2,
            1,
            "OperationalError",
        )
        assert sum(ip is None for ip in (await ips(sessions)).values()) == 2
        # 다시 실행하면 남은 것만 처리한다
        again = await retention.run_task(
            sessions, retention.TASK_INQUIRY_IP, NOW, batch_size=2
        )
        assert (again.processed, again.error_code) == (3, None)
        assert all(ip is None for ip in (await ips(sessions)).values())

    mysql_run(scenario)


# ---------------------------------------------------------------- 감사 기록 행 달력 1년 삭제(WD-09)


async def audit_ids(sessions) -> set[int]:
    async with sessions() as db:
        return set(await db.scalars(select(AdminAuditLog.id)))


def test_mysql_audit_log_table_has_no_foreign_keys_or_triggers():
    """행 삭제가 다른 표로 번지거나(CASCADE) 막히지(RESTRICT · 트리거) 않는지 실제 스키마로 본다."""

    async def scenario(sessions):
        async with sessions() as db:
            fks = await db.scalar(
                text(
                    "SELECT COUNT(*) FROM information_schema.referential_constraints "
                    "WHERE constraint_schema = DATABASE() "
                    "AND (table_name = 'admin_audit_logs' "
                    "OR referenced_table_name = 'admin_audit_logs')"
                )
            )
            triggers = await db.scalar(
                text(
                    "SELECT COUNT(*) FROM information_schema.triggers "
                    "WHERE trigger_schema = DATABASE() "
                    "AND event_object_table = 'admin_audit_logs'"
                )
            )
        assert (fks, triggers) == (0, 0)

    mysql_run(scenario)


@pytest.mark.parametrize(
    ("created_at", "now", "deleted"),
    [
        # 평년: 정확히 1년 되는 순간부터
        (datetime(2026, 11, 26, 3, 0), datetime(2027, 11, 26, 3, 0) - US, False),
        (datetime(2026, 11, 26, 3, 0), datetime(2027, 11, 26, 3, 0), True),
        (datetime(2026, 11, 26, 3, 0), datetime(2027, 11, 27), True),
        # 2/29 수집 → 다음 해 2/28 같은 시각에 만료(달력 말일 규칙)
        (datetime(2028, 2, 29, 10, 0), datetime(2029, 2, 28, 10, 0) - US, False),
        (datetime(2028, 2, 29, 10, 0), datetime(2029, 2, 28, 10, 0), True),
        # 윤년으로 넘어가는 해: 2/28 수집 → 2/28 만료(2/29 까지 기다리지 않는다)
        (datetime(2027, 2, 28, 12, 0), datetime(2028, 2, 28, 12, 0) - US, False),
        (datetime(2027, 2, 28, 12, 0), datetime(2028, 2, 28, 12, 0), True),
        (datetime(2027, 3, 1, 0, 0), datetime(2028, 2, 29, 23, 59), False),
        # 365일이 아니라 달력 1년이다(윤일이 낀 해는 366일)
        (datetime(2027, 6, 1), datetime(2027, 6, 1) + timedelta(days=365), False),
        (datetime(2027, 6, 1), datetime(2028, 6, 1), True),
    ],
)
def test_mysql_audit_log_calendar_year_boundaries(created_at, now, deleted):
    async def scenario(sessions):
        row = audit(created_at)
        await add(sessions, row)
        result = await retention.run_task(sessions, retention.TASK_AUDIT_LOG_PURGE, now)
        assert result.processed == (1 if deleted else 0)
        assert (row.id in await audit_ids(sessions)) is not deleted

    mysql_run(scenario)


def test_mysql_audit_log_purge_deletes_whole_expired_rows_only():
    async def scenario(sessions):
        old = NOW - timedelta(days=400)
        one_year_ago = datetime(2025, 12, 13, 3, 0)  # NOW 의 정확히 1년 전
        expired = {
            "both": audit(old),
            "ip_only": audit(old, ua=None),
            "ua_only": audit(old, ip=None),
            "none": audit(old, ip=None, ua=None),  # IP · UA 가 없어도 만료되면 지운다
            "exactly_one_year": audit(one_year_ago),
        }
        young = {
            "young": audit(NOW - timedelta(days=10)),
            "almost": audit(one_year_ago + US),
            "young_no_ip": audit(NOW - timedelta(days=1), ip=None, ua=None),
        }
        assert all(
            row.target_id for row in expired.values()
        )  # 문의 target_id 가 있는 행
        await add(sessions, *expired.values(), *young.values())
        young_ids = {row.id for row in young.values()}
        kept_before = [
            row
            for row in await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS)
            if row[0] in young_ids
        ]

        async with sessions() as db:
            plans = {p.task: p for p in await retention.plan(db, NOW)}
        assert (
            await count(sessions, AdminAuditLog) == 8
        )  # 건수만 센다(dry-run 은 지우지 않는다)
        result = await retention.run_task(
            sessions, retention.TASK_AUDIT_LOG_PURGE, NOW, batch_size=2
        )
        again = await retention.run_task(sessions, retention.TASK_AUDIT_LOG_PURGE, NOW)

        assert plans[retention.TASK_AUDIT_LOG_PURGE].targets == 5
        assert (result.processed, result.batches, result.error_code) == (5, 3, None)
        assert (again.processed, again.batches) == (0, 0)
        assert await audit_ids(sessions) == young_ids
        # 만료되지 않은 기록은 모든 열이 그대로 남는다
        assert await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS) == kept_before

    mysql_run(scenario)


def test_mysql_audit_log_failed_batch_rolls_back_only_itself():
    async def scenario(sessions):
        await add(sessions, *(audit(NOW - timedelta(days=400)) for _ in range(5)))
        engine = sessions.kw["bind"].sync_engine
        seen = {"deletes": 0}

        def fail_second_delete(conn, cursor, statement, parameters, context, many):
            if statement.lstrip().upper().startswith("DELETE FROM ADMIN_AUDIT_LOGS"):
                seen["deletes"] += 1
                if seen["deletes"] == 2:
                    raise OperationalError("(simulated)", None, Exception("simulated"))

        event.listen(engine, "before_cursor_execute", fail_second_delete)
        try:
            result = await retention.run_task(
                sessions, retention.TASK_AUDIT_LOG_PURGE, NOW, batch_size=2
            )
        finally:
            event.remove(engine, "before_cursor_execute", fail_second_delete)

        assert (result.processed, result.batches, result.error_code) == (
            2,
            1,
            "OperationalError",
        )
        assert await count(sessions, AdminAuditLog) == 3  # 실패한 배치(2건)는 롤백
        again = await retention.run_task(
            sessions, retention.TASK_AUDIT_LOG_PURGE, NOW, batch_size=2
        )
        assert (again.processed, again.error_code) == (3, None)
        assert await count(sessions, AdminAuditLog) == 0

    mysql_run(scenario)


# ---------------------------------------------------------------- 시험운영 종료 문의 파기


async def purge_fixture(sessions):
    doomed = [
        inquiry(datetime(2026, 11, 13, 1, 0), status="open"),
        inquiry(datetime(2026, 12, 1), status="answered"),
        inquiry(PURGE_AT - US, status="closed"),  # 기준 시각 직전
    ]
    kept = [
        inquiry(PURGE_AT, status="open"),  # 정각 · 이후 접수는 정책 미정 → 보존
        inquiry(PURGE_AT + timedelta(days=2), status="answered"),
    ]
    await add(sessions, *doomed, *kept)
    await add(
        sessions, reply(doomed[1]), reply(doomed[1]), reply(doomed[2]), reply(kept[1])
    )
    await add(
        sessions, audit(datetime(2026, 12, 2)), audit(datetime(2026, 12, 20), ip=None)
    )
    return doomed, kept


async def inquiry_ids(sessions) -> set[str]:
    async with sessions() as db:
        return set(await db.scalars(select(Inquiry.id)))


def test_mysql_purge_is_skipped_before_the_instant():
    async def scenario(sessions):
        doomed, kept = await purge_fixture(sessions)
        audits = await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS)
        result = await retention.run_task(
            sessions, retention.TASK_INQUIRY_PURGE, PURGE_AT - US
        )
        assert (result.skipped, result.processed) == (retention.SKIP_BEFORE_PURGE_AT, 0)
        assert await inquiry_ids(sessions) == {r.id for r in doomed + kept}
        assert await count(sessions, InquiryReply) == 4
        assert await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS) == audits

    mysql_run(scenario)


@pytest.fixture
def db_clock_at(monkeypatch):
    """종료 파기 문장이 다시 보는 DB 서버 시계를 가상 값으로 바꾼다(실제 DB 시계는 아직 종료 시각 전이다)."""

    def install(moment: datetime):
        monkeypatch.setattr(retention, "db_clock", lambda: literal(moment, DateTime()))

    return install


def test_mysql_purge_statement_rechecks_the_real_db_clock():
    """넘겨받은 기준 시각이 종료 시각을 지나도, 실제 DB 서버 시계가 아직 전이면 한 건도 지우지 않는다."""

    async def scenario(sessions):
        doomed, kept = await purge_fixture(sessions)
        async with sessions() as db:
            server_now = await db.scalar(text("SELECT UTC_TIMESTAMP(6)"))
        assert server_now < PURGE_AT  # 이 시험은 종료 시각 전에만 의미가 있다
        result = await retention.run_task(
            sessions, retention.TASK_INQUIRY_PURGE, PURGE_AT + timedelta(days=1)
        )
        assert (result.processed, result.error_code) == (0, None)
        assert await inquiry_ids(sessions) == {r.id for r in doomed + kept}
        assert await count(sessions, InquiryReply) == 4

    mysql_run(scenario)


@pytest.mark.parametrize("now", [PURGE_AT, PURGE_AT + timedelta(days=3)])
def test_mysql_purge_deletes_every_status_before_the_instant_with_replies(
    now, db_clock_at
):
    async def scenario(sessions):
        db_clock_at(now)
        doomed, kept = await purge_fixture(sessions)
        audits = await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS)

        async with sessions() as db:
            plans = {p.task: p for p in await retention.plan(db, now)}
        result = await retention.run_task(
            sessions, retention.TASK_INQUIRY_PURGE, now, batch_size=2
        )
        again = await retention.run_task(sessions, retention.TASK_INQUIRY_PURGE, now)

        purge_plan = plans[retention.TASK_INQUIRY_PURGE]
        assert (purge_plan.targets, purge_plan.replies, purge_plan.skipped) == (
            3,
            3,
            None,
        )
        assert (result.processed, result.batches, result.replies_deleted) == (3, 2, 3)
        assert result.error_code is None
        assert (again.processed, again.batches) == (0, 0)
        assert await inquiry_ids(sessions) == {r.id for r in kept}
        async with sessions() as db:
            left = set(await db.scalars(select(InquiryReply.inquiry_id)))
        assert left == {kept[1].id}  # 지운 문의의 답변은 CASCADE 로 함께 사라졌다
        # 감사 기록(target_id 포함)은 그대로 — 이 작업은 감사 기록을 건드리지 않는다
        assert await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS) == audits

    mysql_run(scenario)


def test_mysql_run_all_keeps_other_tasks_running_before_the_instant():
    async def scenario(sessions):
        doomed, kept = await purge_fixture(sessions)
        now = PURGE_AT - timedelta(days=1)
        results = {r.task: r for r in await retention.run_all(sessions, now)}

        assert (
            results[retention.TASK_INQUIRY_PURGE].skipped
            == retention.SKIP_BEFORE_PURGE_AT
        )
        # 11/13 접수 문의(하나)는 30일이 지나 IP 만 지워지고 문의는 남는다
        assert results[retention.TASK_INQUIRY_IP].processed == 1
        assert results[retention.TASK_INQUIRY_IP].targets == 1
        assert await inquiry_ids(sessions) == {r.id for r in doomed + kept}
        assert all(r.error_code is None for r in results.values())

    mysql_run(scenario)


# ---------------------------------------------------------------- 읽기 전용 확인 · CLI


def test_mysql_dry_run_transaction_is_read_only():
    async def scenario(sessions):
        await add(sessions, inquiry(NOW - timedelta(days=40)))
        async with sessions() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            with pytest.raises(OperationalError) as raised:
                await db.execute(text("UPDATE inquiries SET client_ip = NULL"))
            assert raised.value.orig.args[0] == 1792  # read-only transaction
            await db.rollback()
        assert set((await ips(sessions)).values()) == {IP}

    mysql_run(scenario)


class _KeepEngine:
    async def dispose(self):
        pass  # 하네스 엔진은 하네스가 닫는다


@pytest.fixture
def cli_on_test_db(monkeypatch):
    import app.db.session as session_module
    from app.core.config import settings

    def install(sessions):
        monkeypatch.setattr(session_module, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(session_module, "engine", _KeepEngine())
        monkeypatch.setattr(
            settings, "db_name", make_url(os.environ["ADMIN_API_MYSQL_URL"]).database
        )
        return settings.db_name

    return install


def test_mysql_cli_dry_run_execute_and_repeat_without_personal_data(
    cli_on_test_db, capsys
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        real_now = utc_now()  # CLI 는 실제 시계를 쓴다(가상 시각 없음)
        rows = [
            inquiry(real_now - timedelta(days=31)),
            inquiry(real_now - timedelta(days=1)),
        ]
        await add(
            sessions, *rows, reply(rows[0]), audit(real_now - timedelta(days=400))
        )
        before = await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS)

        dry = await cli._run(cli.parse_args([]))
        assert await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS) == before
        assert (
            await count(sessions, AdminAuditLog) == 1
        )  # dry-run 은 감사 기록도 지우지 않는다
        wrong = await cli._run(
            cli.parse_args(["--execute", "--confirm", db_name + "-x"])
        )
        assert await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS) == before
        first = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
        second = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
        captured = capsys.readouterr()

        assert (dry, wrong, first, second) == (0, 2, 0, 0)
        assert "task=inquiry_ip status=DRY_RUN targets=1 changed=0" in captured.out
        assert "task=audit_log_purge status=DRY_RUN targets=1 changed=0" in captured.out
        assert "[DRY-RUN] changed_total=0" in captured.out
        assert (
            "task=inquiry_ip status=OK targets=1 processed=1 batches=1" in captured.out
        )
        assert (
            "task=inquiry_ip status=OK targets=0 processed=0 batches=0" in captured.out
        )
        assert "task=inquiry_purge status=SKIPPED" in captured.out
        assert await ips(sessions) == {rows[0].id: None, rows[1].id: IP}
        assert (
            await count(sessions, Inquiry) == 2
            and await count(sessions, InquiryReply) == 1
        )
        assert await count(sessions, AdminAuditLog) == 0  # 400일 된 감사 기록 행은 삭제
        assert "task=audit_log_purge status=OK targets=1 processed=1" in captured.out
        output = captured.out + captured.err
        for secret in (
            IP,
            UA,
            EMAIL_TAG,
            "(가상) 본문",
            "(가상) 제목",
            "(가상) 답변",
            rows[0].id,
        ):
            assert secret not in output

    mysql_run(scenario)


def test_mysql_cli_refuses_when_host_clock_runs_ahead_of_the_db(
    cli_on_test_db, monkeypatch, capsys
):
    """이 PC 시계를 종료 시각 뒤로 돌려도(가상) DB 서버 시계와 어긋나 종료 파기를 시작하지 않는다."""

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        doomed, kept = await purge_fixture(sessions)
        monkeypatch.setattr(
            retention, "current_time", lambda: PURGE_AT + timedelta(days=1)
        )
        code = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
        assert code == cli.EXIT_USAGE
        assert "시계" in capsys.readouterr().err
        assert await inquiry_ids(sessions) == {r.id for r in doomed + kept}
        assert set((await ips(sessions)).values()) == {IP}

    mysql_run(scenario)


async def table_state(sessions):
    return (
        await snapshot(sessions, Inquiry, *INQUIRY_COLUMNS),
        await snapshot(sessions, AdminAuditLog, *AUDIT_COLUMNS),
        await snapshot(
            sessions, InquiryReply, InquiryReply.id, InquiryReply.inquiry_id
        ),
    )


def test_mysql_cli_dry_run_counts_each_item_and_changes_nothing(cli_on_test_db, capsys):
    """dry-run 건수가 실제 대상과 같고(종료 파기는 문의 · 답변 따로, 종료 시각 전이라 SKIPPED), 표가 그대로다."""

    async def scenario(sessions):
        cli_on_test_db(sessions)
        real_now = utc_now()
        old_ip = [inquiry(real_now - timedelta(days=31 + i)) for i in range(3)]
        fresh = inquiry(real_now - timedelta(days=2))
        no_ip = inquiry(real_now - timedelta(days=40), ip=None)
        await add(sessions, *old_ip, fresh, no_ip)
        await add(sessions, reply(old_ip[0]), reply(old_ip[0]), reply(fresh))
        await add(
            sessions,
            audit(real_now - timedelta(days=400)),
            audit(real_now - timedelta(days=500), ip=None, ua=None),
            audit(real_now - timedelta(days=30)),
        )
        before = await table_state(sessions)

        code = await cli._run(cli.parse_args([]))
        captured = capsys.readouterr()

        assert code == cli.EXIT_OK
        lines = captured.out.splitlines()
        assert "  task=inquiry_ip status=DRY_RUN targets=3 changed=0" in lines
        assert "  task=audit_log_purge status=DRY_RUN targets=2 changed=0" in lines
        # 종료 시각 전(실제 시계): 접수된 문의 5건 · 답변 3건이 대상이지만 건너뛴다
        assert (
            "  task=inquiry_purge status=SKIPPED targets=5 replies=3 changed=0 "
            "reason=before_purge_at purge_at=2026-12-31T15:00:00Z"
        ) in lines
        assert "[DRY-RUN] changed_total=0 (읽기 전용 — 바꾸지 않았습니다)" in lines
        assert await table_state(sessions) == before
        output = captured.out + captured.err
        for secret in (IP, UA, EMAIL_TAG, "(가상)", fresh.id, old_ip[0].number):
            assert secret not in output

    mysql_run(scenario)


def test_mysql_cli_dry_run_with_no_targets(cli_on_test_db, capsys):
    async def scenario(sessions):
        cli_on_test_db(sessions)
        code = await cli._run(cli.parse_args([]))
        lines = capsys.readouterr().out.splitlines()
        assert code == cli.EXIT_OK
        assert "  task=inquiry_ip status=DRY_RUN targets=0 changed=0" in lines
        assert "  task=audit_log_purge status=DRY_RUN targets=0 changed=0" in lines
        assert any(
            line.startswith("  task=inquiry_purge status=SKIPPED targets=0 replies=0")
            for line in lines
        )

    mysql_run(scenario)


def test_mysql_cli_execute_is_refused_while_another_run_holds_the_lock(
    cli_on_test_db, capsys
):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        real_now = utc_now()
        await add(sessions, inquiry(real_now - timedelta(days=40)))
        lock = cli.LOCK_PREFIX + db_name
        async with sessions() as holder:
            assert (
                await holder.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock})
            ).scalar() == 1
            code = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
            await holder.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock})
        assert code == cli.EXIT_BUSY
        assert "다른 파기 실행이 진행 중" in capsys.readouterr().err
        assert set((await ips(sessions)).values()) == {IP}  # 바뀐 것 없음
        # 잠금이 풀리면 같은 명령으로 실행된다(잠금도 다시 풀린다)
        again = await cli._run(cli.parse_args(["--execute", "--confirm", db_name]))
        assert again == cli.EXIT_OK
        assert set((await ips(sessions)).values()) == {None}
        async with sessions() as db:
            free = (
                await db.execute(text("SELECT IS_FREE_LOCK(:n)"), {"n": lock})
            ).scalar()
        assert free == 1

    mysql_run(scenario)


def test_mysql_cli_pinned_tasks_leave_other_items_untouched(cli_on_test_db, capsys):
    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        real_now = utc_now()
        await add(
            sessions,
            inquiry(real_now - timedelta(days=40)),
            audit(real_now - timedelta(days=400)),
        )
        argv = ["--execute", "--confirm", db_name, "--tasks", "audit_log_purge"]
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        lines = capsys.readouterr().out.splitlines()
        assert await count(sessions, AdminAuditLog) == 0
        assert set((await ips(sessions)).values()) == {
            IP
        }  # inquiry_ip 는 고르지 않았다
        assert "  task=inquiry_ip status=NOT_SELECTED changed=0" in lines

    mysql_run(scenario)


# ---------------------------------------------------------------- 신규 인증 데이터 3종(STEP 18 · 11/30 PM 확정)
#
# 경계는 마이크로초까지(DATETIME(6)). 가상 회원 · 해시 · 코드만 쓴다(출력에 키 해시 · 코드 · 이메일이 없는지도 본다).

DAY = timedelta(days=1)
RACE_LIMIT = 30.0  # 초 — 동시성 시험 하나의 전체 제한 시간


def fake_hash(tag: str) -> str:
    return f"{tag:x<64}"[:64]


async def add_member(sessions, *, password_hash: str = "(test-only)") -> AppUser:
    now = utc_now()
    user_id = str(uuid4())
    email = f"rt-{user_id[:8]}@example.com"
    async with sessions() as db, db.begin():
        db.add(
            AppUser(
                id=user_id,
                email=email,
                nickname=f"파기{user_id[:6]}",
                role="user",
                is_test=False,
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
        db.add(
            AuthIdentity(
                id=str(uuid4()),
                app_user_id=user_id,
                provider="local",
                provider_subject=email,
                password_hash=password_hash,
                created_at=now,
                updated_at=now,
            )
        )
    async with sessions() as db:
        return await db.get(AppUser, user_id)


def reset_code(
    user_id: str,
    created_at: datetime,
    *,
    expires_at: datetime | None = None,
    token_expires_at: datetime | None = None,
    used_at: datetime | None = None,
) -> PasswordResetCode:
    row_id = str(uuid4())
    return PasswordResetCode(
        id=row_id,
        app_user_id=user_id,
        code_hash=fake_hash(row_id),
        failed_attempts=0,
        created_at=created_at,
        expires_at=expires_at or created_at + timedelta(minutes=15),
        token_hash=None if token_expires_at is None else fake_hash("t" + row_id),
        token_expires_at=token_expires_at,
        used_at=used_at,
    )


async def keys_of(sessions, model, key) -> set[str]:
    async with sessions() as db:
        return set((await db.scalars(select(key))).all())


THROTTLE_CASES = [
    # (이름, 창 시작(기준 시각에서), 잠금 끝(기준 시각에서 · None=NULL), 지우는가)
    ("day_minus_1us", -DAY + US, None, False),
    ("exactly_day", -DAY, None, False),
    ("day_plus_1us", -DAY - US, None, True),
    ("old_null_lock", -3 * DAY, None, True),
    ("old_lock_ended", -3 * DAY, -US, True),
    ("old_lock_ends_now", -3 * DAY, timedelta(0), False),
    ("old_still_locked", -3 * DAY, US, False),
    ("recent_locked", -timedelta(minutes=5), timedelta(minutes=10), False),
]


# 코드 확인 실패 집계만: PM 11/30 통일로 ② 의 UPSERT 와 같은 경계(정확히 1일 · 잠금 끝 = now 포함)를 지운다.
# 로그인 실패 집계는 기존 경계 그대로다. THROTTLE_CASES 의 「지우는가」는 로그인 기준이다
VERIFY_INCLUSIVE = {"exactly_day", "old_lock_ends_now"}


@pytest.mark.parametrize(
    "task",
    [
        retention.TASK_LOGIN_THROTTLE_PURGE,
        retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE,
    ],
)
@pytest.mark.parametrize("batch_size", [1, 3, 500])
def test_mysql_auth_throttle_purge_boundaries_and_batches(task, batch_size):
    model = {
        retention.TASK_LOGIN_THROTTLE_PURGE: LoginThrottle,
        retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE: PasswordResetVerifyThrottle,
    }[task]

    async def scenario(sessions):
        await add(
            sessions,
            *(
                model(
                    key_hash=fake_hash(name),
                    failed_count=4,
                    window_started_at=NOW + started,
                    locked_until=None if locked is None else NOW + locked,
                )
                for name, started, locked, _ in THROTTLE_CASES
            ),
        )
        inclusive = task == retention.TASK_PASSWORD_RESET_VERIFY_THROTTLE_PURGE
        deletes = {
            n
            for n, *_, d in THROTTLE_CASES
            if d or (inclusive and n in VERIFY_INCLUSIVE)
        }
        doomed = {fake_hash(n) for n in deletes}
        kept = {fake_hash(n) for n, *_ in THROTTLE_CASES if n not in deletes}
        result = await retention.run_task(sessions, task, NOW, batch_size=batch_size)
        assert (result.processed, result.error_code) == (len(doomed), None)
        # 올림(빈 조회는 배치로 세지 않는다)
        assert result.batches == -(-len(doomed) // batch_size)
        assert await keys_of(sessions, model, model.key_hash) == kept
        again = await retention.run_task(sessions, task, NOW, batch_size=batch_size)
        assert (again.processed, again.batches, again.error_code) == (0, 0, None)

    mysql_run(scenario)


def test_mysql_password_reset_code_purge_boundaries():
    async def scenario(sessions):
        member = await add_member(sessions)
        uid = member.id
        minute = timedelta(minutes=1)
        rows = {
            "day_minus_1us": (reset_code(uid, NOW - DAY + US), False),
            "exactly_day": (reset_code(uid, NOW - DAY), True),
            "day_plus_1us": (reset_code(uid, NOW - DAY - US), True),
            "used": (
                reset_code(
                    uid,
                    NOW - 2 * DAY,
                    token_expires_at=NOW - 2 * DAY,
                    used_at=NOW - 2 * DAY,
                ),
                True,
            ),
            # API(비밀번호 변경 · 완료)가 만료 시각을 나중으로 고친 옛 행 — 생성 기준이라 지운다
            "old_expiry_touched": (
                reset_code(
                    uid, NOW - 2 * DAY, expires_at=NOW + US, token_expires_at=NOW + US
                ),
                True,
            ),
            "live_code": (reset_code(uid, NOW - 3 * minute), False),
            "live_token": (
                reset_code(
                    uid,
                    NOW - 20 * minute,
                    expires_at=NOW - 5 * minute,
                    token_expires_at=NOW + 5 * minute,
                ),
                False,
            ),
        }
        await add(sessions, *(row for row, _ in rows.values()))
        result = await retention.run_task(
            sessions, retention.TASK_PASSWORD_RESET_CODE_PURGE, NOW, batch_size=2
        )
        doomed = {row.id for row, d in rows.values() if d}
        assert (result.processed, result.error_code) == (len(doomed), None)
        assert await keys_of(sessions, PasswordResetCode, PasswordResetCode.id) == {
            row.id for row, d in rows.values() if not d
        }
        async with sessions() as db:  # 회원 · 수단은 그대로
            assert await db.get(AppUser, uid) is not None

    mysql_run(scenario)


def _sql_recorder(sessions):
    statements: list[str] = []
    engine = sessions.kw["bind"].sync_engine

    def record(conn, cursor, statement, parameters, context, many):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _tables_in(statements, tables) -> set[str]:
    return {t for t in tables for s in statements if re.search(rf"\b{t}\b", s)}


AUTH_TABLES = (
    "login_throttles",
    "password_reset_codes",
    "password_reset_verify_throttles",
)
OLD_TABLES = ("inquiries", "inquiry_replies", "admin_audit_logs")


async def _seed_all_six(sessions, now):
    member = await add_member(sessions)
    old = now - timedelta(days=400)
    await add(
        sessions,
        inquiry(now - timedelta(days=40)),
        audit(old),
        LoginThrottle(
            key_hash=fake_hash("login"), failed_count=2, window_started_at=now - 2 * DAY
        ),
        PasswordResetVerifyThrottle(
            key_hash=fake_hash("verify"),
            failed_count=2,
            window_started_at=now - 2 * DAY,
        ),
        reset_code(member.id, now - 2 * DAY),
    )


async def _counts(sessions):
    return {
        "inquiry_ips": sum(1 for v in (await ips(sessions)).values() if v),
        "audit": await count(sessions, AdminAuditLog),
        "login": await count(sessions, LoginThrottle),
        "verify": await count(sessions, PasswordResetVerifyThrottle),
        "codes": await count(sessions, PasswordResetCode),
    }


def test_mysql_execute_of_the_existing_three_never_touches_auth_tables():
    """운영 스케줄(기존 3종)의 execute — 계획 · 조회 · 삭제 모두 신규 인증 표에 SQL 이 없다."""

    async def scenario(sessions):
        now = utc_now()
        await _seed_all_six(sessions, now)
        statements, stop = _sql_recorder(sessions)
        try:
            results = await retention.run_all(sessions, now, tasks=retention.TASKS[:3])
        finally:
            stop()
        assert [r.task for r in results] == list(retention.TASKS[:3])
        assert all(r.error_code is None for r in results)
        assert _tables_in(statements, AUTH_TABLES) == set()
        assert _tables_in(statements, ("inquiries", "admin_audit_logs")) == {
            "inquiries",
            "admin_audit_logs",
        }
        assert await _counts(sessions) == {
            "inquiry_ips": 0,
            "audit": 0,
            "login": 1,
            "verify": 1,
            "codes": 1,
        }

    mysql_run(scenario)


def test_mysql_execute_of_the_auth_three_never_touches_inquiries_or_audits():
    async def scenario(sessions):
        now = utc_now()
        await _seed_all_six(sessions, now)
        statements, stop = _sql_recorder(sessions)
        try:
            results = await retention.run_all(sessions, now, tasks=retention.AUTH_TASKS)
        finally:
            stop()
        assert [(r.task, r.processed, r.error_code) for r in results] == [
            (task, 1, None) for task in retention.AUTH_TASKS
        ]
        assert _tables_in(statements, OLD_TABLES) == set()
        assert await _counts(sessions) == {
            "inquiry_ips": 1,
            "audit": 1,
            "login": 0,
            "verify": 0,
            "codes": 0,
        }

    mysql_run(scenario)


def test_mysql_cli_auth_only_dry_run_and_execute(cli_on_test_db, capsys):
    """신규 3종만 고른 dry-run(6종 건수 · 기존 3종은 NOT_SELECTED) → execute(신규 3종만) → 다시 실행 0건. 출력에 키 · 이메일 없음."""
    auth = ",".join(retention.AUTH_TASKS)

    async def scenario(sessions):
        db_name = cli_on_test_db(sessions)
        now = utc_now()
        await _seed_all_six(sessions, now)

        statements, stop = _sql_recorder(sessions)
        try:
            assert await cli._run(cli.parse_args(["--tasks", auth])) == cli.EXIT_OK
        finally:
            stop()
        dry = capsys.readouterr().out
        lines = dry.splitlines()
        for task in retention.AUTH_TASKS:
            assert f"  task={task} status=DRY_RUN targets=1 changed=0" in lines
        assert "  task=inquiry_ip status=NOT_SELECTED targets=1 changed=0" in lines
        assert "  task=audit_log_purge status=NOT_SELECTED targets=1 changed=0" in lines
        # dry-run 은 읽기만 한다(읽기 전용 트랜잭션 안의 SELECT · 끝의 ROLLBACK)
        writes = [s for s in statements if re.match(r"(?i)(insert|update|delete)\b", s)]
        assert writes == []

        argv = ["--execute", "--confirm", db_name, "--tasks", auth]
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        out = capsys.readouterr().out
        lines = out.splitlines()
        for task in retention.AUTH_TASKS:
            assert (
                f"  task={task} status=OK targets=1 processed=1 batches=1 error=None"
                in lines
            )
        for task in retention.TASKS[:3]:
            assert f"  task={task} status=NOT_SELECTED changed=0" in lines
        assert await _counts(sessions) == {
            "inquiry_ips": 1,
            "audit": 1,
            "login": 0,
            "verify": 0,
            "codes": 0,
        }
        assert await cli._run(cli.parse_args(argv)) == cli.EXIT_OK
        again = capsys.readouterr().out
        for task in retention.AUTH_TASKS:
            assert (
                f"  task={task} status=OK targets=0 processed=0 batches=0 error=None"
                in again
            )
        for text_out in (dry, out, again):
            assert fake_hash("login") not in text_out and "@example.com" not in text_out

    mysql_run(scenario)


# ---------------------------------------------------------------- 재설정 코드 파기 × 요청 · 비밀번호 변경(회원별 DELETE · UPDATE)


class PauseAfterCodeWrite:
    """세션을 감싸 password_reset_codes 를 바꾸는 첫 문장(DELETE · UPDATE) 직후 멈춘다 — 트랜잭션은 열린 채(잡은 잠금 유지)."""

    def __init__(self, db):
        self._db = db
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()

    def __getattr__(self, name):
        return getattr(self._db, name)

    async def execute(self, statement, *args, **kwargs):
        result = await self._db.execute(statement, *args, **kwargs)
        table = getattr(statement, "table", None)
        if (
            not self.paused.is_set()
            and getattr(table, "name", None) == "password_reset_codes"
            and statement.is_dml
            and not statement.is_insert
        ):
            self.paused.set()
            await asyncio.wait_for(self.resume.wait(), RACE_LIMIT)
        return result


async def _purge_while_api_holds(sessions, api_call, db_wrapper):
    """API 가 코드 행을 바꾼 채 멈춘 동안 파기를 시작하고(잠금 대기 확인), API 를 놓아준 뒤 둘의 결과를 돌려준다."""
    api = asyncio.create_task(api_call)
    await asyncio.wait_for(db_wrapper.paused.wait(), RACE_LIMIT)
    purge = asyncio.create_task(
        retention.run_task(
            sessions, retention.TASK_PASSWORD_RESET_CODE_PURGE, utc_now()
        )
    )
    await asyncio.sleep(0.5)
    waited = not purge.done()  # 파기가 API 의 행 잠금을 기다린다
    db_wrapper.resume.set()
    api_result, purge_result = await asyncio.wait_for(
        asyncio.gather(api, purge, return_exceptions=True), RACE_LIMIT
    )
    return waited, api_result, purge_result


def test_mysql_code_purge_after_a_request_deleted_the_same_old_rows():
    """요청(①)이 그 회원의 옛 행을 먼저 DELETE 하고 잠근 채 있으면 파기는 기다렸다가 0 건 — 이미 지워졌다."""

    async def scenario(sessions):
        member = await add_member(sessions)
        now = utc_now()
        await add(sessions, *(reset_code(member.id, now - 2 * DAY) for _ in range(3)))
        async with sessions() as raw:
            wrapped = PauseAfterCodeWrite(raw)
            waited, mail, purged = await _purge_while_api_holds(
                sessions,
                password_reset.request_password_reset(wrapped, member.email),
                wrapped,
            )
        assert waited
        assert not isinstance(mail, Exception), type(mail).__name__
        assert mail is not None  # 새 코드 메일(옛 행 셋은 한도에 들지 않는다)
        assert not isinstance(purged, Exception), type(purged).__name__
        assert (purged.targets, purged.processed, purged.error_code) == (None, 0, None)
        async with sessions() as db:  # 남은 것은 방금 만든 새 코드 하나
            rows = (await db.scalars(select(PasswordResetCode.created_at))).all()
        assert len(rows) == 1 and rows[0] > now - timedelta(minutes=1)

    mysql_run(scenario)


def test_mysql_code_purge_after_a_password_change_touched_the_old_rows():
    """비밀번호 변경이 그 회원의 안 쓴 행을 UPDATE(만료) 한 채 있으면 파기는 기다렸다가, 생성 기준으로 옛 행은 지우고 새 행은 남긴다."""

    async def scenario(sessions):
        member = await add_member(
            sessions, password_hash=local_auth.hash_password(PASSWORD)
        )
        now = utc_now()
        old = [reset_code(member.id, now - 2 * DAY) for _ in range(3)]
        live = reset_code(member.id, now - timedelta(minutes=2))
        token = reset_code(
            member.id,
            now - timedelta(minutes=12),
            expires_at=now - timedelta(minutes=1),
            token_expires_at=now + timedelta(minutes=8),
        )
        await add(sessions, *old, live, token)
        async with sessions() as raw:
            user = await raw.get(AppUser, member.id)
            wrapped = PauseAfterCodeWrite(raw)
            waited, changed, purged = await _purge_while_api_holds(
                sessions,
                password_reset.change_password(
                    wrapped, user, PASSWORD, NEW_PASSWORD, keep_session_token_hash=None
                ),
                wrapped,
            )
        assert waited
        assert not isinstance(changed, Exception), type(changed).__name__
        assert not isinstance(purged, Exception), type(purged).__name__
        assert (purged.processed, purged.error_code) == (3, None)
        # 새 코드 · 증표 행은 남는다(변경으로 만료됐지만 생성 1일이 안 됐다)
        assert await keys_of(sessions, PasswordResetCode, PasswordResetCode.id) == {
            live.id,
            token.id,
        }

    mysql_run(scenario)


def test_mysql_code_purge_racing_requests_and_changes_never_fails_the_api(caplog):
    """반복 경합: 같은 회원의 ① 요청 · 비밀번호 변경과 파기(batch 1)를 동시에 여러 번. API 쪽 예외(=500) · 파기 실패 · 1213/1205 를 센다."""
    rounds = 12

    async def scenario(sessions):
        member = await add_member(
            sessions, password_hash=local_auth.hash_password(PASSWORD)
        )
        passwords = [PASSWORD, NEW_PASSWORD]
        api_errors: list[str] = []
        purge_errors: list[str] = []
        processed = 0
        for round_index in range(rounds):
            now = utc_now()
            await add(
                sessions, *(reset_code(member.id, now - 2 * DAY) for _ in range(6))
            )
            current, new = passwords[round_index % 2], passwords[(round_index + 1) % 2]

            async def request():
                async with sessions() as db:
                    return await password_reset.request_password_reset(db, member.email)

            async def change():
                async with sessions() as db:
                    user = await db.get(AppUser, member.id)
                    return await password_reset.change_password(
                        db, user, current, new, keep_session_token_hash=None
                    )

            async def purge():
                return await retention.run_task(
                    sessions,
                    retention.TASK_PASSWORD_RESET_CODE_PURGE,
                    utc_now(),
                    batch_size=1,
                )

            outcomes = await asyncio.wait_for(
                asyncio.gather(
                    purge(), request(), change(), request(), return_exceptions=True
                ),
                RACE_LIMIT,
            )
            result, *api = outcomes
            for outcome in api:
                if isinstance(outcome, Exception):
                    code = getattr(getattr(outcome, "orig", None), "args", ("",))[0]
                    api_errors.append(f"{type(outcome).__name__}:{code}")
            if isinstance(result, Exception):
                purge_errors.append(type(result).__name__)
            else:
                processed += result.processed
                if result.error_code:
                    purge_errors.append(result.error_code)
            # 이번 판에 남은 옛 행은 다음 파기에서 지워진다
            leftover = await retention.run_task(
                sessions, retention.TASK_PASSWORD_RESET_CODE_PURGE, utc_now()
            )
            assert leftover.error_code is None
            processed += leftover.processed
        retries = [r for r in caplog.messages if "retention batch retry" in r]
        print(
            f"code purge race: rounds={rounds} api_errors={api_errors} "
            f"purge_errors={purge_errors} purge_retries={len(retries)} processed={processed}"
        )
        assert api_errors == [], api_errors
        assert purge_errors == [], purge_errors

    mysql_run(scenario)

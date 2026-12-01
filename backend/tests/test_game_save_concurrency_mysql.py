"""격리 MySQL 에서 게임 저장 동시 갱신(INT-002)을 본다 — STEP 21-1 재현 · STEP 21-2 수정 검증.

실행 조건 · 안전 장치는 `test_admin_api_mysql.py` 와 같다(`ADMIN_API_MYSQL_ISOLATED=1` · `ADMIN_API_MYSQL_URL` ·
`ADMIN_API_MYSQL_DATADIR`, `test_admin_api_` 접두사의 빈 schema, 3306 이 아닌 포트, 접속 뒤 `@@datadir` 대조, 끝나면 표를 지운다).

- 회원 인증은 **실제 세션 쿠키**로 한다(`current_user` 를 대체하지 않는다) — 인증 단계의 일반 SELECT 가 REPEATABLE READ 의
  일관 읽기 스냅숏을 여는 실제 순서를 그대로 둔다. 대조(`*_without_auth_snapshot`)만 기존 `sign_in` 대체를 쓴다.
- 요청 순서는 **판정 지점** 관문으로 정한다: 회원 쓰기 확인(`ensure_member`) 직후 = 저장 번호를 판정 · 쓰기 직전.
  수정 전 코드는 이 뒤에서 저장 행을 일반 SELECT 로 읽어 비교했고(STEP 21-1 재현), 수정 뒤에는 조건부 UPDATE 로 판정한다 —
  어느 쪽이든 같은 지점이다. sleep 으로 순서를 추정하지 않는다. 관문마다 제한 시간이 있고, 실패해도 `finally` 에서 모두 연다.
- STEP 21-2 정리: 21-1 의 진단 시험(`test_diagnose_*`, 지금 동작 출력)은 정상 계약을 단언하는 시험으로 바꿨다(이름 · 변경 이유는
  아래 각 시험). 21-1 의 회귀 시험(`test_contract_case_b_*` · `test_contract_case_c_*`)의 결과 단언은 그대로다. 관문 위치만
  `find_save` 앞뒤에서 판정 지점으로 옮겼고(수정 뒤 쓰기 경로는 `find_save` 를 부르지 않는다), 그에 따라 「둘 다 3 을 읽음」 대신
  「둘 다 판정 지점에 닿은 뒤 차례로 진행」을 관문 형성 조건으로 단언한다.
- 출력에는 상태 코드 · revision · 표시용 저장 값 · SQL 문장 모양만 남긴다(토큰 · 이메일 · 바인드 값 없음).
"""

import asyncio
import contextvars
import hashlib
import os
import secrets
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, select, text

import app.api.v1.me as me_module
from app.core.config import settings
from app.main import app
from app.models.account_data import GamePlaySave, UserSession
from app.services.local_auth import utc_now
from app.services.user_session import SESSION_COOKIE
from tests.test_admin_api_mysql import DAY, Seed, mysql_run, sign_in

pytestmark = pytest.mark.skipif(
    os.environ.get("ADMIN_API_MYSQL_ISOLATED") != "1",
    reason="explicit isolated admin API MySQL test database required",
)

URL = "/api/v1/me/game-save"
GATE_TIMEOUT = 10.0
INITIAL_REVISION = 3
DECIDE = "decide"

# 요청 이름(A · B). 각 요청을 띄운 task 에서 정하면 그 요청의 의존성 · 처리 함수가 같은 값을 읽는다
_label: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "save_label", default=None
)


class Gates:
    """요청 이름별 관문 — `ensure_member`(회원 쓰기 확인, 공유 잠금) 직후 = 저장 번호 판정 · 쓰기 직전에서 멈춘다."""

    def __init__(self, *names: str):
        self.reached = {name: asyncio.Event() for name in names}
        self.release = {name: asyncio.Event() for name in names}

    def install(self, monkeypatch) -> None:
        original = me_module.ensure_member

        async def gated_ensure_member(db, user_id):
            await original(db, user_id)
            name = _label.get()
            if name in self.reached:
                self.reached[name].set()
                await asyncio.wait_for(self.release[name].wait(), GATE_TIMEOUT)

        monkeypatch.setattr(me_module, "ensure_member", gated_ensure_member)

    async def wait_reached(self, name: str) -> None:
        await asyncio.wait_for(self.reached[name].wait(), GATE_TIMEOUT)

    def open(self, name: str) -> None:
        self.release[name].set()

    def open_all(self) -> None:
        for gate in self.release.values():
            gate.set()


class SqlShapes:
    """`game_play_saves` UPDATE 문장 모양만 모은다(바인드 값은 보지 않는다)."""

    def __init__(self, sessions) -> None:
        self.engine = sessions.kw["bind"].sync_engine
        self.updates: list[str] = []

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._record)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._record)

    def _record(self, conn, cursor, statement, parameters, context, executemany):
        flat = " ".join(statement.split())
        if flat.upper().startswith("UPDATE GAME_PLAY_SAVES"):
            self.updates.append(flat)


def _body(revision: int, value: str, account_id: str) -> dict:
    return {
        "revision": revision,
        "schema_version": 1,
        "stage": "naju",
        "state": {"sections": {"naju.jars": value}},
        "account_id": account_id,
    }


def _client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Origin": settings.cors_origins[0]},
        cookies={SESSION_COOKIE: token},
    )


async def _labeled_put(name: str, token: str, body: dict) -> httpx.Response:
    _label.set(name)
    async with _client(token) as http:
        return await http.put(URL, json=body)


def _start(name: str, token: str, body: dict) -> asyncio.Task:
    # 새 task 는 지금 컨텍스트를 복사한다 — 이름은 task 안에서 정한다
    return asyncio.create_task(_labeled_put(name, token, body))


async def _sessions_for(db, user, count: int = 2) -> list[str]:
    now = utc_now()
    tokens = []
    for _ in range(count):
        token = secrets.token_urlsafe(32)
        tokens.append(token)
        db.add(
            UserSession(
                id=str(uuid4()),
                app_user_id=user.id,
                token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
                created_at=now,
                expires_at=now + timedelta(days=14),
            )
        )
    return tokens


async def _seed(sessions):
    """회원 M(저장 revision 3 · 세션 쿠키 2개 · 슬롯 1 저장), 다른 회원 O(저장 revision 2)."""
    async with sessions() as db:
        seed = Seed(db)
        member = seed.user("저장경합", utc_now() - DAY)
        other = seed.user("다른회원", utc_now() - DAY)
        await seed.save()
        now = utc_now()
        tokens = await _sessions_for(db, member)
        for user, slot, revision, value in (
            (member, me_module.DEFAULT_SLOT, INITIAL_REVISION, "initial"),
            (member, me_module.DEFAULT_SLOT + 1, 7, "other-slot"),
            (other, me_module.DEFAULT_SLOT, 2, "other-member"),
        ):
            db.add(
                GamePlaySave(
                    id=str(uuid4()),
                    app_user_id=user.id,
                    slot=slot,
                    revision=revision,
                    schema_version=1,
                    stage="naju",
                    state_json={"sections": {"naju.jars": value}},
                    created_at=now - DAY,
                    updated_at=now - DAY,
                )
            )
        await db.commit()
    return member, other, tokens


async def _saves(sessions, user_id: str) -> dict[int, tuple[int, str]]:
    async with sessions() as db:
        rows = (
            await db.scalars(
                select(GamePlaySave).where(GamePlaySave.app_user_id == user_id)
            )
        ).all()
        return {
            row.slot: (row.revision, row.state_json["sections"]["naju.jars"])
            for row in rows
        }


async def _isolation(sessions) -> tuple[str, str]:
    async with sessions() as db:
        return tuple(
            (
                await db.execute(
                    text(
                        "SELECT @@transaction_isolation, @@global.transaction_isolation"
                    )
                )
            ).one()
        )


def _summary(name: str, response: httpx.Response) -> dict:
    body = response.json()
    if response.status_code == 200:
        return {"req": name, "status": 200, "revision": body["revision"]}
    detail = body.get("detail")
    return {"req": name, "status": response.status_code, "detail": detail}


async def _preserved(sessions, member, other) -> None:
    """다른 회원 · 같은 회원 다른 슬롯은 어떤 경우에도 그대로."""
    assert await _saves(sessions, other.id) == {
        me_module.DEFAULT_SLOT: (2, "other-member")
    }
    assert (await _saves(sessions, member.id))[me_module.DEFAULT_SLOT + 1] == (
        7,
        "other-slot",
    )


# ---------------------------------------------------------------- 시나리오


async def _case_a_sequential(sessions, gates: Gates, tokens, member):
    """Case A — A 가 revision 3 으로 저장을 끝낸 뒤 B 가 revision 3 으로 요청."""
    a = await _labeled_put(
        "A", tokens[0], _body(INITIAL_REVISION, "A-progress", member.id)
    )
    b = await _labeled_put(
        "B", tokens[1], _body(INITIAL_REVISION, "B-progress", member.id)
    )
    return a, b


async def _case_b_both_reach_then_commit(sessions, gates: Gates, tokens, member):
    """Case B — 두 요청이 모두 판정 지점에 닿은 뒤(둘 다 revision 3 을 들고), A 를 끝내고 B 를 재개."""
    task_a = _start("A", tokens[0], _body(INITIAL_REVISION, "A-progress", member.id))
    task_b = _start("B", tokens[1], _body(INITIAL_REVISION, "B-progress", member.id))
    try:
        await gates.wait_reached("A")
        await gates.wait_reached("B")
        gates.open("A")
        a = await asyncio.wait_for(task_a, GATE_TIMEOUT)
        gates.open("B")
        b = await asyncio.wait_for(task_b, GATE_TIMEOUT)
    finally:
        gates.open_all()
        await asyncio.gather(task_a, task_b, return_exceptions=True)
    return a, b


async def _case_c_auth_snapshot(sessions, gates: Gates, tokens, member):
    """Case C — B 가 인증(일반 SELECT)으로 스냅숏을 연 뒤 판정 지점에서 멈춤 → A 저장 · 커밋 → B 재개."""
    task_b = _start("B", tokens[1], _body(INITIAL_REVISION, "B-progress", member.id))
    task_a = None
    try:
        await gates.wait_reached("B")
        task_a = _start(
            "A", tokens[0], _body(INITIAL_REVISION, "A-progress", member.id)
        )
        a = await asyncio.wait_for(task_a, GATE_TIMEOUT)
        gates.open("B")
        b = await asyncio.wait_for(task_b, GATE_TIMEOUT)
    finally:
        gates.open_all()
        await asyncio.gather(
            *(t for t in (task_a, task_b) if t), return_exceptions=True
        )
    return a, b


def _run_case(monkeypatch, case, gate_names, observe, *, after=None, auth="cookie"):
    """case 를 실행해 결과(응답 · 최종 저장 · 격리 수준 · UPDATE 모양)를 observe 에 넘긴다. after 는 이어서 할 요청."""

    async def scenario(sessions):
        gates = Gates(*gate_names)
        gates.install(monkeypatch)
        member, other, tokens = await _seed(sessions)
        if auth == "override":
            async with sessions() as db:
                sign_in(await db.get(me_module.AppUser, member.id))
        with SqlShapes(sessions) as shapes:
            a, b = await case(sessions, gates, tokens, member)
        result = {
            "A": _summary("A", a),
            "B": _summary("B", b),
            "final": (await _saves(sessions, member.id))[me_module.DEFAULT_SLOT],
            "isolation": await _isolation(sessions),
            "update_has_revision_condition": [
                " WHERE " in s and "revision" in s.split(" WHERE ", 1)[1]
                for s in shapes.updates
            ],
            "update_shapes": shapes.updates,
        }
        print(f"\n[{case.__name__} auth={auth}] {result}")
        observe(result)
        if after is not None:
            await after(sessions, tokens, member, result)
        await _preserved(sessions, member, other)

    mysql_run(scenario)


def _one_success_one_conflict(result) -> str:
    """정상 계약: 성공 하나(revision 4) · 충돌 하나(save_conflict + 지금 revision 4) · 최종 = 성공한 쪽 저장. 이긴 쪽 이름."""
    statuses = sorted((result["A"]["status"], result["B"]["status"]))
    assert statuses == [200, 409], result
    winner = "A" if result["A"]["status"] == 200 else "B"
    loser = "B" if winner == "A" else "A"
    assert result[winner]["revision"] == INITIAL_REVISION + 1, result
    assert result[loser]["detail"] == {
        "code": "save_conflict",
        "revision": INITIAL_REVISION + 1,
    }, result
    assert result["final"] == (INITIAL_REVISION + 1, f"{winner}-progress"), result
    return winner


# ---------------------------------------------------------------- 시험


def test_case_a_sequential_requests_keep_the_existing_contract(monkeypatch):
    """Case A(대조) — 순차 요청은 A 200(4) · B 409 save_conflict(4) · A 저장 보존."""

    def observe(result):
        assert result["A"] == {"req": "A", "status": 200, "revision": 4}
        assert result["B"]["status"] == 409
        assert result["B"]["detail"] == {"code": "save_conflict", "revision": 4}
        assert result["final"] == (4, "A-progress")

    _run_case(monkeypatch, _case_a_sequential, (), observe)


def test_contract_case_b_concurrent_saves_one_wins_one_conflicts(monkeypatch):
    """Case B(회귀, 21-1) — 같은 revision 을 든 두 저장 중 하나만 성공하고 다른 하나는 409 여야 한다."""

    _run_case(
        monkeypatch,
        _case_b_both_reach_then_commit,
        ("A", "B"),
        _one_success_one_conflict,
    )


def test_case_b_loser_retries_with_the_returned_revision_and_later_saves_continue(
    monkeypatch,
):
    """Case B 이어서(21-1 의 `test_diagnose_case_b_*` 를 정상 계약 시험으로 바꿈) — 충돌 응답의 revision 이 정확해
    진 쪽이 그 번호로 한 번에 다시 저장할 수 있고(200 · 5), 그 뒤 옛 번호(4)를 든 이긴 쪽은 409(5),
    최신 번호(5)로는 정상 후속 저장(200 · 6)이 된다."""

    async def after(sessions, tokens, member, result):
        winner = "A" if result["A"]["status"] == 200 else "B"
        loser = "B" if winner == "A" else "A"
        token = {"A": tokens[0], "B": tokens[1]}
        retried = await _labeled_put(
            loser,
            token[loser],
            _body(result[loser]["detail"]["revision"], f"{loser}-retry", member.id),
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["revision"] == INITIAL_REVISION + 2
        stale = await _labeled_put(
            winner, token[winner], _body(INITIAL_REVISION + 1, "stale", member.id)
        )
        assert stale.status_code == 409
        assert stale.json()["detail"] == {
            "code": "save_conflict",
            "revision": INITIAL_REVISION + 2,
        }
        later = await _labeled_put(
            winner, token[winner], _body(INITIAL_REVISION + 2, "later", member.id)
        )
        assert later.status_code == 200 and later.json()["revision"] == 6
        saves = await _saves(sessions, member.id)
        assert saves[me_module.DEFAULT_SLOT] == (6, "later")

    _run_case(
        monkeypatch,
        _case_b_both_reach_then_commit,
        ("A", "B"),
        _one_success_one_conflict,
        after=after,
    )


def test_contract_case_c_save_after_a_committed_save_conflicts(monkeypatch):
    """Case C(회귀, 21-1) — A 가 이미 커밋한 뒤 revision 3 으로 온 B 는 409(지금 revision 4) · A 저장 보존이어야 한다.
    (21-1 의 `test_diagnose_case_c_auth_snapshot_hides_a_committed_save` 는 같은 시나리오의 관찰용이라 이 시험으로 합쳤다.)"""

    def observe(result):
        assert result["A"] == {"req": "A", "status": 200, "revision": 4}, result
        assert result["B"]["status"] == 409, result
        assert result["B"]["detail"] == {"code": "save_conflict", "revision": 4}, result
        assert result["final"] == (4, "A-progress"), result

    _run_case(monkeypatch, _case_c_auth_snapshot, ("B",), observe)


def test_case_c_without_auth_snapshot_conflicts_too(monkeypatch):
    """Case C 대조(21-1 의 `test_diagnose_case_c_without_auth_snapshot` 을 정상 계약 시험으로 바꿈) — 인증을 기존
    `sign_in` 대체로 바꿔 인증 단계 SELECT 가 없을 때도 같은 결과(B 409 · 4, A 보존)여야 한다."""

    def observe(result):
        assert result["A"] == {"req": "A", "status": 200, "revision": 4}, result
        assert result["B"]["detail"] == {"code": "save_conflict", "revision": 4}, result
        assert result["final"] == (4, "A-progress"), result

    _run_case(monkeypatch, _case_c_auth_snapshot, ("B",), observe, auth="override")


def test_case_d_first_save_race_keeps_the_unique_conflict_contract(monkeypatch):
    """Case D(대조) — 저장본이 없는 회원의 두 첫 저장(revision 0)이 둘 다 판정 지점에 닿은 뒤 차례로 진행 →
    UNIQUE 가 한쪽을 막고 409 save_conflict(이긴 쪽 번호 1). 기존 계약(account_me_v0.1 §2)."""

    async def scenario(sessions):
        gates = Gates("A", "B")
        gates.install(monkeypatch)
        async with sessions() as db:
            seed = Seed(db)
            fresh = seed.user("첫저장", utc_now() - DAY)
            await seed.save()
            tokens = await _sessions_for(db, fresh)
            await db.commit()
        task_a = _start("A", tokens[0], _body(0, "A-progress", fresh.id))
        task_b = _start("B", tokens[1], _body(0, "B-progress", fresh.id))
        try:
            await gates.wait_reached("A")
            await gates.wait_reached("B")
            gates.open("A")
            a = await asyncio.wait_for(task_a, GATE_TIMEOUT)
            gates.open("B")
            b = await asyncio.wait_for(task_b, GATE_TIMEOUT)
        finally:
            gates.open_all()
            await asyncio.gather(task_a, task_b, return_exceptions=True)
        result = {
            "A": _summary("A", a),
            "B": _summary("B", b),
            "final": await _saves(sessions, fresh.id),
        }
        print(f"\n[case_d_first_save_race] {result}")
        assert result["A"] == {"req": "A", "status": 200, "revision": 1}, result
        assert result["B"]["status"] == 409, result
        assert result["B"]["detail"] == {"code": "save_conflict", "revision": 1}, result
        assert result["final"] == {me_module.DEFAULT_SLOT: (1, "A-progress")}, result
        # 충돌 뒤 받은 번호(1)로 다시 저장하면 바로 된다
        retried = await _labeled_put("B", tokens[1], _body(1, "B-retry", fresh.id))
        assert retried.status_code == 200 and retried.json()["revision"] == 2
        assert await _saves(sessions, fresh.id) == {
            me_module.DEFAULT_SLOT: (2, "B-retry")
        }

    mysql_run(scenario)

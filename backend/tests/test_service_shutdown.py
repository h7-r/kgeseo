"""시험운영 종료 가드(STEP 23A) — MySQL 없이 보는 부분.

- 설정 · 판정: 기본값(운영 기본값을 시험 시계와 따로 확인), 종료 직전 · 정확히 · 직후, 강제 종료, 늦은 · 시간대 없는 · 형식 오류 종료 시각.
- 라우트 분류: 중첩 라우터(`_IncludedRouter.original_router`)까지 모든 라우트를 열거해 분류표와 정확히 맞춘다(빠지거나 늘면 실패).
  막는 라우트는 가드 의존성이 Origin 다음 · 그 밖의 모든 의존성보다 앞에 있다.
- 종료 뒤 막는 라우트는 인증 · 쿠키와 상관없이 같은 410 `service_ended` 이고 DB 세션을 열지 않는다.
- 소셜 셋은 Google · 네이버를 부르지 않는다. 막힌 요청은 IP 빈도 한도를 쓰지 않는다. 로비 입장권은 회원 확인 · 빈도 · 발급 전에 410.
- CORS: 허용 출처의 410 에도 CORS 헤더가 붙고, 사전 요청(OPTIONS)은 가드에 닿지 않는다.
로그인 행렬 · `/me` 관리자 · 실제 DB 행 변화 · 진행 중 요청 한계는 `test_service_shutdown_mysql.py`.
"""

from datetime import timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1 import auth as auth_api
from app.api.v1 import site as site_api
from app.core.config import KST, SERVICE_ENDS_AT_DEFAULT, Settings, settings
from app.db.session import get_db
from app.main import app
from app.services import naver_auth
from app.services.guest_session import GUEST_COOKIE
from app.services.lobby_ticket import get_issue_rate_limiter
from app.services.service_phase import (
    get_service_clock,
    is_service_ended,
    require_service_active,
    system_clock,
)
from app.services.user_session import SESSION_COOKIE, current_user
from tests.test_api_error_contract import assert_documented

pytestmark = [pytest.mark.real_service_clock, pytest.mark.real_play_auth]

ORIGIN = "http://localhost:5173"
FOREIGN = "https://evil.example.invalid"
ENDS = SERVICE_ENDS_AT_DEFAULT
BEFORE = ENDS - timedelta(microseconds=1)
AFTER = ENDS + timedelta(microseconds=1)
ENDED_BODY = {
    "detail": {"code": "service_ended", "message": "시험운영이 종료되었습니다."}
}
BASE = dict(
    _env_file=None,
    db_host="db.invalid",
    db_user="app",
    db_password="synthetic-only",
    db_name="app",
)


# ── 설정 · 판정 ──


def test_production_defaults_are_the_approved_end_without_force():
    config = Settings(**BASE)
    assert config.service_force_ended is False
    assert config.service_ends_at == ENDS
    assert config.service_ends_at.isoformat() == "2027-01-01T00:00:00+09:00"
    # 운영 시계는 실제 시각(UTC, 시간대 있음) — 시험 고정 시계(conftest)와 따로 확인한다
    assert get_service_clock() is system_clock
    now = system_clock()
    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "value",
    ["2027-01-01T00:00:01+09:00", "2027-01-01T00:00:00+08:00", "2027-06-01T00:00:00Z"],
    ids=["one-second-later", "later-other-offset", "months-later"],
)
def test_later_end_time_refuses_to_start(value, monkeypatch):
    with pytest.raises(ValidationError) as error:
        Settings(**BASE, service_ends_at=value)
    assert "SERVICE_ENDS_AT cannot be later" in str(error.value)
    # .env · 환경 변수로 들어와도 같다
    monkeypatch.setenv("SERVICE_ENDS_AT", value)
    with pytest.raises(ValidationError):
        Settings(**BASE)


@pytest.mark.parametrize(
    "value", ["2026-12-20T00:00:00", "next week", "", "2026-13-01T00:00:00+09:00"]
)
def test_end_time_without_offset_or_malformed_refuses_to_start(value):
    with pytest.raises(ValidationError):
        Settings(**BASE, service_ends_at=value)


@pytest.mark.parametrize(
    "value",
    ["2026-12-20T00:00:00+09:00", "2026-12-31T15:00:00Z", "2027-01-01T00:00:00+09:00"],
)
def test_earlier_or_equal_end_time_is_accepted(value):
    assert Settings(**BASE, service_ends_at=value).service_ends_at <= ENDS


def test_force_ended_value_must_be_a_boolean():
    with pytest.raises(ValidationError):
        Settings(**BASE, service_force_ended="sometimes")


@pytest.mark.parametrize(
    "now, force, ended",
    [
        (BEFORE, False, False),
        (ENDS, False, True),
        (AFTER, False, True),
        (ENDS.astimezone(timezone.utc), False, True),
        (BEFORE - timedelta(days=30), True, True),
        (AFTER + timedelta(days=30), False, True),
    ],
    ids=[
        "1us-before",
        "exactly",
        "1us-after",
        "exactly-in-utc",
        "forced-early",
        "cannot-reopen",
    ],
)
def test_phase_boundaries(now, force, ended):
    config = Settings(**BASE, service_force_ended=force)
    assert is_service_ended(now, config) is ended


def test_naive_clock_is_rejected():
    with pytest.raises(ValueError):
        is_service_ended(BEFORE.replace(tzinfo=None), Settings(**BASE))


# ── 시계 · 요청 도구 ──


@pytest.fixture
def clock():
    state = {"now": BEFORE}
    app.dependency_overrides[get_service_clock] = lambda: lambda: state["now"]
    try:
        yield state
    finally:
        app.dependency_overrides.pop(get_service_clock, None)


@pytest.fixture
def no_db():
    """막는 라우트가 DB 세션을 열면 기록한다(열리면 실패로 본다)."""
    opened: list[str] = []

    async def tracking_db():
        opened.append("opened")
        raise AssertionError("blocked route must not open a DB session")
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = tracking_db
    try:
        yield opened
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def http():
    with TestClient(app, raise_server_exceptions=True) as client:
        yield client


@pytest.fixture
def maintenance_off(monkeypatch):
    async def read(db):
        return SimpleNamespace(on=False, message="")

    monkeypatch.setattr(site_api, "read_maintenance", read)


# ── 라우트 분류 ──

ALLOWED = "allowed"  # 종료 뒤에도 그대로
ADMIN = "admin"  # 관리자 API — 기존 관리자 인증 · 인가 그대로(가드 없음)
BLOCKED = "blocked"  # 종료 뒤 410(가드 의존성)
LOGIN = "login"  # 핸들러 안: 비밀번호가 맞는 관리자만 기존 200
ME = "me"  # 핸들러 안: 관리자 세션만 기존 200

CLASSIFICATION = {
    ("GET", "/"): ALLOWED,
    ("GET", "/docs"): ALLOWED,
    ("HEAD", "/docs"): ALLOWED,
    ("GET", "/docs/oauth2-redirect"): ALLOWED,
    ("HEAD", "/docs/oauth2-redirect"): ALLOWED,
    ("GET", "/redoc"): ALLOWED,
    ("HEAD", "/redoc"): ALLOWED,
    ("GET", "/openapi.json"): ALLOWED,
    ("HEAD", "/openapi.json"): ALLOWED,
    ("GET", "/api/v1/health"): ALLOWED,
    ("GET", "/api/v1/health/ready"): ALLOWED,
    ("GET", "/api/v1/site/status"): ALLOWED,
    ("GET", "/api/v1/notices"): ALLOWED,
    ("GET", "/api/v1/notices/{notice_id}"): ALLOWED,
    ("POST", "/api/v1/me/logout"): ALLOWED,
    ("POST", "/api/v1/auth/login"): LOGIN,
    ("GET", "/api/v1/me"): ME,
    ("POST", "/api/v1/auth/google"): BLOCKED,
    ("POST", "/api/v1/auth/naver"): BLOCKED,
    ("POST", "/api/v1/auth/social-onboarding/complete"): BLOCKED,
    ("POST", "/api/v1/auth/register"): BLOCKED,
    ("POST", "/api/v1/auth/email-exists"): BLOCKED,
    ("POST", "/api/v1/auth/nickname-exists"): BLOCKED,
    ("POST", "/api/v1/auth/password-reset/request"): BLOCKED,
    ("POST", "/api/v1/auth/password-reset/verify"): BLOCKED,
    ("POST", "/api/v1/auth/password-reset/complete"): BLOCKED,
    ("POST", "/api/v1/me/password"): BLOCKED,
    ("POST", "/api/v1/me/withdrawal"): BLOCKED,
    ("GET", "/api/v1/me/inquiries"): BLOCKED,
    ("GET", "/api/v1/me/game-save"): BLOCKED,
    ("PUT", "/api/v1/me/game-save"): BLOCKED,
    ("DELETE", "/api/v1/me/game-save"): BLOCKED,
    ("GET", "/api/v1/me/character"): BLOCKED,
    ("PUT", "/api/v1/me/character"): BLOCKED,
    ("GET", "/api/v1/me/items"): BLOCKED,
    ("POST", "/api/v1/inquiries"): BLOCKED,
    ("POST", "/api/v1/lobby/ticket"): BLOCKED,
    ("POST", "/api/v1/beta-events"): BLOCKED,
    ("POST", "/api/v1/anonymous-sessions"): BLOCKED,
    ("POST", "/api/v1/play-sessions"): BLOCKED,
    ("GET", "/api/v1/play-sessions/{play_session_id}"): BLOCKED,
    ("GET", "/api/v1/play-sessions/{play_session_id}/clues"): BLOCKED,
    ("GET", "/api/v1/play-sessions/{play_session_id}/bundle"): BLOCKED,
    ("POST", "/api/v1/play-sessions/{play_session_id}/interactions"): BLOCKED,
    ("POST", "/api/v1/play-sessions/{play_session_id}/npc/turns"): BLOCKED,
    ("POST", "/api/v1/play-sessions/{play_session_id}/hints"): BLOCKED,
    (
        "POST",
        "/api/v1/play-sessions/{play_session_id}/puzzles/{puzzle_id}/hints",
    ): BLOCKED,
    ("GET", "/api/v1/cases/{case_id}/bundle"): BLOCKED,
    **{
        (method, f"/api/v1/admin{path}"): ADMIN
        for method, path in [
            ("GET", "/admins"),
            ("GET", "/audit-logs"),
            ("GET", "/beta-events"),
            ("GET", "/contents"),
            ("GET", "/contents/{case_id}"),
            ("GET", "/inquiries"),
            ("GET", "/inquiries/{inquiry_id}"),
            ("PATCH", "/inquiries/{inquiry_id}"),
            ("POST", "/inquiries/{inquiry_id}/replies"),
            ("GET", "/notices"),
            ("POST", "/notices"),
            ("GET", "/notices/{notice_id}"),
            ("PATCH", "/notices/{notice_id}"),
            ("DELETE", "/notices/{notice_id}"),
            ("GET", "/security/summary"),
            ("GET", "/settings"),
            ("PUT", "/settings/maintenance_mode"),
            ("GET", "/stats/active-sessions"),
            ("GET", "/stats/game"),
            ("GET", "/stats/members"),
            ("GET", "/stats/summary"),
            ("GET", "/stats/traffic"),
            ("GET", "/users"),
            ("GET", "/users/{user_id}"),
        ]
    },
}
ORIGIN_DEPENDENCIES = {"require_same_origin", "require_play_origin"}


def all_routes():
    """앱의 모든 라우트 — 포함 라우터는 감싼 객체(`_IncludedRouter`) 안의 원본 라우터까지 내려간다."""

    def walk(routes, prefix=""):
        for route in routes:
            original = getattr(route, "original_router", None)
            if original is not None:
                yield from walk(original.routes, prefix + route.include_context.prefix)
            elif isinstance(route, APIRoute):
                yield prefix + route.path, route
            elif hasattr(route, "methods"):
                yield prefix + route.path, route
            else:  # pragma: no cover - 새 종류의 라우트는 분류표가 잡도록
                yield prefix + getattr(route, "path", repr(route)), route

    return list(walk(app.routes))


def test_every_route_is_classified_and_nothing_else():
    found = {(method, path) for path, route in all_routes() for method in route.methods}
    assert len(found) == len(CLASSIFICATION)
    missing = sorted(found - set(CLASSIFICATION))
    stale = sorted(set(CLASSIFICATION) - found)
    assert not missing, f"unclassified routes: {missing}"
    assert not stale, f"classified routes that no longer exist: {stale}"
    assert sum(1 for cls in CLASSIFICATION.values() if cls == BLOCKED) == 31
    assert sum(1 for cls in CLASSIFICATION.values() if cls == ADMIN) == 24


def _dependency_names(route: APIRoute) -> list[str]:
    return [
        getattr(d.call, "__name__", repr(d.call)) for d in route.dependant.dependencies
    ]


@pytest.mark.parametrize(
    "path, route",
    [r for r in all_routes() if isinstance(r[1], APIRoute)],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_guard_position_matches_the_classification(path, route):
    for method in route.methods:
        cls = CLASSIFICATION[(method, path)]
        names = _dependency_names(route)
        if cls == BLOCKED:
            assert names.count(require_service_active.__name__) == 1, (
                method,
                path,
                names,
            )
            position = names.index(require_service_active.__name__)
            # Origin 만 앞에 올 수 있다 — 회원 확인 · 소유권 · IP 빈도 · DB 는 모두 뒤
            assert set(names[:position]) <= ORIGIN_DEPENDENCIES, (method, path, names)
        else:
            assert require_service_active.__name__ not in names, (method, path, names)
        if cls in (LOGIN, ME) or path == "/api/v1/site/status":
            # 핸들러 안에서 판정하는 곳은 같은 시계 의존성을 쓴다
            assert get_service_clock.__name__ in names, (method, path, names)


# ── 종료 뒤 막는 라우트 ──


def _request_for(method: str, path: str) -> tuple[str, str, dict | None]:
    url = (
        path.replace("{play_session_id}", str(uuid4()))
        .replace("{puzzle_id}", "PZ_A")
        .replace("{case_id}", "case_test")
    )
    body = {} if method in ("POST", "PUT", "PATCH") else None
    return method, url, body


BLOCKED_ROUTES = sorted(key for key, cls in CLASSIFICATION.items() if cls == BLOCKED)


@pytest.mark.parametrize("method, path", BLOCKED_ROUTES)
@pytest.mark.parametrize(
    "cookies",
    [
        {},
        {
            SESSION_COOKIE: "synthetic-member-token",
            GUEST_COOKIE: "synthetic-guest-token",
        },
    ],
    ids=["anonymous", "member-and-guest-cookies"],
)
def test_blocked_routes_answer_410_before_any_db_access(
    method, path, cookies, clock, no_db, http
):
    clock["now"] = AFTER
    method, url, body = _request_for(method, path)
    http.cookies.clear()
    for name, value in cookies.items():
        http.cookies.set(name, value)
    response = http.request(method, url, json=body, headers={"Origin": ORIGIN})
    assert response.status_code == 410, response.text
    assert response.json() == ENDED_BODY
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert no_db == []
    assert_documented(response, method, path)


@pytest.mark.parametrize("method, path", BLOCKED_ROUTES)
def test_blocked_routes_also_close_under_force_before_the_end_time(
    method, path, clock, no_db, http, monkeypatch
):
    clock["now"] = BEFORE
    monkeypatch.setattr(settings, "service_force_ended", True)
    method, url, body = _request_for(method, path)
    response = http.request(method, url, json=body, headers={"Origin": ORIGIN})
    assert response.status_code == 410
    assert response.json() == ENDED_BODY
    assert no_db == []


def test_play_session_create_keeps_two_distinct_410_bodies(clock, no_db, http):
    clock["now"] = AFTER
    ended = http.post(
        "/api/v1/play-sessions",
        json={"anonymous_session_id": str(uuid4()), "case_id": "case_test"},
        headers={"Origin": ORIGIN},
    )
    assert ended.status_code == 410
    assert ended.json()["detail"]["code"] == "service_ended"
    # 기존 익명 세션 만료 410 은 문장 detail 이다 — `detail.code` 가 없어 종료로 오인되지 않는다
    spec = app.openapi()["paths"]["/api/v1/play-sessions"]["post"]["responses"]["410"]
    assert "`Anonymous session has expired.`" in spec["description"]
    assert "`service_ended`" in spec["description"]


def test_social_routes_never_call_google_or_naver(clock, no_db, http, monkeypatch):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("provider must not be called after the end")

    monkeypatch.setattr(auth_api, "verify_google_credential", forbidden)
    monkeypatch.setattr(naver_auth.requests, "post", forbidden)
    monkeypatch.setattr(naver_auth.requests, "get", forbidden)
    clock["now"] = AFTER
    for path, body in [
        ("google", {"credential": "synthetic-credential"}),
        ("naver", {"code": "synthetic-code", "state": "synthetic-state"}),
        (
            "social-onboarding/complete",
            {"onboarding_token": "synthetic", "nickname": "가상회원", "consent": {}},
        ),
        ("google", {"credential": 42}),  # 잘못된 본문도 410(본문 검증보다 먼저)
    ]:
        response = http.post(
            f"/api/v1/auth/{path}", json=body, headers={"Origin": ORIGIN}
        )
        assert response.status_code == 410, (path, response.text)
        assert response.json() == ENDED_BODY
        assert "set-cookie" not in response.headers
    assert calls == []
    assert no_db == []


def test_blocked_requests_do_not_consume_ip_rate_limits(clock, http):
    clock["now"] = AFTER
    limit = settings.rate_limit_register
    for _ in range(limit + 5):
        assert (
            http.post(
                "/api/v1/auth/register", json={}, headers={"Origin": ORIGIN}
            ).status_code
            == 410
        )
    clock["now"] = BEFORE
    # 운영 중으로 돌아가면 한도는 그대로다 — 본문 검증 422(429 아님)
    assert (
        http.post(
            "/api/v1/auth/register", json={}, headers={"Origin": ORIGIN}
        ).status_code
        == 422
    )


def test_lobby_ticket_closes_before_member_check_rate_limit_and_issue(
    clock, no_db, http, monkeypatch
):
    from app.api.v1 import lobby as lobby_api

    touched = []

    def issue(*args, **kwargs):
        touched.append("issue_ticket")
        raise AssertionError("issue_ticket")

    def member():
        touched.append("current_user")
        raise AssertionError("current_user")

    def limiter():
        touched.append("rate_limiter")
        raise AssertionError("rate_limiter")

    monkeypatch.setattr(lobby_api, "issue_ticket", issue)
    app.dependency_overrides[current_user] = member
    app.dependency_overrides[get_issue_rate_limiter] = limiter
    try:
        clock["now"] = AFTER
        response = http.post("/api/v1/lobby/ticket", headers={"Origin": ORIGIN})
    finally:
        app.dependency_overrides.pop(current_user, None)
        app.dependency_overrides.pop(get_issue_rate_limiter, None)
    assert response.status_code == 410
    assert response.json() == ENDED_BODY
    assert "ticket" not in response.json()
    assert touched == []
    assert no_db == []


def test_member_session_me_is_410_but_missing_session_stays_401(clock, http):
    clock["now"] = AFTER
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(
        id="member-1", role="member"
    )
    try:
        member = http.get("/api/v1/me", headers={"Origin": ORIGIN})
    finally:
        app.dependency_overrides.pop(current_user, None)
    assert member.status_code == 410
    assert member.json() == ENDED_BODY
    assert_documented(member, "GET", "/api/v1/me")
    # 세션이 없으면(만료 · 폐기 포함) 기존 401 그대로 — 판정은 기존 세션 확인 뒤(B9, 승인 계약)
    missing = http.get("/api/v1/me", headers={"Origin": ORIGIN})
    assert missing.status_code == 401
    assert missing.json() == {"detail": "Login required."}


# ── 종료 뒤에도 열린 라우트 ──


def test_status_health_logout_and_admin_stay_reachable(clock, http, maintenance_off):
    clock["now"] = AFTER
    assert http.get("/").status_code == 200
    assert http.get("/api/v1/health").status_code == 200
    status = http.get("/api/v1/site/status")
    assert status.status_code == 200
    assert status.json()["service"] == {
        "phase": "ended",
        "ends_at": "2027-01-01T00:00:00+09:00",
    }
    assert set(status.json()) == {"maintenance", "social", "service"}
    logout = http.post("/api/v1/me/logout", headers={"Origin": ORIGIN})
    assert logout.status_code == 204
    # 관리자 API 는 가드 없음 — 쿠키가 없으면 기존 401(410 아님)
    admin = http.get("/api/v1/admin/users")
    assert admin.status_code == 401


@pytest.mark.parametrize(
    "now, force, phase",
    [
        (BEFORE, False, "active"),
        (ENDS, False, "ended"),
        (AFTER, False, "ended"),
        (BEFORE, True, "ended"),
    ],
    ids=["1us-before", "exactly", "1us-after", "forced"],
)
def test_site_status_phase_follows_the_clock(
    now, force, phase, clock, http, maintenance_off, monkeypatch
):
    monkeypatch.setattr(settings, "service_force_ended", force)
    clock["now"] = now
    body = http.get("/api/v1/site/status").json()
    assert body["service"]["phase"] == phase
    # 강제 종료여도 ends_at 은 설정값(+09:00 표기) 그대로
    assert body["service"]["ends_at"] == "2027-01-01T00:00:00+09:00"
    assert body["maintenance"] == {"on": False, "message": ""}


def test_earlier_configured_end_is_published_in_kst(
    clock, http, maintenance_off, monkeypatch
):
    monkeypatch.setattr(
        settings, "service_ends_at", ENDS.astimezone(timezone.utc) - timedelta(days=12)
    )
    clock["now"] = BEFORE
    body = http.get("/api/v1/site/status").json()
    assert body["service"] == {"phase": "ended", "ends_at": "2026-12-20T00:00:00+09:00"}
    assert KST.utcoffset(None) == timedelta(hours=9)


# ── CORS · 사전 요청 ──


def test_ended_410_carries_cors_headers_for_allowed_origins(clock, no_db, http):
    clock["now"] = AFTER
    response = http.post("/api/v1/inquiries", json={}, headers={"Origin": ORIGIN})
    assert response.status_code == 410
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"


def test_foreign_origin_keeps_the_origin_check_first(clock, no_db, http):
    clock["now"] = AFTER
    # Origin 검사가 있는 쓰기는 다른 출처면 기존 403(종료보다 먼저)
    write = http.post("/api/v1/auth/register", json={}, headers={"Origin": FOREIGN})
    assert write.status_code == 403
    # Origin 검사가 없는 조회는 410, CORS 허용 헤더 없음
    read = http.get(f"/api/v1/play-sessions/{uuid4()}", headers={"Origin": FOREIGN})
    assert read.status_code == 410
    assert "access-control-allow-origin" not in read.headers
    assert no_db == []


@pytest.mark.parametrize("origin, status", [(ORIGIN, 200), (FOREIGN, 400)])
def test_preflight_never_reaches_the_guard(origin, status, clock, no_db, http):
    clock["now"] = AFTER
    response = http.options(
        "/api/v1/auth/register",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == status
    assert response.status_code != 410
    if status == 200:
        assert response.headers["access-control-allow-origin"] == origin
    assert no_db == []


# ── S-R02 · S-R03(23A-3 검토) ──


def test_early_end_is_reversible_only_before_the_default_cutoff():
    """앞당긴 종료(이른 SERVICE_ENDS_AT 또는 강제 종료)는 설정을 되돌려 재시작하면 기본 종료 시각 전까지 다시 열린다.
    보장되는 것은 기본 종료 시각(2027-01-01 KST) 이후 재개 불가뿐이다 — 상태를 따로 저장하지 않는다."""
    between = ENDS - timedelta(days=5)
    early = Settings(**BASE, service_ends_at=ENDS - timedelta(days=12))
    forced = Settings(**BASE, service_force_ended=True)
    restored = Settings(**BASE)  # 키를 지우고 재시작한 것과 같다
    assert is_service_ended(between, early) is True
    assert is_service_ended(between, forced) is True
    assert is_service_ended(between, restored) is False  # 다시 열린다(기본 종료 전)
    assert (
        is_service_ended(ENDS, restored) is True
    )  # 기본 종료 시각부터는 어떤 설정으로도 닫혀 있다
    assert is_service_ended(AFTER, Settings(**BASE, service_force_ended=False)) is True


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/google"),
        ("POST", "/api/v1/inquiries"),
        ("PUT", "/api/v1/me/game-save"),
    ],
)
def test_malformed_json_is_rejected_by_body_parsing_before_the_guard(
    method, path, clock, no_db, http
):
    """FastAPI 는 본문 모델이 있는 라우트의 JSON 파싱을 의존성보다 먼저 한다 — 깨진 JSON 은 종료 뒤에도 기존 422(부수 효과 · DB 없음).
    JSON 은 맞고 칸이 틀린 본문 · 빈 본문은 가드가 먼저라 410."""
    clock["now"] = AFTER
    headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
    malformed = http.request(method, path, content=b"{bad json", headers=headers)
    assert malformed.status_code == 422
    assert "set-cookie" not in malformed.headers
    for body in (b'{"unexpected": 1}', b""):
        assert (
            http.request(method, path, content=body, headers=headers).json()
            == ENDED_BODY
        )
    assert no_db == []


def test_manually_parsed_body_route_answers_410_even_for_malformed_json(
    clock, no_db, http
):
    # 베타 기록은 본문을 직접 읽는다(본문 모델 없음) — 깨진 JSON 도 가드가 먼저
    clock["now"] = AFTER
    response = http.post(
        "/api/v1/beta-events",
        content=b"{bad json",
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert response.json() == ENDED_BODY
    assert no_db == []

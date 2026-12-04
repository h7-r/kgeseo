"""설정 · 점검 모드 · 관리자 목록 응답(관리자 API v0.3 3단계 P3-2)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MaintenanceMode(BaseModel):
    on: bool
    message: str
    updated_at: datetime | None
    # 마지막으로 바꾼 관리자 닉네임(계정이 사라졌으면 null)
    updated_by: str | None


class MaintenanceModeUpdate(BaseModel):
    on: bool
    message: str = Field(default="", max_length=200)


class AdminSettingsEditable(BaseModel):
    maintenance_mode: MaintenanceMode


class AdminSettingsResponse(BaseModel):
    editable: AdminSettingsEditable
    # 실행 중 서버의 실제 config · 상수 값(비밀값 없음). 바꾸려면 배포
    readonly: dict[str, int | bool]


class SiteMaintenance(BaseModel):
    on: bool
    message: str


class SiteSocial(BaseModel):
    """소셜 로그인이 서버에 설정돼 있는지만(11/18 해랑, 점검 H2). 키 · 비밀값 · 콜백 주소는 내지 않는다.
    false 면 단추를 눌러도 503 이 나니 웹사이트가 미리 「준비 중」으로 보일 수 있다."""

    google: bool
    naver: bool


class SiteService(BaseModel):
    """시험운영 단계(STEP 23A, FE 계약 B1 · B2). `phase` 는 active · ended 둘뿐 — 12/15 예고는 FE 가 날짜로 정한다.
    `ends_at` 은 설정한 종료 시각(+09:00 표기). 강제 종료 중에도 이 값은 그대로이고 `phase` 만 ended 다."""

    phase: Literal["active", "ended"]
    ends_at: datetime


class SiteStatus(BaseModel):
    maintenance: SiteMaintenance
    social: SiteSocial
    service: SiteService


class AdminAccount(BaseModel):
    user_id: str
    nickname: str
    # 목록은 가림(1단계 규칙)
    email: str
    created_at: datetime
    last_login_at: datetime | None
    last_session_started_at: datetime | None


class AdminAccountList(BaseModel):
    items: list[AdminAccount]

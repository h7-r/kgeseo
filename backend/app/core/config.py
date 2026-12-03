# .env에 있는 MySQL 설정을 Python에서 읽는 파일
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import AwareDatetime, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.core.deployment import validate_deployment

KST = timezone(timedelta(hours=9), "KST")
# 시험운영 종료 시각(PM A1 · END-D6, 12/01 승인). 설정으로 이보다 늦출 수 없다 — 앞당기기만 된다
SERVICE_ENDS_AT_DEFAULT = datetime(2027, 1, 1, 0, 0, tzinfo=KST)


class Settings(BaseSettings):
    app_env: Literal["development", "test", "production"] = "development"
    # cors_origins 는 아래(로그인 쿠키 설정 곁) 하나만 둔다 — production 에서는 validate_deployment 가 HTTPS 정확 origin 을 요구한다

    @model_validator(mode="after")
    def production_settings(self):
        return validate_deployment(self)

    db_host: str
    db_port: int = 3306
    db_user: str
    db_password: str
    db_name: str
    google_client_id: str = ""
    naver_client_id: str = ""
    naver_client_secret: str = ""
    naver_redirect_uri: str = ""

    # 로그인 쿠키. 실제 서비스(https)에서는 반드시 true 로 둔다.
    session_cookie_secure: bool = False
    # 쿠키를 함께 보내고 쓰기 요청을 할 수 있는 사이트 주소. .env 에는 JSON 배열로 적는다.
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://localhost:5174",
            "http://localhost:5175",
        ]
    )

    # IP 기준 요청 빈도 제한(베타 전 보안 PR B, `app/services/request_rate_limit.py`). IP 당 창(초) 안의 최대 요청 수.
    # 값이 없으면 기본값으로 켜진다. 0 · 음수 · 숫자가 아닌 값은 거부한다(제한을 끄는 설정은 없다). APP_ENV 와 무관.
    rate_limit_window_sec: int = Field(default=60, ge=1, le=3600)
    rate_limit_email_exists: int = Field(default=30, ge=1)
    rate_limit_nickname_exists: int = Field(default=30, ge=1)
    # 베타 30(11/11 미르). 베타 종료 뒤 10 으로 낮출 예정(환경 변수만 바꾼다).
    rate_limit_register: int = Field(default=30, ge=1)
    rate_limit_anonymous_session_create: int = Field(default=60, ge=1)
    # 이메일 로그인(POST /auth/login). 이메일 · IP 잠금(15분 5회 · 30회)과 별개로 요청 자체의 빈도를 센다(11/18).
    # 교실 하나가 같은 IP 로 로그인할 수 있어 가입보다 넉넉히 둔다.
    rate_limit_login: int = Field(default=60, ge=1)
    # 소셜 로그인 셋(POST /auth/google · /auth/naver · /auth/social-onboarding/complete). 값 하나를 셋이 같이 쓰되 API 마다 따로 센다(11/18)
    rate_limit_social_login: int = Field(default=30, ge=1)
    # 베타 분석 기록 받기(POST /api/v1/beta-events). 교실 하나가 같은 IP 로 나갈 수 있어 넉넉히 둔다(11/11 미르).
    rate_limit_beta_events: int = Field(default=1500, ge=1)
    # 1:1 문의 접수(POST /api/v1/inquiries) — IP 당 창(초) 안 최대 건수. 기본 10분 5건(세진 · 해랑 11/13)
    rate_limit_inquiry_create: int = Field(default=5, ge=1)
    rate_limit_inquiry_window_sec: int = Field(default=600, ge=1, le=86400)

    # 비밀번호 찾기(계약 password_reset_v0.1, 11/25). IP 당 창(초) 안 최대 요청 수 — 코드 메일 · 코드 확인 · 새 비밀번호 저장을 따로 센다
    rate_limit_password_reset_request: int = Field(default=10, ge=1)
    rate_limit_password_reset_verify: int = Field(default=30, ge=1)
    rate_limit_password_reset_complete: int = Field(default=30, ge=1)

    # 메일 발송(비밀번호 찾기 코드). disabled = 보내지 않음(비밀번호 찾기는 503 mail_unavailable) ·
    # console = 서버 로그에 적기(개발 전용, production 에서는 시작되지 않는다) · smtp = SMTP 서버로 보내기(AWS SES SMTP · Gmail 등)
    mail_backend: Literal["disabled", "console", "smtp"] = "disabled"
    # 보내는 사람. 예: 왜곡 <no-reply@k-escape.com>(이름은 미르 11/26) — 발송 서비스에서 인증한 주소 · 도메인이어야 한다
    mail_from: str = ""
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    # 587 은 STARTTLS, 465 는 처음부터 TLS(smtp_ssl=true). 둘 다 끄는 평문 발송은 production 에서 막는다
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    # 시험 발송 기간에 받을 수 있는 주소(쉼표로 구분). 비어 있으면 누구에게나 보낸다. 값이 있으면 목록 밖 이메일의 비밀번호 찾기는
    # 메일 꺼짐과 같은 503(「고객센터로 문의」) — 입력한 이메일만 보고 정하므로 가입 여부는 드러나지 않는다.
    # 처리방침상 AWS 메일 발송 위탁이 2026-12-04 시행이라 그 전에는 팀 계정만 넣어 시험하고, 시행일에 비우고 재시작한다(미르 11/27)
    mail_test_recipients: str = ""
    # 인증코드 해시에 섞는 서버 비밀값(HMAC-SHA256). 6자리 코드는 경우의 수가 백만이라 DB 를 읽으면 비밀값 없는 해시는 곧바로 풀린다(세진 11/27).
    # 운영에서 MAIL_BACKEND=smtp 면 32자 이상이어야 시작된다. 바꾸면 살아 있던 코드(15분)만 못 쓰게 된다
    password_reset_code_secret: SecretStr = SecretStr("")

    # 베타 분석 기록을 저장할지. false 면 받기만 하고 저장하지 않는다(`disabled: true` 응답 — 게임 화면은 그만 보낸다).
    beta_events_enabled: bool = True

    # 힌트 잔액(PM v0.4.8 · v0.4.9 §9). 숫자는 PM 확정 뒤 환경 변수로 바꾼다.
    # 회차(play_session) 시작 때 주는 잔액 N
    hint_initial_balance: int = Field(default=3, ge=0)
    # 회차당 재미 미니게임 수 · 특별 미니게임 수(잔액 부족 응답 값. 충전 API는 아직 없다)
    hint_fun_minigames_per_session: int = Field(default=2, ge=0)
    hint_special_minigames_per_session: int = Field(default=1, ge=0)

    # hint_ref 발급 키(운영 비밀). 비어 있으면 hint_ref를 발급하지 않는다(fail closed).
    # 형식: HINT_REF_KEYS="<key id>:<base64url 비밀>[,<key id>:<base64url 비밀>...]"
    hint_ref_current_key_id: str = ""
    hint_ref_keys: SecretStr = SecretStr("")

    # 게시 콘텐츠 원본 루트(<root>/<case_id>/v<version>/*.json). 비어 있으면 서버 시작 때 게시본을 복구하지 않는다.
    # 앱은 이 파일을 쓰지 않는다. 게시한 버전의 파일은 바꾸거나 지우지 않아야 한다(바뀌면 fingerprint 불일치로 비활성).
    published_content_root: str = ""

    # 공식 일반 대사 팩(`<pack_id>/v<pack_version>`, 예: general_default/v1). 비어 있으면 일반 팩을 공급하지 않는다.
    # 공급해도 `npc_approval_reviews`의 dialogue_pack G1~G3 승인이 그 팩 fingerprint에 있을 때만 대사를 쓴다.
    npc_general_pack: str = ""

    # 시험운영 종료(STEP 23A, 설계 docs/service_shutdown_design_v0.2.md §4). 매 요청 `종료 = 강제 or 지금 >= 종료 시각`.
    # 종료 시각은 오프셋 필수(없으면 시작 실패) · 기본값보다 늦은 값도 시작 실패(재개 금지, END-D6). 이른 값 = 앞당기기.
    # 강제 종료는 재시작해야 적용된다. **이 두 키는 이 기능을 배포한 뒤에만 .env 에 넣는다**(옛 코드는 모르는 키로 시작하지 못한다).
    service_ends_at: AwareDatetime = SERVICE_ENDS_AT_DEFAULT
    service_force_ended: bool = False

    @field_validator("service_ends_at")
    @classmethod
    def service_end_not_postponed(cls, value: datetime) -> datetime:
        if value > SERVICE_ENDS_AT_DEFAULT:
            raise ValueError(
                "SERVICE_ENDS_AT cannot be later than the approved end time"
            )
        return value

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="mysql+aiomysql",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


settings = Settings()

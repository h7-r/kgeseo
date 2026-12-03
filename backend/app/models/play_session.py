from datetime import datetime
from typing import Any

from sqlalchemy import CHAR, INTEGER, VARCHAR, ForeignKey, Index, event
from sqlalchemy.dialects.mysql import DATETIME, JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# "sha256:" + 16진 64자 = 71자. 형식은 아직 확정 전이라 여유를 둔다(값은 불투명 문자열).
CONTENT_FINGERPRINT_MAX_LENGTH = 128


class ContentPinColumnsError(ValueError):
    """content_version · content_fingerprint는 둘 다 NULL이거나 둘 다 유효한 값이어야 한다."""


def check_content_pin_columns(content_version: Any, content_fingerprint: Any) -> None:
    if content_version is None and content_fingerprint is None:
        return
    if content_version is None or content_fingerprint is None:
        raise ContentPinColumnsError(
            "content_version and content_fingerprint must be set together"
        )
    if (
        isinstance(content_version, bool)
        or not isinstance(content_version, int)
        or content_version < 1
    ):
        raise ContentPinColumnsError("content_version must be a positive integer")
    if (
        not isinstance(content_fingerprint, str)
        or not content_fingerprint.strip()
        or len(content_fingerprint) > CONTENT_FINGERPRINT_MAX_LENGTH
    ):
        raise ContentPinColumnsError("content_fingerprint must be a non-blank string")


class PlaySession(Base):
    """
    한 번의 실제 게임 플레이 진행 상태를 저장하는 테이블.

    AnonymousSession이 '누가 플레이하는가'를 구분한다면,
    PlaySession은 '그 사용자가 어떤 플레이를 진행하고 있는가'를 관리한다.
    """

    __tablename__ = "play_sessions"

    # 한 번의 플레이를 구분하는 UUID
    id: Mapped[str] = mapped_column(
        CHAR(36),
        primary_key=True,
        nullable=False,
    )

    # 이 플레이를 시작한 익명 사용자의 ID
    #
    # anonymous_sessions.id를 참조하는 Foreign Key다.
    anonymous_session_id: Mapped[str] = mapped_column(
        CHAR(36),
        ForeignKey("anonymous_sessions.id"),
        nullable=False,
    )

    # 어떤 사건(Case)을 플레이하고 있는지 구분한다.
    #
    # 아직 cases 테이블을 만들지 않았기 때문에
    # 현재는 문자열 ID만 저장하고 Foreign Key는 걸지 않는다.
    case_id: Mapped[str] = mapped_column(
        VARCHAR(64),
        nullable=False,
    )

    # 현재 게임 진행 상태를 JSON 형태로 저장한다.
    #
    # 예:
    # {
    #   "completed_puzzle_ids": [],
    #   "acquired_clue_ids": [],
    #   "hint_levels": {},
    #   "flags": {}
    # }
    state_json: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
    )

    # 플레이를 처음 시작한 시각
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6),
        nullable=False,
    )

    # 게임 상태가 마지막으로 변경된 시각
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6),
        nullable=False,
    )

    # 플레이를 완료한 시각
    #
    # 아직 플레이 중이라면 NULL이다.
    completed_at: Mapped[datetime | None] = mapped_column(
        DATETIME(fsp=6),
        nullable=True,
    )

    # 세션이 시작할 때 고정한 콘텐츠 버전(게임 진행 상태가 아니라 세션 메타데이터).
    #
    # 버전 체계 이전 세션 · 레거시 케이스는 둘 다 NULL이다. 둘은 함께 있거나 함께 없다
    # (아래 check_content_pin_columns를 저장 전에 검사한다. DB CHECK 제약은 MySQL 버전 확인 전이라 두지 않았다).
    content_version: Mapped[int | None] = mapped_column(
        INTEGER,
        nullable=True,
    )
    content_fingerprint: Mapped[str | None] = mapped_column(
        VARCHAR(CONTENT_FINGERPRINT_MAX_LENGTH),
        nullable=True,
    )

    # 힌트 잔액(PM v0.4.8 §4). 회차 시작 때 설정값 N을 넣고, 새 힌트 단계를 열 때 1씩 줄인다.
    # 바꾸는 곳은 Hint 서비스(`app.services.hint`)뿐이고, 세션 행 잠금 안에서 0 미만이 되지 않게 확인한다.
    # 기본값 0은 지급 경로를 거치지 않은 행이 무료 힌트를 받지 않게 하는 안전값이다(fail closed).
    hint_balance: Mapped[int] = mapped_column(
        INTEGER,
        nullable=False,
        default=0,
        server_default="0",
    )

    # 이 회차에서 새로 연 힌트 단계 수의 합(별 계산용, PM v0.4.9 §4). 재열람은 세지 않는다.
    help_used: Mapped[int] = mapped_column(
        INTEGER,
        nullable=False,
        default=0,
        server_default="0",
    )

    # 소유자(11/6 PM). 둘 중 정확히 하나만 값이 있다 — 로그인 사용자이거나, 게스트(그 게스트의 익명 세션).
    # 둘 다 NULL 인 행은 소유권 도입 전 레거시 행이라 누구도 접근할 수 없다(404).
    # anonymous_session_id(위)는 호환을 위해 남기지만 권한 증명이 아니다.
    owner_user_id: Mapped[str | None] = mapped_column(
        CHAR(36),
        ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    owner_anonymous_session_id: Mapped[str | None] = mapped_column(
        CHAR(36),
        ForeignKey("anonymous_sessions.id"),
        nullable=True,
    )

    # 마지막 플레이 시각(UTC naive, 게스트 정기 파기 「마지막 플레이 30일」 기준 · GUEST-D1, 12/02).
    # 처리가 확정된 플레이어 시작 쓰기만 갱신한다 — 회차 생성 · 상호작용(오답 · 상태 변화 없음 포함) · 힌트 요청 ·
    # NPC player_message. NPC auto · 재전송 · 조회 · 거절 요청은 바꾸지 않는다. 갱신은 그 쓰기와 같은 트랜잭션에서,
    # 이전 값보다 늦을 때만(`app.services.play_activity`). 기존 행은 NULL 로 두고 별도 백필 CLI 가 채운다.
    last_played_at: Mapped[datetime | None] = mapped_column(
        DATETIME(fsp=6),
        nullable=True,
    )

    # 특정 익명 사용자의 플레이 기록을 찾을 때 사용하기 위한 Index
    __table_args__ = (
        Index(
            "ix_play_sessions_anonymous_session_id",
            "anonymous_session_id",
        ),
        Index("ix_play_sessions_owner_user_id", "owner_user_id"),
        Index(
            "ix_play_sessions_owner_anonymous_session_id",
            "owner_anonymous_session_id",
        ),
        # 게스트 정기 파기 후보 선정(게스트 소유 · 마지막 플레이 기준)
        Index(
            "ix_play_sessions_owner_anon_last_played",
            "owner_anonymous_session_id",
            "last_played_at",
        ),
    )


@event.listens_for(PlaySession, "before_insert")
@event.listens_for(PlaySession, "before_update")
def _check_content_pin_before_flush(
    mapper: Any, connection: Any, target: PlaySession
) -> None:
    check_content_pin_columns(target.content_version, target.content_fingerprint)

"""회차 마지막 플레이 시각(play_sessions.last_played_at) + 게스트 파기 후보 색인(12/02 세진, 설계 `docs/guest_data_retention_design_v0.1.md` §5).

Revision ID: 4efc37c15f8c
Revises: b7e4c2a9d1f3

- last_played_at: DATETIME(6) · NULL 허용 · 기본값 없음(다른 시각 열과 같은 UTC naive). 끝 열 추가라 MySQL 8.0.29+ 기본
  알고리즘은 INSTANT 다. ALGORITHM 을 강제하지 않는다 — 표의 INSTANT 변경 횟수 상한에 닿았으면 MySQL 이 표 재구성으로
  넘어가게 둔다(운영 139행, 12/01 조회).
- 기존 행은 **NULL 그대로** 둔다. 추정 시각을 채우는 UPDATE 를 넣지 않는다 — 백필은 PM 이 실행하는 별도 CLI(STEP 20-2C-3B)다.
  정기 파기는 NULL 회차를 고르지 않으므로 백필 전 회차는 보호된다.
- 색인 ix_play_sessions_owner_anon_last_played(owner_anonymous_session_id, last_played_at): 게스트 파기 후보 선정용.
  `ALGORITHM=INPLACE, LOCK=NONE` 을 명시해 온라인으로 만들 수 없으면 표를 잠그는 대신 실패하게 한다. 시작 · 끝의 메타데이터
  잠금은 여전히 필요하다 — 긴 트랜잭션이 있으면 배포 마이그레이션이 기다린다(운영 8.4.11 동작은 격리 8.0.46 시험으로 보장되지 않음).
- 기존 단일 열 색인 ix_play_sessions_owner_anonymous_session_id 는 그대로 둔다(FK 가 쓰는 색인, 이번 범위 밖).
- downgrade 는 색인 · 열을 지운다. 열 값(활동 시각)은 잃는다 — 다시 올린 뒤 백필 CLI 로 복원한다.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op

revision = "4efc37c15f8c"
down_revision = "b7e4c2a9d1f3"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_play_sessions_owner_anon_last_played"


def upgrade() -> None:
    op.add_column(
        "play_sessions",
        sa.Column("last_played_at", DATETIME(fsp=6), nullable=True),
    )
    op.execute(
        f"ALTER TABLE play_sessions ADD INDEX {INDEX_NAME} "
        "(owner_anonymous_session_id, last_played_at), ALGORITHM=INPLACE, LOCK=NONE"
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="play_sessions")
    op.drop_column("play_sessions", "last_played_at")

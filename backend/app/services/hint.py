"""정식 Hint API 공통 서비스 (팀 검토 대기, 라우터 미등록).

힌트 단계(PlaySession `hint_levels`)를 바꾸는 곳은 이 서비스뿐이다. 다음은 PM 결정 전이라
서비스가 정하지 않고 호출하는 쪽이 넘긴다.

- 힌트 원문: `hint_source`. 공식 원문은 server.json `puzzles[].hints[]`(PM v0.4.2)이고,
  `server_hint_source()` · `server_hint_text()`가 그 원문을 읽는 HintSource를 만든다.
- 새 단계 해금의 접근 조건(Zone · 완료한 퍼즐 · 선행 단서): `access_policy`

힌트 원문은 이벤트에 저장하지 않는다. 응답할 때마다 `hint_source`에서 읽는다.

힌트 잔액(PM v0.4.8 §4 · §5, v0.4.9 §1 · §3 · §7). 처리 순서는 고정이다.
1. 세션 행 잠금(`FOR UPDATE`)
2. 세션이 고정한 콘텐츠 버전의 로더인지 확인하고, 새 단계면 접근 조건(`access_policy`)을 본 뒤
   요청 단계의 승인 원문을 **먼저** 읽는다.
   여기서 실패하면 차감하지 않고 오류를 낸다(「차감했는데 줄 게 없음」 방지).
3. 새 단계면 잔액 확인 → `hint_level` +1 · `hint_balance` −1 · `help_used` +1 · 이벤트를 한 commit에 저장한다.
   잔액이 0이면 `HintBalanceEmptyError`(상태 · 이벤트 변화 없음).
이미 연 단계(재열람)는 잔액 0이어도 무료다. 같은 `client_event_id` 재전송은 처음 결과를 그대로 준다.
게시 상태(긴급 차단)는 보지 않는다. 차단 중에도 Hint API는 승인 원문을 준다(v0.4.6 §3 · v0.4.9 §3).
"""

import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.schemas.hint import (
    MAX_HINT_LEVEL,
    HintText,
    HintUnlockProcessResult,
    HintUnlockRequest,
    HintUnlockResult,
    HintUnlockResultType,
    PuzzleHintState,
)
from app.schemas.interaction import HintLevelChangedStateChange
from app.schemas.play_session import PlaySessionState
from app.schemas.puzzle_runtime import PuzzleDefinition, PuzzleRuntimeDefinition
from app.services.hint_balance import (
    HintBalanceEmptyError,
    HintEconomyConfig,
    hint_economy_config,
    minigame_allowance,
)
from app.services.interaction import (
    IdempotencyConflictError,
    PuzzleNotFoundError,
    _find_interaction_event,
    _get_play_session_for_update,
    _is_same_request,
    _to_db_datetime,
)
from app.services.pinned_content import ensure_loaders_match_session
from app.services.play_activity import touch_locked_play_session
from app.services.play_session import PlaySessionNotFoundError
from app.services.puzzle_runtime import load_case_runtime
from app.services.user_session import ensure_member_for_write

RuntimeLoader = Callable[[str], PuzzleRuntimeDefinition]
# (case_id, puzzle_id, level) -> 원문. 정의가 없으면 None.
HintSource = Callable[[str, str, int], str | None]
# 새 단계를 해금하기 직전에 호출한다. 허용하지 않으면 HintAccessDeniedError를 던진다.
HintAccessPolicy = Callable[[dict[str, Any], PuzzleDefinition, int], None]

# interaction_events.interaction_type. Interaction API의 action과 겹치지 않는다.
HINT_INTERACTION_TYPE = "unlock_hint"


def server_hint_text(
    runtime: PuzzleRuntimeDefinition, puzzle_id: str, level: int
) -> str | None:
    """server.json의 정식 힌트 원문. 퍼즐 · 단계가 없으면 None.

    `PinnedContent.hint_source(resolver)`에 그대로 넘길 수 있는 모양이다.
    """

    for puzzle in runtime.puzzles:
        if puzzle.puzzle_id == puzzle_id:
            return puzzle.hint_text(level)
    return None


def server_hint_source(runtime_loader: RuntimeLoader = load_case_runtime) -> HintSource:
    """케이스의 server.json에서 원문을 읽는 HintSource."""

    def source(case_id: str, puzzle_id: str, level: int) -> str | None:
        return server_hint_text(runtime_loader(case_id), puzzle_id, level)

    return source


class HintServiceError(Exception):
    pass


class HintNotFoundError(HintServiceError):
    """요청한 단계의 힌트가 정의되어 있지 않다."""


class HintLevelSkippedError(HintServiceError):
    """이전 단계를 열지 않고 다음 단계를 요청했다."""


class HintAccessDeniedError(HintServiceError):
    """접근 조건(access_policy)이 새 단계 해금을 허용하지 않았다."""


class InvalidHintStateError(HintServiceError):
    """저장된 hint_levels 값이 0~MAX_HINT_LEVEL 정수가 아니다."""


async def unlock_hint(
    db: AsyncSession,
    play_session_id: str,
    puzzle_id: str,
    request: HintUnlockRequest,
    *,
    hint_source: HintSource,
    access_policy: HintAccessPolicy,
    runtime_loader: RuntimeLoader = load_case_runtime,
    economy: HintEconomyConfig | None = None,
    member_user_id: str | None = None,
) -> HintUnlockProcessResult:
    """`member_user_id`(회원 주체일 때만)가 있으면 세션 행 잠금 전에 탈퇴 여부를 확인한다 — 상호작용과 같은 순서(STEP 22)."""
    payload_json = {"target_level": request.target_level}
    try:
        if member_user_id is not None:
            await ensure_member_for_write(db, member_user_id)
        play_session = await _get_play_session_for_update(db, play_session_id)
        if play_session is None:
            raise PlaySessionNotFoundError()
        # 고정 세션은 그 버전의 로더 · 원문만 쓴다(최신 버전으로 바꾸지 않는다). 레거시 세션은 고정 로더를 거부한다.
        ensure_loaders_match_session(play_session, runtime_loader, hint_source)

        existing_event = await _find_interaction_event(
            db, play_session_id, request.client_event_id
        )
        if existing_event is not None:
            result = _replay_existing_event(
                existing_event, puzzle_id=puzzle_id, payload_json=payload_json
            )
            # rollback은 ORM 객체를 만료시키므로 필요한 값은 그 전에 읽어 둔다.
            event_id = existing_event.id
            case_id = play_session.case_id
            await db.rollback()
            return _with_text(
                event_id,
                result,
                request.target_level,
                _require_hint_text(
                    hint_source, case_id, puzzle_id, request.target_level
                ),
            )

        runtime = runtime_loader(play_session.case_id)
        puzzle = _find_puzzle(runtime, puzzle_id)
        current_state = deepcopy(play_session.state_json)
        current_level = _current_hint_level(current_state, puzzle_id)
        unlocked = request.target_level > current_level
        if unlocked:
            # 접근 조건(미발견 퍼즐 등)을 원문 조회 · 단계 판정보다 먼저 본다. 거부 응답으로 그 퍼즐의 힌트 유무 ·
            # 단계가 드러나지 않게 한다. 이미 연 단계(재열람)는 조건 없이 준다.
            access_policy(current_state, puzzle, request.target_level)
        text = _require_hint_text(
            hint_source, play_session.case_id, puzzle_id, request.target_level
        )

        result_type: HintUnlockResultType
        if not unlocked:
            # 이미 연 단계는 다시 해금하지 않는다. 사용 횟수에 넣지 않도록 변화도 없다.
            result_type = "already_unlocked"
            result_state = current_state
            state_changes: list[HintLevelChangedStateChange] = []
        else:
            if request.target_level != current_level + 1:
                raise HintLevelSkippedError(puzzle_id)
            if play_session.hint_balance <= 0:
                raise HintBalanceEmptyError(
                    minigame_allowance(economy or hint_economy_config())
                )
            result_type = "hint_unlocked"
            result_state = deepcopy(current_state)
            result_state.setdefault("hint_levels", {})[puzzle_id] = request.target_level
            state_changes = [
                HintLevelChangedStateChange(
                    type="hint_level_changed",
                    puzzle_id=puzzle_id,
                    hint_level=request.target_level,
                ),
            ]

        result = HintUnlockResult(
            result_type=result_type,
            puzzle_id=puzzle_id,
            hint_level=_current_hint_level(result_state, puzzle_id),
            state=PlaySessionState.model_validate(result_state),
            state_changes=state_changes,
            hint_balance=play_session.hint_balance - (1 if unlocked else 0),
            help_used=play_session.help_used + (1 if unlocked else 0),
        )
        now_db = datetime.now(timezone.utc).replace(tzinfo=None)
        interaction_id = str(uuid4())

        if unlocked:
            # 단계 · 잔액 · 도움 수 · 이벤트를 한 commit에 저장한다(세션 행 잠금 안).
            play_session.state_json = result_state
            play_session.hint_balance = result.hint_balance
            play_session.help_used = result.help_used
            play_session.updated_at = now_db
        # 힌트 요청(새 해금 · 이미 연 단계 다시 보기 모두 이벤트가 남는 확정 요청)은 플레이어 활동이다(GUEST-D1)
        touch_locked_play_session(play_session, now_db)

        db.add(
            InteractionEvent(
                id=interaction_id,
                play_session_id=play_session_id,
                client_event_id=request.client_event_id,
                client_timestamp=_to_db_datetime(request.client_timestamp),
                interaction_type=HINT_INTERACTION_TYPE,
                target_id=puzzle_id,
                payload_json=payload_json,
                result_type=result_type,
                response_json=result.model_dump(mode="json"),
                created_at=now_db,
            )
        )

        try:
            await db.commit()
        except IntegrityError as error:
            await db.rollback()
            existing_event = await _find_interaction_event(
                db, play_session_id, request.client_event_id
            )
            if existing_event is None:
                raise error
            result = _replay_existing_event(
                existing_event, puzzle_id=puzzle_id, payload_json=payload_json
            )
            event_id = existing_event.id
            await db.rollback()
            return _with_text(event_id, result, request.target_level, text)
    except asyncio.CancelledError:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return _with_text(interaction_id, result, request.target_level, text)


async def get_puzzle_hint_state(
    db: AsyncSession,
    play_session_id: str,
    puzzle_id: str,
    *,
    hint_source: HintSource,
    runtime_loader: RuntimeLoader = load_case_runtime,
) -> PuzzleHintState:
    """현재 단계와 해금한 단계의 원문을 돌려준다. 상태 · 이벤트를 바꾸지 않는다."""

    play_session = await db.get(PlaySession, play_session_id)
    if play_session is None:
        raise PlaySessionNotFoundError()
    ensure_loaders_match_session(play_session, runtime_loader, hint_source)

    _find_puzzle(runtime_loader(play_session.case_id), puzzle_id)
    current_level = _current_hint_level(play_session.state_json, puzzle_id)
    return PuzzleHintState(
        puzzle_id=puzzle_id,
        hint_level=current_level,
        unlocked=[
            HintText(
                level=level,
                text=_require_hint_text(
                    hint_source, play_session.case_id, puzzle_id, level
                ),
            )
            for level in range(1, current_level + 1)
        ],
    )


def _find_puzzle(runtime: PuzzleRuntimeDefinition, puzzle_id: str) -> PuzzleDefinition:
    puzzle = next(
        (puzzle for puzzle in runtime.puzzles if puzzle.puzzle_id == puzzle_id),
        None,
    )
    if puzzle is None:
        raise PuzzleNotFoundError(puzzle_id)
    return puzzle


def _current_hint_level(state: dict[str, Any], puzzle_id: str) -> int:
    level = state.get("hint_levels", {}).get(puzzle_id, 0)
    if isinstance(level, bool) or not isinstance(level, int):
        raise InvalidHintStateError(puzzle_id)
    if not 0 <= level <= MAX_HINT_LEVEL:
        raise InvalidHintStateError(puzzle_id)
    return level


def _require_hint_text(
    hint_source: HintSource,
    case_id: str,
    puzzle_id: str,
    level: int,
) -> str:
    text = hint_source(case_id, puzzle_id, level)
    if text is None or not text.strip():
        # 오류에는 퍼즐 ID와 단계만 싣는다.
        raise HintNotFoundError(f"{puzzle_id}:{level}")
    return text


def _replay_existing_event(
    event: InteractionEvent,
    *,
    puzzle_id: str,
    payload_json: dict[str, Any],
) -> HintUnlockResult:
    if not _is_same_request(
        event,
        interaction_type=HINT_INTERACTION_TYPE,
        target_id=puzzle_id,
        payload_json=payload_json,
    ):
        raise IdempotencyConflictError()
    return HintUnlockResult.model_validate(event.response_json)


def _with_text(
    interaction_id: str,
    result: HintUnlockResult,
    level: int,
    text: str,
) -> HintUnlockProcessResult:
    return HintUnlockProcessResult(
        interaction_id=interaction_id,
        result=result,
        hint=HintText(level=level, text=text),
    )

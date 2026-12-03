import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.interaction_event import InteractionEvent
from app.models.play_session import PlaySession
from app.schemas.case_content import CaseClientContent
from app.schemas.interaction import (
    CaseCompletedStateChange,
    ClueAcquiredStateChange,
    CombineCluesInteraction,
    CompletePuzzleInteraction,
    CurrentZoneChangedStateChange,
    FlagUpdatedStateChange,
    InspectInteraction,
    InteractionProcessResult,
    InteractionRequest,
    InteractionResult,
    InteractionResultType,
    InteractionStateChange,
    ItemAcquiredStateChange,
    ItemConsumedStateChange,
    NavigateInteraction,
    ObjectHiddenStateChange,
    ObjectRevealedStateChange,
    ObjectUnlockedStateChange,
    PuzzleCompletedStateChange,
    SelectChoiceInteraction,
    SubmitAnswerInteraction,
)
from app.schemas.play_session import PlaySessionState
from app.schemas.puzzle_runtime import (
    CaseCompletionDefinition,
    PuzzleRuntimeDefinition,
    RuntimeEffect,
)
from app.services.case_content import load_case_client_content
from app.services.case_content_validation import validate_case_content_links
from app.services.object_resolver import (
    ZoneNotFoundError,
    find_zone,
    resolve_object_interaction,
)
from app.services.object_state import resolve_effective_object_state
from app.services.pinned_content import ensure_loaders_match_session
from app.services.play_activity import touch_locked_play_session
from app.services.play_session import PlaySessionNotFoundError
from app.services.puzzle_runtime import load_case_runtime, normalize_answer
from app.services.scene_progress import clear_scenes
from app.services.user_session import ensure_member_for_write

RuntimeLoader = Callable[[str], PuzzleRuntimeDefinition]
ClientContentLoader = Callable[[str], CaseClientContent]

# PM 11/8: 나주 v1은 navigate 계약 없이 진행한다 — 요청의 zone_id를 현재 위치로 인정한다(정식 navigate는 v2).
# 버전 고정 세션의 (case_id, content_version)이 정확히 이 목록에 있을 때만 적용한다. 다른 케이스 · 버전 ·
# 버전 없는(레거시) 세션은 기존 현재 구역 검사를 그대로 쓴다. 요청 Zone은 콘텐츠에 있어야 하고(404),
# Object는 그 Zone 안에서만 찾으므로(object_resolver) 다른 Zone의 Object로 판정을 우회할 수 없다.
REQUEST_ZONE_AS_CURRENT = frozenset({("naju-angam-01", 1)})


def accepts_request_zone(play_session: PlaySession) -> bool:
    return (play_session.case_id, play_session.content_version) in (
        REQUEST_ZONE_AS_CURRENT
    )


class InteractionServiceError(Exception):
    pass


class PuzzleNotFoundError(InteractionServiceError):
    pass


class PuzzleSolveModeMismatchError(InteractionServiceError):
    pass


class ClueNotAcquiredError(InteractionServiceError):
    pass


class IdempotencyConflictError(InteractionServiceError):
    pass


class InspectionNotFoundError(InteractionServiceError):
    pass


class ObjectNotVisibleError(InteractionServiceError):
    pass


class ObjectNotEnabledError(InteractionServiceError):
    pass


class ZoneNotCurrentError(InteractionServiceError):
    pass


class CurrentZoneUnknownError(InteractionServiceError):
    pass


class NavigationUnavailableError(InteractionServiceError):
    pass


class RequiredCluesMissingError(InteractionServiceError):
    """선행 단서가 부족하다. 외부에는 부족한 개수만 알리고 단서 ID는 알리지 않는다."""

    def __init__(self, missing_clue_count: int) -> None:
        self.missing_clue_count = missing_clue_count
        super().__init__(missing_clue_count)


class RequiredPuzzlesMissingError(InteractionServiceError):
    """선행 퍼즐을 다 풀지 않았다. 외부에는 부족한 개수만 알리고 퍼즐 ID는 알리지 않는다."""

    def __init__(self, missing_puzzle_count: int) -> None:
        self.missing_puzzle_count = missing_puzzle_count
        super().__init__(missing_puzzle_count)


class RequiredItemsNotHeldError(InteractionServiceError):
    """소비할 아이템을 보유하지 않았다(미획득 또는 이미 소비). 외부에는 부족한 개수만 알린다."""

    def __init__(self, missing_item_count: int) -> None:
        self.missing_item_count = missing_item_count
        super().__init__(missing_item_count)


async def process_interaction(
    db: AsyncSession,
    play_session_id: str,
    interaction: InteractionRequest,
    *,
    runtime_loader: RuntimeLoader = load_case_runtime,
    client_content_loader: ClientContentLoader = load_case_client_content,
    member_user_id: str | None = None,
) -> InteractionProcessResult:
    """`member_user_id`(회원 주체일 때만)가 있으면 세션 행 잠금보다 먼저 회원 행을 공유 잠금하고 탈퇴 여부를 확인한다.

    잠금 순서 「회원(공유) → 세션(배타) → 이벤트」 — 탈퇴(회원 배타 → 회차 → 이벤트 범위)와 같은 방향으로 맞췄다(시험한 조합은
    설계 문서 `docs/withdrawal_game_race_design_v0.1.md` §5 · 한계는 §6).
    탈퇴가 먼저 회원 행을 쥐었으면 기다렸다가 탈퇴를 보고 `WithdrawnAccountError`(아무것도 쓰지 않음), 이 요청이 먼저면
    탈퇴가 이 commit 을 기다렸다가 방금 쓴 입력까지 지운다(STEP 22). 재전송 응답도 이 확인 뒤에 돌려준다.
    """
    target_id, payload_json = _request_values(interaction)
    try:
        if member_user_id is not None:
            await ensure_member_for_write(db, member_user_id)
        play_session = await _get_play_session_for_update(db, play_session_id)
        if play_session is None:
            raise PlaySessionNotFoundError()

        # 버전 고정 세션은 그 버전 묶음의 로더로만 처리한다(기본 로더로 바꾸지 않는다).
        # 재전송도 같은 규칙이다. 이 검사는 콘텐츠를 읽지 않으므로 재전송은 여전히 판정 없이 응답만 돌려준다.
        ensure_loaders_match_session(
            play_session, runtime_loader, client_content_loader
        )

        existing_event = await _find_interaction_event(
            db, play_session_id, interaction.client_event_id
        )

        if existing_event is not None:
            result = _replay_existing_event(
                existing_event,
                interaction_type=interaction.interaction_type,
                target_id=target_id,
                payload_json=payload_json,
            )
            await db.rollback()
            return result

        runtime = runtime_loader(play_session.case_id)
        current_state = deepcopy(play_session.state_json)
        loaded_client_content: list[CaseClientContent] = []

        # Object 상태가 필요할 때만 Client Content를 읽고 교차 검증한다.
        def load_client_content() -> CaseClientContent:
            if not loaded_client_content:
                client_content = client_content_loader(play_session.case_id)
                validate_case_content_links(client_content, runtime)
                loaded_client_content.append(client_content)
            return loaded_client_content[0]

        accept_request_zone = accepts_request_zone(play_session)

        def current_zone_state(zone_id: str) -> dict[str, Any]:
            return _ensure_current_zone(
                current_state,
                zone_id,
                load_client_content,
                accept_request_zone=accept_request_zone,
            )

        message = None
        if isinstance(interaction, CompletePuzzleInteraction):
            result_type, result_state, state_changes, attempt_count = _process_complete(
                interaction,
                current_zone_state(interaction.zone_id),
                runtime,
                load_client_content,
            )
        elif isinstance(interaction, SubmitAnswerInteraction):
            (
                result_type,
                result_state,
                state_changes,
                attempt_count,
            ) = _process_submit_answer(
                interaction,
                current_zone_state(interaction.zone_id),
                runtime,
                load_client_content,
            )
        elif isinstance(interaction, InspectInteraction):
            result_type, result_state, state_changes, message = _process_inspect(
                interaction,
                current_zone_state(interaction.zone_id),
                runtime,
                load_client_content,
            )
            attempt_count = None
        elif isinstance(interaction, NavigateInteraction):
            result_type, result_state, state_changes = _process_navigate(
                interaction,
                current_zone_state(interaction.zone_id),
                load_client_content,
            )
            attempt_count = None
        elif isinstance(interaction, SelectChoiceInteraction):
            (
                result_type,
                result_state,
                state_changes,
                attempt_count,
            ) = _process_select_choice(
                interaction,
                current_zone_state(interaction.zone_id),
                runtime,
                load_client_content,
            )
        else:
            result_type, result_state, state_changes = _process_combine_clues(
                interaction,
                current_state,
                runtime,
                load_client_content,
            )
            attempt_count = None

        # 요청 Zone을 현재 위치로 인정했으면 그 이동을 알린다(navigate는 자기 이동을 이미 알린다).
        moved_to = result_state.get("current_zone_id")
        if (
            accept_request_zone
            and not isinstance(interaction, NavigateInteraction)
            and moved_to != current_state.get("current_zone_id")
        ):
            state_changes = [
                CurrentZoneChangedStateChange(
                    type="current_zone_changed", zone_id=moved_to
                ),
                *state_changes,
            ]

        # 같은 세션 행 잠금 안에서 판정하므로 장면 · Case 완료 기록은 한 번만 일어난다.
        # 장면은 이번 상호작용을 반영한 최신 상태로 판정하고, 같은 state_json에 함께 저장한다.
        result_state, scene_changes = clear_scenes(runtime.scenes, result_state)
        state_changes = [*state_changes, *scene_changes]
        is_case_completed_now = (
            play_session.completed_at is None
            and _meets_case_completion(runtime.case_completion, result_state)
        )
        if is_case_completed_now:
            state_changes = [
                *state_changes,
                CaseCompletedStateChange(type="case_completed"),
            ]

        response = InteractionResult(
            result_type=result_type,
            state=PlaySessionState.model_validate(result_state),
            state_changes=state_changes,
            message=message,
            attempt_count=attempt_count,
            ui_actions=[],
        )
        now_db = datetime.now(timezone.utc).replace(tzinfo=None)
        interaction_id = str(uuid4())

        if result_state != current_state:
            play_session.state_json = result_state
            play_session.updated_at = now_db
        if is_case_completed_now:
            play_session.completed_at = now_db
            play_session.updated_at = now_db
        # 확정되는 상호작용은 상태가 바뀌지 않아도(오답 · 이미 조사함 등) 플레이어 활동이다 — 이벤트와 같은 시각 · 같은 commit
        touch_locked_play_session(play_session, now_db)

        interaction_event = InteractionEvent(
            id=interaction_id,
            play_session_id=play_session_id,
            client_event_id=interaction.client_event_id,
            client_timestamp=_to_db_datetime(interaction.client_timestamp),
            interaction_type=interaction.interaction_type,
            target_id=target_id,
            payload_json=payload_json,
            result_type=result_type,
            response_json=response.model_dump(mode="json"),
            created_at=now_db,
        )
        db.add(interaction_event)

        try:
            await db.commit()
        except IntegrityError as error:
            await db.rollback()
            existing_event = await _find_interaction_event(
                db, play_session_id, interaction.client_event_id
            )
            if existing_event is None:
                raise error
            result = _replay_existing_event(
                existing_event,
                interaction_type=interaction.interaction_type,
                target_id=target_id,
                payload_json=payload_json,
            )
            await db.rollback()
            return result
    except asyncio.CancelledError:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise

    return InteractionProcessResult(
        interaction_id=interaction_id,
        result=response,
    )


async def _get_play_session_for_update(
    db: AsyncSession,
    play_session_id: str,
) -> PlaySession | None:
    return await db.get(
        PlaySession,
        play_session_id,
        with_for_update=True,
        populate_existing=True,
    )


def apply_runtime_effect(
    state: dict[str, Any],
    effect: RuntimeEffect,
    *,
    complete_puzzle_ids: list[str] | None = None,
    consume_item_ids: list[str] | None = None,
    client_content: CaseClientContent | None = None,
) -> tuple[dict[str, Any], list[InteractionStateChange]]:
    updated_state = deepcopy(state)
    state_changes: list[InteractionStateChange] = []

    puzzle_ids = [*(complete_puzzle_ids or []), *effect.complete_puzzle_ids]
    for puzzle_id in puzzle_ids:
        if puzzle_id not in updated_state["completed_puzzle_ids"]:
            updated_state["completed_puzzle_ids"].append(puzzle_id)
            state_changes.append(
                PuzzleCompletedStateChange(
                    type="puzzle_completed",
                    puzzle_id=puzzle_id,
                ),
            )

    # 보유 여부는 호출 전에 확인한다(_ensure_items_held). 여기서는 소비 기록만 남긴다.
    for item_id in consume_item_ids or []:
        consumed = updated_state.setdefault("consumed_item_ids", [])
        if item_id not in consumed:
            consumed.append(item_id)
            state_changes.append(
                ItemConsumedStateChange(type="item_consumed", item_id=item_id),
            )

    for clue_id in effect.grant_clue_ids:
        if clue_id not in updated_state["acquired_clue_ids"]:
            updated_state["acquired_clue_ids"].append(clue_id)
            state_changes.append(
                ClueAcquiredStateChange(
                    type="clue_acquired",
                    clue_id=clue_id,
                ),
            )

    # 한 번 획득한 아이템은 소비한 뒤에도 다시 지급하지 않는다(재획득 없음).
    for item_id in effect.grant_item_ids:
        acquired = updated_state.setdefault("acquired_item_ids", [])
        if item_id not in acquired:
            acquired.append(item_id)
            state_changes.append(
                ItemAcquiredStateChange(type="item_acquired", item_id=item_id),
            )

    for flag_id, value in effect.set_flags.items():
        if updated_state["flags"].get(flag_id) != value:
            updated_state["flags"][flag_id] = value
            state_changes.append(
                FlagUpdatedStateChange(
                    type="flag_updated",
                    flag=flag_id,
                    value=value,
                ),
            )

    if effect.set_object_states:
        if client_content is None:
            raise ValueError("client_content is required for set_object_states")
        state_changes.extend(
            _apply_object_state_effects(updated_state, effect, client_content)
        )

    return updated_state, state_changes


def _apply_object_state_effects(
    state: dict[str, Any],
    effect: RuntimeEffect,
    client_content: CaseClientContent,
) -> list[InteractionStateChange]:
    """콘텐츠 초기값과 세션 변경값을 합친 최종 상태와 다를 때만 기록하고 알린다."""

    state_changes: list[InteractionStateChange] = []
    for object_effect in effect.set_object_states:
        zone_id = object_effect.zone_id
        object_id = object_effect.object_id
        current = resolve_effective_object_state(
            client_content,
            state.get("object_states", {}),
            zone_id,
            object_id,
        )

        def record(field: str, value: bool) -> None:
            overrides = (
                state.setdefault("object_states", {})
                .setdefault(zone_id, {})
                .setdefault(object_id, {})
            )
            overrides[field] = value

        if (
            object_effect.visible is not None
            and object_effect.visible != current.visible
        ):
            record("visible", object_effect.visible)
            if object_effect.visible:
                state_changes.append(
                    ObjectRevealedStateChange(
                        type="object_revealed",
                        zone_id=zone_id,
                        object_id=object_id,
                    ),
                )
            else:
                state_changes.append(
                    ObjectHiddenStateChange(
                        type="object_hidden",
                        zone_id=zone_id,
                        object_id=object_id,
                    ),
                )

        if (
            object_effect.enabled is not None
            and object_effect.enabled != current.enabled
        ):
            # enabled=false는 RuntimeEffect 스키마에서 거부되므로 여기서는 잠금 해제만 온다.
            if not object_effect.enabled:
                raise ValueError("set_object_states enabled=false is not supported")
            record("enabled", True)
            state_changes.append(
                ObjectUnlockedStateChange(
                    type="object_unlocked",
                    zone_id=zone_id,
                    object_id=object_id,
                ),
            )

    return state_changes


GradeResult = tuple[
    InteractionResultType,
    dict[str, Any],
    list[InteractionStateChange],
    int | None,
]


def _process_submit_answer(
    interaction: SubmitAnswerInteraction,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
) -> GradeResult:
    # input은 Object visible/enabled를 보지 않는다(현행 계약 유지).
    return _grade_puzzle(
        interaction.target_id,
        interaction.payload.answer,
        state,
        runtime,
        load_client_content,
    )


def _process_select_choice(
    interaction: SelectChoiceInteraction,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
) -> GradeResult:
    def ensure_object_available() -> None:
        current = resolve_effective_object_state(
            load_client_content(),
            state.get("object_states", {}),
            interaction.zone_id,
            interaction.object_id,
        )
        if not current.visible:
            raise ObjectNotVisibleError(interaction.object_id)
        if not current.enabled:
            raise ObjectNotEnabledError(interaction.object_id)

    return _grade_puzzle(
        interaction.target_id,
        interaction.payload.choice,
        state,
        runtime,
        load_client_content,
        ensure_object_available=ensure_object_available,
    )


def _process_complete(
    interaction: CompletePuzzleInteraction,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
) -> GradeResult:
    resolved = resolve_object_interaction(
        load_client_content(), interaction.zone_id, interaction.target_id, "complete"
    )

    def ensure_object_available() -> None:
        current = resolve_effective_object_state(
            load_client_content(),
            state.get("object_states", {}),
            interaction.zone_id,
            interaction.target_id,
        )
        if not current.visible:
            raise ObjectNotVisibleError(interaction.target_id)
        if not current.enabled:
            raise ObjectNotEnabledError(interaction.target_id)

    return _grade_puzzle(
        resolved.target_id,
        None,
        state,
        runtime,
        load_client_content,
        ensure_object_available=ensure_object_available,
        client_skill=True,
    )


def _grade_puzzle(
    puzzle_id: str,
    answer: str | None,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
    *,
    ensure_object_available: Callable[[], None] | None = None,
    client_skill: bool = False,
) -> GradeResult:
    puzzle = next(
        (puzzle for puzzle in runtime.puzzles if puzzle.puzzle_id == puzzle_id),
        None,
    )
    if puzzle is None:
        raise PuzzleNotFoundError(puzzle_id)

    if client_skill != (
        puzzle.solve is not None and puzzle.solve.mode == "client_skill"
    ):
        raise PuzzleSolveModeMismatchError(puzzle_id)

    # 완료한 퍼즐은 나중에 Object가 숨거나 선행 조건이 바뀌어도 그대로 완료다.
    if puzzle_id in state["completed_puzzle_ids"]:
        attempt_count = state.get("attempt_counts", {}).get(puzzle_id)
        return "already_completed", state, [], attempt_count

    if ensure_object_available is not None:
        ensure_object_available()
    # 정답 비교·시도 횟수 증가 전에 판정해 정답 여부가 드러나지 않게 한다.
    _ensure_required_puzzles(puzzle.requires_puzzle_ids, state)
    _ensure_required_clues(puzzle.requires_clue_ids, state)
    _ensure_items_held(puzzle.consumes_item_ids, state)

    graded_state = deepcopy(state)
    attempt_counts = graded_state.setdefault("attempt_counts", {})
    attempt_count = attempt_counts.get(puzzle_id, 0) + 1
    attempt_counts[puzzle_id] = attempt_count

    if not client_skill:
        normalized_answer = normalize_answer(answer)
        accepted_answers = {
            normalize_answer(value) for value in puzzle.accepted_answers
        }
        if normalized_answer not in accepted_answers:
            return "incorrect", graded_state, [], attempt_count

    updated_state, state_changes = apply_runtime_effect(
        graded_state,
        puzzle.on_correct,
        complete_puzzle_ids=[puzzle_id],
        consume_item_ids=puzzle.consumes_item_ids,
        client_content=(
            load_client_content() if puzzle.on_correct.set_object_states else None
        ),
    )
    return "correct", updated_state, state_changes, attempt_count


def _process_combine_clues(
    interaction: CombineCluesInteraction,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
) -> tuple[
    InteractionResultType,
    dict[str, Any],
    list[InteractionStateChange],
]:
    clue_ids = interaction.payload.clue_ids
    if any(clue_id not in state["acquired_clue_ids"] for clue_id in clue_ids):
        raise ClueNotAcquiredError()

    combination = next(
        (
            combination
            for combination in runtime.clue_combinations
            if sorted(combination.clue_ids) == sorted(clue_ids)
        ),
        None,
    )
    if combination is None:
        return "incorrect_combination", state, []

    updated_state, state_changes = apply_runtime_effect(
        state,
        combination.on_success,
        client_content=(
            load_client_content() if combination.on_success.set_object_states else None
        ),
    )
    return "combined", updated_state, state_changes


def _process_inspect(
    interaction: InspectInteraction,
    state: dict[str, Any],
    runtime: PuzzleRuntimeDefinition,
    load_client_content: Callable[[], CaseClientContent],
) -> tuple[
    InteractionResultType,
    dict[str, Any],
    list[InteractionStateChange],
    str | None,
]:
    inspection = next(
        (
            inspection
            for inspection in runtime.inspections
            if inspection.inspect_id == interaction.target_id
        ),
        None,
    )
    if inspection is None:
        raise InspectionNotFoundError(interaction.target_id)

    # 효과를 이미 적용한 조사는 지금 숨김·비활성이어도 오류 없이 변화 없음으로 응답한다.
    # 조사를 다시 수행하지 않으므로 문구도 싣지 않는다(첫 성공 응답은 같은 이벤트 재전송으로 재현).
    if interaction.target_id in state.get("completed_inspect_ids", []):
        return "already_inspected", state, [], None

    client_content = load_client_content()
    current = resolve_effective_object_state(
        client_content,
        state.get("object_states", {}),
        interaction.zone_id,
        interaction.object_id,
    )
    if not current.visible:
        raise ObjectNotVisibleError(interaction.object_id)
    if not current.enabled:
        raise ObjectNotEnabledError(interaction.object_id)
    _ensure_required_clues(inspection.requires_clue_ids, state)

    updated_state, state_changes = apply_runtime_effect(
        state,
        inspection.on_inspect,
        client_content=client_content,
    )
    updated_state.setdefault("completed_inspect_ids", []).append(interaction.target_id)
    return "inspected", updated_state, state_changes, inspection.message


def _process_navigate(
    interaction: NavigateInteraction,
    state: dict[str, Any],
    load_client_content: Callable[[], CaseClientContent],
) -> tuple[
    InteractionResultType,
    dict[str, Any],
    list[InteractionStateChange],
]:
    client_content = load_client_content()
    zone = find_zone(client_content, interaction.zone_id)
    find_zone(client_content, interaction.target_id)

    # 콘텐츠 검증으로 Zone 안의 목적지가 유일하므로 문은 최대 하나다.
    navigation = next(
        (
            navigation
            for navigation in zone.navigation
            if navigation.target_zone_id == interaction.target_id
        ),
        None,
    )
    if navigation is None:
        raise NavigationUnavailableError(interaction.target_id)

    door = resolve_effective_object_state(
        client_content,
        state.get("object_states", {}),
        zone.zone_id,
        navigation.door_object_id,
    )
    if not door.visible:
        raise ObjectNotVisibleError(navigation.door_object_id)
    if not door.enabled:
        raise ObjectNotEnabledError(navigation.door_object_id)

    updated_state = deepcopy(state)
    updated_state["current_zone_id"] = interaction.target_id
    return (
        "navigated",
        updated_state,
        [
            CurrentZoneChangedStateChange(
                type="current_zone_changed",
                zone_id=interaction.target_id,
            ),
        ],
    )


def _ensure_current_zone(
    state: dict[str, Any],
    zone_id: str,
    load_client_content: Callable[[], CaseClientContent],
    *,
    accept_request_zone: bool = False,
) -> dict[str, Any]:
    """요청 Zone이 서버의 현재 위치인지 확인하고, 판정에 쓸 상태를 반환한다.

    current_zone_id가 없는 과거 세션은 Zone이 하나뿐인 콘텐츠에서만 입구로 복원한다.
    복원한 값은 반환 상태에 담겨 이번 상호작용과 함께 저장된다.
    `accept_request_zone`(REQUEST_ZONE_AS_CURRENT 콘텐츠)이면 콘텐츠에 있는 요청 Zone을 현재 위치로 삼는다.
    """

    current_zone_id = state.get("current_zone_id")
    if current_zone_id is not None and current_zone_id == zone_id:
        return state

    client_content = load_client_content()
    zone_ids = {zone.zone_id for zone in client_content.zones}
    if zone_id not in zone_ids:
        raise ZoneNotFoundError(f"Zone '{zone_id}' not found.")

    if accept_request_zone:
        return {**state, "current_zone_id": zone_id}

    if current_zone_id is None:
        # Zone이 여러 개면 실제 위치를 알 수 없으므로 입구로 간주하지 않는다.
        if len(client_content.zones) != 1:
            raise CurrentZoneUnknownError()
        current_zone_id = client_content.entry_zone_id
        state = {**state, "current_zone_id": current_zone_id}
    elif current_zone_id not in zone_ids:
        raise CurrentZoneUnknownError()

    if current_zone_id != zone_id:
        raise ZoneNotCurrentError(zone_id)
    return state


def _ensure_required_clues(required_clue_ids: list[str], state: dict[str, Any]) -> None:
    acquired = set(state.get("acquired_clue_ids", []))
    missing = [clue_id for clue_id in required_clue_ids if clue_id not in acquired]
    if missing:
        raise RequiredCluesMissingError(len(missing))


def _ensure_items_held(item_ids: list[str], state: dict[str, Any]) -> None:
    held = set(state.get("acquired_item_ids", [])) - set(
        state.get("consumed_item_ids", [])
    )
    missing = [item_id for item_id in item_ids if item_id not in held]
    if missing:
        raise RequiredItemsNotHeldError(len(missing))


def _ensure_required_puzzles(
    required_puzzle_ids: list[str], state: dict[str, Any]
) -> None:
    completed = set(state.get("completed_puzzle_ids", []))
    missing = [
        puzzle_id for puzzle_id in required_puzzle_ids if puzzle_id not in completed
    ]
    if missing:
        raise RequiredPuzzlesMissingError(len(missing))


def _meets_case_completion(
    case_completion: CaseCompletionDefinition | None, state: dict[str, Any]
) -> bool:
    if case_completion is None:
        return False
    completed = set(state.get("completed_puzzle_ids", []))
    return all(
        puzzle_id in completed for puzzle_id in case_completion.requires_puzzle_ids
    )


def _request_values(
    interaction: InteractionRequest,
) -> tuple[str | None, dict[str, Any]]:
    if isinstance(interaction, CompletePuzzleInteraction):
        # Compare the complete external envelope, including address and timestamp.
        # Do not resolve content before replay; retries return the saved response.
        return interaction.target_id, {
            "zone_id": interaction.zone_id,
            "client_timestamp": interaction.client_timestamp.isoformat(),
            "payload": interaction.payload.model_dump(mode="json"),
        }
    target_id = (
        interaction.target_id
        if isinstance(
            interaction,
            SubmitAnswerInteraction
            | InspectInteraction
            | NavigateInteraction
            | SelectChoiceInteraction,
        )
        else None
    )
    return target_id, interaction.payload.model_dump(mode="json")


async def _find_interaction_event(
    db: AsyncSession,
    play_session_id: str,
    client_event_id: str,
) -> InteractionEvent | None:
    return await db.scalar(
        select(InteractionEvent)
        .where(
            InteractionEvent.play_session_id == play_session_id,
            InteractionEvent.client_event_id == client_event_id,
        )
        .with_for_update(),
    )


def _replay_existing_event(
    event: InteractionEvent,
    *,
    interaction_type: str,
    target_id: str | None,
    payload_json: dict[str, Any],
) -> InteractionProcessResult:
    if not _is_same_request(
        event,
        interaction_type=interaction_type,
        target_id=target_id,
        payload_json=payload_json,
    ):
        raise IdempotencyConflictError()

    return InteractionProcessResult(
        interaction_id=event.id,
        result=InteractionResult.model_validate(
            _normalize_legacy_response_json(event.response_json)
        ),
    )


def _is_same_request(
    event: InteractionEvent,
    *,
    interaction_type: str,
    target_id: str | None,
    payload_json: dict[str, Any],
) -> bool:
    return (
        event.interaction_type == interaction_type
        and event.target_id == target_id
        and event.payload_json == payload_json
    )


def _to_db_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("client_timestamp must include a timezone offset")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _normalize_legacy_response_json(response_json: dict[str, Any]) -> dict[str, Any]:
    normalized = deepcopy(response_json)
    normalized.setdefault("state_changes", [])
    normalized.setdefault("message", None)
    normalized.setdefault("attempt_count", None)
    normalized.setdefault("ui_actions", [])

    state_changes: list[dict[str, Any]] = []
    for change in normalized["state_changes"]:
        if "target_id" not in change:
            state_changes.append(change)
            continue

        change_type = change.get("type")
        target_id = change["target_id"]
        if change_type == "puzzle_completed":
            state_changes.append({"type": "puzzle_completed", "puzzle_id": target_id})
        elif change_type == "clue_acquired":
            state_changes.append({"type": "clue_acquired", "clue_id": target_id})
        elif change_type == "flag_updated":
            state_changes.append(
                {
                    "type": "flag_updated",
                    "flag": target_id,
                    "value": change.get("value"),
                }
            )
        else:
            state_changes.append(change)

    normalized["state_changes"] = state_changes
    return normalized

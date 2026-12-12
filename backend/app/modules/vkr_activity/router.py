"""HTTP-интерфейс уведомлений участников проверки ВКР."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Response
from pydantic import BaseModel
from redis.exceptions import RedisError

from app.core.db import DbSession
from app.core.errors import AppError, ErrorCode, request_error
from app.core.events import ActivityEventsDep, VkrActivityUpdatedData, is_event_id
from app.core.shutdown import ShutdownDep
from app.modules.auth.dependencies import BrowserUser
from app.modules.events import service as sse
from app.modules.events.router import EVENTS_UNAVAILABLE_MESSAGE, EventStreamResponse
from app.modules.vkr_activity import service
from app.modules.vkr_activity.schemas import VkrActivity, VkrActivityRead
from app.modules.vkr_supervision.links import activity_scope

router = APIRouter(tags=["vkr"])


@router.get("/projects/{pid}/vkr/activity")
async def get_vkr_activity(
    pid: UUID, user: BrowserUser, session: DbSession, response: Response
) -> VkrActivity:
    """Прочитать счётчики и курсор событий проверки работы."""
    link_id = await activity_scope(session, pid, user)
    response.headers["Cache-Control"] = "private, no-store"
    totals = await service.summaries(session, user.id, [pid], link_ids=[link_id] if link_id else [])
    return totals.get(pid, VkrActivity())


@router.put("/projects/{pid}/vkr/activity/read", status_code=204)
async def read_vkr_activity(
    pid: UUID,
    data: VkrActivityRead,
    user: BrowserUser,
    session: DbSession,
    events: ActivityEventsDep,
) -> None:
    """Отметить события проверки до курсора включительно."""
    link_id = await activity_scope(session, pid, user, lock=True)
    await service.mark_read(session, events, pid, user.id, link_id, data.through)


class VkrActivityEvent(BaseModel):
    id: str
    event: Literal["vkr.activity.updated", "vkr.ai.updated"]
    data: VkrActivityUpdatedData


@router.get(
    "/vkr/activity/events",
    response_class=Response,
    response_model=VkrActivityEvent,
    responses={
        200: {
            "description": "Сигнал об обновлении счётчиков проверки или очереди ИИ",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "itemSchema": {"$ref": "#/components/schemas/VkrActivityEvent"},
                }
            },
        }
    },
)
async def vkr_activity_events(
    user: BrowserUser,
    events: ActivityEventsDep,
    shutdown: ShutdownDep,
    last_event_id: Annotated[str | None, Header()] = None,
) -> EventStreamResponse:
    """Личный поток сигналов для обновления счётчиков проверки и очереди ИИ."""
    seen = (last_event_id or "").strip()
    if seen and not is_event_id(seen):
        raise request_error(
            ["header", "last-event-id"], "Ожидается номер события, например 1730650000000-0"
        )
    try:
        last = await events.last_id(user.id)
    except RedisError as error:
        raise AppError(ErrorCode.INTERNAL, EVENTS_UNAVAILABLE_MESSAGE, 500) from error
    return EventStreamResponse(
        sse.stream_events(events, user.id, seen or last, shutdown),
        headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"},
    )

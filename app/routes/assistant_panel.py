"""The assistant panel: a drawer on the home page, the kvas and cheese pages and a
bake's page (counter mode included) where the baker chats with the model set up on Settings →
AI assistant → Use in Zakvaska.

Every answer is HTML for HTMX to put in the drawer. Nothing here waits on
the model: asking puts the message on the conversation and starts the
reply on a background thread (`chat.spawn`), and the conversation polls
itself until it is done.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.models.assistant_chat import AssistantChat, AssistantMessage
from app.routes.deps import ViewContext, get_view_context
from app.services.assistant import chat as chat_service
from app.services.assistant.undo import UndoError
from app.templates_env import render

router = APIRouter(prefix="/assistant")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _id(raw: str | None) -> int | None:
    try:
        return int(raw) if raw not in (None, "") else None
    except ValueError:
        return None


def _chat(ctx: ViewContext, chat_id: int) -> AssistantChat:
    found = ctx.session.get(AssistantChat, chat_id)
    if found is None:
        raise HTTPException(status_code=404)
    return found


def _log_context(ctx: ViewContext, chat: AssistantChat, **extra) -> dict:
    return {
        "chat": chat,
        "chat_messages": list(chat.messages),
        "busy": chat_service.is_busy(chat, ctx.now),
        "can_undo": chat_service.can_undo,
        **extra,
    }


def _log(request: Request, ctx: ViewContext, chat: AssistantChat, **extra) -> HTMLResponse:
    return render(
        request=request, ctx=ctx, name="partials/assistant/log.html",
        context=_log_context(ctx, chat, **extra),
    )


def _panel(request: Request, ctx: ViewContext, chat: AssistantChat) -> HTMLResponse:
    cfg = chat_service.config(ctx.session)
    return render(
        request=request, ctx=ctx, name="partials/assistant/panel.html",
        context={
            **_log_context(ctx, chat),
            "panel": cfg,
            "about": chat_service.about_label(ctx.session, chat),
        },
    )


@router.get("/launcher", response_class=HTMLResponse)
def launcher(
    request: Request, ctx: Ctx, bake_id: str | None = None, brew_id: str | None = None,
    cheese_id: str | None = None,
) -> HTMLResponse:
    """The Ask button and its drawer, or nothing while the panel is off."""
    cfg = chat_service.config(ctx.session)
    return render(
        request=request, ctx=ctx, name="partials/assistant/launcher.html",
        context={"panel": cfg, "bake_id": _id(bake_id), "brew_id": _id(brew_id), "cheese_id": _id(cheese_id)},
    )


@router.get("/chat", response_class=HTMLResponse)
def open_chat(
    request: Request, ctx: Ctx, bake_id: str | None = None, brew_id: str | None = None,
    cheese_id: str | None = None,
) -> HTMLResponse:
    chat = chat_service.open_chat(ctx.session, _id(bake_id), _id(brew_id), _id(cheese_id))
    ctx.session.commit()
    return _panel(request, ctx, chat)


@router.get("/chat/{chat_id}/log", response_class=HTMLResponse)
def chat_log(request: Request, ctx: Ctx, chat_id: int) -> HTMLResponse:
    return _log(request, ctx, _chat(ctx, chat_id))


@router.post("/chat/{chat_id}/ask", response_class=HTMLResponse)
def ask(
    request: Request,
    ctx: Ctx,
    chat_id: int,
    text: Annotated[str, Form()] = "",
) -> HTMLResponse:
    chat = _chat(ctx, chat_id)
    if not chat_service.config(ctx.session).ready:
        return _log(request, ctx, chat, problem="The assistant is switched off on Settings → AI assistant.")
    try:
        chat_service.ask(ctx.session, chat, text, ctx.now)
    except chat_service.Busy:
        return _log(request, ctx, chat, problem="Still working on the last one.")
    except ValueError as exc:
        return _log(request, ctx, chat, problem=str(exc))
    ctx.session.commit()
    chat_service.spawn(chat.id)
    ctx.session.expire_all()
    return _log(request, ctx, _chat(ctx, chat_id))


@router.post("/chat/{chat_id}/new", response_class=HTMLResponse)
def new_chat(request: Request, ctx: Ctx, chat_id: int) -> HTMLResponse:
    chat = _chat(ctx, chat_id)
    if chat_service.is_busy(chat, ctx.now):
        return _log(request, ctx, chat, problem="Still working on the last one.")
    fresh = chat_service.new_chat(ctx.session, chat)
    ctx.session.commit()
    return _panel(request, ctx, fresh)


@router.post("/message/{message_id}/undo", response_class=HTMLResponse)
def undo(request: Request, ctx: Ctx, message_id: int) -> HTMLResponse:
    message = ctx.session.get(AssistantMessage, message_id)
    if message is None:
        raise HTTPException(status_code=404)
    chat = message.chat
    try:
        done = chat_service.undo_action(ctx.session, message, ctx.now)
    except UndoError as exc:
        ctx.session.rollback()
        return _log(request, ctx, _chat(ctx, chat.id), problem=str(exc))
    ctx.session.commit()
    return _log(request, ctx, chat, notice=done.text)

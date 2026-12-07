"""Nodes: what a paired node posts, and the card that connects one.

Two endpoints are the node's own (`docs/node-protocol.md`): its lines over
Wi-Fi and the firmware it fetches when an update is on offer. Both always
want its token, with the address the token was given to.

The rest is the "Counter node" card on the Settings page. The page asks for
the card once it has loaded, and the card's status line asks again every
few seconds, so that plugging a board in shows up by itself. Looking for
USB boards happens only there, never while the Settings page is drawn.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app import lan
from app.db import get_session
from app.models.node import COUNTER_NODE, Node
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import bridges, node_lines, nodes
from app.templates_env import render

router = APIRouter()

Db = Annotated[Session, Depends(get_session)]
Ctx = Annotated[ViewContext, Depends(get_view_context)]


# --- the node's own endpoints ------------------------------------------------------


def paired_node(request: Request, session: Db) -> Node:
    """The node whose token and address this request carries, or a 401."""
    node = node_lines.authenticate(
        session, request.headers.get("x-node-token"), request.headers.get("x-node-mac")
    )
    if node is None:
        raise HTTPException(status_code=401, detail="That token is not this node's.")
    return node


Paired = Annotated[Node, Depends(paired_node)]


@router.post("/api/nodes/lines")
async def post_lines(request: Request, node: Paired, session: Db) -> JSONResponse:
    """The lines a node would have printed on USB, as the body, one to a
    line. An empty body is its heartbeat. The answer carries the commands
    waiting for the scale and, when one was asked for, an update."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > node_lines.MAX_BODY:
        raise HTTPException(status_code=413, detail="That is more than a node sends at once.")
    data = await request.body()
    if len(data) > node_lines.MAX_BODY:
        raise HTTPException(status_code=413, detail="That is more than a node sends at once.")
    headers = request.headers
    answer = node_lines.handle(
        session,
        node,
        data.decode("utf-8", "replace"),
        ip=request.client.host if request.client else None,
        fw=headers.get("x-node-fw"),
        chip=headers.get("x-node-chip"),
        slot=headers.get("x-node-slot"),
        pending=headers.get("x-node-pending", "").strip() == "1",
    )
    return JSONResponse(answer)


@router.get("/api/nodes/health")
def health(node: Paired) -> JSONResponse:
    """A paired node asking whether it has found its server."""
    return JSONResponse({"ok": True})


@router.get("/api/nodes/firmware/{chip}.bin")
def firmware(chip: str, node: Paired) -> FileResponse:
    """The image for this node's chip, for it to write into its spare slot."""
    if node_lines.feeding_in_progress():
        raise HTTPException(status_code=409, detail="Not while a feed is being weighed out.")
    bundle = nodes.bundle_for(node.kind, chip)
    if bundle is None or not bundle.app_path.is_file():
        raise HTTPException(status_code=404, detail="No firmware here for that chip.")
    return FileResponse(
        bundle.app_path,
        media_type="application/octet-stream",
        headers={"X-Firmware-Version": bundle.version, "X-Firmware-Sha256": bundle.app_sha256},
    )


# --- the card ----------------------------------------------------------------------


def _card(request: Request, ctx: ViewContext, name: str = "partials/node_card.html",
          **more: Any) -> HTMLResponse:
    return render(
        request=request, ctx=ctx, name=name,
        context={"node": nodes.panel(ctx.session), **more},
    )


def _back(request: Request, ctx: ViewContext):
    """After a button: the card again, or the page for a browser without
    scripting."""
    if request.headers.get("HX-Request"):
        return _card(request, ctx)
    return RedirectResponse("/settings/connections#node", status_code=303)


@router.get("/settings/node", response_class=HTMLResponse)
def node_card(request: Request, ctx: Ctx, part: str = "", have: str = "") -> HTMLResponse:
    """The card, or (`part=status`) only its status line, which is what
    asks again. `have` is the form the page is showing: when that is no
    longer the right one, the new form rides along."""
    if part != "status":
        return _card(request, ctx)
    panel = nodes.panel(ctx.session)
    return render(
        request=request, ctx=ctx, name="partials/node_status.html",
        context={"node": panel, "with_form": have != panel.form_key},
    )


@router.post("/settings/node/connect")
def connect(
    request: Request,
    ctx: Ctx,
    ssid: Annotated[str, Form()] = "",
    psk: Annotated[str, Form()] = "",
    server_url: Annotated[str, Form()] = "",
    choose: Annotated[str | None, Form()] = None,
    allow: Annotated[str, Form()] = "",
):
    """Connect the board on USB, or connect it again.

    A node on Wi-Fi can only reach an app that answers the network, so when
    this one does not, the first press only puts the question; `allow=yes`
    is the answer, and opens the network listener there and then. The
    password box is blank unless the person was asked for one; it goes to
    the job and nowhere else."""
    wants = f.checkbox(choose) and choose != ""
    try:
        if allow == "no":
            nodes.drop_consent()
            return _back(request, ctx)
        if not lan.status(ctx.session).up:
            if allow != "yes":
                nodes.want_consent(ssid, server_url, wants)
                return _back(request, ctx)
            try:
                lan.switch(ctx.session, True)
            except lan.LanError as exc:
                raise nodes.NodeError(str(exc)) from None
        nodes.connect(ssid=ssid, psk=psk, server_url=server_url, choose=wants)
    except nodes.NodeError as exc:
        nodes.complain(str(exc))
    return _back(request, ctx)


@router.post("/settings/node/update")
def update(request: Request, ctx: Ctx, kind: Annotated[str, Form()] = COUNTER_NODE):
    """Bring a node's firmware up to the one this app carries: the counter
    node's, or (`kind=box-node`) the proofing box's."""
    try:
        nodes.request_update(ctx.session, kind)
    except nodes.NodeError as exc:
        nodes.complain(str(exc))
    return _back(request, ctx)


@router.post("/settings/lan")
def save_lan(ctx: Ctx, enabled: Annotated[str | None, Form()] = None) -> RedirectResponse:
    """Whether the app answers the network. Made so at once: the network
    listener starts, or stops, before this returns."""
    try:
        lan.switch(ctx.session, f.checkbox(enabled))
    except lan.LanError:
        pass  # kept as the status's `error`, which the card shows
    return RedirectResponse("/settings/connections#network", status_code=303)


# --- bridges -----------------------------------------------------------------------


@router.post("/settings/node/bridges")
def pair_bridge(request: Request, ctx: Ctx, name: Annotated[str, Form()] = ""):
    """Pair a bridge. The answer is the one page its token is ever on: it
    is drawn straight from here, never redirected to, and not to be kept
    by anything in between."""
    try:
        row, token = bridges.pair(ctx.session, name)
    except bridges.BridgeError as exc:
        if request.headers.get("HX-Request"):
            return _card(request, ctx, bridge_error=str(exc))
        return _page(request, ctx, bridge_error=str(exc))
    made = {"name": bridges.name_of(row), "token": token}
    if request.headers.get("HX-Request"):
        response = _card(request, ctx, bridge_made=made)
    else:
        response = _page(request, ctx, bridge_made=made)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/settings/node/bridges/{ident}/unpair")
def unpair_bridge(request: Request, ctx: Ctx, ident: int):
    """Take a bridge's token away. Its next post is turned away."""
    bridges.unpair(ctx.session, ident)
    return _back(request, ctx)


def _page(request: Request, ctx: ViewContext, **more: Any) -> HTMLResponse:
    """The card on a page of its own, for a browser without scripting."""
    return _card(request, ctx, name="settings/node.html", title="Counter node", **more)


# --- a browser holding the serial port (static/js/node_web.js) ----------------------


@router.post("/settings/node/web/begin")
def web_begin(payload: Annotated[Any, Body()]) -> JSONResponse:
    """The board said hello to the browser: hand over a token for it and
    the address to give it."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    url = payload.get("server_url")
    try:
        answer = nodes.web_begin(
            payload.get("node"), payload.get("mac"), payload.get("fw"), payload.get("chip"),
            url if isinstance(url, str) else None,
        )
    except nodes.NodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(answer)


@router.post("/settings/node/web/done")
def web_done(payload: Annotated[Any, Body()], session: Db) -> JSONResponse:
    """How provisioning went in the browser, so the node is written down."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    paired = nodes.web_done(
        session, payload.get("mac"), payload.get("ok") is True, payload.get("ip")
    )
    return JSONResponse({"ok": True, "paired": paired})

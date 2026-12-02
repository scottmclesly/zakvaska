"""The bridge's heartbeat: which serial port it is on, and whether to let go.

See `app/services/node_bridge.py`. Nothing here is stored. Like the sensor
endpoints the bridge already posts to, it wants a paired bridge's token
once anything is paired (`routes/sensors.paired_bridge`).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from app.routes.sensors import Guarded
from app.services import node_bridge

router = APIRouter(prefix="/api/nodes")


@router.post("/bridge", dependencies=[Guarded])
def post_bridge(payload: Annotated[Any, Body()]) -> JSONResponse:
    """`{"port": "/dev/cu.usbmodem1", "node": "counter-node", "open": true}`,
    every two seconds. `port` is null while the bridge has no board. The
    answer is `{}` or `{"release": seconds}`."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    port, node = payload.get("port"), payload.get("node")
    if port is not None and (not isinstance(port, str) or not 0 < len(port) <= 255):
        raise HTTPException(status_code=422, detail='"port" must be a serial port\'s name.')
    if node is not None and (not isinstance(node, str) or len(node) > 64):
        raise HTTPException(status_code=422, detail='"node" must be a node\'s name.')
    return JSONResponse(node_bridge.ports.heard(port, node, payload.get("open") is True))

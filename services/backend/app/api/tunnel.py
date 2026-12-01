"""Tunnel WebSocket endpoint — instance-initiated connection to backend."""

from fastapi import APIRouter, Depends, WebSocket

from app.core.deps import _get_current_user_dep

router = APIRouter()


@router.websocket("/tunnel/connect")
async def tunnel_connect(ws: WebSocket):
    from app.services.tunnel import tunnel_adapter
    await tunnel_adapter.handle_websocket(ws)


@router.get("/admin/tunnel/status")
async def tunnel_status(org_ctx=Depends(_get_current_user_dep())):
    from app.services.tunnel import tunnel_adapter
    return {"code": 0, "message": "success", "data": tunnel_adapter.get_status()}

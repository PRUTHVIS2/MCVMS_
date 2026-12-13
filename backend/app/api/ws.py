"""WebSocket manager for real-time tracks, events, alerts, and system status updates.

docs/08_API_AND_UI.md section 2:
WebSocket /ws: alert.created, alert.updated, event.created|updated|ended, camera.status, tracks.

A connection needs a valid login token (`?token=`). Messages contain number plates and camera data, so each one is sent
only to users who may see it (`may_receive`). A client that is refused gets HTTP 403: check that its token is valid.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool

from app.api.dependencies import user_from_token
from app.core.db import get_connection
from app.core.security import decode_access_token
from app.models.user import UserOut

router = APIRouter(prefix="/ws", tags=["websocket"])
logger = logging.getLogger(__name__)


@dataclass
class Client:
    """The user behind a connection, when the login ends, and the cameras asked for."""

    user: UserOut
    expires_at: float  # epoch seconds
    cameras: set[str] = field(default_factory=set)


def may_receive(user: UserOut, message: dict[str, Any]) -> bool:
    """Decide whether a user may see a message. Unknown kinds of messages go to owner and admin only."""
    kind = str(message.get("type", ""))
    data = message.get("data") or {}
    if kind.startswith("event."):
        return user.can("events") and user.sees_camera(data.get("camera_id"))
    if kind.startswith("alert."):
        return user.sees_alert(data)
    if kind == "tracks":
        return user.can("live") and user.sees_camera(message.get("camera_id"))
    if kind == "camera.status":
        return user.sees_camera(message.get("camera_id"))
    return not user.restricted


class ConnectionManager:
    """Manages active WebSocket connections and delivers broadcasts."""

    def __init__(self):
        self.clients: dict[WebSocket, Client] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    async def connect(self, websocket: WebSocket, client: Client):
        await websocket.accept()
        self.clients[websocket] = client

    def disconnect(self, websocket: WebSocket):
        self.clients.pop(websocket, None)

    def subscribe(self, websocket: WebSocket, camera_ids: list[str]) -> None:
        """Subscribe connection to a list of camera IDs."""
        if client := self.clients.get(websocket):
            client.cameras.update(camera_ids)

    def unsubscribe(self, websocket: WebSocket, camera_ids: list[str]) -> None:
        """Unsubscribe connection from a list of camera IDs."""
        if client := self.clients.get(websocket):
            client.cameras.difference_update(camera_ids)

    def update_user(self, user: UserOut) -> None:
        """Apply changed access to the open connections of a user and tell their pages to reload."""
        changed = [(ws, c) for ws, c in list(self.clients.items()) if c.user.id == user.id]
        for _, client in changed:
            client.user = user
        if changed and self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._send({"type": "access.changed"}, lambda c: c.user.id == user.id), self.loop
            )

    async def _send(self, message: dict[str, Any], wanted: Callable[[Client], bool]) -> None:
        """Send a message to the wanted clients; drops broken connections and ended logins."""
        if not self.clients:
            return
        data = json.dumps(message)
        for connection, client in list(self.clients.items()):
            try:
                if client.expires_at <= time.time():
                    self.disconnect(connection)
                    await connection.close(code=status.WS_1008_POLICY_VIOLATION)
                elif wanted(client):
                    await connection.send_text(data)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"WebSocket client disconnected during send: {type(e).__name__}")
                self.disconnect(connection)

    async def broadcast(self, message: dict[str, Any]):
        """Asynchronously send message to all connected clients that may see it."""
        await self._send(message, lambda c: may_receive(c.user, message))

    async def broadcast_tracks(self, camera_id: str, message: dict[str, Any]):
        """Send tracks message to allowed clients that subscribed to camera_id or to no camera in particular."""
        await self._send(
            message, lambda c: (not c.cameras or camera_id in c.cameras) and may_receive(c.user, message)
        )

    def broadcast_sync(self, message: dict[str, Any]):
        """Thread-safe synchronous broadcast dispatch."""
        if self.loop and self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.broadcast(message), self.loop)
            except Exception as e:  # noqa: BLE001
                logger.error(f"Failed to schedule WebSocket broadcast: {e}")
        else:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self.broadcast(message))
            except Exception:  # noqa: BLE001, S110
                pass

    def broadcast_tracks_sync(self, camera_id: str, message: dict[str, Any]):
        """Thread-safe synchronous tracks broadcast dispatch."""
        if self.loop and self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.broadcast_tracks(camera_id, message), self.loop)
            except Exception as e:  # noqa: BLE001
                logger.error(f"Failed to schedule WebSocket tracks broadcast: {e}")
        else:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self.broadcast_tracks(camera_id, message))
            except Exception:  # noqa: BLE001, S110
                pass

    def broadcast_event(self, event_type: str, data: dict[str, Any]):
        """Broadcast an event update: event.created, event.updated, event.ended."""
        self.broadcast_sync({"type": event_type, "data": data})

    def broadcast_alert(self, alert_type: str, data: dict[str, Any]):
        """Broadcast an alert update: alert.created, alert.updated."""
        self.broadcast_sync({"type": alert_type, "data": data})


manager = ConnectionManager()


def authenticate(token: str | None) -> Client | None:
    """The client a token belongs to, or None when it is missing, invalid or its user is disabled."""
    try:
        user = user_from_token(token, get_connection())
    except HTTPException:
        return None
    return Client(user=user, expires_at=float((decode_access_token(token) or {}).get("exp", 0)))


@router.websocket("")
@router.websocket("/")
async def websocket_dashboard(websocket: WebSocket, token: str | None = None):
    """Main dashboard WebSocket for events, alerts, tracks, and system notices."""
    client = await run_in_threadpool(authenticate, token)
    if client is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    await manager.connect(websocket, client)
    try:
        while True:
            text = await websocket.receive_text()
            if not text:
                continue
            try:
                cmd = json.loads(text)
                cmd_type = cmd.get("type")
                if cmd_type == "subscribe":
                    cams = cmd.get("camera_ids", [])
                    manager.subscribe(websocket, cams)
                    await websocket.send_text(json.dumps({"type": "subscribed", "camera_ids": cams}))
                elif cmd_type == "unsubscribe":
                    cams = cmd.get("camera_ids", [])
                    manager.unsubscribe(websocket, cams)
                    await websocket.send_text(json.dumps({"type": "unsubscribed", "camera_ids": cams}))
                elif cmd_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:  # noqa: BLE001
        manager.disconnect(websocket)


@router.websocket("/tracks/{cam_id}")
async def websocket_tracks(websocket: WebSocket, cam_id: str, token: str | None = None):
    """Live camera track overlay feed."""
    client = await run_in_threadpool(authenticate, token)
    if client is None or not client.user.can("live") or not client.user.sees_camera(cam_id):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    client.cameras.add(cam_id)
    await manager.connect(websocket, client)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:  # noqa: BLE001
        manager.disconnect(websocket)

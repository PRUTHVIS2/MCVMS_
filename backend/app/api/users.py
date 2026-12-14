"""User accounts and what an In-charge user may access (owner only).

- GET /users
- POST /users (an In-charge user gets cameras and resources here)
- PATCH /users/{id}/access (replaces cameras and resources; open pages of that user are updated at once)
"""

import json
import sqlite3
from typing import Annotated

import ulid
from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import load_user, require_owner
from app.api.ws import manager as ws_manager
from app.core.audit import log_audit
from app.core.clock import Clock
from app.core.db import begin_write, get_db
from app.core.security import get_password_hash
from app.models.user import UserAccessUpdate, UserCreate, UserOut

router = APIRouter(prefix="/users", tags=["users"])


def _store_access(db: sqlite3.Connection, user_id: str, cameras: list[str], access: list[str]) -> dict:
    """Replace the cameras and resources of a user; returns them for the audit log."""
    cameras, access = sorted(set(cameras)), sorted(set(access))
    known = {r["id"] for r in db.execute("SELECT id FROM cameras")}
    if unknown := [c for c in cameras if c not in known]:
        raise HTTPException(status_code=422, detail=f"Unknown camera: {', '.join(unknown)}")
    db.execute("DELETE FROM user_cameras WHERE user_id = ?", (user_id,))
    db.executemany("INSERT INTO user_cameras (user_id, camera_id) VALUES (?, ?)", [(user_id, c) for c in cameras])
    db.execute("UPDATE users SET access_json = ? WHERE id = ?", (json.dumps(access), user_id))
    return {"cameras": cameras, "access": access}


@router.get("", response_model=list[UserOut])
def list_users(
    db: Annotated[sqlite3.Connection, Depends(get_db)],
    current_user: Annotated[UserOut, Depends(require_owner)]
):
    return [load_user(r["id"], db) for r in db.execute("SELECT id FROM users ORDER BY created_at").fetchall()]


@router.post("", response_model=UserOut)
def create_user(
    user_in: UserCreate,
    db: Annotated[sqlite3.Connection, Depends(get_db)],
    current_user: Annotated[UserOut, Depends(require_owner)]
):
    if user_in.role not in ('owner', 'admin', 'incharge'):
        raise HTTPException(status_code=422, detail="Invalid role")

    existing = db.execute("SELECT id FROM users WHERE username = ?", (user_in.username,)).fetchone()
    if existing:
        raise HTTPException(status_code=409, detail="Username already exists")

    user_id = str(ulid.ULID())
    password_hash = get_password_hash(user_in.password)  # slow on purpose, so before the write starts
    begin_write(db)
    db.execute(
        "INSERT INTO users (id, username, password_hash, role, active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, user_in.username, password_hash, user_in.role, 1, Clock().now_ms())
    )
    detail = {"role": user_in.role}
    if user_in.role == "incharge":
        detail |= _store_access(db, user_id, user_in.cameras, user_in.access)
    db.commit()  # before the audit entry, which may use another connection

    log_audit(current_user.id, "user_created", user_in.username, detail)
    return load_user(user_id, db)


@router.patch("/{user_id}/access", response_model=UserOut)
def update_access(
    user_id: str,
    body: UserAccessUpdate,
    db: Annotated[sqlite3.Connection, Depends(get_db)],
    current_user: Annotated[UserOut, Depends(require_owner)]
):
    """Replace what an In-charge user may access. It applies from the next request and to open live updates."""
    user = load_user(user_id, db)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.restricted:
        raise HTTPException(status_code=422, detail="Only In-charge users have limited access")

    begin_write(db)
    detail = _store_access(db, user_id, body.cameras, body.access)
    db.commit()
    log_audit(current_user.id, "user_access_changed", user.username, detail)
    updated = load_user(user_id, db)
    ws_manager.update_user(updated)
    return updated

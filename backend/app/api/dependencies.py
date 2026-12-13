import json
import sqlite3
import time
from collections import defaultdict
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

from app.core.db import get_db
from app.core.security import decode_access_token
from app.models.user import ALL_RESOURCES, Resource, UserOut

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login", auto_error=False)

def load_user(user_id: str, db: sqlite3.Connection) -> UserOut | None:
    """Load a user with the cameras and resources they may access."""
    row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    cameras = db.execute("SELECT camera_id FROM user_cameras WHERE user_id = ?", (user_id,)).fetchall()
    return UserOut(
        id=row["id"],
        username=row["username"],
        role=row["role"],
        active=bool(row["active"]),
        created_at=row["created_at"],
        cameras=[r["camera_id"] for r in cameras],
        access=json.loads(row["access_json"]) if row["role"] == "incharge" else ALL_RESOURCES
    )


def user_from_token(raw_token: str | None, db: sqlite3.Connection) -> UserOut:
    """The active user a login token belongs to; raises 401 otherwise."""
    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    payload = decode_access_token(raw_token)
    if payload is None or payload.get("sub") is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    user = load_user(payload["sub"], db)
    if user is None or not user.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    return user


def get_current_user(
    request: Request,
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[sqlite3.Connection, Depends(get_db)]
) -> UserOut:
    return user_from_token(token or request.cookies.get("access_token") or request.query_params.get("token"), db)


def require_access(resource: Resource):
    """Allow owner and admin, and In-charge users who were granted this resource."""
    def access_checker(current_user: Annotated[UserOut, Depends(get_current_user)]):
        if not current_user.can(resource):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
        return current_user
    return access_checker


def require_role(allowed_roles: list[str]):
    def role_checker(current_user: Annotated[UserOut, Depends(get_current_user)]):
        if current_user.role not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
        return current_user
    return role_checker

require_owner = require_role(["owner"])
require_admin = require_role(["owner", "admin"])
require_incharge = require_role(["owner", "admin", "incharge"])

login_attempts = defaultdict(list)

def rate_limit_login(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    login_attempts[ip] = [t for t in login_attempts[ip] if now - t < 60]
    if len(login_attempts[ip]) >= 5:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please wait 60 seconds."
        )
    login_attempts[ip].append(now)

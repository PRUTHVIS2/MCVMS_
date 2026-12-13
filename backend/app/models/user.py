"""User models and the access rules of a user.

WHY: every endpoint and the WebSocket must answer "may this user see this?" in the same way. Owner and admin see
everything. An In-charge user sees only the assigned cameras (none assigned means none) and, for those, only the
resources that were granted. If someone sees too much or too little, check `user_cameras` and `users.access_json`.
"""

from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

Resource = Literal["live", "events", "alerts", "system", "audit"]
ALL_RESOURCES: list[Resource] = list(get_args(Resource))
DEFAULT_ACCESS: list[Resource] = ["live", "events", "alerts", "system"]


class UserAccess(BaseModel):
    """Cameras and resources of an In-charge user."""

    cameras: list[str] = Field(default_factory=list, description="Camera ids; empty means no camera")
    access: list[Resource] = Field(default_factory=lambda: list(DEFAULT_ACCESS))


class UserCreate(UserAccess):
    username: str
    password: str
    role: str


class UserAccessUpdate(BaseModel):
    """Both lists replace the stored ones, so neither has a default."""

    cameras: list[str]
    access: list[Resource]


class UserOut(BaseModel):
    id: str
    username: str
    role: str
    active: bool
    created_at: int
    cameras: list[str] = []
    access: list[Resource] = []

    @property
    def restricted(self) -> bool:
        return self.role not in ("owner", "admin")

    @property
    def camera_scope(self) -> list[str] | None:
        """Camera ids the user may see; None means all."""
        return self.cameras if self.restricted else None

    def can(self, resource: Resource) -> bool:
        return not self.restricted or resource in self.access

    def sees_camera(self, camera_id: str | None) -> bool:
        return not self.restricted or camera_id in self.cameras

    def sees_alert(self, alert: dict[str, Any]) -> bool:
        """Alerts follow their camera. Alerts about the system itself (disk) go with access to the System page."""
        if not self.can("alerts"):
            return False
        if alert.get("camera_id") or not self.restricted:
            return self.sees_camera(alert.get("camera_id"))
        is_system_alert = alert.get("kind") != "rule" and not alert.get("event_id")
        return is_system_alert and bool(self.cameras) and self.can("system")


class LoginData(BaseModel):
    username: str
    password: str

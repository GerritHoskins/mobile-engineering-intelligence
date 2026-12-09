"""OS notification permission: platform-reported status -> push capability.

The single place that decides what each iOS / Android status means for push
delivery. Apps report the platform's own value so this mapping can change
without an app release.

Accepted observation values for (source="os", key="permission"):

- {"platform": "ios", "status": <UNAuthorizationStatus name>}
  as read from UNUserNotificationCenter.notificationSettings().authorizationStatus
- {"platform": "android", "status": "granted" | "denied" | "channel_blocked"}
  "denied" when NotificationManagerCompat.areNotificationsEnabled() is false;
  "channel_blocked" when it is true but the push channel's importance is
  IMPORTANCE_NONE.
- a bare string "allowed" | "granted" | "denied" | "unknown": the
  platform-neutral form the seed data and early producers use.
"""

from dataclasses import dataclass
from typing import Any, Literal

from app.reconciliation.common import UnrecognizedObservationValue

Capability = Literal["ALLOWED", "DENIED", "UNKNOWN"]
# Extra meaning a capability alone loses; each one becomes an INFO finding.
Qualifier = Literal["QUIET_DELIVERY", "NOT_DETERMINED"]


@dataclass(frozen=True)
class OsPermission:
    capability: Capability
    qualifier: Qualifier | None = None


UNKNOWN_PERMISSION = OsPermission("UNKNOWN")

PLATFORM_STATUS: dict[tuple[str, str], OsPermission] = {
    # iOS: provisional delivers silently to Notification Center (no banner,
    # sound or badge), so it counts as deliverable but is flagged.
    ("ios", "authorized"): OsPermission("ALLOWED"),
    ("ios", "provisional"): OsPermission("ALLOWED", "QUIET_DELIVERY"),
    ("ios", "ephemeral"): OsPermission("ALLOWED"),  # App Clips: time-limited, but granted
    ("ios", "denied"): OsPermission("DENIED"),
    # The app has not asked yet. No visible push arrives until it does, but
    # this is the app's next move rather than the user's refusal.
    ("ios", "notdetermined"): OsPermission("UNKNOWN", "NOT_DETERMINED"),
    ("android", "granted"): OsPermission("ALLOWED"),
    ("android", "denied"): OsPermission("DENIED"),
    ("android", "channel_blocked"): OsPermission("DENIED"),
}

NEUTRAL_STATUS: dict[str, OsPermission] = {
    "ALLOWED": OsPermission("ALLOWED"),
    "GRANTED": OsPermission("ALLOWED"),
    "DENIED": OsPermission("DENIED"),
    "UNKNOWN": UNKNOWN_PERMISSION,
}


def normalize_os_permission(value: Any) -> OsPermission:
    if value is None:
        return UNKNOWN_PERMISSION
    if isinstance(value, str):
        permission = NEUTRAL_STATUS.get(value.strip().upper())
        if permission is not None:
            return permission
    elif isinstance(value, dict) and isinstance(value.get("platform"), str) and isinstance(value.get("status"), str):
        # Case-folded so "notDetermined" (Swift's case name) and
        # "notdetermined" mean the same thing.
        permission = PLATFORM_STATUS.get((value["platform"].strip().lower(), value["status"].strip().lower()))
        if permission is not None:
            return permission
    raise UnrecognizedObservationValue(f"Unrecognized os permission value: {value!r}")

"""Platform permission status -> push capability, and the findings it adds."""

from datetime import datetime, timedelta, timezone

import pytest

from app.reconciliation.common import RawObservation, UnrecognizedObservationValue
from app.reconciliation.os_permission import OsPermission, normalize_os_permission
from app.reconciliation.push_state import evaluate_push_state

NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)
FRESH = NOW - timedelta(days=1)


def ios(status: str) -> dict:
    return {"platform": "ios", "status": status}


def android(status: str) -> dict:
    return {"platform": "android", "status": status}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (ios("authorized"), OsPermission("ALLOWED")),
        (ios("provisional"), OsPermission("ALLOWED", "QUIET_DELIVERY")),
        (ios("ephemeral"), OsPermission("ALLOWED")),
        (ios("denied"), OsPermission("DENIED")),
        (ios("notDetermined"), OsPermission("UNKNOWN", "NOT_DETERMINED")),
        (ios("notdetermined"), OsPermission("UNKNOWN", "NOT_DETERMINED")),
        ({"platform": " iOS ", "status": "Authorized"}, OsPermission("ALLOWED")),
        (android("granted"), OsPermission("ALLOWED")),
        (android("denied"), OsPermission("DENIED")),
        (android("channel_blocked"), OsPermission("DENIED")),
        ("allowed", OsPermission("ALLOWED")),
        ("GRANTED", OsPermission("ALLOWED")),
        ("denied", OsPermission("DENIED")),
        ("unknown", OsPermission("UNKNOWN")),
        (None, OsPermission("UNKNOWN")),
    ],
)
def test_mapping(value, expected: OsPermission) -> None:
    assert normalize_os_permission(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        ios("granted"),  # Android vocabulary on iOS
        android("provisional"),  # iOS vocabulary on Android
        {"platform": "web", "status": "granted"},
        {"status": "authorized"},
        {"platform": "ios"},
        {"platform": "ios", "status": 2},  # raw UNAuthorizationStatus rawValue, not its name
        "provisional",  # platform-specific status without a platform
        True,
        3,
    ],
)
def test_unrecognized_values_raise(value) -> None:
    with pytest.raises(UnrecognizedObservationValue):
        normalize_os_permission(value)


def evaluate(permission) -> tuple:
    evaluation = evaluate_push_state(
        [
            RawObservation(source="backend", key="enabled", value=True, observed_at=FRESH),
            RawObservation(source="os", key="permission", value=permission, observed_at=FRESH),
            RawObservation(source="braze", key="registration", value="registered", observed_at=FRESH),
        ],
        now=NOW,
    )
    return (
        evaluation.capability_state["os_permission"],
        evaluation.effective_state["deliverable"],
        [(issue.code, issue.severity) for issue in evaluation.consistency_issues],
    )


def test_provisional_is_deliverable_and_flagged_as_quiet() -> None:
    assert evaluate(ios("provisional")) == ("ALLOWED", True, [("OS_PERMISSION_QUIET_DELIVERY", "INFO")])


def test_not_determined_is_unknown_and_flagged() -> None:
    assert evaluate(ios("notDetermined")) == ("UNKNOWN", None, [("OS_PERMISSION_NOT_DETERMINED", "INFO")])


def test_ephemeral_is_deliverable_without_finding() -> None:
    assert evaluate(ios("ephemeral")) == ("ALLOWED", True, [])


@pytest.mark.parametrize("value", [ios("denied"), android("denied"), android("channel_blocked")])
def test_denied_blocks_push(value) -> None:
    assert evaluate(value) == ("DENIED", False, [("OS_PERMISSION_BLOCKS_PUSH", "INFO")])


def test_quiet_delivery_evidence_is_the_os_observation() -> None:
    evaluation = evaluate_push_state(
        [RawObservation(source="os", key="permission", value=ios("provisional"), observed_at=FRESH)], now=NOW
    )
    [issue] = [i for i in evaluation.consistency_issues if i.code == "OS_PERMISSION_QUIET_DELIVERY"]
    assert [(e.source, e.key, e.value) for e in issue.evidence] == [("os", "permission", ios("provisional"))]

"""Write-time validation for state observations.

Reads normalize every observation they load and raise on an unrecognized
value, so one bad row would break that subject's state until a newer valid
row arrived. Writers therefore run the very same normalizers before storing
anything: a value that is accepted here is one the read path understands.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from app.reconciliation.common import UnrecognizedObservationValue
from app.reconciliation.os_permission import normalize_os_permission
from app.reconciliation.profile_state import FIELD_AUTHORITY, normalize_field
from app.reconciliation.push_state import _normalize_desired, _normalize_registration
from app.reconciliation.service import DOMAINS

# Producer clocks drift; anything further ahead than this is a broken clock,
# and would otherwise win every latest-per-key read until real time caught up.
MAX_CLOCK_SKEW = timedelta(minutes=5)

Validator = Callable[[Any, datetime], object]

_PUSH_KEYS: dict[tuple[str, str], Validator] = {
    ("backend", "enabled"): lambda value, _: _normalize_desired(value),
    ("os", "permission"): lambda value, _: normalize_os_permission(value),
    ("braze", "registration"): lambda value, at: _normalize_registration(value, at, now=at),
}

_PROFILE_KEYS: dict[tuple[str, str], Validator] = {
    (source, field): (lambda value, _, field=field: normalize_field(field, value))
    for field, (authority, copies) in FIELD_AUTHORITY.items()
    for source in (authority, *copies)
}

# domain -> the (source, key) pairs its evaluator reads.
KNOWN_KEYS: dict[str, dict[tuple[str, str], Validator]] = {"push": _PUSH_KEYS, "profile": _PROFILE_KEYS}
assert KNOWN_KEYS.keys() == DOMAINS.keys(), "every domain needs write validation"


class InvalidObservation(ValueError):
    pass


def validate_observation(
    *, subject_type: str, domain: str, source: str, key: str, value: Any, observed_at: datetime, now: datetime
) -> None:
    """Raises InvalidObservation with a message fit for the producer."""
    spec = DOMAINS.get(domain)
    if spec is None:
        raise InvalidObservation(f"Unsupported domain: {domain!r}")
    if spec.subject_type != subject_type:
        raise InvalidObservation(f"Domain {domain!r} requires subject_type {spec.subject_type!r}, got {subject_type!r}")
    validator = KNOWN_KEYS[domain].get((source, key))
    if validator is None:
        raise InvalidObservation(f"Unknown key {source}.{key} for domain {domain!r}")
    if value is None:
        raise InvalidObservation("value must not be null: omit the observation when nothing was observed")
    if observed_at.tzinfo is None:
        raise InvalidObservation("observed_at must include a timezone")
    if observed_at > now + MAX_CLOCK_SKEW:
        raise InvalidObservation(f"observed_at {observed_at.isoformat()} is in the future")
    try:
        validator(value, observed_at)
    except UnrecognizedObservationValue as error:
        raise InvalidObservation(str(error)) from error

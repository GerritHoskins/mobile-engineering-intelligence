"""Write-time validation: whatever it accepts, the read path can evaluate."""

from datetime import datetime, timedelta, timezone

import pytest

from app.reconciliation.common import RawObservation
from app.reconciliation.service import DOMAINS
from app.reconciliation.validation import KNOWN_KEYS, MAX_CLOCK_SKEW, InvalidObservation, validate_observation

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

VALID = {
    ("push", "backend", "enabled"): [True, False, "enabled", "DISABLED"],
    ("push", "os", "permission"): ["allowed", {"platform": "ios", "status": "provisional"},
                                   {"platform": "android", "status": "channel_blocked"}],
    ("push", "braze", "registration"): ["registered", "not_registered"],
    ("profile", "auth", "email"): ["anna@example.de"],
    ("profile", "backend", "email"): [" Anna@Example.de "],
    ("profile", "job_profile", "email"): ["anna@example.de"],
    ("profile", "backend", "postal_code"): ["01067"],
    ("profile", "job_profile", "postal_code"): [" 01067"],
}


def validate(domain="push", source="backend", key="enabled", value=True, observed_at=NOW, subject_type=None):
    validate_observation(
        subject_type=subject_type or (DOMAINS[domain].subject_type if domain in DOMAINS else "installation"),
        domain=domain, source=source, key=key, value=value, observed_at=observed_at, now=NOW,
    )


def test_every_evaluated_key_has_a_valid_example() -> None:
    known = {(domain, source, key) for domain, keys in KNOWN_KEYS.items() for source, key in keys}
    assert known == VALID.keys()


@pytest.mark.parametrize(("domain", "source", "key", "value"),
                         [(*k, v) for k, values in VALID.items() for v in values])
def test_valid_values_pass_and_evaluate(domain, source, key, value) -> None:
    validate(domain, source, key, value)
    # The point of validating on write: the read path accepts it too.
    DOMAINS[domain].evaluate([RawObservation(source=source, key=key, value=value, observed_at=NOW)])


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"domain": "bogus"}, "Unsupported domain"),
        ({"subject_type": "account"}, "requires subject_type 'installation'"),
        ({"source": "braze", "key": "enabled"}, "Unknown key braze.enabled"),
        ({"domain": "profile", "source": "auth", "key": "postal_code", "value": "01067"}, "Unknown key"),
        ({"value": None}, "must not be null"),
        ({"value": "maybe"}, "Unrecognized desired_state"),
        ({"source": "os", "key": "permission", "value": {"platform": "ios", "status": "granted"}},
         "Unrecognized os permission"),
        ({"source": "braze", "key": "registration", "value": "pending"}, "Unrecognized registration"),
        ({"domain": "profile", "source": "backend", "key": "postal_code", "value": 1067}, "Unrecognized postal_code"),
        ({"domain": "profile", "source": "auth", "key": "email", "value": "  "}, "Unrecognized email"),
        ({"observed_at": NOW.replace(tzinfo=None)}, "timezone"),
        ({"observed_at": NOW + MAX_CLOCK_SKEW + timedelta(seconds=1)}, "in the future"),
    ],
)
def test_rejections(kwargs, message) -> None:
    with pytest.raises(InvalidObservation, match=message):
        validate(**kwargs)


def test_small_clock_skew_is_tolerated() -> None:
    validate(observed_at=NOW + MAX_CLOCK_SKEW)


def test_old_registration_is_valid_and_left_to_the_read_path_to_call_stale() -> None:
    validate(source="braze", key="registration", value="registered", observed_at=NOW - timedelta(days=90))

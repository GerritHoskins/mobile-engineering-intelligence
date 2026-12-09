"""POST /v1/observations: auth, scoping, validation and idempotency, then a
read through /v1/state to prove what was written is what gets evaluated."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.producers import Producer, authenticate, hash_key, new_key, parse_producers

pytestmark = pytest.mark.usefixtures("_truncate_state_observation")

BACKEND_KEY, BACKEND_HASH = new_key()
BRAZE_KEY, BRAZE_HASH = new_key()


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    from app import producers
    from app.main import app

    configured = (
        Producer(name="app-backend", org="demo", sources=frozenset({"backend", "os"}), sha256=BACKEND_HASH),
        Producer(name="braze-sync", org="demo", sources=frozenset({"braze"}), sha256=BRAZE_HASH),
    )
    monkeypatch.setattr(producers, "configured_producers", lambda: configured)
    return TestClient(app)


def auth(key: str = BACKEND_KEY) -> dict:
    return {"Authorization": f"Bearer {key}"}


def obs(event_id: str = "evt-1", **overrides) -> dict:
    body = {
        "event_id": event_id, "subject_type": "installation", "subject_id": "inst-1", "domain": "push",
        "source": "backend", "key": "enabled", "value": True,
        "observed_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
    }
    return body | overrides


def post(client: TestClient, *observations: dict, key: str = BACKEND_KEY):
    return client.post("/v1/observations", json={"observations": list(observations)}, headers=auth(key))


def test_write_then_read(client: TestClient) -> None:
    response = post(
        client,
        obs("e1"),
        obs("e2", source="os", key="permission", value={"platform": "ios", "status": "provisional"}),
    )
    assert response.status_code == 200
    assert response.json() == {"inserted": 2, "duplicates": 0}
    assert post(client, obs("e3", source="braze", key="registration", value="registered"),
                key=BRAZE_KEY).status_code == 200

    state = client.get("/v1/state/installation/inst-1").json()
    assert state["desired_state"] == {"push_enabled": "ENABLED"}
    assert state["capability_state"] == {"os_permission": "ALLOWED"}
    assert state["effective_state"] == {"deliverable": True}
    assert [i["code"] for i in state["consistency_issues"]] == ["OS_PERMISSION_QUIET_DELIVERY"]


def test_retry_is_idempotent(client: TestClient) -> None:
    assert post(client, obs("e1"), obs("e2")).json() == {"inserted": 2, "duplicates": 0}
    assert post(client, obs("e1"), obs("e2"), obs("e3")).json() == {"inserted": 1, "duplicates": 2}


def test_duplicate_event_id_within_one_batch_is_stored_once(client: TestClient) -> None:
    assert post(client, obs("e1"), obs("e1")).json() == {"inserted": 1, "duplicates": 1}


def test_stored_row_carries_org_producer_and_received_at(client: TestClient) -> None:
    from app.db import SessionLocal
    from app.models import StateObservation

    post(client, obs("e1"))
    with SessionLocal() as session:
        [row] = session.query(StateObservation).all()
    assert (row.org, row.producer_event_id, row.metadata_) == ("demo", "e1", {"producer": "app-backend"})
    assert row.received_at is not None


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": f"Basic {BACKEND_KEY}"}])
def test_missing_or_wrong_key_is_401(client: TestClient, headers: dict) -> None:
    response = client.post("/v1/observations", json={"observations": [obs()]}, headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_source_outside_the_producers_scope_is_403_and_nothing_is_stored(client: TestClient) -> None:
    response = post(client, obs("e1"), obs("e2", source="braze", key="registration", value="registered"))
    assert response.status_code == 403
    assert "braze" in response.json()["detail"]
    assert client.get("/v1/state/installation/inst-1").json()["desired_state"] == {"push_enabled": "UNKNOWN"}


def test_invalid_observation_rejects_the_whole_batch(client: TestClient) -> None:
    response = post(
        client, obs("e1"), obs("e2", source="os", key="permission", value={"platform": "ios", "status": "granted"})
    )
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["index"] == 1 and error["event_id"] == "e2"
    assert "Unrecognized os permission" in error["error"]
    assert client.get("/v1/state/installation/inst-1").json()["desired_state"] == {"push_enabled": "UNKNOWN"}


@pytest.mark.parametrize(
    "body",
    [
        {"observations": []},
        {"observations": [obs(f"e{i}") for i in range(501)]},
        {"observations": [obs(observed_at="2026-12-09T10:00:00")]},  # no timezone
        {"observations": [obs(org="other")]},  # org comes from the key, never the body
        {"observations": [{k: v for k, v in obs().items() if k != "event_id"}]},
    ],
)
def test_malformed_batches_are_422(client: TestClient, body: dict) -> None:
    assert client.post("/v1/observations", json=body, headers=auth()).status_code == 422


def test_get_is_not_allowed(client: TestClient) -> None:
    assert client.get("/v1/observations", headers=auth()).status_code == 405


# ------------------------------------------------------------ configuration


def test_parse_producers() -> None:
    [producer] = parse_producers(
        f'[{{"name": "app-backend", "org": "demo", "sources": ["backend"], "sha256": "{BACKEND_HASH}"}}]'
    )
    assert producer.sources == {"backend"}
    assert parse_producers(None) == () and parse_producers("  ") == ()


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        '[{"name": "x", "org": "nope", "sources": ["backend"], "sha256": "' + "a" * 64 + '"}]',
        '[{"name": "x", "org": "demo", "sources": [], "sha256": "' + "a" * 64 + '"}]',
        '[{"name": "x", "org": "demo", "sources": ["backend"], "sha256": "plaintext-key"}]',
        '[{"name": "x", "org": "demo", "sources": ["backend"], "sha256": "' + "a" * 64 + '", "extra": 1}]',
    ],
)
def test_malformed_config_raises(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_producers(raw)


def test_rotation_accepts_either_key() -> None:
    old, new = new_key(), new_key()
    configured = tuple(
        Producer(name="app-backend", org="demo", sources=frozenset({"backend"}), sha256=digest)
        for _, digest in (old, new)
    )
    assert authenticate(old[0], configured) is configured[0]
    assert authenticate(new[0], configured) is configured[1]
    assert authenticate("mei_other", configured) is None


def test_new_key_shape() -> None:
    key, digest = new_key()
    assert key.startswith("mei_") and len(key) > 40 and hash_key(key) == digest

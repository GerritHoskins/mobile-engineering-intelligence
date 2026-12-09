"""Producer credentials for state observation writes.

Each producer (e.g. the mobile backend) gets its own bearer key, bound to one
org and the observation sources it may write. Only SHA-256 hashes are
configured; keys are 256-bit random tokens, so a fast hash is enough (there
is nothing to brute-force).

    MEI_PRODUCER_KEYS='[{"name": "app-backend", "org": "demo",
                         "sources": ["backend", "os"], "sha256": "<hex>"}]'

On ECS the value comes from Secrets Manager. Two entries with the same name
and different hashes allow rotation without downtime. No entries, no writes.

    python -m app.producers new-key   # prints a key and the hash to configure
"""

import hashlib
import hmac
import json
import os
import secrets
import sys
from functools import cache

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.orgs import available_orgs

KEY_PREFIX = "mei_"
ENV_VAR = "MEI_PRODUCER_KEYS"


class Producer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    org: str
    sources: frozenset[str] = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("org")
    @classmethod
    def _known_org(cls, value: str) -> str:
        if value not in available_orgs():
            raise ValueError(f"unknown org {value!r}")
        return value


_PRODUCERS = TypeAdapter(tuple[Producer, ...])


def parse_producers(raw: str | None) -> tuple[Producer, ...]:
    """Raises on malformed config: a typo must not silently disable a producer."""
    if not raw or not raw.strip():
        return ()
    return _PRODUCERS.validate_python(json.loads(raw))


@cache
def configured_producers() -> tuple[Producer, ...]:
    return parse_producers(os.environ.get(ENV_VAR))


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def authenticate(key: str, producers: tuple[Producer, ...]) -> Producer | None:
    digest = hash_key(key)
    match = None
    # Compare against every entry so timing doesn't reveal which one matched.
    for producer in producers:
        if hmac.compare_digest(digest, producer.sha256):
            match = producer
    return match


_bearer = HTTPBearer(auto_error=False)


def current_producer(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Producer:
    unauthorized = HTTPException(
        status_code=401, detail="Missing or invalid producer key", headers={"WWW-Authenticate": "Bearer"}
    )
    if credentials is None:
        raise unauthorized
    producer = authenticate(credentials.credentials, configured_producers())
    if producer is None:
        raise unauthorized
    return producer


def new_key() -> tuple[str, str]:
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, hash_key(key)


if __name__ == "__main__":
    if sys.argv[1:] != ["new-key"]:
        sys.exit("usage: python -m app.producers new-key")
    key, digest = new_key()
    print(f"key (give to the producer, store nowhere else): {key}")
    print(f"sha256 (put in {ENV_VAR}): {digest}")

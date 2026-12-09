"""POST /v1/observations: authenticated, validated, idempotent state writes.

A batch is all-or-nothing: any invalid or forbidden observation rejects the
whole request, so a producer never has to work out which half was stored.
Retrying a batch is safe: rows are keyed by (org, source, event_id), and an
already stored event_id is counted as a duplicate rather than written again.
"""

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import StateObservation
from app.producers import Producer, current_producer
from app.reconciliation.validation import InvalidObservation, validate_observation

router = APIRouter(prefix="/v1/observations")

MAX_BATCH = 500


class ObservationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=200, description="Producer's id; makes retries idempotent")
    subject_type: str = Field(min_length=1, max_length=100)
    subject_id: str = Field(min_length=1, max_length=500)
    domain: str = Field(min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=100)
    key: str = Field(min_length=1, max_length=100)
    value: Any
    observed_at: AwareDatetime


class ObservationBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observations: list[ObservationIn] = Field(min_length=1, max_length=MAX_BATCH)


@router.post("")
def write_observations(
    batch: ObservationBatch,
    producer: Producer = Depends(current_producer),
    session: Session = Depends(get_session),
) -> dict:
    forbidden = sorted({o.source for o in batch.observations} - producer.sources)
    if forbidden:
        raise HTTPException(status_code=403, detail=f"Producer {producer.name!r} may not write source(s) {forbidden}")

    now = datetime.now(timezone.utc)
    errors = []
    for index, o in enumerate(batch.observations):
        try:
            validate_observation(
                subject_type=o.subject_type, domain=o.domain, source=o.source, key=o.key,
                value=o.value, observed_at=o.observed_at, now=now,
            )
        except InvalidObservation as error:
            errors.append({"index": index, "event_id": o.event_id, "error": str(error)})
    if errors:
        raise HTTPException(status_code=422, detail=errors)

    rows = [
        {
            "org": producer.org, "subject_type": o.subject_type, "subject_id": o.subject_id, "domain": o.domain,
            "source": o.source, "key": o.key, "value": o.value, "observed_at": o.observed_at,
            "producer_event_id": o.event_id, "received_at": now,
            "metadata_": {"producer": producer.name},
        }
        for o in batch.observations
    ]
    stmt = (
        insert(StateObservation)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_state_observation_producer_event")
        .returning(StateObservation.id)
    )
    inserted = len(session.execute(stmt).all())
    session.commit()
    return {"inserted": inserted, "duplicates": len(rows) - inserted}

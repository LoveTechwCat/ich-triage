"""StudyResult and the other bodies of plan 2.5. Field names are the JSON names."""
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, model_validator


class State(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class Finding(str, Enum):
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"


class Priority(str, Enum):
    URGENT = "URGENT"
    ROUTINE = "ROUTINE"


class Decision(str, Enum):
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    CORRECTED = "CORRECTED"


class Up(str, Enum):
    up = "up"
    down = "down"


class Health(BaseModel):
    status: str = Field(description="ok when the worker and the inference server are up, otherwise degraded or down")
    worker: Up
    inference: Up
    modelVersion: str | None = Field(description="Model the inference server uses now")


class Review(BaseModel):
    decision: Decision
    reader: str
    at: datetime
    fixSeriesUid: str | None = Field(default=None, description="The radiologist's corrected SEG series; set only with CORRECTED")


class StudyResult(BaseModel):
    studyInstanceUid: str
    seriesInstanceUid: str = Field(description="The CT series the state and result belong to")
    accessionNumber: str | None
    state: State
    finding: Finding | None = Field(description="Set only when state is DONE")
    priority: Priority | None = Field(description="URGENT when POSITIVE, ROUTINE when NEGATIVE")
    totalVolumeMl: float | None
    volumesMl: dict[str, float] | None = Field(
        description="Volume per subtype, keyed by short code (HEMORRHAGE, IVH, IPH, SAH, EDH, SDH)")
    modelVersion: str | None
    segSeriesInstanceUid: str | None = Field(description="AI SEG series; null when the study is negative")
    srSeriesInstanceUid: str | None
    receivedAt: datetime
    finishedAt: datetime | None
    error: str | None = Field(description="Reason for SKIPPED or FAILED, or the last failed attempt; no patient data")
    review: Review | None


class ReviewRequest(BaseModel):
    decision: Decision
    reader: str = Field(min_length=1, max_length=64)
    fixSeriesUid: str | None = Field(default=None, max_length=64, pattern=r"^[0-9.]+$")
    comment: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def fix_goes_with_corrected(self):
        if (self.decision == Decision.CORRECTED) != (self.fixSeriesUid is not None):
            raise ValueError("fixSeriesUid is required with CORRECTED and only with CORRECTED")
        return self

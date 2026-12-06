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
    CRITICAL = "CRITICAL"
    URGENT = "URGENT"
    ROUTINE = "ROUTINE"


class Decision(str, Enum):
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    CORRECTED = "CORRECTED"


class Reason(str, Enum):
    NO_HEMORRHAGE = "NO_HEMORRHAGE"
    MISSED_HEMORRHAGE = "MISSED_HEMORRHAGE"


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
    reason: Reason | None = Field(default=None, description="What the AI got wrong; set only with REJECTED")


class StudyResult(BaseModel):
    studyInstanceUid: str
    seriesInstanceUid: str = Field(description="The CT series the state and result belong to")
    accessionNumber: str | None
    state: State
    finding: Finding | None = Field(description="Set only when state is DONE")
    priority: Priority | None = Field(description="CRITICAL when POSITIVE with a large volume or a critical subtype, "
                                                  "otherwise URGENT when POSITIVE, ROUTINE when NEGATIVE")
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
    reason: Reason | None = Field(default=None, description=(
        "Required with REJECTED: NO_HEMORRHAGE for a positive result without hemorrhage, MISSED_HEMORRHAGE for a "
        "negative result that missed one"))

    @model_validator(mode="after")
    def fix_goes_with_corrected(self):
        if (self.decision == Decision.CORRECTED) != (self.fixSeriesUid is not None):
            raise ValueError("fixSeriesUid is required with CORRECTED and only with CORRECTED")
        if (self.decision == Decision.REJECTED) != (self.reason is not None):
            raise ValueError("reason is required with REJECTED and only with REJECTED")
        return self


class Latency(BaseModel):
    n: int
    median: float | None
    p90: float | None
    max: float | None


class Metrics(BaseModel):
    studies: dict[str, int] = Field(description=(
        "Studies the AI received: total, positive, negative, critical, failed, skipped, pending (queued or running)"))
    subtypes: dict[str, int] = Field(description="Positive studies with a volume for each subtype code")
    reviews: dict[str, int] = Field(description=(
        "Latest review per study: reviewed, CONFIRMED, CORRECTED, and the REJECTED reasons"))
    rates: dict[str, float | None] = Field(description=(
        "confirmed, corrected, rejected: share of reviewed studies; reviewed: share of studies with a finding"))
    latencySeconds: dict[str, Latency] = Field(description=(
        "ai: last CT instance on the gateway to the result; toReviewPositive, toReviewNegative: study received by "
        "the AI to its first review"))

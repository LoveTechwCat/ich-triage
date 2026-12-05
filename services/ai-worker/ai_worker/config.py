"""Settings from the environment. The worker refuses to start on a setting that would leak or lose data."""
import os
from dataclasses import dataclass

from .contract import LABEL_TABLES


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    database_url: str
    orthanc_url: str
    orthanc_user: str
    orthanc_password: str
    result_modality: str
    ai_segment_url: str
    ai_timeout: float
    label_table: str
    positive_min_ml: float
    research_url: str
    research_user: str
    research_password: str
    deid_key: bytes
    research_select: str
    workers: int
    poll_seconds: float
    sweep_after: float
    lease_seconds: float
    max_attempts: int
    ian_listen_port: int | None
    ian_ae_title: str
    ian_calling_aets: tuple

    @property
    def labels(self):
        return LABEL_TABLES[self.label_table]

    @property
    def model_name(self):
        return self.ai_segment_url.rstrip("/").rsplit("/", 1)[-1]

    @property
    def inference_base(self):
        return self.ai_segment_url.split("/infer/", 1)[0]

    def research_selected(self, accession_number):
        """Decision 7.5: RESEARCH_SELECT is all, none, or accession numbers separated by spaces or commas."""
        rule = self.research_select.strip()
        if not self.research_url or rule.lower() == "none" or not rule:
            return False
        if rule.lower() == "all":
            return True
        return accession_number in rule.replace(",", " ").split()


def load(env=os.environ):
    def number(name, default, kind=float):
        try:
            return kind(env.get(name) or default)
        except ValueError:
            raise ConfigError(f"{name} must be a number") from None

    config = Config(
        database_url=env.get("DATABASE_URL", ""),
        orthanc_url=env.get("ORTHANC_URL", "http://orthanc:8042").rstrip("/"),
        orthanc_user=env.get("ORTHANC_USER", "ai"),
        orthanc_password=env.get("ORTHANC_PASSWORD", ""),
        result_modality=env.get("RESULT_MODALITY", "pacs"),
        ai_segment_url=env.get("AI_SEGMENT_URL", ""),
        ai_timeout=number("AI_TIMEOUT_SECONDS", 600),
        label_table=env.get("AI_LABEL_TABLE") or "binary",
        positive_min_ml=number("ICH_POSITIVE_MIN_ML", 0.1),
        research_url=env.get("RESEARCH_URL", "").rstrip("/"),
        research_user=env.get("RESEARCH_USER", ""),
        research_password=env.get("RESEARCH_PASSWORD", ""),
        deid_key=env.get("DEID_KEY", "").encode(),
        research_select=env.get("RESEARCH_SELECT") or "none",
        workers=number("WORKER_THREADS", 1, int),
        poll_seconds=number("POLL_SECONDS", 1),
        sweep_after=number("SWEEP_AFTER_SECONDS", 180),
        lease_seconds=number("JOB_LEASE_SECONDS", 900),
        max_attempts=number("MAX_ATTEMPTS", 3, int),
        ian_listen_port=number("IAN_LISTEN_PORT", 0, int) if env.get("IAN_LISTEN_PORT") else None,
        ian_ae_title=env.get("IAN_AE_TITLE") or "AI_WORKER",
        ian_calling_aets=tuple((env.get("IAN_CALLING_AETS") or "DCM4CHEE").replace(",", " ").split()),
    )
    if not config.database_url:
        raise ConfigError("DATABASE_URL is not set")
    if "/infer/" not in config.ai_segment_url:
        raise ConfigError("AI_SEGMENT_URL must be the infer endpoint, for example http://monai:8000/infer/hemorrhage_approved")
    if config.label_table not in LABEL_TABLES:
        raise ConfigError(f"AI_LABEL_TABLE must be one of {', '.join(LABEL_TABLES)}")
    if config.research_url and not config.deid_key:
        raise ConfigError("RESEARCH_URL is set but DEID_KEY is empty: refusing to copy anything to research")
    if config.lease_seconds <= config.ai_timeout:
        raise ConfigError("JOB_LEASE_SECONDS must be longer than AI_TIMEOUT_SECONDS")
    return config

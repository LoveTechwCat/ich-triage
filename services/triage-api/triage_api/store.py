"""Reads of the job table written by the AI worker, and the review table this API writes."""
import json

import statistics

from .models import Health, Latency, Metrics, Review, StudyResult

CHANNEL = "ai_events"
# Which job speaks for a study with several series: a positive result first, then work in progress, then the rest.
RANK = {("DONE", "POSITIVE"): 0, ("RUNNING", None): 1, ("QUEUED", None): 1, ("DONE", "NEGATIVE"): 2,
        ("FAILED", None): 3, ("SKIPPED", None): 4}
TERMINAL = {"DONE", "FAILED", "SKIPPED"}


def representative(jobs):
    return min(jobs, key=lambda j: (RANK.get((j["state"], j["finding"]), 5), -j["received_at"].timestamp()))


def priority(job, critical_min_ml, critical_codes):
    if job["finding"] == "NEGATIVE":
        return "ROUTINE"
    if job["finding"] != "POSITIVE":
        return None
    volumes = job["volumes_ml"] or {}
    if (job["total_volume_ml"] or 0) >= critical_min_ml or any(volumes.get(code, 0) > 0 for code in critical_codes):
        return "CRITICAL"
    return "URGENT"


def latency(seconds):
    if not seconds:
        return Latency(n=0, median=None, p90=None, max=None)
    ordered = sorted(seconds)
    return Latency(n=len(ordered), median=statistics.median(ordered),
                   p90=ordered[min(len(ordered) - 1, round(0.9 * (len(ordered) - 1)))], max=ordered[-1])


def study_result(jobs, review, critical_min_ml=30.0, critical_codes=("EDH",)):
    job = representative(jobs)
    done = job["state"] == "DONE"
    return StudyResult(
        studyInstanceUid=job["study_instance_uid"],
        seriesInstanceUid=job["series_instance_uid"],
        accessionNumber=job["accession_number"],
        state=job["state"],
        finding=job["finding"] if done else None,
        priority=priority(job, critical_min_ml, critical_codes) if done else None,
        totalVolumeMl=job["total_volume_ml"] if done else None,
        volumesMl=job["volumes_ml"] if done else None,
        modelVersion=job["model_version"] if done else None,
        segSeriesInstanceUid=job["seg_series_instance_uid"] if done else None,
        srSeriesInstanceUid=job["sr_series_instance_uid"] if done else None,
        receivedAt=job["received_at"],
        finishedAt=job["finished_at"] if job["state"] in TERMINAL else None,
        error=job["error"],
        review=Review(decision=review["decision"], reader=review["reader"], at=review["at"],
                      fixSeriesUid=review["fix_series_uid"], reason=review.get("reason")) if review else None,
    )


class Store:
    def __init__(self, pool, worker_stale_seconds=30, critical_min_ml=30.0, critical_codes=("EDH",)):
        self.pool = pool
        self.worker_stale_seconds = worker_stale_seconds
        self.critical_min_ml = critical_min_ml
        self.critical_codes = tuple(critical_codes)

    async def _results(self, conn, studies):
        if not studies:
            return []
        jobs = await (await conn.execute(
            "SELECT * FROM jobs WHERE kind = 'AI' AND study_instance_uid = ANY(%s)", (studies,))).fetchall()
        reviews = await (await conn.execute(
            """SELECT DISTINCT ON (study_instance_uid) * FROM reviews WHERE study_instance_uid = ANY(%s)
               ORDER BY study_instance_uid, at DESC, id DESC""", (studies,))).fetchall()
        by_study = {}
        for job in jobs:
            by_study.setdefault(job["study_instance_uid"], []).append(job)
        latest = {r["study_instance_uid"]: r for r in reviews}
        return [study_result(by_study[s], latest.get(s), self.critical_min_ml, self.critical_codes)
                for s in studies if s in by_study]

    async def studies(self, since, limit):
        async with self.pool.connection() as conn:
            rows = await (await conn.execute(
                """SELECT j.study_instance_uid, max(j.received_at) AS received
                   FROM jobs j WHERE j.kind = 'AI'
                   GROUP BY j.study_instance_uid
                   HAVING %(since)s::timestamptz IS NULL
                       OR greatest(max(j.updated_at), (SELECT max(r.at) FROM reviews r
                                                       WHERE r.study_instance_uid = j.study_instance_uid))
                          >= %(since)s::timestamptz
                   ORDER BY received DESC LIMIT %(limit)s""", {"since": since, "limit": limit})).fetchall()
            return await self._results(conn, [r["study_instance_uid"] for r in rows])

    async def study(self, study_uid):
        async with self.pool.connection() as conn:
            found = await self._results(conn, [study_uid])
            return found[0] if found else None

    async def review(self, study_uid, request):
        async with self.pool.connection() as conn:
            await conn.execute(
                """INSERT INTO reviews (study_instance_uid, decision, reader, fix_series_uid, comment, reason)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (study_uid, request.decision.value, request.reader, request.fixSeriesUid, request.comment,
                 request.reason.value if request.reason else None))
            await conn.execute("SELECT pg_notify(%s, %s)",
                               (CHANNEL, json.dumps({"event": "state", "study": study_uid})))
            return (await self._results(conn, [study_uid]))[0]

    async def metrics(self, since):
        async with self.pool.connection() as conn:
            jobs = await (await conn.execute(
                """SELECT * FROM jobs WHERE kind = 'AI'
                   AND (%(since)s::timestamptz IS NULL OR received_at >= %(since)s::timestamptz)""",
                {"since": since})).fetchall()
            studies = sorted({j["study_instance_uid"] for j in jobs})
            reviews = await (await conn.execute(
                """SELECT study_instance_uid, (array_agg(decision ORDER BY at DESC, id DESC))[1] AS decision,
                          (array_agg(reason ORDER BY at DESC, id DESC))[1] AS reason, min(at) AS first_at
                   FROM reviews WHERE study_instance_uid = ANY(%s) GROUP BY study_instance_uid""",
                (studies,))).fetchall()
        by_study = {}
        for job in jobs:
            by_study.setdefault(job["study_instance_uid"], []).append(job)
        reviewed = {r["study_instance_uid"]: r for r in reviews}
        results = {s: study_result(by_study[s], None, self.critical_min_ml, self.critical_codes) for s in studies}
        counts = {"total": len(results), "positive": 0, "negative": 0, "critical": 0, "failed": 0, "skipped": 0,
                  "pending": 0}
        subtypes = {}
        to_review = {"POSITIVE": [], "NEGATIVE": []}
        for study, result in results.items():
            state, finding = result.state.value, result.finding.value if result.finding else None
            key = {"FAILED": "failed", "SKIPPED": "skipped", "QUEUED": "pending", "RUNNING": "pending"}.get(state)
            counts[key or finding.lower()] += 1
            counts["critical"] += result.priority is not None and result.priority.value == "CRITICAL"
            if finding == "POSITIVE":
                for code, ml in (result.volumesMl or {}).items():
                    if ml > 0:
                        subtypes[code] = subtypes.get(code, 0) + 1
            if study in reviewed and finding:
                to_review[finding].append((reviewed[study]["first_at"] - result.receivedAt).total_seconds())
        decisions = {"reviewed": len(reviewed), "CONFIRMED": 0, "CORRECTED": 0, "NO_HEMORRHAGE": 0,
                     "MISSED_HEMORRHAGE": 0}
        for r in reviewed.values():
            name = r["reason"] if r["decision"] == "REJECTED" else r["decision"]
            if name in decisions:
                decisions[name] += 1
        n, with_finding = len(reviewed), counts["positive"] + counts["negative"]
        rejected = decisions["NO_HEMORRHAGE"] + decisions["MISSED_HEMORRHAGE"]
        rates = {"confirmed": decisions["CONFIRMED"] / n if n else None,
                 "corrected": decisions["CORRECTED"] / n if n else None,
                 "rejected": rejected / n if n else None,
                 "reviewed": n / with_finding if with_finding else None}
        ai = [(j["finished_at"] - (j["last_instance_at"] or j["received_at"])).total_seconds()
              for j in jobs if j["state"] == "DONE" and j["finished_at"]]
        return Metrics(studies=counts, subtypes=dict(sorted(subtypes.items())), reviews=decisions, rates=rates,
                       latencySeconds={"ai": latency(ai), "toReviewPositive": latency(to_review["POSITIVE"]),
                                       "toReviewNegative": latency(to_review["NEGATIVE"])})

    async def health(self):
        try:
            async with self.pool.connection(timeout=5) as conn:
                row = await (await conn.execute(
                    """SELECT bool_or(updated_at > now() - make_interval(secs => %s)) AS worker,
                              (array_agg(inference_up ORDER BY updated_at DESC))[1] AS inference,
                              (array_agg(model_version ORDER BY updated_at DESC))[1] AS version
                       FROM worker_status""", (self.worker_stale_seconds,))).fetchone()
        except Exception:
            return Health(status="down", worker="down", inference="down", modelVersion=None)
        worker = bool(row["worker"])
        inference = worker and bool(row["inference"])
        return Health(status="ok" if inference else "degraded", worker="up" if worker else "down",
                      inference="up" if inference else "down", modelVersion=row["version"] if inference else None)

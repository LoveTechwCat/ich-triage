"""Time per finished AI job, step by step, with the median and the worst case (A9).

export: StudyDate/StudyTime to the first instance on the gateway. Meaningful only for the CT-ICH loader, which stamps
        the load time as the study time in UTC; for a real scanner it is the scan time.
stable: last instance on the gateway to the job being ready (StableAge, or the sweep).
queue, convert, infer: ready to claimed, claimed to NIfTI, NIfTI to mask.
return: mask to the SR stored by the PACS (SEG first, then SR).
total:  last instance on the gateway to the SR stored by the PACS.
"""
import statistics
from datetime import timezone

from .jobs import connect

STEPS = (
    ("export", "study_datetime", "received_at"),
    ("stable", "last_instance_at", "stable_at"),
    ("queue", "ready_at", "started_at"),
    ("convert", "started_at", "converted_at"),
    ("infer", "converted_at", "inferred_at"),
    ("return", "inferred_at", "returned_at"),
    ("total", "last_instance_at", "returned_at"),
)


def seconds(job, start, end):
    a, b = job[start], job[end]
    if a is None or b is None:
        return None
    if a.tzinfo is None:
        a = a.replace(tzinfo=timezone.utc)
    return (b - a).total_seconds()


def rows(database_url, since=None):
    with connect(database_url) as conn:
        return conn.execute(
            """SELECT * FROM jobs WHERE kind = 'AI' AND state = 'DONE'
                 AND (%(since)s::timestamptz IS NULL OR received_at >= %(since)s::timestamptz)
               ORDER BY received_at""", {"since": since}).fetchall()


def table(jobs):
    lines = ["accession       " + "".join(f"{name:>9}" for name, _, _ in STEPS)]
    columns = {name: [] for name, _, _ in STEPS}
    for job in jobs:
        cells = ""
        for name, start, end in STEPS:
            value = seconds(job, start, end)
            if value is not None:
                columns[name].append(value)
            cells += f"{value:9.1f}" if value is not None else f"{'-':>9}"
        lines.append(f"{(job['accession_number'] or job['series_instance_uid'][-12:]):<16}{cells}")
    for label, summary in (("median", statistics.median), ("worst", max)):
        lines.append(f"{label:<16}" + "".join(
            f"{summary(values):9.1f}" if values else f"{'-':>9}" for values in columns.values()))
    return "\n".join(lines)


def report(database_url, since=None):
    jobs = rows(database_url, since)
    print(f"{len(jobs)} finished AI jobs, seconds per step")
    print(table(jobs))

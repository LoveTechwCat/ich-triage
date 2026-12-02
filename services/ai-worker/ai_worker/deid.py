"""Keyed-hash de-identification shared by the research copy (step 4) and fix forwarding (step 5).

The same key maps a UID to the same pseudonym every time, so a CT copied today and a mask of it copied later still
reference each other on the research Orthanc.
"""
import hashlib
import hmac

UID_TAGS = ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID", "FrameOfReferenceUID")


def pseudonym_uid(uid, key):
    return "2.25." + str(int.from_bytes(hmac.new(key, uid.encode(), hashlib.sha256).digest()[:16], "big"))


def pseudonym(prefix, value, key):
    return prefix + hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:12]


def anonymize_request(ds, key):
    """Body of Orthanc /instances/{id}/anonymize: basic profile, with UIDs and patient ID replaced by the keyed hash."""
    patient = pseudonym("ANON-", ds.PatientID, key)
    uids = {tag: pseudonym_uid(str(ds.get(tag)), key) for tag in UID_TAGS if ds.get(tag)}
    return {"Replace": {**uids, "PatientID": patient, "PatientName": patient}, "Force": True}

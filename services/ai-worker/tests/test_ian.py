import pytest
from pydicom.dataset import Dataset
from pynetdicom import AE
from pynetdicom.sop_class import InstanceAvailabilityNotification

from ai_worker import jobs
from ai_worker.ian import IanListener
from conftest import settings


def notification(series):
    ds = Dataset()
    ds.StudyInstanceUID = "9.9"
    ds.ReferencedSeriesSequence = []
    for uid, count in series.items():
        item = Dataset()
        item.SeriesInstanceUID = uid
        item.ReferencedSOPSequence = []
        for n in range(count):
            sop = Dataset()
            sop.ReferencedSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
            sop.ReferencedSOPInstanceUID = f"{uid}.{n + 1}"
            sop.InstanceAvailability = "ONLINE"
            sop.RetrieveAETitle = "DCM4CHEE"
            item.ReferencedSOPSequence.append(sop)
        ds.ReferencedSeriesSequence.append(item)
    return ds


def send(port, ds, calling="DCM4CHEE"):
    scu = AE(ae_title=calling)
    scu.add_requested_context(InstanceAvailabilityNotification)
    assoc = scu.associate("127.0.0.1", port, ae_title="AI_WORKER")
    if not assoc.is_established:
        return None
    status, _ = assoc.send_n_create(ds, InstanceAvailabilityNotification, "1.2.3.4")
    assoc.release()
    return status.Status


@pytest.fixture
def listener(database_url):
    with jobs.connect(database_url) as conn:
        jobs.migrate(conn)
    ian = IanListener(settings(database_url=database_url, ian_listen_port=0, ian_calling_aets="DCM4CHEE")).start()
    yield ian
    ian.stop()


def test_a_notification_from_the_pacs_records_each_series_and_its_instance_count(listener, store):
    assert send(listener.port, notification({"1.1": 34, "2.2": 1})) == 0x0000
    rows = store.conn.execute("SELECT series_instance_uid, instances FROM ian_series ORDER BY 1").fetchall()
    assert [tuple(r.values()) for r in rows] == [("1.1", 34), ("2.2", 1)]


def test_a_notification_from_an_unknown_ae_is_refused(listener, store):
    assert send(listener.port, notification({"1.1": 34}), calling="INTRUDER") is None
    assert store.conn.execute("SELECT count(*) AS n FROM ian_series").fetchone()["n"] == 0

"""Instance Availability Notification (IAN) receiver.

The PACS exports a series to the gateway in one association, then sends an IAN (PS3.4 Annex R) that lists every
instance of the study it holds. The count per series tells intake when the gateway has the whole series, so the
job does not wait for Orthanc's StableAge. Only IAN is accepted, and only from the PACS AE titles in
IAN_CALLING_AETS; the series counts go to table ian_series.
"""
import logging

from pynetdicom import AE, evt
from pynetdicom.sop_class import InstanceAvailabilityNotification

from . import jobs as jobstore

log = logging.getLogger(__name__)

SUCCESS = 0x0000
PROCESSING_FAILURE = 0x0110


def instances_per_series(notification):
    return {str(series.SeriesInstanceUID): len(series.get("ReferencedSOPSequence", []))
            for series in notification.get("ReferencedSeriesSequence", [])}


class IanListener:
    def __init__(self, config):
        self.config = config
        self.server = None

    @property
    def port(self):
        return self.server.server_address[1]

    def on_n_create(self, event):
        try:
            counts = instances_per_series(event.attribute_list)
            with jobstore.connect(self.config.database_url) as conn:
                jobstore.Jobs(conn).announce(counts)
        except Exception:
            log.exception("IAN from %s not recorded", event.assoc.requestor.ae_title)
            return PROCESSING_FAILURE, None
        log.info("IAN from %s: %d series", event.assoc.requestor.ae_title, len(counts))
        return SUCCESS, None

    def start(self):
        ae = AE(ae_title=self.config.ian_ae_title)
        ae.add_supported_context(InstanceAvailabilityNotification)
        ae.require_called_aet = True
        ae.require_calling_aet = list(self.config.ian_calling_aets)
        self.server = ae.start_server(("0.0.0.0", self.config.ian_listen_port), block=False,
                                      evt_handlers=[(evt.EVT_N_CREATE, self.on_n_create)])
        log.info("IAN: AE %s listening on port %d for %s", self.config.ian_ae_title, self.port,
                 ", ".join(self.config.ian_calling_aets))
        return self

    def stop(self):
        self.server.shutdown()

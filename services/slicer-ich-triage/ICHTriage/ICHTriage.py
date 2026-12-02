import http.server
import json
import logging
import socket
import threading
import time

import qt

import slicer
from slicer.i18n import tr as _
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule,
    ScriptedLoadableModuleLogic,
    ScriptedLoadableModuleTest,
    ScriptedLoadableModuleWidget,
)

from ICHTriageLib import contract, dicomweb

#
# ICHTriage
#


class ICHTriage(ScriptedLoadableModule):
    """Module description for Slicer's module list.

    Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("ICH Triage")
        self.parent.categories = ["ICH"]
        self.parent.dependencies = []
        self.parent.contributors = ["LoveTechwCat (ich-triage)"]
        self.parent.helpText = _("""
Radiologist module of the ICH (intracerebral hemorrhage) AI triage system.
Lists the newest studies in the PACS, opens one over DICOMweb and loads the AI result, with the mask hidden until asked for.
See <a href="https://github.com/LoveTechwCat/ich-triage/tree/main/services/slicer-ich-triage">the module README</a>.
""")
        self.parent.acknowledgementText = _("""
Built on the 3D Slicer scripted module template (Extension Wizard).
""")


#
# ICHTriageWidget
#


class ICHTriageWidget(ScriptedLoadableModuleWidget):
    """Module panel.

    Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent=None) -> None:
        ScriptedLoadableModuleWidget.__init__(self, parent)
        self.logic = None

    def setup(self) -> None:
        ScriptedLoadableModuleWidget.setup(self)

        uiWidget = slicer.util.loadUI(self.resourcePath("UI/ICHTriage.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)
        uiWidget.setMRMLScene(slicer.mrmlScene)

        self.logic = ICHTriageLogic()

        self.ui.pacsUrlLineEdit.placeholderText = dicomweb.EXAMPLE_DCM4CHEE_ROOT
        self.ui.pacsUrlLineEdit.text = self.logic.pacsUrl()
        # Messages hold long URLs: wrap them anywhere so the whole message stays visible.
        self.ui.statusTextEdit.setWordWrapMode(qt.QTextOption.WrapAtWordBoundaryOrAnywhere)

        self.ui.pacsUrlLineEdit.connect("editingFinished()", self.onPacsUrlEdited)
        self.ui.checkConnectionButton.connect("clicked(bool)", self.onCheckConnection)

        table = self.ui.studiesTable
        table.setColumnCount(len(self.STUDY_COLUMNS))
        table.setHorizontalHeaderLabels([title for title, _ in self.STUDY_COLUMNS])
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().hide()
        self.studies = []
        self.ui.refreshStudiesButton.connect("clicked(bool)", self.onRefreshStudies)
        self.ui.openStudyButton.connect("clicked(bool)", self.onOpenStudy)
        table.connect("cellDoubleClicked(int,int)", lambda row, column: self.onOpenStudy())

        self.aiResult = None
        self.askedOwnRead = False
        self.ui.showMaskButton.connect("toggled(bool)", self.onShowMask)

        # Stretch so the panel content stays at the top.
        self.layout.addStretch(1)

    def cleanup(self) -> None:
        pass

    def _showStatus(self, text: str, ok: bool) -> None:
        color = "#1a7f37" if ok else "#cf222e"
        self.ui.statusTextEdit.setStyleSheet(f"QPlainTextEdit {{ color: {color}; background: transparent; }}")
        self.ui.statusTextEdit.plainText = text

    STUDY_COLUMNS = (
        ("Date", lambda s: _formatDate(s.study_date, s.study_time)),
        ("Patient", lambda s: s.patient_name.replace("^", " ")),
        ("Accession", lambda s: s.accession),
        ("Description", lambda s: s.description),
    )

    def onPacsUrlEdited(self) -> bool:
        try:
            self.ui.pacsUrlLineEdit.text = self.logic.setPacsUrl(self.ui.pacsUrlLineEdit.text)
        except dicomweb.UrlError as error:
            self._showStatus(str(error), ok=False)
            return False
        return True

    def onCheckConnection(self) -> None:
        if not self.onPacsUrlEdited():
            return
        if not self.logic.pacsUrl():
            self._showStatus(_("Set the PACS DICOMweb URL first."), ok=False)
            return
        self._showStatus(_("Connecting to {url} ...").format(url=self.logic.pacsUrl()), ok=True)
        self.ui.checkConnectionButton.enabled = False
        slicer.app.processEvents()
        try:
            # Synchronous call with a short timeout: the UI is blocked at most
            # ICHTriageLogic.CONNECTION_TIMEOUT_SECONDS.
            with slicer.util.WaitCursor():
                result = self.logic.checkConnection()
        except (dicomweb.DicomWebError, dicomweb.UrlError) as error:
            self._showStatus(_("Connection failed: {error}").format(error=error), ok=False)
        else:
            self._showStatus(dicomweb.format_result(result), ok=True)
        finally:
            self.ui.checkConnectionButton.enabled = True

    def _setStudyStatus(self, text: str, ok: bool = True) -> None:
        self.ui.studyStatusLabel.setStyleSheet("" if ok else "color: #cf222e;")
        self.ui.studyStatusLabel.text = text

    def onRefreshStudies(self) -> None:
        if not self.onPacsUrlEdited():
            return
        try:
            with slicer.util.WaitCursor():
                self.studies = self.logic.searchStudies()
        except (dicomweb.DicomWebError, dicomweb.UrlError) as error:
            self._setStudyStatus(_("Search failed: {error}").format(error=error), ok=False)
            return
        table = self.ui.studiesTable
        table.setRowCount(len(self.studies))
        for row, study in enumerate(self.studies):
            for column, (_title, value) in enumerate(self.STUDY_COLUMNS):
                table.setItem(row, column, qt.QTableWidgetItem(value(study)))
        table.resizeColumnsToContents()
        if not self.studies:
            self._setStudyStatus(_("No studies in the PACS."))
        elif len(self.studies) == 1:
            self._setStudyStatus(_("1 study."))
        else:
            self._setStudyStatus(_("{count} newest studies.").format(count=len(self.studies)))

    def selectedStudy(self):
        rows = {index.row() for index in self.ui.studiesTable.selectedIndexes()}
        return self.studies[rows.pop()] if len(rows) == 1 else None

    def onOpenStudy(self) -> None:
        study = self.selectedStudy()
        if study is None:
            self._setStudyStatus(_("Select a study first."), ok=False)
            return
        self.ui.openStudyButton.enabled = False
        self._setStudyStatus(_("Opening the study ..."))
        slicer.app.processEvents()
        try:
            with slicer.util.WaitCursor():
                timing = self.logic.openStudy(study.study_uid)
        except (dicomweb.DicomWebError, dicomweb.UrlError, contract.ContractError, RuntimeError, OSError) as error:
            self._setStudyStatus(_("Could not open the study: {error}").format(error=error), ok=False)
        else:
            self._setStudyStatus(timing.summary())
            self.loadAiResult(study.study_uid)
        finally:
            self.ui.openStudyButton.enabled = True

    def _setAiStatus(self, text: str, ok: bool = True) -> None:
        self.ui.aiStatusLabel.setStyleSheet("" if ok else "color: #cf222e;")
        self.ui.aiStatusLabel.text = text

    def loadAiResult(self, studyUid: str) -> None:
        self.aiResult = None
        self.askedOwnRead = False
        self.ui.showMaskButton.blockSignals(True)
        self.ui.showMaskButton.checked = False
        self.ui.showMaskButton.blockSignals(False)
        self.ui.showMaskButton.enabled = False
        self._setAiStatus(_("Looking for the AI result ..."))
        slicer.app.processEvents()
        try:
            with slicer.util.WaitCursor():
                self.aiResult = self.logic.loadAiResult(studyUid)
        except (dicomweb.DicomWebError, dicomweb.UrlError, contract.ContractError, RuntimeError, OSError) as error:
            # Never looks like a negative study.
            self._setAiStatus(_("No AI result: {error}").format(error=error), ok=False)
            return
        self._setAiStatus(self.aiResult.summary(), ok=self.aiResult.report is not None)
        self.ui.showMaskButton.enabled = self.aiResult.segmentation is not None

    def onShowMask(self, show: bool) -> None:
        if not self.aiResult or not self.aiResult.segmentation:
            return
        if show and not self.askedOwnRead:
            # FR6: ask before the first look, to limit automation bias. The answer goes to the log only.
            readFirst = slicer.util.confirmYesNoDisplay(_("Have you read the study yourself before looking at the AI mask?"))
            logging.info("ICH Triage: AI mask shown, read the study first: %s", "yes" if readFirst else "no")
            self.askedOwnRead = True
        self.aiResult.segmentation.GetDisplayNode().SetVisibility(show)
        self.ui.showMaskButton.text = _("Hide AI mask") if show else _("Show AI mask")


#
# ICHTriageLogic
#


class ICHTriageLogic(ScriptedLoadableModuleLogic):
    """Settings and server calls, usable without the widget.

    Settings are application-wide (QSettings), not part of the MRML scene, so
    this module has no parameter node.
    """

    PACS_URL_SETTING = "ICHTriage/PacsDicomWebUrl"
    CONNECTION_TIMEOUT_SECONDS = dicomweb.DEFAULT_TIMEOUT_SECONDS

    def __init__(self) -> None:
        ScriptedLoadableModuleLogic.__init__(self)

    def pacsUrl(self) -> str:
        value = qt.QSettings().value(self.PACS_URL_SETTING)
        return str(value) if value else ""

    def setPacsUrl(self, url: str) -> str:
        """Validate, store and return the PACS DICOMweb root URL (may be empty)."""
        normalized = dicomweb.normalize_dicomweb_url(url)
        qt.QSettings().setValue(self.PACS_URL_SETTING, normalized)
        return normalized

    def checkConnection(self, pacsUrl: str | None = None) -> dicomweb.QidoCheckResult:
        """Run a one-study QIDO-RS search on the PACS. Raises dicomweb.DicomWebError or dicomweb.UrlError."""
        return dicomweb.check_qido(pacsUrl or self.pacsUrl(), timeout=self.CONNECTION_TIMEOUT_SECONDS)

    def searchStudies(self, pacsUrl: str | None = None, limit: int = 50) -> list:
        return dicomweb.search_studies(pacsUrl or self.pacsUrl(), limit=limit, timeout=self.CONNECTION_TIMEOUT_SECONDS)

    def openStudy(self, studyUid: str, pacsUrl: str | None = None) -> "OpenTiming":
        """Download the study's CT series into the DICOM database and show it. One study at a time: the scene is cleared.

        Viewer PoC step 1 records the time from click to image, so the steps are timed.
        """
        from DICOMLib import DICOMUtils

        url = pacsUrl or self.pacsUrl()
        start = time.monotonic()
        ct = contract.pick_ct_series(dicomweb.search_series(url, studyUid, timeout=self.CONNECTION_TIMEOUT_SECONDS))
        searched = time.monotonic()
        if not slicer.dicomDatabase or not slicer.dicomDatabase.isOpen:
            raise RuntimeError(_("the Slicer DICOM database is not open; open the DICOM module once to create it"))
        # Shows its own popup on download errors and returns what it imported.
        imported = DICOMUtils.importFromDICOMWeb(dicomWebEndpoint=url, studyInstanceUID=studyUid, seriesInstanceUID=ct.series_uid)
        if ct.series_uid not in (imported or []):
            raise RuntimeError(_("the CT series could not be downloaded from the PACS"))
        downloaded = time.monotonic()
        slicer.mrmlScene.Clear()
        nodeIds = DICOMUtils.loadSeriesByUID([ct.series_uid])
        volumes = [slicer.mrmlScene.GetNodeByID(i) for i in nodeIds]
        volumes = [v for v in volumes if v and v.IsA("vtkMRMLScalarVolumeNode")]
        if not volumes:
            raise RuntimeError(_("the CT series was downloaded but Slicer could not load it as a volume"))
        slicer.util.setSliceViewerLayers(background=volumes[0], foreground=None, label=None, fit=True)
        timing = OpenTiming(searched - start, downloaded - searched, time.monotonic() - downloaded, ct.instances)
        # No patient data or UIDs in the log.
        logging.info("ICH Triage: %s", timing.summary())
        return timing

    def loadAiResult(self, studyUid: str, pacsUrl: str | None = None) -> "AiResult":
        """Download the AI SR and SEG of the open study. The SEG is loaded hidden; the SR is only read."""
        import pydicom
        from DICOMLib import DICOMUtils

        url = pacsUrl or self.pacsUrl()
        found = contract.find_ai_series(dicomweb.search_series(url, studyUid, timeout=self.CONNECTION_TIMEOUT_SECONDS))
        if found.sr is None:
            return AiResult()
        for series in (found.sr, found.seg):
            if series is not None:
                imported = DICOMUtils.importFromDICOMWeb(dicomWebEndpoint=url, studyInstanceUID=studyUid, seriesInstanceUID=series.series_uid)
                if series.series_uid not in (imported or []):
                    raise RuntimeError(_("the AI result could not be downloaded from the PACS"))
        files = slicer.dicomDatabase.filesForSeries(found.sr.series_uid)
        report = contract.parse_ai_report(pydicom.dcmread(files[0]))
        if found.seg is None:
            return AiResult(report)

        nodeIds = DICOMUtils.loadSeriesByUID([found.seg.series_uid])
        nodes = [slicer.mrmlScene.GetNodeByID(i) for i in nodeIds]
        segmentations = [n for n in nodes if n and n.IsA("vtkMRMLSegmentationNode")]
        if not segmentations:
            raise RuntimeError(_("the AI SEG was downloaded but Slicer could not load it"))
        node = segmentations[0]
        node.CreateDefaultDisplayNodes()
        node.GetDisplayNode().SetVisibility(False)
        segmentation = node.GetSegmentation()
        names = [segmentation.GetNthSegment(i).GetName() for i in range(segmentation.GetNumberOfSegments())]
        return AiResult(report, node, [n for n in names if n not in contract.SEGMENT_CODES])


class AiResult:
    def __init__(self, report=None, segmentation=None, unknownSegments=()) -> None:
        self.report = report
        self.segmentation = segmentation
        self.unknownSegments = list(unknownSegments)

    def summary(self) -> str:
        if self.report is None:
            return _("No AI result yet.")
        text = self.report.summary()
        if self.report.suspected and self.segmentation is None:
            text += " " + _("The AI mask is missing from the PACS.")
        if self.unknownSegments:
            text += " " + _("Unknown segments: {names}.").format(names=", ".join(self.unknownSegments))
        return text


class OpenTiming:
    def __init__(self, search: float, download: float, load: float, images: int | None) -> None:
        self.search, self.download, self.load, self.images = search, download, load, images

    @property
    def total(self) -> float:
        return self.search + self.download + self.load

    def summary(self) -> str:
        images = f"{self.images} images, " if self.images else ""
        return (f"Opened in {self.total:.1f} s ({images}search {self.search:.1f} s, "
                f"download {self.download:.1f} s, load {self.load:.1f} s).")


def _formatDate(date: str, time_: str) -> str:
    if len(date) != 8:
        return date
    text = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return f"{text} {time_[:2]}:{time_[2:4]}" if len(time_) >= 4 else text


#
# ICHTriageTest
#

# One synthetic study in the DICOM JSON model (PS3.18 Annex F); no real patient data.
_SAMPLE_STUDY = {
    "0020000D": {"vr": "UI", "Value": ["2.25.152043377154416372733150337017361744193"]},
    "00080061": {"vr": "CS", "Value": ["CT"]},
    "00100010": {"vr": "PN", "Value": [{"Alphabetic": "Test^Synthetic"}]},
}

_SAMPLE_CT_SERIES = {
    "0020000E": {"vr": "UI", "Value": ["2.25.302185427946154236426412360839553409766"]},
    "00080060": {"vr": "CS", "Value": ["CT"]},
    "00080070": {"vr": "LO", "Value": ["dataset import"]},
    "00201209": {"vr": "IS", "Value": [33]},
}


class _FakePacsHandler(http.server.BaseHTTPRequestHandler):
    # Set per test: True answers 200 with one study, False answers 204 No Content.
    hasStudies = True

    def do_GET(self):
        if not self.path.startswith("/rs/studies"):
            self.send_error(404)
            return
        if not type(self).hasStudies:
            self.send_response(204)
            self.end_headers()
            return
        payload = [_SAMPLE_CT_SERIES] if "/series" in self.path else [_SAMPLE_STUDY]
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", dicomweb.DICOM_JSON)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def _unusedLocalPort() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ICHTriageTest(ScriptedLoadableModuleTest):
    """Self-test, runs in the GUI (Reload and Test) or headless (--testing --no-main-window).

    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()
        self._savedPacsUrl = qt.QSettings().value(ICHTriageLogic.PACS_URL_SETTING)

    def tearDown(self):
        if self._savedPacsUrl is None:
            qt.QSettings().remove(ICHTriageLogic.PACS_URL_SETTING)
        else:
            qt.QSettings().setValue(ICHTriageLogic.PACS_URL_SETTING, self._savedPacsUrl)

    def runTest(self):
        for test in (
            self.test_ModuleRegisteredInIchCategory,
            self.test_SettingsRoundTrip,
            self.test_CheckConnectionWithStudies,
            self.test_CheckConnectionNoStudies,
            self.test_CheckConnectionRefused,
            self.test_WidgetAsksForUrlFirst,
            self.test_WidgetShowsConnectionError,
            self.test_SearchStudies,
            self.test_WidgetListsStudies,
            self.test_WidgetOpenNeedsASelection,
            self.test_WidgetStudyWithoutAiResult,
        ):
            self.setUp()
            try:
                test()
            finally:
                self.tearDown()
        self.delayDisplay("All ICHTriage tests passed")

    def _startFakePacs(self, hasStudies):
        _FakePacsHandler.hasStudies = hasStudies
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakePacsHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}/rs"

    def test_ModuleRegisteredInIchCategory(self):
        self.delayDisplay("Module is registered in category ICH")
        module = slicer.modules.ichtriage
        self.assertEqual(module.title, "ICH Triage")
        self.assertIn("ICH", list(module.categories))

    def test_SettingsRoundTrip(self):
        self.delayDisplay("Settings round trip")
        logic = ICHTriageLogic()
        qt.QSettings().remove(ICHTriageLogic.PACS_URL_SETTING)
        self.assertEqual(logic.pacsUrl(), "")

        url = "http://pacs/dcm4chee-arc/aets/DCM4CHEE/rs"
        self.assertEqual(logic.setPacsUrl(" " + url + "/ "), url)
        self.assertEqual(logic.pacsUrl(), url)
        with self.assertRaises(dicomweb.UrlError):
            logic.setPacsUrl("pacs:8080/rs")
        self.assertEqual(logic.pacsUrl(), url)
        self.assertEqual(logic.setPacsUrl(""), "")
        self.assertEqual(logic.pacsUrl(), "")

    def test_CheckConnectionWithStudies(self):
        self.delayDisplay("Check connection against a fake PACS with one study")
        server, url = self._startFakePacs(hasStudies=True)
        try:
            result = ICHTriageLogic().checkConnection(url)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((result.status, result.studies_returned), (200, 1))

    def test_CheckConnectionNoStudies(self):
        self.delayDisplay("Check connection against an empty fake PACS (204 No Content)")
        server, url = self._startFakePacs(hasStudies=False)
        try:
            result = ICHTriageLogic().checkConnection(url)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((result.status, result.studies_returned), (204, 0))

    def test_CheckConnectionRefused(self):
        self.delayDisplay("Check connection with no server reports an error without hanging")
        url = f"http://127.0.0.1:{_unusedLocalPort()}/rs"
        start = time.monotonic()
        with self.assertRaises(dicomweb.DicomWebConnectionError):
            ICHTriageLogic().checkConnection(url)
        self.assertLess(time.monotonic() - start, ICHTriageLogic.CONNECTION_TIMEOUT_SECONDS + 2)

    def test_WidgetAsksForUrlFirst(self):
        self.delayDisplay("Check connection button asks for the URL when it is empty")
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        widget.ui.pacsUrlLineEdit.text = ""
        widget.ui.checkConnectionButton.click()
        self.assertEqual(widget.ui.statusTextEdit.plainText, "Set the PACS DICOMweb URL first.")

    def test_WidgetShowsConnectionError(self):
        self.delayDisplay("Check connection button shows an error when no PACS runs")
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        widget.ui.pacsUrlLineEdit.text = f"http://127.0.0.1:{_unusedLocalPort()}/rs"
        widget.ui.checkConnectionButton.click()
        self.assertTrue(widget.ui.statusTextEdit.plainText.startswith("Connection failed:"), widget.ui.statusTextEdit.plainText)
        self.assertIn("connection refused", widget.ui.statusTextEdit.plainText)
        self.assertTrue(widget.ui.checkConnectionButton.enabled)

    def test_SearchStudies(self):
        self.delayDisplay("Study search against a fake PACS")
        server, url = self._startFakePacs(hasStudies=True)
        try:
            studies = ICHTriageLogic().searchStudies(url)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual([s.study_uid for s in studies], [_SAMPLE_STUDY["0020000D"]["Value"][0]])

    def test_WidgetListsStudies(self):
        self.delayDisplay("Refresh fills the study table")
        server, url = self._startFakePacs(hasStudies=True)
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.refreshStudiesButton.click()
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(widget.ui.studiesTable.rowCount, 1)
        self.assertEqual(widget.ui.studiesTable.item(0, 1).text(), "Test Synthetic")
        self.assertEqual(widget.ui.studyStatusLabel.text, "1 study.")

    def test_WidgetOpenNeedsASelection(self):
        self.delayDisplay("Open study asks for a selection first")
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        widget.studies = []
        widget.ui.studiesTable.setRowCount(0)
        widget.ui.openStudyButton.click()
        self.assertEqual(widget.ui.studyStatusLabel.text, "Select a study first.")

    def test_WidgetStudyWithoutAiResult(self):
        self.delayDisplay("A study without AI result says so and keeps the mask button off")
        server, url = self._startFakePacs(hasStudies=True)
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.onPacsUrlEdited()
            widget.loadAiResult(_SAMPLE_STUDY["0020000D"]["Value"][0])
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(widget.ui.aiStatusLabel.text, "No AI result yet.")
        self.assertFalse(widget.ui.showMaskButton.enabled)

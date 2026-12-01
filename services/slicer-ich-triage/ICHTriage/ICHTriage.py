import http.server
import json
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

from ICHTriageLib import dicomweb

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
This first version only stores the PACS DICOMweb address and checks the connection to it.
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

        # Stretch so the panel content stays at the top.
        self.layout.addStretch(1)

    def cleanup(self) -> None:
        pass

    def _showStatus(self, text: str, ok: bool) -> None:
        color = "#1a7f37" if ok else "#cf222e"
        self.ui.statusTextEdit.setStyleSheet(f"QPlainTextEdit {{ color: {color}; background: transparent; }}")
        self.ui.statusTextEdit.plainText = text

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


#
# ICHTriageTest
#

# One synthetic study in the DICOM JSON model (PS3.18 Annex F); no real patient data.
_SAMPLE_STUDY = {
    "0020000D": {"vr": "UI", "Value": ["2.25.152043377154416372733150337017361744193"]},
    "00080061": {"vr": "CS", "Value": ["CT"]},
    "00100010": {"vr": "PN", "Value": [{"Alphabetic": "Test^Synthetic"}]},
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
        body = json.dumps([_SAMPLE_STUDY]).encode("utf-8")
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

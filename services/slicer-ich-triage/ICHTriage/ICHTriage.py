import http.server
import json
import logging
import sys
import urllib.request
from pathlib import Path
import socket
import threading
import time

import qt
import vtk

import slicer
from slicer.i18n import tr as _
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule,
    ScriptedLoadableModuleLogic,
    ScriptedLoadableModuleTest,
    ScriptedLoadableModuleWidget,
)

from ICHTriageLib import contract, dicomweb, triageapi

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
Worklist of the newest studies with their AI state, opening a study over DICOMweb with its AI result (mask hidden until asked for), Confirm or Reject, and saving a corrected mask to the PACS.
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
        self.ui.triageUrlLineEdit.placeholderText = "http://<gateway-host>:8090/api/v1"
        self.ui.triageUrlLineEdit.text = self.logic.triageUrl()
        self.ui.triageUrlLineEdit.connect("editingFinished()", self.onTriageUrlEdited)
        self.ui.readerLineEdit.text = self.logic.reader()
        self.ui.readerLineEdit.connect("editingFinished()", lambda: self.logic.setReader(self.ui.readerLineEdit.text))

        table = self.ui.studiesTable
        table.setColumnCount(len(self.STUDY_COLUMNS))
        table.setHorizontalHeaderLabels([title for title, _ in self.STUDY_COLUMNS])
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().hide()
        self.studies = []
        self.rows = []
        self.results = {}
        self.lastSynced = {}
        self.heartbeat = triageapi.Heartbeat()
        self.triageError = ""
        self.openStudyUid = None
        self.stream = None
        self.wasPaused = None
        self.synced = False
        self.streamUp = False
        self.nextResync = 0.0
        # The event stream fills a queue in its own thread; this timer reads it on the main thread.
        self.timer = qt.QTimer()
        self.timer.setInterval(1000)
        self.timer.connect("timeout()", self.onTick)
        self.ui.refreshStudiesButton.connect("clicked(bool)", self.onRefreshStudies)
        self.ui.openStudyButton.connect("clicked(bool)", self.onOpenStudy)
        table.connect("cellDoubleClicked(int,int)", lambda row, column: self.onOpenStudy())

        self.aiResult = None
        self.askedOwnRead = False
        self.ui.showMaskButton.connect("toggled(bool)", self.onShowMask)
        self.ui.confirmButton.connect("clicked(bool)", lambda: self.onReview("CONFIRMED"))
        self.ui.rejectButton.connect("clicked(bool)", lambda: self.onReview(
            "REJECTED", reason=triageapi.reject_reason(self.results.get(self.openStudyUid)) or ""))
        self.alerted = set()
        self.ui.alertLabel.hide()
        self.fix = None
        self.savedFixUid = ""
        self.correction = None
        self.ui.showFixButton.connect("toggled(bool)", self.onShowFix)
        self.ui.correctMaskButton.connect("clicked(bool)", self.onCorrectMask)
        self.ui.saveFixButton.connect("clicked(bool)", self.onSaveFix)

        # Stretch so the panel content stays at the top.
        self.layout.addStretch(1)
        self.sceneClosedTag = slicer.mrmlScene.AddObserver(slicer.mrmlScene.EndCloseEvent, self.onSceneClosed)
        self.startEvents()

    def cleanup(self) -> None:
        self.stopEvents()
        slicer.mrmlScene.RemoveObserver(self.sceneClosedTag)

    def onSceneClosed(self, *unused) -> None:
        """A cleared scene has removed every mask: forget the open study so no button points at a removed node."""
        self.aiResult = None
        self.fix = None
        self.correction = None
        self.savedFixUid = ""
        self.openStudyUid = None
        self._setMaskButton(self.ui.showMaskButton, False, False, _("Show AI mask"))
        self._setMaskButton(self.ui.showFixButton, False, False, _("Show saved correction"))
        self.ui.correctMaskButton.enabled = False
        self.ui.saveFixButton.enabled = False
        self._setAiStatus(_("No study open."))
        self.showReview()

    @staticmethod
    def _setMaskButton(button, checked: bool, enabled: bool, text: str) -> None:
        button.blockSignals(True)
        button.checked = checked
        button.blockSignals(False)
        button.enabled = enabled
        button.text = text

    def startEvents(self) -> None:
        self.stopEvents()
        self.streamUp = False
        if self.logic.triageUrl():
            self.stream = triageapi.EventStream(self.logic.triageUrl()).start()
            self.timer.start()

    def stopEvents(self) -> None:
        self.timer.stop()
        if self.stream:
            self.stream.stop()
            self.stream = None

    def onTick(self) -> None:
        """Apply what the event stream brought (heartbeats, new results, late mask) and what a resync found."""
        updates, resync = [], False
        for _ in range(100):
            try:
                event, data = self.stream.events.get_nowait() if self.stream else (None, None)
            except Exception:  # queue.Empty
                break
            if event is None:
                break
            if event == "connected":
                resync = self.streamUp = True
            elif event == "disconnected":
                self.streamUp = False
            elif event == "heartbeat":
                self.heartbeat.beat(data)
                self.triageError = ""
            elif event in ("result", "state"):
                try:
                    result = triageapi.parse_result(data)
                except triageapi.TriageApiError as error:
                    logging.warning("ICH Triage: %s", error)
                    continue
                updates.append((event == "result", result))
        # No periodic resync while the stream is down: the Triage API is then unreachable and each call would block the panel.
        if resync or (self.streamUp and time.monotonic() >= self.nextResync):
            updates += self.resync()
        changed, unknownStudy = bool(updates), False
        for finished, result in updates:
            self.results[result.study_uid] = result
            if finished and result.priority == "CRITICAL" and result.review is None:
                self.alertCritical(result)
            unknownStudy = unknownStudy or result.study_uid not in {s.study_uid for s in self.studies}
            if result.study_uid == self.openStudyUid and result.state == "DONE" and not (self.aiResult and self.aiResult.report):
                # Late mask: the result came after the study was opened.
                self.loadAiResult(self.openStudyUid)
        paused = self.aiPaused()
        if unknownStudy and self.logic.pacsUrl():
            try:
                self.studies = self.logic.searchStudies()
            except (dicomweb.DicomWebError, dicomweb.UrlError) as error:
                logging.warning("ICH Triage: study search after a new AI result failed: %s", error)
        if changed or paused != self.wasPaused:
            self.wasPaused = paused
            self.renderWorklist()
            self.showReview()

    def _showStatus(self, text: str, ok: bool) -> None:
        color = "#1a7f37" if ok else "#cf222e"
        self.ui.statusTextEdit.setStyleSheet(f"QPlainTextEdit {{ color: {color}; background: transparent; }}")
        self.ui.statusTextEdit.plainText = text

    STUDY_COLUMNS = (
        ("AI", lambda row: row.ai_text),
        ("Date", lambda row: _formatDate(row.study.study_date, row.study.study_time)),
        ("Patient", lambda row: row.study.patient_name.replace("^", " ")),
        ("Accession", lambda row: row.study.accession),
        ("Description", lambda row: row.study.description),
    )

    def onPacsUrlEdited(self) -> bool:
        try:
            self.ui.pacsUrlLineEdit.text = self.logic.setPacsUrl(self.ui.pacsUrlLineEdit.text)
        except dicomweb.UrlError as error:
            self._showStatus(str(error), ok=False)
            return False
        return True

    def onTriageUrlEdited(self) -> bool:
        before = self.logic.triageUrl()
        try:
            self.ui.triageUrlLineEdit.text = self.logic.setTriageUrl(self.ui.triageUrlLineEdit.text)
        except dicomweb.UrlError as error:
            self._setAiService(str(error), ok=False)
            return False
        if self.logic.triageUrl() != before:
            self.heartbeat = triageapi.Heartbeat()
            self.startEvents()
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

    def _setAiService(self, text: str, ok: bool = True) -> None:
        self.ui.aiServiceLabel.setStyleSheet("" if ok else "color: #cf222e; font-weight: bold;")
        self.ui.aiServiceLabel.text = text

    def aiPaused(self) -> bool:
        return bool(self.logic.triageUrl()) and (bool(self.triageError) or self.heartbeat.paused())

    def _showAiService(self) -> None:
        if not self.logic.triageUrl():
            self._setAiService(_("No Triage API set: the worklist shows no AI state."), ok=False)
        elif self.triageError:
            self._setAiService(_("AI state unknown: {error} Studies are read in normal order.").format(error=self.triageError), ok=False)
        elif self.heartbeat.paused():
            self._setAiService(_("AI paused: studies are read in normal order."), ok=False)
        else:
            self._setAiService(_("AI running."))

    def refreshResults(self) -> None:
        """AI state of every study, from the Triage API. A failure leaves the worklist without AI state, never negative."""
        self.triageError = ""
        if not self.logic.triageUrl():
            self.results = self.lastSynced = {}
            return
        try:
            self.heartbeat.beat(self.logic.triageHealth())
            self.results = self.lastSynced = self.logic.triageResults()
            self.synced = True
        except (triageapi.TriageApiError, dicomweb.UrlError) as error:
            self.triageError = str(error)
            self.results = {}

    RESYNC_SECONDS = 60.0

    def resync(self) -> list:
        """(finished, result) for every result that changed since the last sync.

        The event stream misses what happens while it reconnects, and the Triage API can miss a database notice,
        so the module also reads the full list after each connection and every RESYNC_SECONDS. Only a result that
        finishes after an earlier sync raises the critical alert, as it would have over the stream.
        """
        self.nextResync = time.monotonic() + self.RESYNC_SECONDS
        # A failed sync empties the results, so the next one compares with the last one that worked.
        before, alertable = self.results or self.lastSynced, self.synced
        self.refreshResults()
        return [(alertable and result.state == "DONE" and getattr(before.get(uid), "state", None) != "DONE", result)
                for uid, result in self.results.items() if before.get(uid) != result]

    def alertCritical(self, result) -> None:
        """Once per study: a banner above the list, a beep and a status bar message."""
        if result.study_uid in self.alerted:
            return
        self.alerted.add(result.study_uid)
        study = next((s for s in self.studies if s.study_uid == result.study_uid), None)
        who = study.accession if study and study.accession else (result.accession or _("new study"))
        text = _("{who}: {ai}").format(who=who, ai=triageapi.ai_text(result, False))
        self.ui.alertLabel.text = text
        self.ui.alertLabel.show()
        slicer.util.showStatusMessage(text, 15000)
        qt.QApplication.beep()

    def renderWorklist(self) -> None:
        selected = self.selectedStudy()
        self.rows = triageapi.build_worklist(self.studies, self.results, paused=self.aiPaused())
        table = self.ui.studiesTable
        table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            for column, (_title, value) in enumerate(self.STUDY_COLUMNS):
                item = qt.QTableWidgetItem(value(row) if column or self.logic.triageUrl() else "")
                if column == 0 and row.result and row.result.finding == "POSITIVE" and row.result.review is None:
                    item.setForeground(qt.QBrush(qt.QColor("#cf222e")))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                if row.result and row.result.priority == "CRITICAL" and row.result.review is None:
                    item.setBackground(qt.QBrush(qt.QColor("#ffebe9")))
                table.setItem(index, column, item)
            if selected and row.study.study_uid == selected.study_uid:
                table.selectRow(index)
        table.resizeColumnsToContents()
        self._showAiService()

    def onRefreshStudies(self) -> None:
        if not self.onPacsUrlEdited() or not self.onTriageUrlEdited():
            return
        try:
            with slicer.util.WaitCursor():
                self.studies = self.logic.searchStudies()
                self.refreshResults()
        except (dicomweb.DicomWebError, dicomweb.UrlError) as error:
            self._setStudyStatus(_("Search failed: {error}").format(error=error), ok=False)
            return
        self.renderWorklist()
        if not self.studies:
            self._setStudyStatus(_("No studies in the PACS."))
        elif len(self.studies) == 1:
            self._setStudyStatus(_("1 study."))
        else:
            self._setStudyStatus(_("{count} newest studies.").format(count=len(self.studies)))

    def selectedStudy(self):
        rows = {index.row() for index in self.ui.studiesTable.selectedIndexes()}
        return self.rows[rows.pop()].study if len(rows) == 1 and self.rows else None

    def onOpenStudy(self) -> None:
        study = self.selectedStudy()
        if study is None:
            self._setStudyStatus(_("Select a study first."), ok=False)
            return
        if self.hasUnsavedCorrection() and not self.confirmDiscardCorrection():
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
            self.openStudyUid = study.study_uid
            if study.study_uid in self.alerted:
                self.ui.alertLabel.hide()
            self.loadAiResult(study.study_uid)
            self.loadCorrection(study.study_uid)
            self.showReview()
        finally:
            self.ui.openStudyButton.enabled = True

    def _setAiStatus(self, text: str, ok: bool = True) -> None:
        self.ui.aiStatusLabel.setStyleSheet("" if ok else "color: #cf222e;")
        self.ui.aiStatusLabel.text = text

    def loadAiResult(self, studyUid: str) -> None:
        self.aiResult = None
        self.askedOwnRead = False
        self.fix = None
        self.savedFixUid = ""
        self.ui.correctMaskButton.enabled = False
        self.ui.saveFixButton.enabled = False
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
        self.ui.correctMaskButton.enabled = self.aiResult.segmentation is not None

    def hasUnsavedCorrection(self) -> bool:
        return self.fix is not None and self.ui.saveFixButton.enabled

    def confirmDiscardCorrection(self) -> bool:
        return slicer.util.confirmYesNoDisplay(
            _("The correction of the open study is not saved. Open another study and discard the correction?"))

    def loadCorrection(self, studyUid: str) -> None:
        """Load the correction named by the latest CORRECTED review, hidden, and enable its button."""
        self.correction = None
        self._setMaskButton(self.ui.showFixButton, False, False, _("Show saved correction"))
        result = self.results.get(studyUid)
        if not (result and result.review and result.review.decision == "CORRECTED" and result.review.fix_series_uid):
            return
        try:
            with slicer.util.WaitCursor():
                self.correction = self.logic.loadCorrection(studyUid, result.review.fix_series_uid)
        except (dicomweb.DicomWebError, dicomweb.UrlError, RuntimeError, OSError) as error:
            self._setAiStatus(_("Saved correction not loaded: {error}").format(error=error), ok=False)
            return
        self.ui.showFixButton.enabled = True

    def onShowFix(self, show: bool) -> None:
        if self.correction is None:
            return
        if show:
            self.askOwnReadOnce()
        self.showMask(self.correction, show)
        self.ui.showFixButton.text = _("Hide saved correction") if show else _("Show saved correction")

    REJECT_TEXT = {"NO_HEMORRHAGE": _("No hemorrhage"), "MISSED_HEMORRHAGE": _("Hemorrhage missed")}

    def showReview(self) -> None:
        """AI state of the open study from the Triage API, and the Confirm and Reject buttons."""
        result = self.results.get(self.openStudyUid) if self.openStudyUid else None
        canReview = result is not None and result.state == "DONE" and not self.triageError
        reason = triageapi.reject_reason(result)
        self.ui.confirmButton.enabled = canReview
        self.ui.rejectButton.enabled = canReview and reason is not None
        self.ui.rejectButton.text = self.REJECT_TEXT.get(reason, _("Reject"))
        if self.openStudyUid is None:
            text = ""
        elif not self.logic.triageUrl():
            text = _("No Triage API set: Confirm and Reject are off.")
        else:
            text = _("Triage API: {state}.").format(state=triageapi.ai_text(result, self.aiPaused()))
            if result and result.review:
                text += " " + _("Reviewed by {reader}.").format(reader=result.review.reader.replace("^", " "))
        self.ui.reviewLabel.text = text

    def onReview(self, decision: str, fixSeriesUid: str = "", reason: str = "") -> bool:
        reader = self.ui.readerLineEdit.text.strip()
        if not reader:
            self.ui.reviewLabel.text = _("Type your name in Reader first.")
            return False
        self.logic.setReader(reader)
        try:
            result = self.logic.review(self.openStudyUid, decision, fixSeriesUid, reason)
        except (triageapi.TriageApiError, dicomweb.UrlError) as error:
            self.ui.reviewLabel.text = _("Review not saved: {error}").format(error=error)
            return False
        self.results[result.study_uid] = result
        self.renderWorklist()
        self.showReview()
        return True

    def askOwnReadOnce(self) -> None:
        # FR6: ask before the first look at the AI mask, to limit automation bias. The answer goes to the log only.
        if not self.askedOwnRead:
            readFirst = slicer.util.confirmYesNoDisplay(_("Have you read the study yourself before looking at the AI mask?"))
            logging.info("ICH Triage: AI mask shown, read the study first: %s", "yes" if readFirst else "no")
            self.askedOwnRead = True

    def onCorrectMask(self) -> None:
        if not self.aiResult or not self.aiResult.segmentation:
            return
        self.askOwnReadOnce()
        self.ui.showMaskButton.checked = False
        if self.fix is None:
            self.fix = self.logic.startCorrection(self.correction or self.aiResult.segmentation)
        self.fix.GetDisplayNode().SetVisibility(True)
        if self.correction is not None:
            self.correction.GetDisplayNode().SetVisibility(self.correction is self.fix)
        self._setMaskButton(self.ui.showFixButton, False, False, _("Show saved correction"))
        if self.correction is self.fix:
            self.correction = None
        self.savedFixUid = ""
        self.ui.saveFixButton.enabled = True
        self.ui.reviewLabel.text = _("Edit \"Radiologist correction\" in Segment Editor, then come back and click Save correction.")
        if not slicer.app.testingEnabled():
            slicer.util.selectModule("SegmentEditor")
            editor = slicer.modules.segmenteditor.widgetRepresentation().self().editor
            editor.setSegmentationNode(self.fix)
            editor.setSourceVolumeNode(self.logic.ctVolume)

    def onSaveFix(self) -> bool:
        reader = self.ui.readerLineEdit.text.strip()
        if not reader:
            self.ui.reviewLabel.text = _("Type your name in Reader first.")
            return False
        self.logic.setReader(reader)
        if not self.savedFixUid:
            try:
                with slicer.util.WaitCursor():
                    self.savedFixUid = self.logic.saveCorrection(self.fix, self.aiResult)
            except (dicomweb.DicomWebError, dicomweb.UrlError, contract.ContractError, RuntimeError, ValueError) as error:
                self.ui.reviewLabel.text = _("Correction not saved: {error}").format(error=error)
                return False
        if self.logic.triageUrl() and self.results.get(self.openStudyUid):
            if not self.onReview("CORRECTED", self.savedFixUid):
                self.ui.reviewLabel.text += " " + _("The correction is in the PACS; click Save correction to send the review again.")
                return False
        self.ui.saveFixButton.enabled = False
        self.correction = self.fix
        self._setMaskButton(self.ui.showFixButton, True, True, _("Hide saved correction"))
        if not self.logic.triageUrl():
            self.ui.reviewLabel.text = _("Correction saved to the PACS.")
        return True

    @staticmethod
    def showMask(node, show: bool) -> None:
        """Show a mask in the slice views and, as a surface, in the 3D view centred on it; or hide it everywhere."""
        if show:
            node.CreateClosedSurfaceRepresentation()
            node.GetDisplayNode().SetVisibility3D(True)
        node.GetDisplayNode().SetVisibility(show)
        layout = slicer.app.layoutManager()
        if show and layout and layout.threeDViewCount:
            layout.threeDWidget(0).threeDView().resetFocalPoint()

    def onShowMask(self, show: bool) -> None:
        if not self.aiResult or not self.aiResult.segmentation:
            return
        if show:
            self.askOwnReadOnce()
        self.showMask(self.aiResult.segmentation, show)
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
    TRIAGE_URL_SETTING = "ICHTriage/TriageApiUrl"
    READER_SETTING = "ICHTriage/Reader"
    CORRECTION_COLOR = (1.0, 0.85, 0.0)
    CONNECTION_TIMEOUT_SECONDS = dicomweb.DEFAULT_TIMEOUT_SECONDS

    def __init__(self) -> None:
        ScriptedLoadableModuleLogic.__init__(self)
        self.ctVolume = None

    def pacsUrl(self) -> str:
        value = qt.QSettings().value(self.PACS_URL_SETTING)
        return str(value) if value else ""

    def setPacsUrl(self, url: str) -> str:
        """Validate, store and return the PACS DICOMweb root URL (may be empty)."""
        normalized = dicomweb.normalize_dicomweb_url(url)
        qt.QSettings().setValue(self.PACS_URL_SETTING, normalized)
        return normalized

    def triageUrl(self) -> str:
        value = qt.QSettings().value(self.TRIAGE_URL_SETTING)
        return str(value) if value else ""

    def setTriageUrl(self, url: str) -> str:
        normalized = dicomweb.normalize_dicomweb_url(url, triageapi.WHAT)
        qt.QSettings().setValue(self.TRIAGE_URL_SETTING, normalized)
        return normalized

    def reader(self) -> str:
        value = qt.QSettings().value(self.READER_SETTING)
        return str(value) if value else ""

    def setReader(self, name: str) -> None:
        qt.QSettings().setValue(self.READER_SETTING, name.strip())

    def triageHealth(self) -> dict:
        return triageapi.get_health(self.triageUrl(), timeout=self.CONNECTION_TIMEOUT_SECONDS)

    def triageResults(self) -> dict:
        return triageapi.list_results(self.triageUrl(), timeout=self.CONNECTION_TIMEOUT_SECONDS)

    def review(self, studyUid: str, decision: str, fixSeriesUid: str = "", reason: str = ""):
        # The reader's name goes to the Triage API, never to the log.
        return triageapi.post_review(self.triageUrl(), studyUid, decision, self.reader(), fixSeriesUid,
                                     timeout=self.CONNECTION_TIMEOUT_SECONDS, reason=reason)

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
        self.ctVolume = volumes[0]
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
        if not files:
            raise RuntimeError(_('the AI report was downloaded but is not in the Slicer DICOM database'))
        report = contract.parse_ai_report(pydicom.dcmread(files[0]))
        if found.seg is None:
            return AiResult(report)

        node = self.loadHiddenSegmentation(found.seg.series_uid)
        segmentation = node.GetSegmentation()
        names = [segmentation.GetNthSegment(i).GetName() for i in range(segmentation.GetNumberOfSegments())]
        segSopUid = (slicer.dicomDatabase.instancesForSeries(found.seg.series_uid) or [""])[0]
        return AiResult(report, node, [n for n in names if n not in contract.SEGMENT_CODES], segSopUid)

    def loadHiddenSegmentation(self, seriesUid: str):
        """Load a SEG series already in the DICOM database as a hidden segmentation node.

        The SEG loader shows a temporary labelmap and a visible segmentation while it works, so no view may render
        until both are hidden: the radiologist must not see a mask before asking for it (FR6).
        """
        from DICOMLib import DICOMUtils

        slicer.app.pauseRender()
        try:
            nodeIds = DICOMUtils.loadSeriesByUID([seriesUid])
            nodes = [slicer.mrmlScene.GetNodeByID(i) for i in nodeIds]
            segmentations = [n for n in nodes if n and n.IsA("vtkMRMLSegmentationNode")]
            for node in segmentations:
                node.CreateDefaultDisplayNodes()
                node.GetDisplayNode().SetVisibility(False)
            slicer.util.setSliceViewerLayers(label=None)
        finally:
            slicer.app.resumeRender()
        if not segmentations:
            raise RuntimeError(_("the SEG was downloaded but Slicer could not load it"))
        return segmentations[0]

    def loadCorrection(self, studyUid: str, seriesUid: str, pacsUrl: str | None = None):
        """Download a saved radiologist correction unless the DICOM database has it, and load it hidden."""
        from DICOMLib import DICOMUtils

        if not slicer.dicomDatabase.filesForSeries(seriesUid):
            imported = DICOMUtils.importFromDICOMWeb(dicomWebEndpoint=pacsUrl or self.pacsUrl(),
                                                     studyInstanceUID=studyUid, seriesInstanceUID=seriesUid)
            if seriesUid not in (imported or []):
                raise RuntimeError(_("the saved correction could not be downloaded from the PACS"))
        node = self.loadHiddenSegmentation(seriesUid)
        node.SetName(_("Saved correction"))
        return node

    def startCorrection(self, source):
        """A copy of source (the AI mask or a saved correction) to edit, in its own colour; source is never changed."""
        fix = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Radiologist correction")
        fix.CreateDefaultDisplayNodes()
        if self.ctVolume:
            fix.SetReferenceImageGeometryParameterFromVolumeNode(self.ctVolume)
        segmentation = fix.GetSegmentation()
        segmentation.DeepCopy(source.GetSegmentation())
        for i in range(segmentation.GetNumberOfSegments()):
            segmentation.GetNthSegment(i).SetColor(*self.CORRECTION_COLOR)
        source.GetDisplayNode().SetVisibility(False)
        return fix

    def saveCorrection(self, fix, aiResult: "AiResult", pacsUrl: str | None = None) -> str:
        """Export the corrected mask as a SEG, make it a radiologist fix (plan 2.4) and store it. Returns its series UID."""
        import os
        import tempfile

        import numpy as np
        import pydicom
        from DICOMSegmentationPlugin import DICOMSegmentationExporter

        if fix is None or aiResult is None or aiResult.segmentation is None:
            raise RuntimeError(_("there is no corrected mask; click Correct mask first"))
        reader = self.reader()
        ai = aiResult.segmentation
        segmentation = fix.GetSegmentation()
        for i in range(segmentation.GetNumberOfSegments()):
            segmentId = segmentation.GetNthSegmentID(i)
            segment = segmentation.GetSegment(segmentId)
            same = ai.GetSegmentation().GetSegment(segmentId) is not None and np.array_equal(
                slicer.util.arrayFromSegmentBinaryLabelmap(fix, segmentId, self.ctVolume),
                slicer.util.arrayFromSegmentBinaryLabelmap(ai, segmentId, self.ctVolume))
            if not same:
                segment.SetTag("DICOM.SegmentAlgorithmType", "MANUAL")
                segment.RemoveTag("DICOM.SegmentAlgorithmName")

        exporter = DICOMSegmentationExporter(fix, contentCreatorName=reader)
        outputDir = tempfile.mkdtemp(prefix="ich-triage-fix-")
        path = os.path.join(outputDir, "fix.dcm")
        try:
            exporter.export(outputDir, "fix.dcm", {"SeriesNumber": str(contract.FIX_SERIES_NUMBER),
                                                   "SeriesDescription": "Radiologist correction"}, skipEmpty=True)
        except DICOMSegmentationExporter.NoNonEmptySegmentsFoundError:
            raise RuntimeError(_("the corrected mask is empty; use Reject when there is no hemorrhage")) from None
        finally:
            exporter.cleanup()
        ds = pydicom.dcmread(path)
        contract.apply_fix_attributes(ds, aiResult.segSopUid, reader)
        ds.save_as(path)
        with open(path, "rb") as stream:
            dicomweb.store_instances(pacsUrl or self.pacsUrl(), [stream.read()])
        os.remove(path)
        os.rmdir(outputDir)
        logging.info("ICH Triage: correction saved to the PACS")
        return str(ds.SeriesInstanceUID)


class AiResult:
    def __init__(self, report=None, segmentation=None, unknownSegments=(), segSopUid="") -> None:
        self.report = report
        self.segmentation = segmentation
        self.unknownSegments = list(unknownSegments)
        self.segSopUid = segSopUid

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


def _writeSyntheticCt(directory: str) -> str:
    """Four 16 x 16 CT slices with made-up identity, written to directory. Returns the series UID."""
    import numpy as np
    import pydicom
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

    study, series, frame = generate_uid(), generate_uid(), generate_uid()
    for k in range(4):
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
        ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, generate_uid()
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID = study, series, frame
        ds.PatientID, ds.PatientName, ds.StudyDate, ds.StudyTime = "TEST", "Test^Synthetic", "20261201", "120000"
        ds.Modality, ds.SeriesNumber, ds.InstanceNumber = "CT", 1, k + 1
        ds.ImageOrientationPatient, ds.ImagePositionPatient = [1, 0, 0, 0, 1, 0], [0, 0, 5.0 * k]
        ds.PixelSpacing, ds.SliceThickness = [1.0, 1.0], 5.0
        ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
        ds.Rows = ds.Columns = 16
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 1
        ds.RescaleIntercept, ds.RescaleSlope = 0, 1
        ds.PixelData = np.full((16, 16), 40, np.int16).tobytes()
        pydicom.dcmwrite(f"{directory}/ct{k}.dcm", ds, enforce_file_format=True)
    return series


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
            self.test_WorklistWithTriageApi,
            self.test_EventsUpdateTheWorklist,
            self.test_AiSegNeverRenderedWhileLoading,
            self.test_SavedCorrectionLoadsHiddenOnOpen,
            self.test_OpenKeepsAnUnsavedCorrection,
            self.test_FailedReviewAfterStoreRetriesOnlyTheReview,
            self.test_CorrectionIsDistinctAndNotDuplicated,
            self.test_SavedCorrectionCanBeHidden,
            self.test_CorrectingAgainStartsFromTheSavedCorrection,
            self.test_CloseSceneResetsTheOpenStudy,
            self.test_RejectNamesWhatTheAiGotWrong,
            self.test_CriticalResultRaisesAnAlert,
            self.test_ResultsMissedByTheStreamComeBack,
            self.test_AnOutageDoesNotAlertOldResultsAgain,
            self.test_ShownMaskAppearsIn3D,
        ):
            self.setUp()
            try:
                test()
            finally:
                self.tearDown()
        self.delayDisplay("All ICHTriage tests passed")

    def _startFakeTriageApi(self):
        """The fake service from tools/, or None when the module runs outside the repository."""
        tools = Path(__file__).resolve().parents[3] / "tools"
        if not (tools / "fake_triage_api.py").exists():
            return None, None
        sys.path.insert(0, str(tools))
        import fake_triage_api

        server = fake_triage_api.make_server(port=0, heartbeat=0.5)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def _post(self, url, body):
        request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=5).read()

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
        self.assertEqual(widget.ui.studiesTable.item(0, 2).text(), "Test Synthetic")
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

    def test_AiSegNeverRenderedWhileLoading(self):
        self.delayDisplay("Loading the AI SEG never lets a view render it before the radiologist asks")
        from DICOMLib import DICOMUtils

        with DICOMUtils.TemporaryDICOMDatabase():
            ct, segSeries = self._importCtAndSeg("900")

            layoutManager = slicer.app.layoutManager()
            if layoutManager is None:
                self.skipTest("needs the slice views of the main window")
            renderWindows = [layoutManager.sliceWidget(name).sliceView().renderWindow()
                             for name in layoutManager.sliceViewNames()]
            compositeNodes = slicer.util.getNodesByClass("vtkMRMLSliceCompositeNode")
            shownInARender = []

            def onRender(*_):
                if any(node.GetLabelVolumeID() for node in compositeNodes):
                    shownInARender.append("label layer")
                if any(d.GetVisibility() for d in slicer.util.getNodesByClass("vtkMRMLSegmentationDisplayNode")):
                    shownInARender.append("segmentation")

            observers = [(w, w.AddObserver(vtk.vtkCommand.EndEvent, onRender)) for w in renderWindows]
            try:
                segmentation = ICHTriageLogic().loadHiddenSegmentation(segSeries)
                slicer.util.forceRenderAllViews()
            finally:
                for window, tag in observers:
                    window.RemoveObserver(tag)

        self.assertFalse(segmentation.GetDisplayNode().GetVisibility())
        self.assertEqual(shownInARender, [])

    def _importCtAndSeg(self, seriesNumber):
        """Import a synthetic CT and a SEG of it into the open DICOM database and show the CT. Returns (CT node, SEG series UID)."""
        import os
        import tempfile

        import numpy as np
        import pydicom
        from DICOMLib import DICOMUtils
        from DICOMSegmentationPlugin import DICOMSegmentationExporter

        ctDir, segDir = tempfile.mkdtemp(), tempfile.mkdtemp()
        ctSeries = _writeSyntheticCt(ctDir)
        DICOMUtils.importDicom(ctDir)
        ct = slicer.mrmlScene.GetNodeByID(DICOMUtils.loadSeriesByUID([ctSeries])[0])
        slicer.util.setSliceViewerLayers(background=ct, foreground=None, label=None, fit=True)
        mask = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode")
        mask.SetReferenceImageGeometryParameterFromVolumeNode(ct)
        segmentId = mask.GetSegmentation().AddEmptySegment("Hemorrhage")
        array = np.zeros(slicer.util.arrayFromVolume(ct).shape, np.uint8)
        array[1:3, 4:10, 4:10] = 1
        slicer.util.updateSegmentBinaryLabelmapFromArray(array, mask, segmentId, ct)
        exporter = DICOMSegmentationExporter(mask)
        exporter.export(segDir, "seg.dcm", {"SeriesNumber": seriesNumber})
        exporter.cleanup()
        slicer.mrmlScene.RemoveNode(mask)
        DICOMUtils.importDicom(segDir)
        return ct, str(pydicom.dcmread(os.path.join(segDir, "seg.dcm")).SeriesInstanceUID)

    def test_SavedCorrectionLoadsHiddenOnOpen(self):
        self.delayDisplay("A study reviewed as CORRECTED opens with the saved correction, hidden until asked for")
        from DICOMLib import DICOMUtils

        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        with DICOMUtils.TemporaryDICOMDatabase():
            ct, fixSeries = self._importCtAndSeg("950")
            widget.logic.ctVolume = ct
            widget.results[uid] = triageapi.StudyResult(uid, "DONE", "POSITIVE",
                                                        review=triageapi.Review("CORRECTED", "Test^Reader", "", fixSeries))
            widget.askedOwnRead = False
            try:
                widget.loadCorrection(uid)
                self.assertTrue(widget.ui.showFixButton.enabled)
                self.assertFalse(widget.correction.GetDisplayNode().GetVisibility())
                widget.ui.showFixButton.click()
                self.assertTrue(widget.askedOwnRead)
                self.assertTrue(widget.correction.GetDisplayNode().GetVisibility())
                self.assertEqual(widget.ui.showFixButton.text, "Hide saved correction")

                widget.results[uid] = triageapi.StudyResult(uid, "DONE", "POSITIVE",
                                                            review=triageapi.Review("CONFIRMED", "Test^Reader"))
                widget.loadCorrection(uid)
                self.assertFalse(widget.ui.showFixButton.enabled)
                self.assertIsNone(widget.correction)
            finally:
                widget.results.pop(uid, None)

    def test_OpenKeepsAnUnsavedCorrection(self):
        self.delayDisplay("Open asks before it discards a correction that is not saved")
        import types

        study = types.SimpleNamespace(study_uid=_SAMPLE_STUDY["0020000D"]["Value"][0])
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        opened = []
        widget.selectedStudy = lambda: study
        widget.logic.openStudy = lambda studyUid: opened.append(studyUid)
        widget.confirmDiscardCorrection = lambda: False
        try:
            widget.fix = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Radiologist correction")
            widget.ui.saveFixButton.enabled = True
            widget.ui.openStudyButton.click()
            self.assertEqual(opened, [])
            self.assertIsNotNone(slicer.mrmlScene.GetNodeByID(widget.fix.GetID()))
            self.assertTrue(widget.ui.saveFixButton.enabled)
        finally:
            del widget.selectedStudy, widget.logic.openStudy, widget.confirmDiscardCorrection
            widget.fix = None
            widget.ui.saveFixButton.enabled = False

    def test_FailedReviewAfterStoreRetriesOnlyTheReview(self):
        self.delayDisplay("A correction stored in the PACS whose review failed is reviewed again without a second SEG")
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        stored, reviews = [], []

        def review(studyUid, decision, fixSeriesUid="", reason=""):
            reviews.append((decision, fixSeriesUid))
            if len(reviews) == 1:
                raise triageapi.TriageApiError("the Triage API did not answer")
            return triageapi.StudyResult(studyUid, "DONE", "POSITIVE", review=triageapi.Review(decision, "Test^Reader", "", fixSeriesUid))

        widget.logic.saveCorrection = lambda fix, aiResult: stored.append(fix) or "2.25.7"
        widget.logic.review = review
        widget.logic.triageUrl = lambda: "http://127.0.0.1:1/api/v1"
        try:
            widget.openStudyUid = uid
            widget.results[uid] = triageapi.StudyResult(uid, "DONE", "POSITIVE")
            widget.fix = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Radiologist correction")
            widget.ui.readerLineEdit.text = "Test^Reader"
            widget.ui.saveFixButton.enabled = True
            self.assertFalse(widget.onSaveFix())
            self.assertTrue(widget.ui.saveFixButton.enabled)
            self.assertTrue(widget.onSaveFix())
            self.assertEqual(len(stored), 1)
            self.assertEqual(reviews, [("CORRECTED", "2.25.7"), ("CORRECTED", "2.25.7")])
            self.assertFalse(widget.ui.saveFixButton.enabled)
        finally:
            del widget.logic.saveCorrection, widget.logic.review, widget.logic.triageUrl
            widget.openStudyUid = None
            widget.results.pop(uid, None)
            widget.fix = None

    def _widgetWithAiMask(self):
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        ai = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "AI hemorrhage")
        ai.CreateDefaultDisplayNodes()
        ai.GetSegmentation().AddEmptySegment("Hemorrhage", "Hemorrhage", [0.5, 0.7, 0.5])
        ai.GetDisplayNode().SetVisibility(False)
        widget.aiResult = AiResult(None, ai)
        widget.askedOwnRead = True
        widget.ui.showMaskButton.enabled = True
        widget.ui.correctMaskButton.enabled = True
        return widget, ai

    def test_CorrectionIsDistinctAndNotDuplicated(self):
        self.delayDisplay("The correction has its own colour, Correct mask twice edits the same copy, Show AI mask still works")
        widget, ai = self._widgetWithAiMask()
        try:
            widget.ui.correctMaskButton.click()
            fix = widget.fix
            self.assertNotEqual(fix.GetSegmentation().GetNthSegment(0).GetColor(), ai.GetSegmentation().GetNthSegment(0).GetColor())
            widget.ui.correctMaskButton.click()
            self.assertIs(widget.fix, fix)
            self.assertEqual(len(slicer.util.getNodes("Radiologist correction*")), 1)
            widget.ui.showMaskButton.checked = True
            self.assertTrue(ai.GetDisplayNode().GetVisibility())
            widget.ui.showMaskButton.checked = False
            self.assertFalse(ai.GetDisplayNode().GetVisibility())
        finally:
            widget.aiResult, widget.fix = None, None
            widget.ui.saveFixButton.enabled = False

    def test_SavedCorrectionCanBeHidden(self):
        self.delayDisplay("After Save correction the correction is shown and its button hides it")
        widget, ai = self._widgetWithAiMask()
        widget.logic.saveCorrection = lambda fix, aiResult: "2.25.8"
        widget.logic.triageUrl = lambda: ""
        try:
            widget.ui.readerLineEdit.text = "Test^Reader"
            widget.ui.correctMaskButton.click()
            self.assertTrue(widget.onSaveFix())
            self.assertIs(widget.correction, widget.fix)
            self.assertTrue(widget.ui.showFixButton.enabled and widget.ui.showFixButton.checked)
            widget.ui.showFixButton.checked = False
            self.assertFalse(widget.fix.GetDisplayNode().GetVisibility())
        finally:
            del widget.logic.saveCorrection, widget.logic.triageUrl
            widget.aiResult, widget.fix, widget.correction = None, None, None

    def test_ShownMaskAppearsIn3D(self):
        self.delayDisplay("Show AI mask and Show saved correction also draw the mask in the 3D view")
        widget, ai = self._widgetWithAiMask()
        saved = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Saved correction")
        saved.CreateDefaultDisplayNodes()
        saved.GetSegmentation().AddEmptySegment("Hemorrhage")
        saved.GetDisplayNode().SetVisibility(False)
        widget.correction = saved
        surface = slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        try:
            widget.ui.showMaskButton.checked = True
            self.assertTrue(ai.GetSegmentation().ContainsRepresentation(surface))
            self.assertTrue(ai.GetDisplayNode().GetVisibility3D())
            widget.onShowFix(True)
            self.assertTrue(saved.GetSegmentation().ContainsRepresentation(surface))
            widget.ui.showMaskButton.checked = False
            self.assertFalse(ai.GetDisplayNode().GetVisibility())
        finally:
            widget.aiResult, widget.fix, widget.correction = None, None, None

    def test_CorrectingAgainStartsFromTheSavedCorrection(self):
        self.delayDisplay("Correct mask on a study with a saved correction edits a copy of that correction")
        widget, ai = self._widgetWithAiMask()
        saved = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Saved correction")
        saved.CreateDefaultDisplayNodes()
        saved.GetSegmentation().AddEmptySegment("Hemorrhage")
        saved.GetSegmentation().AddEmptySegment("Edge")
        widget.correction = saved
        try:
            widget.ui.correctMaskButton.click()
            self.assertEqual(widget.fix.GetSegmentation().GetNumberOfSegments(), 2)
            self.assertFalse(saved.GetDisplayNode().GetVisibility())
        finally:
            widget.aiResult, widget.fix, widget.correction = None, None, None
            widget.ui.saveFixButton.enabled = False

    def test_CloseSceneResetsTheOpenStudy(self):
        self.delayDisplay("Close scene leaves no button pointing at a removed mask")
        widget, ai = self._widgetWithAiMask()
        widget.openStudyUid = "2.25.1"
        slicer.mrmlScene.Clear()
        self.assertIsNone(widget.aiResult)
        self.assertIsNone(widget.openStudyUid)
        self.assertFalse(widget.ui.showMaskButton.enabled)
        self.assertFalse(widget.ui.correctMaskButton.enabled)
        widget.onShowMask(True)

    def test_RejectNamesWhatTheAiGotWrong(self):
        self.delayDisplay("Reject reads No hemorrhage on a positive and Hemorrhage missed on a negative")
        triage, root = self._startFakeTriageApi()
        if triage is None:
            self.delayDisplay("tools/fake_triage_api.py not found, skipped")
            return
        pacs, url = self._startFakePacs(hasStudies=True)
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.triageUrlLineEdit.text = root + "/api/v1"
            widget.ui.readerLineEdit.text = "Test^Reader"
            for finding, label, reason in (("POSITIVE", "No hemorrhage", "NO_HEMORRHAGE"),
                                           ("NEGATIVE", "Hemorrhage missed", "MISSED_HEMORRHAGE")):
                self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "DONE", "finding": finding,
                                                    "review": None})
                widget.ui.refreshStudiesButton.click()
                widget.openStudyUid = uid
                widget.showReview()
                self.assertEqual(widget.ui.rejectButton.text, label)
                widget.ui.rejectButton.click()
                self.assertEqual(widget.results[uid].review.reason, reason)
        finally:
            widget.openStudyUid = None
            widget.ui.triageUrlLineEdit.text = ""
            widget.onTriageUrlEdited()
            for server in (pacs, triage):
                server.shutdown()
                server.server_close()

    def test_CriticalResultRaisesAnAlert(self):
        self.delayDisplay("A critical result goes to the top of the list and raises an alert once")
        triage, root = self._startFakeTriageApi()
        if triage is None:
            self.delayDisplay("tools/fake_triage_api.py not found, skipped")
            return
        pacs, url = self._startFakePacs(hasStudies=True)
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.triageUrlLineEdit.text = root + "/api/v1"
            widget.ui.refreshStudiesButton.click()
            widget.timer.stop()  # the test drives onTick itself
            self.assertTrue(widget.ui.alertLabel.isHidden())
            self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "DONE", "finding": "POSITIVE",
                                                "priority": "CRITICAL", "totalVolumeMl": 45.0,
                                                "volumesMl": {"IPH": 43.0, "EDH": 2.0}})
            self.assertTrue(self._tickUntil(widget, lambda: not widget.ui.alertLabel.isHidden()))
            self.assertIn("Critical", widget.ui.alertLabel.text)
            self.assertIn("45.0 mL", widget.ui.alertLabel.text)
            self.assertTrue(widget.ui.studiesTable.item(0, 0).text().startswith("Critical"))
            widget.ui.alertLabel.hide()
            widget.onTick()
            self.assertTrue(widget.ui.alertLabel.isHidden())
        finally:
            widget.ui.alertLabel.hide()
            widget.ui.triageUrlLineEdit.text = ""
            widget.onTriageUrlEdited()
            for server in (pacs, triage):
                server.shutdown()
                server.server_close()

    def test_WorklistWithTriageApi(self):
        self.delayDisplay("Worklist with the AI state, AI paused, and Confirm")
        triage, root = self._startFakeTriageApi()
        if triage is None:
            self.delayDisplay("tools/fake_triage_api.py not found, skipped")
            return
        pacs, url = self._startFakePacs(hasStudies=True)
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "DONE", "finding": "POSITIVE",
                                                "priority": "URGENT", "totalVolumeMl": 12.0})
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.triageUrlLineEdit.text = root + "/api/v1"
            widget.ui.refreshStudiesButton.click()
            self.assertEqual(widget.ui.studiesTable.item(0, 0).text(), "Hemorrhage suspected, 12.0 mL")
            self.assertEqual(widget.ui.aiServiceLabel.text, "AI running.")

            widget.openStudyUid = uid
            widget.showReview()
            self.assertTrue(widget.ui.confirmButton.enabled)
            widget.ui.readerLineEdit.text = "Test^Reader"
            widget.ui.confirmButton.click()
            self.assertEqual(widget.results[uid].review.decision, "CONFIRMED")
            self.assertEqual(widget.ui.studiesTable.item(0, 0).text(), "Hemorrhage suspected, 12.0 mL (confirmed)")

            self._post(root + "/fake/pause", {})
            widget.ui.refreshStudiesButton.click()
            self.assertEqual(widget.ui.aiServiceLabel.text, "AI paused: studies are read in normal order.")
        finally:
            widget.openStudyUid = None
            widget.ui.triageUrlLineEdit.text = ""
            widget.onTriageUrlEdited()
            for server in (pacs, triage):
                server.shutdown()
                server.server_close()

    def _tickUntil(self, widget, condition, seconds=5.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            widget.onTick()
            if condition():
                return True
            time.sleep(0.1)
        return False

    def test_AnOutageDoesNotAlertOldResultsAgain(self):
        self.delayDisplay("After the Triage API was unreachable for a while, only new results raise the critical alert")
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        old = triageapi.StudyResult("2.25.77", "DONE", "POSITIVE", "CRITICAL", 45.0)
        saved = (widget.results, widget.synced, widget.triageError)
        widget.results, widget.synced = {old.study_uid: old}, True
        widget.logic.triageUrl = lambda: "http://127.0.0.1:9/api/v1"
        widget.logic.triageHealth = lambda: {"worker": "up", "inference": "up"}
        try:
            widget.logic.triageResults = lambda: {old.study_uid: old}
            self.assertEqual(widget.resync(), [])
            widget.logic.triageResults = lambda: (_ for _ in ()).throw(triageapi.TriageApiError("down"))
            widget.resync()
            widget.logic.triageResults = lambda: {old.study_uid: old}
            self.assertFalse(any(finished for finished, _ in widget.resync()))
        finally:
            del widget.logic.triageUrl, widget.logic.triageHealth, widget.logic.triageResults
            widget.results, widget.synced, widget.triageError = saved

    def test_ResultsMissedByTheStreamComeBack(self):
        self.delayDisplay("A result sent while the event stream was down, or never announced, still reaches the list")
        triage, root = self._startFakeTriageApi()
        if triage is None:
            self.delayDisplay("tools/fake_triage_api.py not found, skipped")
            return
        pacs, url = self._startFakePacs(hasStudies=True)
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.triageUrlLineEdit.text = root + "/api/v1"
            widget.ui.refreshStudiesButton.click()
            widget.timer.stop()  # the test drives onTick itself
            widget.alerted.clear()  # the critical alert test raised it for the same study
            widget.stream.stop()
            self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "DONE", "finding": "POSITIVE",
                                                "priority": "CRITICAL", "totalVolumeMl": 45.0})
            widget.startEvents()
            widget.timer.stop()
            self.assertTrue(self._tickUntil(widget, lambda: not widget.ui.alertLabel.isHidden()))
            self.assertTrue(widget.ui.studiesTable.item(0, 0).text().startswith("Critical"))

            triage.store.results[uid] = {**triage.store.results[uid], "totalVolumeMl": 50.0}
            widget.nextResync = 0.0
            self.assertTrue(self._tickUntil(widget, lambda: "50.0 mL" in widget.ui.studiesTable.item(0, 0).text()))
        finally:
            widget.ui.alertLabel.hide()
            widget.ui.triageUrlLineEdit.text = ""
            widget.onTriageUrlEdited()
            for server in (pacs, triage):
                server.shutdown()
                server.server_close()

    def test_EventsUpdateTheWorklist(self):
        self.delayDisplay("A result arriving later updates the list; no heartbeat means AI paused")
        triage, root = self._startFakeTriageApi()
        if triage is None:
            self.delayDisplay("tools/fake_triage_api.py not found, skipped")
            return
        pacs, url = self._startFakePacs(hasStudies=True)
        uid = _SAMPLE_STUDY["0020000D"]["Value"][0]
        widget = slicer.modules.ichtriage.widgetRepresentation().self()
        try:
            widget.ui.pacsUrlLineEdit.text = url
            widget.ui.triageUrlLineEdit.text = root + "/api/v1"
            widget.ui.refreshStudiesButton.click()
            widget.timer.stop()  # the test drives onTick itself
            self.assertEqual(widget.ui.studiesTable.item(0, 0).text(), "AI not run yet")

            self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "RUNNING"})
            self.assertTrue(self._tickUntil(widget, lambda: widget.ui.studiesTable.item(0, 0).text() == "AI running"))
            self._post(root + "/fake/studies", {"studyInstanceUid": uid, "state": "DONE", "finding": "NEGATIVE"})
            self.assertTrue(self._tickUntil(widget, lambda: widget.ui.studiesTable.item(0, 0).text() == "No hemorrhage found"))

            widget.heartbeat.timeout = 1.0
            self._post(root + "/fake/pause", {})
            self.assertTrue(self._tickUntil(widget, lambda: widget.ui.aiServiceLabel.text.startswith("AI paused")))
            self._post(root + "/fake/resume", {})
            self.assertTrue(self._tickUntil(widget, lambda: widget.ui.aiServiceLabel.text == "AI running."))
        finally:
            widget.ui.triageUrlLineEdit.text = ""
            widget.onTriageUrlEdited()
            for server in (pacs, triage):
                server.shutdown()
                server.server_close()

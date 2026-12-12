import React, { useEffect, useState } from 'react';
import { Button, Input } from '@ohif/ui-next';
import { aiText, rejectReason, reportLines, reviewText } from './triage';
import { findSeries, showSegmentation } from './aiSeries';
import { useTriage } from './useTriage';

const READER_KEY = 'ichTriage.reader';
const REJECT_LABEL = { NO_HEMORRHAGE: 'No hemorrhage', MISSED_HEMORRHAGE: 'Hemorrhage missed' };

function useOpenStudy(displaySetService) {
  const studyOf = () => displaySetService.getActiveDisplaySets()[0]?.StudyInstanceUID || null;
  const [studyUid, setStudyUid] = useState(studyOf);
  const [, setSeriesCount] = useState(0);
  useEffect(() => {
    const update = () => {
      setStudyUid(studyOf());
      setSeriesCount(displaySetService.getActiveDisplaySets().length);
    };
    const subscriptions = [displaySetService.EVENTS.DISPLAY_SETS_ADDED, displaySetService.EVENTS.DISPLAY_SETS_CHANGED]
      .map(event => displaySetService.subscribe(event, update));
    return () => subscriptions.forEach(subscription => subscription.unsubscribe());
  }, [displaySetService]);
  return studyUid;
}

/** The read-first question (FR6), asked once per study before the first look at a mask; the answer goes to the
 * browser console only, as the Slicer module logs it. */
function askOwnReadOnce(asked, studyUid) {
  if (asked.has(studyUid)) {
    return;
  }
  asked.add(studyUid);
  const readFirst = window.confirm('Have you read the study yourself before looking at the AI mask?');
  console.info(`ICH Triage: AI mask shown, read the study first: ${readFirst ? 'yes' : 'no'}`);
}

const askedOwnRead = new Set<string>();

function MaskButton({ label, servicesManager, studyUid, displaySet }) {
  const [shown, setShown] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => setShown(false), [studyUid, displaySet]);
  if (!displaySet) {
    return null;
  }
  const toggle = async () => {
    const show = !shown;
    if (show) {
      askOwnReadOnce(askedOwnRead, studyUid);
    }
    try {
      await showSegmentation(servicesManager, displaySet, show);
      setShown(show);
      setError('');
    } catch (e) {
      setError(`Mask not shown: ${e.message || e}`);
    }
  };
  return (
    <div>
      <Button
        variant={shown ? 'default' : 'secondary'}
        className="w-full"
        onClick={toggle}
      >
        {shown ? `Hide ${label}` : `Show ${label}`}
      </Button>
      {error && <div className="mt-1 text-xs text-red-400">{error}</div>}
    </div>
  );
}

/**
 * The ICH Triage panel: the AI result of the open study and the content of its AI SR, the radiologist's review,
 * the AI mask and the saved correction (view only), and Confirm or Reject. Correcting the mask stays in 3D Slicer.
 */
export function IchTriagePanel({ servicesManager, store }) {
  useTriage(store);
  const { displaySetService } = servicesManager.services;
  const studyUid = useOpenStudy(displaySetService);
  const [reader, setReader] = useState(() => localStorage.getItem(READER_KEY) || '');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => setMessage(''), [studyUid]);

  const result = studyUid ? store.result(studyUid) : null;
  const paused = store.paused();
  const reason = rejectReason(result);
  const canReview = result?.state === 'DONE' && !store.error && !busy;
  const aiMask = findSeries(displaySetService, result?.segSeriesInstanceUid);
  const fixUid = result?.review?.decision === 'CORRECTED' ? result.review.fixSeriesUid : '';
  const fix = findSeries(displaySetService, fixUid);
  const maskMissing = Boolean(result?.segSeriesInstanceUid) && !aiMask;

  const review = async (decision, rejectAs = '') => {
    const name = reader.trim();
    if (!name) {
      setMessage('Type your name in Reader first.');
      return;
    }
    localStorage.setItem(READER_KEY, name);
    setBusy(true);
    try {
      await store.review(studyUid, decision, name, rejectAs);
      setMessage('');
    } catch (e) {
      setMessage(`Review not saved: ${e.message || e}`);
    } finally {
      setBusy(false);
    }
  };

  const service = store.error
    ? `AI state unknown: ${store.error} Studies are read in normal order.`
    : paused
      ? 'AI paused: studies are read in normal order.'
      : 'AI running.';

  return (
    <div className="text-foreground flex flex-col gap-3 p-3 text-sm">
      <div className={paused ? 'font-semibold text-red-400' : 'text-muted-foreground'}>{service}</div>
      {!studyUid ? (
        <div>No study open.</div>
      ) : (
        <>
          <div>
            <div className="text-muted-foreground text-xs uppercase">AI result</div>
            <div className={result?.priority === 'CRITICAL' && !result.review ? 'font-semibold text-red-400' : ''}>
              {result ? aiText(result, paused) : 'The AI never received this study.'}
            </div>
            {result?.error && <div className="text-muted-foreground text-xs">{result.error}</div>}
          </div>
          {reportLines(result).length > 0 && (
            <div>
              <div className="text-muted-foreground text-xs uppercase">AI report (SR)</div>
              {reportLines(result).map(line => (
                <div key={line}>{line}</div>
              ))}
            </div>
          )}
          <MaskButton
            label="AI mask"
            servicesManager={servicesManager}
            studyUid={studyUid}
            displaySet={aiMask}
          />
          {maskMissing && (
            <Button
              variant="secondary"
              onClick={() => window.location.reload()}
            >
              The AI mask came after the study was opened: reload
            </Button>
          )}
          <MaskButton
            label="saved correction"
            servicesManager={servicesManager}
            studyUid={studyUid}
            displaySet={fix}
          />
          <div>
            <div className="text-muted-foreground text-xs uppercase">Review</div>
            <div>{reviewText(result) || 'No AI result to review yet.'}</div>
          </div>
          <label className="flex flex-col gap-1">
            <span className="text-muted-foreground text-xs uppercase">Reader</span>
            <Input
              value={reader}
              onChange={event => setReader(event.target.value)}
              placeholder="Your name"
            />
          </label>
          <div className="flex gap-2">
            <Button
              className="flex-1"
              disabled={!canReview}
              onClick={() => review('CONFIRMED')}
            >
              Confirm
            </Button>
            <Button
              className="flex-1"
              variant="secondary"
              disabled={!canReview || !reason}
              onClick={() => review('REJECTED', reason)}
            >
              {REJECT_LABEL[reason] || 'Reject'}
            </Button>
          </div>
          {message && <div className="text-red-400">{message}</div>}
          <div className="text-muted-foreground text-xs">Correcting the mask is done in 3D Slicer.</div>
        </>
      )}
    </div>
  );
}

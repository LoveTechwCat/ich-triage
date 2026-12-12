/**
 * The ICH Triage state of the web viewer, without React: the wording and order of the Slicer module's worklist,
 * the AI heartbeat, and a store fed by the Triage API event stream and a full resync after each connection and
 * every minute. The worklist built on it stands in for the hospital RIS worklist, which the project does not have.
 */

export const HEARTBEAT_TIMEOUT_MS = 45_000;
export const RESYNC_MS = 60_000;

const REVIEW_NOTE = { NO_HEMORRHAGE: 'no hemorrhage', MISSED_HEMORRHAGE: 'hemorrhage missed' };
const REVIEW_LINE = {
  CONFIRMED: 'Confirmed by',
  CORRECTED: 'Corrected by',
  NO_HEMORRHAGE: 'No hemorrhage, by',
  MISSED_HEMORRHAGE: 'Hemorrhage missed, by',
};

const ml = value => `${Number(value).toFixed(1)}`;
const subtypes = result =>
  Object.entries(result.volumesMl || {}).filter(([code, volume]) => code !== 'HEMORRHAGE' && volume > 0);
const readerName = reader => (reader || '').replace('^', ' ').trim();

/** Text of the AI column. Nothing here may read like a negative study unless the AI said so. */
export function aiText(result, paused) {
  if (!result || result.state === 'QUEUED' || result.state === 'RUNNING') {
    if (paused) {
      return 'AI paused';
    }
    return !result ? 'AI not run yet' : result.state === 'QUEUED' ? 'AI queued' : 'AI running';
  }
  let text;
  if (result.state === 'FAILED') {
    text = 'No AI result';
  } else if (result.state === 'SKIPPED') {
    text = 'Not analysable';
  } else if (result.finding === 'POSITIVE') {
    const volumes = Object.values(result.volumesMl || {});
    const known = result.totalVolumeMl != null || volumes.length > 0;
    const total = result.totalVolumeMl ?? volumes.reduce((sum, volume) => sum + volume, 0);
    text = known ? `Hemorrhage suspected, ${ml(total)} mL` : 'Hemorrhage suspected';
    const parts = subtypes(result).map(([code, volume]) => `${code} ${ml(volume)}`);
    if (parts.length) {
      text += ` (${parts.join(', ')})`;
    }
    if (result.priority === 'CRITICAL') {
      text = 'Critical: ' + text[0].toLowerCase() + text.slice(1);
    }
  } else if (result.finding === 'NEGATIVE') {
    text = 'No hemorrhage found';
  } else {
    text = 'AI result without a finding';
  }
  if (result.review) {
    text += ` (${REVIEW_NOTE[result.review.reason] || result.review.decision.toLowerCase()})`;
  }
  return text;
}

/** What a Reject means for this result: a positive without hemorrhage, or a negative that missed one. */
export function rejectReason(result) {
  if (!result || result.state !== 'DONE') {
    return null;
  }
  return { POSITIVE: 'NO_HEMORRHAGE', NEGATIVE: 'MISSED_HEMORRHAGE' }[result.finding] || null;
}

/** Worklist order: unconfirmed critical studies, then the other unconfirmed positives, then everything else. The
 * AI only moves a study up, never down. */
export function rank(result) {
  const raised = result && result.state === 'DONE' && result.finding === 'POSITIVE' && !result.review;
  if (!raised) {
    return 2;
  }
  return result.priority === 'CRITICAL' ? 0 : 1;
}

export function reviewText(result) {
  if (!result || result.state !== 'DONE') {
    return '';
  }
  const review = result.review;
  if (!review) {
    return 'Not reviewed';
  }
  return `${REVIEW_LINE[review.reason] || REVIEW_LINE[review.decision] || review.decision} ${readerName(review.reader)}`;
}

/** The content of the AI SR (TID 1500): each segment's volume, the total, "ICH suspected" and the model. */
export function reportLines(result) {
  if (!result || result.state !== 'DONE') {
    return [];
  }
  return [
    ...subtypes(result).map(([code, volume]) => `${code}: ${ml(volume)} mL`),
    `Total: ${ml(result.totalVolumeMl ?? 0)} mL`,
    `ICH suspected: ${result.finding === 'POSITIVE' ? 'yes' : 'no'}`,
    `Model: ${result.modelVersion || 'unknown'}`,
  ];
}

/** AI paused when the last heartbeat is older than the timeout, or it said the worker or inference is down. */
export class Heartbeat {
  constructor(timeoutMs = HEARTBEAT_TIMEOUT_MS, clock = () => Date.now()) {
    this.timeoutMs = timeoutMs;
    this.clock = clock;
    this.last = null;
    this.up = false;
  }

  beat(health) {
    this.last = this.clock();
    this.up = Boolean(health) && health.worker === 'up' && (health.inference ?? 'up') === 'up';
  }

  paused() {
    return this.last === null || this.clock() - this.last > this.timeoutMs || !this.up;
  }
}

/**
 * AI results by StudyInstanceUID. `api` is the Triage API client (triageApi.js); `onCritical` is called once per
 * study for a critical result that finishes while the store runs.
 */
export class TriageStore {
  constructor(api, { onCritical = () => {}, clock = () => Date.now(), resyncMs = RESYNC_MS } = {}) {
    this.api = api;
    this.onCritical = onCritical;
    this.clock = clock;
    this.resyncMs = resyncMs;
    this.heartbeat = new Heartbeat(HEARTBEAT_TIMEOUT_MS, clock);
    this.results = new Map();
    this.lastSynced = new Map();
    this.synced = false;
    this.error = '';
    this.streamUp = false;
    this.nextResync = 0;
    this.alerted = new Set();
    this.listeners = new Set();
    this.version = 0;
    this.stream = null;
  }

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Changes on every update, for React's useSyncExternalStore. */
  getVersion() {
    return this.version;
  }

  changed() {
    this.version++;
    this.listeners.forEach(listener => listener());
  }

  result(studyUid) {
    return this.results.get(studyUid) || null;
  }

  paused() {
    return Boolean(this.error) || this.heartbeat.paused();
  }

  start() {
    this.stream = this.api.openEvents((event, data) => this.onEvent(event, data));
  }

  stop() {
    this.stream?.close();
    this.stream = null;
  }

  onEvent(event, data) {
    if (event === 'connected') {
      this.streamUp = true;
      return this.resync();
    }
    if (event === 'disconnected') {
      this.streamUp = false;
    } else if (event === 'heartbeat') {
      this.heartbeat.beat(data);
      this.error = '';
    } else if ((event === 'result' || event === 'state') && data?.studyInstanceUid) {
      this.apply(event === 'result', data);
    }
    this.changed();
  }

  /** Called every few seconds: resync once a minute while the stream is up. While it is down the Triage API is
   * unreachable, so the event stream's reconnect triggers the resync instead. */
  async tick() {
    if (this.streamUp && this.clock() >= this.nextResync) {
      await this.resync();
    }
  }

  /** Read the full list. Only a result that finishes after an earlier sync raises the critical alert; a failed
   * sync empties the results, so the next one compares with the last one that worked. */
  async resync() {
    this.nextResync = this.clock() + this.resyncMs;
    const before = this.results.size ? this.results : this.lastSynced;
    const alertable = this.synced;
    try {
      this.heartbeat.beat(await this.api.getHealth());
      const list = await this.api.listResults();
      this.results = new Map(list.map(result => [result.studyInstanceUid, result]));
      this.lastSynced = this.results;
      this.synced = true;
      this.error = '';
    } catch (error) {
      this.error = error.message || String(error);
      this.results = new Map();
    }
    for (const result of this.results.values()) {
      const old = before.get(result.studyInstanceUid);
      if (JSON.stringify(old) !== JSON.stringify(result)) {
        this.apply(alertable && result.state === 'DONE' && old?.state !== 'DONE', result);
      }
    }
    this.changed();
  }

  apply(finished, result) {
    this.results.set(result.studyInstanceUid, result);
    if (finished && result.priority === 'CRITICAL' && !result.review && !this.alerted.has(result.studyInstanceUid)) {
      this.alerted.add(result.studyInstanceUid);
      this.onCritical(result);
    }
  }

  async review(studyUid, decision, reader, reason) {
    const body = { decision, reader, ...(reason ? { reason } : {}) };
    const result = await this.api.postReview(studyUid, body);
    this.apply(false, result);
    this.changed();
    return result;
  }
}

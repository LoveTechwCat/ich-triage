import test from 'node:test';
import assert from 'node:assert/strict';
import {
  Heartbeat,
  TriageStore,
  aiText,
  rank,
  rejectReason,
  reportLines,
  reviewText,
} from './triage.js';

const UID = '2.25.1';
const done = (fields = {}) => ({ studyInstanceUid: UID, state: 'DONE', review: null, volumesMl: {}, ...fields });
const UP = { status: 'ok', worker: 'up', inference: 'up' };

test('the AI column reads like the Slicer worklist and never like a negative without an AI result', () => {
  assert.equal(aiText(null, false), 'AI not run yet');
  assert.equal(aiText(null, true), 'AI paused');
  assert.equal(aiText({ state: 'QUEUED' }, false), 'AI queued');
  assert.equal(aiText({ state: 'RUNNING' }, true), 'AI paused');
  assert.equal(aiText({ state: 'FAILED' }, false), 'No AI result');
  assert.equal(aiText({ state: 'SKIPPED' }, false), 'Not analysable');
  assert.equal(aiText(done({ finding: 'NEGATIVE' }), false), 'No hemorrhage found');
  assert.equal(aiText(done({ finding: 'POSITIVE', totalVolumeMl: 7.73, volumesMl: { HEMORRHAGE: 7.73 } }), false),
    'Hemorrhage suspected, 7.7 mL');
  assert.equal(aiText(done({ finding: 'POSITIVE', priority: 'CRITICAL', totalVolumeMl: 45,
    volumesMl: { IPH: 43, EDH: 2, SDH: 0 } }), false), 'Critical: hemorrhage suspected, 45.0 mL (IPH 43.0, EDH 2.0)');
  assert.equal(aiText(done({ finding: 'POSITIVE', review: { decision: 'CONFIRMED', reader: 'R' } }), false),
    'Hemorrhage suspected (confirmed)');
  assert.equal(aiText(done({ finding: 'POSITIVE', review: { decision: 'REJECTED', reason: 'NO_HEMORRHAGE', reader: 'R' } }), false),
    'Hemorrhage suspected (no hemorrhage)');
});

test('unconfirmed critical studies rank first, then unconfirmed positives, then the rest', () => {
  assert.equal(rank(done({ finding: 'POSITIVE', priority: 'CRITICAL' })), 0);
  assert.equal(rank(done({ finding: 'POSITIVE', priority: 'URGENT' })), 1);
  assert.equal(rank(done({ finding: 'POSITIVE', priority: 'CRITICAL', review: { decision: 'CONFIRMED' } })), 2);
  assert.equal(rank(done({ finding: 'NEGATIVE' })), 2);
  assert.equal(rank(null), 2);
});

test('a reject names what the AI got wrong', () => {
  assert.equal(rejectReason(done({ finding: 'POSITIVE' })), 'NO_HEMORRHAGE');
  assert.equal(rejectReason(done({ finding: 'NEGATIVE' })), 'MISSED_HEMORRHAGE');
  assert.equal(rejectReason({ state: 'RUNNING' }), null);
  assert.equal(rejectReason(null), null);
});

test('the review line names the decision and the reader', () => {
  assert.equal(reviewText(done()), 'Not reviewed');
  assert.equal(reviewText({ state: 'RUNNING', review: null }), '');
  const by = (decision, reason = null) => done({ review: { decision, reason, reader: 'Doe^Jane' } });
  assert.equal(reviewText(by('CONFIRMED')), 'Confirmed by Doe Jane');
  assert.equal(reviewText(by('CORRECTED')), 'Corrected by Doe Jane');
  assert.equal(reviewText(by('REJECTED', 'NO_HEMORRHAGE')), 'No hemorrhage, by Doe Jane');
  assert.equal(reviewText(by('REJECTED', 'MISSED_HEMORRHAGE')), 'Hemorrhage missed, by Doe Jane');
});

test('the report lines carry what the AI SR holds: each volume, the total, the finding and the model', () => {
  assert.deepEqual(reportLines(done({ finding: 'POSITIVE', totalVolumeMl: 45, modelVersion: 'v3',
    volumesMl: { IPH: 43, EDH: 2, SDH: 0 } })), ['IPH: 43.0 mL', 'EDH: 2.0 mL', 'Total: 45.0 mL',
    'ICH suspected: yes', 'Model: v3']);
  assert.deepEqual(reportLines(done({ finding: 'NEGATIVE', totalVolumeMl: 0, modelVersion: 'v3' })),
    ['Total: 0.0 mL', 'ICH suspected: no', 'Model: v3']);
  assert.deepEqual(reportLines({ state: 'RUNNING' }), []);
});

test('the AI is paused without a heartbeat for 45 s, or when the worker or inference is down', () => {
  let now = 0;
  const heartbeat = new Heartbeat(45_000, () => now);
  assert.ok(heartbeat.paused());
  heartbeat.beat(UP);
  assert.ok(!heartbeat.paused());
  now = 45_001;
  assert.ok(heartbeat.paused());
  heartbeat.beat({ ...UP, inference: 'down' });
  assert.ok(heartbeat.paused());
});

function fakeApi(results = []) {
  const api = {
    list: results,
    health: UP,
    failing: false,
    reviews: [],
    handler: null,
    async getHealth() {
      if (api.failing) throw new Error('unreachable');
      return api.health;
    },
    async listResults() {
      if (api.failing) throw new Error('unreachable');
      return api.list;
    },
    async postReview(uid, body) {
      api.reviews.push([uid, body]);
      return { ...api.list.find(r => r.studyInstanceUid === uid), review: { ...body, at: 'now' } };
    },
    openEvents(handler) {
      api.handler = handler;
      return { close() { api.handler = null; } };
    },
  };
  return api;
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test('a result sent over the stream updates the store and a critical one alerts once', async () => {
  const api = fakeApi();
  const alerts = [];
  const store = new TriageStore(api, { onCritical: result => alerts.push(result.studyInstanceUid) });
  let changes = 0;
  store.subscribe(() => changes++);
  store.start();
  api.handler('connected');
  await settle();
  const critical = done({ finding: 'POSITIVE', priority: 'CRITICAL', totalVolumeMl: 45 });
  api.handler('result', critical);
  api.handler('result', critical);
  assert.equal(store.result(UID).priority, 'CRITICAL');
  assert.deepEqual(alerts, [UID]);
  assert.ok(changes > 0);
  store.stop();
  assert.equal(api.handler, null);
});

test('a result the stream missed comes back on the next sync, and old results do not alert', async () => {
  const old = done({ studyInstanceUid: '2.25.7', finding: 'POSITIVE', priority: 'CRITICAL' });
  const api = fakeApi([old]);
  const alerts = [];
  const store = new TriageStore(api, { onCritical: result => alerts.push(result.studyInstanceUid) });
  store.start();
  api.handler('connected');
  await settle();
  assert.equal(store.result('2.25.7').state, 'DONE');
  assert.deepEqual(alerts, [], 'a result that was already there when the list was first read');

  api.failing = true;
  await store.resync();
  assert.ok(store.paused());
  assert.equal(store.result('2.25.7'), null, 'no stale AI state while the Triage API is unreachable');
  api.failing = false;
  await store.resync();
  assert.deepEqual(alerts, [], 'no second alert for an old result after an outage');

  api.list = [old, done({ finding: 'POSITIVE', priority: 'CRITICAL' })];
  await store.resync();
  assert.deepEqual(alerts, [UID], 'a result that finished after an earlier sync');
});

test('the store resyncs every minute while the stream is up', async () => {
  let now = 0;
  const api = fakeApi();
  const store = new TriageStore(api, { clock: () => now });
  store.start();
  api.handler('connected');
  await settle();
  api.list = [done({ finding: 'NEGATIVE' })];
  now = 59_000;
  await store.tick();
  assert.equal(store.result(UID), null);
  now = 60_001;
  await store.tick();
  assert.equal(store.result(UID).finding, 'NEGATIVE');
  api.handler('disconnected', 'gone');
  api.list = [];
  now = 200_000;
  await store.tick();
  assert.equal(store.result(UID).finding, 'NEGATIVE', 'no resync while the stream is down');
});

test('a review is sent with the reader and the reason and updates the store', async () => {
  const api = fakeApi([done({ finding: 'NEGATIVE' })]);
  const store = new TriageStore(api);
  store.start();
  api.handler('connected');
  await settle();
  await store.review(UID, 'REJECTED', 'Doe^Jane', 'MISSED_HEMORRHAGE');
  assert.deepEqual(api.reviews, [[UID, { decision: 'REJECTED', reader: 'Doe^Jane', reason: 'MISSED_HEMORRHAGE' }]]);
  assert.equal(store.result(UID).review.reason, 'MISSED_HEMORRHAGE');
});

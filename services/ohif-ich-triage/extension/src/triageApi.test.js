import test from 'node:test';
import assert from 'node:assert/strict';
import { TriageApi } from './triageApi.js';

const reply = (status, body) => async () => ({ ok: status < 300, status, json: async () => body });

test('a refused review shows the reason the Triage API gives', async () => {
  const api = new TriageApi('/triage-api/api/v1', reply(409, { detail: 'the AI result is RUNNING, not DONE' }));
  await assert.rejects(api.postReview('2.25.1', { decision: 'CONFIRMED', reader: 'R' }),
    /HTTP 409: the AI result is RUNNING, not DONE/);
});

test('health answered with 503 still gives the health body', async () => {
  const api = new TriageApi('/triage-api/api/v1', reply(503, { status: 'degraded', worker: 'up', inference: 'down' }));
  assert.equal((await api.getHealth()).inference, 'down');
});

test('calls go to the proxied Triage API with the study UID escaped', async () => {
  const calls = [];
  const api = new TriageApi('/triage-api/api/v1/', async (url, init) => {
    calls.push([url, init?.method || 'GET', init?.body]);
    return { ok: true, status: 200, json: async () => [] };
  });
  await api.listResults();
  await api.postReview('2.25.1', { decision: 'CONFIRMED', reader: 'R' });
  assert.deepEqual(calls, [
    ['/triage-api/api/v1/studies?limit=200', 'GET', undefined],
    ['/triage-api/api/v1/studies/2.25.1/review', 'POST', '{"decision":"CONFIRMED","reader":"R"}'],
  ]);
});

test('the event stream reports connects, drops and each event with its JSON', () => {
  const events = [];
  class FakeEventSource {
    constructor(url) {
      FakeEventSource.last = this;
      this.url = url;
      this.listeners = {};
    }
    addEventListener(name, listener) {
      this.listeners[name] = listener;
    }
    close() {
      this.closed = true;
    }
  }
  const api = new TriageApi('/triage-api/api/v1', null, FakeEventSource);
  const stream = api.openEvents((event, data) => events.push([event, data]));
  const source = FakeEventSource.last;
  assert.equal(source.url, '/triage-api/api/v1/events');
  source.onopen();
  source.listeners.heartbeat({ data: '{"worker":"up"}' });
  source.listeners.result({ data: '{"studyInstanceUid":"2.25.1"}' });
  source.listeners.state({ data: 'not json' });
  source.onerror();
  stream.close();
  assert.deepEqual(events, [['connected', undefined], ['heartbeat', { worker: 'up' }],
    ['result', { studyInstanceUid: '2.25.1' }], ['disconnected', 'no event from the Triage API']]);
  assert.ok(source.closed);
});

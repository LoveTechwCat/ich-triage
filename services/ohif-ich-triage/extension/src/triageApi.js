/**
 * Client of the Triage API (plan 2.5) for the browser. The OHIF server proxies it under the viewer's own origin,
 * so it needs no CORS and no URL setting in the viewer.
 */

export const DEFAULT_ROOT = '/triage-api/api/v1';
const EVENTS = ['heartbeat', 'result', 'state'];

export class TriageApi {
  constructor(root = DEFAULT_ROOT, fetchFn = (...args) => fetch(...args), EventSourceClass = globalThis.EventSource) {
    this.root = root.replace(/\/+$/, '');
    this.fetch = fetchFn;
    this.EventSource = EventSourceClass;
  }

  async call(path, { method = 'GET', body, acceptStatus = [] } = {}) {
    const init = body === undefined ? undefined
      : { method, body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } };
    const response = await this.fetch(this.root + path, init);
    const data = await response.json().catch(() => null);
    if (!response.ok && !acceptStatus.includes(response.status)) {
      const detail = typeof data?.detail === 'string' ? `: ${data.detail}` : '';
      throw new Error(`The Triage API answered HTTP ${response.status}${detail}.`);
    }
    return data;
  }

  /** The real service answers 503 with the same body when the worker or the inference server is down. */
  getHealth() {
    return this.call('/health', { acceptStatus: [503] });
  }

  listResults(limit = 200) {
    return this.call(`/studies?limit=${limit}`);
  }

  postReview(studyUid, body) {
    return this.call(`/studies/${encodeURIComponent(studyUid)}/review`, { method: 'POST', body });
  }

  /** Server-Sent Events as handler(event, data): "connected" on each (re)connect, "disconnected" on a drop, then
   * heartbeat, result and state with their JSON. The browser reconnects by itself. */
  openEvents(handler) {
    const source = new this.EventSource(`${this.root}/events`);
    source.onopen = () => handler('connected');
    source.onerror = () => handler('disconnected', 'no event from the Triage API');
    for (const name of EVENTS) {
      source.addEventListener(name, message => {
        let data;
        try {
          data = JSON.parse(message.data);
        } catch {
          return;
        }
        handler(name, data);
      });
    }
    return { close: () => source.close() };
  }
}

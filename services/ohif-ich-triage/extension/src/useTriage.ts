import { useSyncExternalStore } from 'react';
import type { TriageStore } from './triage';

/** Re-render on every change of the store: an event, a resync or a review. */
export function useTriage(store: TriageStore): number {
  return useSyncExternalStore(
    listener => store.subscribe(listener),
    () => store.getVersion()
  );
}

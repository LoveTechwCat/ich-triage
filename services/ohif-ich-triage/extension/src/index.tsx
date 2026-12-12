import React from 'react';
import { id, MODE_ID } from './id';
import { TriageStore, aiText } from './triage';
import { TriageApi, DEFAULT_ROOT } from './triageApi';
import { IchTriagePanel } from './IchTriagePanel';
import { aiColumn, AI_COLUMN_ID } from './workListColumn';
import { alertCritical } from './alerts';
import { hideAiSeries, keepCtOutOf3DViews } from './aiSeries';

const TICK_MS = 5_000;
let store: TriageStore;
let subscriptions: { unsubscribe: () => void }[] = [];

/** Open the study list sorted by the AI column unless the URL asks for another order. */
function sortStudyListByAi() {
  const url = new URL(window.location.href);
  if (url.pathname.replace(/\/+$/, '') === '' && !url.searchParams.has('sortBy')) {
    url.searchParams.set('sortBy', AI_COLUMN_ID);
    url.searchParams.set('sortDirection', 'ascending');
    window.history.replaceState(null, '', url);
  }
}

/**
 * ICH Triage for OHIF: the web counterpart of the 3D Slicer ICH Triage module without mask correction. One store
 * per page follows the Triage API (proxied at `apiRoot`) for the study list and the viewer alike.
 */
const extension = {
  id,

  preRegistration({ servicesManager, configuration = {} }) {
    const { uiNotificationService } = servicesManager.services;
    store = new TriageStore(new TriageApi(configuration.apiRoot || DEFAULT_ROOT), {
      onCritical: result => alertCritical(uiNotificationService, `${result.accessionNumber || 'New study'}: ${aiText(result, false)}`),
    });
    store.start();
    setInterval(() => store.tick(), TICK_MS);
    sortStudyListByAi();
  },

  onModeEnter({ servicesManager }) {
    const { displaySetService, cornerstoneViewportService } = servicesManager.services;
    hideAiSeries(displaySetService.getActiveDisplaySets());
    subscriptions = [
      displaySetService.subscribe(displaySetService.EVENTS.DISPLAY_SETS_ADDED, ({ displaySetsAdded }) =>
        hideAiSeries(displaySetsAdded)
      ),
      keepCtOutOf3DViews(cornerstoneViewportService),
    ];
  },

  onModeExit() {
    subscriptions.forEach(subscription => subscription.unsubscribe());
  },

  getPanelModule({ servicesManager }) {
    return [
      {
        name: 'ichTriage',
        iconName: 'tab-segmentation',
        iconLabel: 'ICH Triage',
        label: 'ICH Triage',
        component: () => (
          <IchTriagePanel
            servicesManager={servicesManager}
            store={store}
          />
        ),
      },
    ];
  },

  getCustomizationModule() {
    return [
      {
        name: 'global',
        value: {
          'workList.columns': { $apply: columns => [aiColumn(store), ...columns] },
          'workList.onStudyDoubleClick': {
            $set: { commandName: 'launchDefaultMode', commandOptions: { workflowId: MODE_ID } },
          },
        },
      },
    ];
  },
};

export default extension;

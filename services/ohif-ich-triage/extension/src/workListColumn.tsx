import React from 'react';
import { StudyList } from '@ohif/ui-next';
import { aiText, rank } from './triage';
import { useTriage } from './useTriage';

export const AI_COLUMN_ID = 'ichAi';

function AiCell({ store, studyUid }) {
  useTriage(store);
  const result = store.result(studyUid);
  const raised = rank(result) < 2;
  const critical = rank(result) === 0;
  return (
    <div
      className={`truncate ${raised ? 'font-semibold text-red-400' : ''} ${critical ? 'rounded bg-red-950 px-1' : ''}`}
      title={aiText(result, store.paused())}
    >
      {aiText(result, store.paused())}
    </div>
  );
}

/** The AI column of the study list, a stand-in for the priority flag on the hospital RIS worklist. Sorting on it
 * puts unconfirmed critical studies first, then unconfirmed positives, newest first in each group. */
export function aiColumn(store) {
  return {
    id: AI_COLUMN_ID,
    accessorFn: row => rank(store.result(row.studyInstanceUid)),
    sortingFn: (a, b) =>
      a.getValue(AI_COLUMN_ID) - b.getValue(AI_COLUMN_ID) ||
      `${b.original.date}${b.original.time}`.localeCompare(`${a.original.date}${a.original.time}`),
    header: StudyList.textColumn(AI_COLUMN_ID, 'AI').header,
    cell: ({ row }) => (
      <AiCell
        store={store}
        studyUid={row.original.studyInstanceUid}
      />
    ),
    meta: {
      label: 'AI',
      minWidth: 320,
      headerClassName: 'min-w-[320px]',
      cellClassName: 'min-w-[320px]',
      priority: 110,
    },
  };
}

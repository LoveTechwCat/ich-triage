import test from 'node:test';
import assert from 'node:assert/strict';
import { findSeries, hideAiSeries } from './aiSeries.js';

test('only the AI SEG, the AI SR and the fix SEG leave the thumbnail list', () => {
  const sets = [
    { Modality: 'CT', SeriesNumber: 1 },
    { Modality: 'SEG', SeriesNumber: 900 },
    { Modality: 'SR', SeriesNumber: '901' },
    { Modality: 'SEG', SeriesNumber: 950 },
    { Modality: 'SEG', SeriesNumber: 5 },
  ];
  hideAiSeries(sets);
  assert.deepEqual(sets.map(ds => Boolean(ds.excludeFromThumbnailBrowser)), [false, true, true, true, false]);
});

test('a series is found by its UID among the active display sets', () => {
  const service = { getActiveDisplaySets: () => [{ SeriesInstanceUID: '1.2' }, { SeriesInstanceUID: '1.3' }] };
  assert.equal(findSeries(service, '1.3').SeriesInstanceUID, '1.3');
  assert.equal(findSeries(service, '1.4'), null);
  assert.equal(findSeries(service, ''), null);
});

function viewerServices(viewportTypes) {
  const calls = [];
  const segmentations = new Set();
  const ct = { visible: true, getClassName: () => 'vtkVolume', setVisibility(v) { ct.visible = v; } };
  const surface = { getClassName: () => 'vtkActor', setVisibility() {} };
  const viewports = Object.fromEntries(Object.entries(viewportTypes).map(([id, type]) => [id, {
    type,
    getActors: () => [{ actor: ct }, { actor: surface }],
    resetCamera: () => calls.push(['camera', id]),
    render: () => {},
  }]));
  return {
    calls,
    ct,
    servicesManager: {
      services: {
        userAuthenticationService: { getAuthorizationHeader: () => ({}) },
        viewportGridService: {
          getActiveViewportId: () => 'axial',
          getState: () => ({ viewports: new Map(Object.keys(viewportTypes).map(id => [id, {}])) }),
        },
        cornerstoneViewportService: { getCornerstoneViewport: id => viewports[id] },
        segmentationService: {
          getSegmentation: id => segmentations.has(id),
          createSegmentationForSEGDisplaySet: async ds => segmentations.add(ds.displaySetInstanceUID),
          addSegmentationRepresentation: async (viewportId, { type }) => calls.push(['add', viewportId, type]),
          removeRepresentationsFromViewport: viewportId => calls.push(['remove', viewportId]),
          jumpToSegmentCenter: (id, index, viewportId) => calls.push(['jump', viewportId]),
        },
      },
    },
  };
}

test('the mask is drawn in every view, as a surface in the 3D view, and removed from every view', async () => {
  const { showSegmentation } = await import('./aiSeries.js');
  const fake = viewerServices({ axial: 'orthographic', volume3d: 'volume3d', coronal: 'orthographic' });
  const seg = { displaySetInstanceUID: 'seg-1', isLoaded: true };
  await showSegmentation(fake.servicesManager, seg, true);
  assert.deepEqual(fake.calls, [['add', 'axial', 'Labelmap'], ['add', 'volume3d', 'Surface'], ['camera', 'volume3d'],
    ['add', 'coronal', 'Labelmap'], ['jump', 'axial']]);
  assert.equal(fake.ct.visible, false, 'the 3D view shows the mask model alone, as in 3D Slicer');
  fake.calls.length = 0;
  await showSegmentation(fake.servicesManager, seg, false);
  assert.deepEqual(fake.calls, [['remove', 'axial'], ['remove', 'volume3d'], ['remove', 'coronal']]);
  assert.equal(fake.ct.visible, false, 'the 3D view stays empty once the mask is hidden');
});

test('a 3D view never renders the CT volume, from the moment the study opens', async () => {
  const { keepCtOutOf3DViews } = await import('./aiSeries.js');
  const fake = viewerServices({ axial: 'orthographic', volume3d: 'volume3d' });
  const listeners = [];
  const service = {
    ...fake.servicesManager.services.cornerstoneViewportService,
    EVENTS: { VIEWPORT_DATA_CHANGED: 'changed' },
    subscribe: (event, listener) => listeners.push(listener) && { unsubscribe() {} },
  };
  keepCtOutOf3DViews(service);
  listeners.forEach(listener => listener({ viewportId: 'axial' }));
  assert.equal(fake.ct.visible, true, 'the axial view keeps its CT');
  listeners.forEach(listener => listener({ viewportId: 'volume3d' }));
  assert.equal(fake.ct.visible, false);
});

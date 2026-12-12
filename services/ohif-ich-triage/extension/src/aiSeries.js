/** AI SEG (900), AI SR (901) and radiologist fix SEG (950) from the result contract, plan 2.3 and 2.4. */
export const AI_SERIES_NUMBERS = new Set([900, 901, 950]);

/** The AI's series stay out of the thumbnail list: the mask is shown only through the panel, after the radiologist
 * was asked whether they read the study first. */
export function hideAiSeries(displaySets) {
  for (const displaySet of displaySets) {
    if (['SEG', 'SR'].includes(displaySet.Modality) && AI_SERIES_NUMBERS.has(Number(displaySet.SeriesNumber))) {
      displaySet.excludeFromThumbnailBrowser = true;
    }
  }
}

export function findSeries(displaySetService, seriesUid) {
  if (!seriesUid) {
    return null;
  }
  return displaySetService.getActiveDisplaySets().find(ds => ds.SeriesInstanceUID === seriesUid) || null;
}

/** Show a SEG display set in every view (as a surface in the 3D view) and centre the active view on it, loading it
 * the first time; or remove it from every view. */
export async function showSegmentation(servicesManager, segDisplaySet, show) {
  const { segmentationService, userAuthenticationService, viewportGridService, cornerstoneViewportService } =
    servicesManager.services;
  const segmentationId = segDisplaySet.displaySetInstanceUID;
  const viewportIds = [...viewportGridService.getState().viewports.keys()];
  const viewport3D = viewportId => {
    const viewport = cornerstoneViewportService.getCornerstoneViewport(viewportId);
    return viewport?.type === 'volume3d' ? viewport : null;
  };
  if (!show) {
    viewportIds.forEach(viewportId => segmentationService.removeRepresentationsFromViewport(viewportId, { segmentationId }));
    return;
  }
  if (!segDisplaySet.isLoaded) {
    await segDisplaySet.load({ headers: userAuthenticationService.getAuthorizationHeader() });
  }
  if (!segmentationService.getSegmentation(segmentationId)) {
    await segmentationService.createSegmentationForSEGDisplaySet(segDisplaySet);
  }
  for (const viewportId of viewportIds) {
    const is3D = Boolean(viewport3D(viewportId));
    await segmentationService.addSegmentationRepresentation(viewportId, {
      segmentationId,
      type: is3D ? 'Surface' : 'Labelmap',
    });
    hideCtVolume(viewport3D(viewportId));
  }
  segmentationService.jumpToSegmentCenter(segmentationId, 1, viewportGridService.getActiveViewportId());
}

/** The CT volume rendering of a 3D view hides a mask surface inside the skull, so a 3D view shows mask models only,
 * and is empty until a mask is shown, as in 3D Slicer. */
function hideCtVolume(viewport) {
  if (!viewport) {
    return;
  }
  viewport
    .getActors()
    .filter(({ actor }) => actor.getClassName() === 'vtkVolume')
    .forEach(({ actor }) => actor.setVisibility(false));
  viewport.resetCamera();
  viewport.render();
}

/** Hide the CT volume of every 3D view as soon as the view gets its data. Returns the subscription. */
export function keepCtOutOf3DViews(cornerstoneViewportService) {
  return cornerstoneViewportService.subscribe(cornerstoneViewportService.EVENTS.VIEWPORT_DATA_CHANGED, ({ viewportId }) => {
    const viewport = cornerstoneViewportService.getCornerstoneViewport(viewportId);
    if (viewport?.type === 'volume3d') {
      hideCtVolume(viewport);
    }
  });
}

/** OHIF viewer reading the lab archive (AE DCM4CHEE) over DICOMweb, through the same-origin proxy. */
const archive = `${window.location.origin}/dcm4chee-arc/aets/DCM4CHEE`;

// The radiologist reads in the ICH Triage mode only: the other workflows would show the AI SEG without the read-first
// question, and the Segmentation mode would edit and store masks outside the correction flow of 3D Slicer.
const hidden = { hide: { $set: true } };

window.config = {
  routerBasename: null,
  extensions: [],
  modes: [],
  modesConfiguration: Object.fromEntries(
    [
      '@ohif/mode-basic',
      '@ohif/mode-longitudinal',
      '@ohif/mode-segmentation',
      '@ohif/mode-tmtv',
      '@ohif/mode-microscopy',
      '@ohif/mode-preclinical-4d',
      '@ohif/mode-ultrasound-pleura-bline',
    ].map(id => [id, hidden])
  ),
  showStudyList: true,
  maxNumberOfWebWorkers: 3,
  showLoadingIndicator: true,
  strictZSpacingForVolumeViewport: true,
  defaultDataSourceName: 'dcm4chee',
  dataSources: [
    {
      namespace: '@ohif/extension-default.dataSourcesModule.dicomweb',
      sourceName: 'dcm4chee',
      configuration: {
        friendlyName: 'dcm4chee lab archive',
        name: 'dcm4chee',
        qidoRoot: `${archive}/rs`,
        wadoRoot: `${archive}/rs`,
        wadoUriRoot: `${archive}/wado`,
        qidoSupportsIncludeField: true,
        supportsReject: true,
        imageRendering: 'wadors',
        thumbnailRendering: 'wadors',
        enableStudyLazyLoad: true,
        supportsFuzzyMatching: true,
        supportsWildcard: true,
        omitQuotationForMultipartRequest: true,
        bulkDataURI: { enabled: true },
      },
    },
  ],
};

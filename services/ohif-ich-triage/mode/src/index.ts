import { id } from './id';
import {
  basicLayout,
  basicRoute,
  extensionDependencies as basicDependencies,
  mode as basicMode,
  modeInstance as basicModeInstance,
  ohif,
} from '@ohif/mode-basic';

const ICH_TRIAGE = '@medical-ai/ohif-extension-ich-triage';
const ichTriagePanel = `${ICH_TRIAGE}.panelModule.ichTriage`;

export const extensionDependencies = {
  ...basicDependencies,
  [ICH_TRIAGE]: '^0.1.0',
};

const layoutInstance = {
  ...basicLayout,
  props: {
    ...basicLayout.props,
    leftPanels: [ohif.thumbnailList],
    rightPanels: [ichTriagePanel],
    rightPanelClosed: false,
  },
};

const route = {
  ...basicRoute,
  path: 'ich-triage',
  layoutInstance,
};

/** ICH Triage reading: a CT study in four views (axial, 3D, coronal, sagittal) as in 3D Slicer, with the ICH Triage
 * panel open on the right. */
export const modeInstance = {
  ...basicModeInstance,
  id,
  routeName: 'ich-triage',
  displayName: 'Viewer',
  routes: [route],
  extensions: extensionDependencies,
  modeModalities: ['CT'],
  hangingProtocol: 'fourUp',
};

const mode = {
  ...basicMode,
  id,
  modeInstance,
  extensionDependencies,
};

export default mode;

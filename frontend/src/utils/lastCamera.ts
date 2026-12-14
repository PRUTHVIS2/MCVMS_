import type { Camera } from '../types';

const KEY = 'mcvms_setup_camera';

/** Remember the camera chosen on the setup pages, until the browser tab is closed. */
export function rememberCamera(cameraId: string): void {
  sessionStorage.setItem(KEY, cameraId);
}

/** The camera chosen last, otherwise the first one that is switched on. The list must not be empty. */
export function cameraToStartWith(cameras: Camera[]): Camera {
  const last = sessionStorage.getItem(KEY);
  return cameras.find((c) => c.id === last) ?? cameras.find((c) => c.enabled) ?? cameras[0];
}

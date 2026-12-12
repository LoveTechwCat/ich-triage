/** Critical alert, once per study: a notification that stays until closed, and a beep. */
export function alertCritical(uiNotificationService, text) {
  uiNotificationService.show({ title: 'Critical AI result', message: text, type: 'error', duration: 600_000 });
  beep();
}

function beep() {
  const AudioContext = globalThis.AudioContext || globalThis.webkitAudioContext;
  if (!AudioContext) {
    return;
  }
  const context = new AudioContext();
  const tone = context.createOscillator();
  tone.frequency.value = 880;
  tone.connect(context.destination);
  tone.start();
  tone.stop(context.currentTime + 0.3);
  tone.onended = () => context.close();
}

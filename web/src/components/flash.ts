// Message de confirmation (ex. « Jeton révoqué. ») montré sur la page où l'on arrive après une action,
// puis effacé à la navigation suivante (remplace l'ancien ?ok=… du rendu serveur).
import { useSyncExternalStore } from 'react';

type Flash = { text: string; kind: 'ok' | 'err'; path: string } | null;
let current: Flash = null;
const listeners = new Set<() => void>();
const emit = () => {
  for (const l of listeners) l();
};

export function flash(text: string, path: string, kind: 'ok' | 'err' = 'ok') {
  current = { text, kind, path };
  emit();
}

export function clearFlashUnless(path: string) {
  if (current && current.path !== path) {
    current = null;
    emit();
  }
}

export function useFlash(): Flash {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => current,
  );
}

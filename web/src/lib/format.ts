// Affichage des dates (ancien filtre |dt) : heure LOCALE DU CONTENEUR (fuseau donné par /meta, E47),
// année ajoutée si elle diffère de l'année courante ; infobulle = valeur UTC exacte.
const pad = (n: number) => String(n).padStart(2, '0');

function parts(d: Date, tz: string | null): Record<string, string> {
  const f = new Intl.DateTimeFormat('fr-FR', {
    timeZone: tz ?? undefined,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  });
  const out: Record<string, string> = {};
  for (const p of f.formatToParts(d)) out[p.type] = p.value;
  return out;
}

export function parseIso(value: string | null | undefined): Date | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatDate(
  value: string | null | undefined,
  tz: string | null,
  mode: 'short' | 'full' = 'short',
) {
  const d = parseIso(value);
  if (!d) return null;
  const p = parts(d, tz);
  const now = parts(new Date(), tz);
  let text: string;
  if (mode === 'full') text = `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
  else if (p.year !== now.year) text = `${p.day}/${p.month}/${p.year} ${p.hour}:${p.minute}`;
  else text = `${p.day}/${p.month} ${p.hour}:${p.minute}`;
  const utc = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
  return { text, title: `${utc} UTC` };
}

/** ISO UTC → valeur d'un champ datetime-local à l'heure du conteneur (AAAA-MM-JJTHH:MM). */
export function toLocalInput(value: string | null | undefined, tz: string | null): string {
  const d = parseIso(value);
  if (!d) return '';
  const p = parts(d, tz);
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
}

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

/** Heure seule (HH:MM, heure du conteneur) : pied de page. */
export function timeOf(value: string | null | undefined, tz: string | null): string | null {
  const d = parseIso(value);
  if (!d) return null;
  const p = parts(d, tz);
  return `${p.hour}:${p.minute}`;
}

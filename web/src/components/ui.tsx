// Briques d'interface : mêmes classes et même structure que l'ancien rendu serveur (admin.css inchangé).
import { useEffect, useRef, useState } from 'react';
import { formatDate } from '../lib/format.ts';
import { useMeta } from '../lib/hooks.ts';

/** Bulle d'aide « i » (E58) : texte servi par /meta (source unique : kura/admin/help.py). TAB ne s'y arrête pas. */
export function Info({ k, uid }: { k: string; uid?: string }) {
  const meta = useMeta();
  const tip = useRef<HTMLSpanElement>(null);
  const id = `h-${k}${uid ? `--${uid}` : ''}`;
  // Gardée dans l'écran : ouverte vers la gauche si elle déborderait à droite.
  const place = () => {
    const el = tip.current;
    if (!el) return;
    el.classList.remove('left', 'right');
    requestAnimationFrame(() => {
      const r = el.getBoundingClientRect();
      if (r.right > document.documentElement.clientWidth - 8) el.classList.add('left');
      else if (r.left < 8) el.classList.add('right');
    });
  };
  return (
    <>
      <button
        type="button"
        className="info"
        tabIndex={-1}
        aria-label="Aide"
        aria-describedby={id}
        onMouseOver={place}
        onFocus={place}
      >
        i
      </button>
      <span
        className="tip"
        role="tooltip"
        id={id}
        ref={tip}
        dangerouslySetInnerHTML={{ __html: meta.data?.help[k] ?? '' }}
      />
    </>
  );
}

export function Lbl({ text, k, uid }: { text: string; k: string; uid?: string }) {
  return (
    <span className="lbl">
      {text}
      <Info k={k} uid={uid} />
    </span>
  );
}

/** Valeur technique brute (anglais, E48), colorée selon son ton. */
export function Status({ v }: { v: string }) {
  const meta = useMeta();
  return <span className={`tag dot ${meta.data?.tones[v] ?? ''}`}>{v}</span>;
}

export function KindTag({ kind }: { kind: string }) {
  const meta = useMeta();
  return <span className={`tag ${meta.data?.tones[kind] ?? ''}`}>{kind}</span>;
}

export function AlertKind({ k }: { k: string }) {
  const meta = useMeta();
  return <span className={`tag ${meta.data?.alert_tones[k] ?? 'err'}`}>{k}</span>;
}

export function LevelTag({ level }: { level: number }) {
  const meta = useMeta();
  return (
    <span
      className={`tag ${meta.data?.level_tone[String(level)] ?? ''}`}
      title="Niveau visuel, sans effet sur les droits"
    >
      {level} · {meta.data?.level_label[String(level)] ?? level}
    </span>
  );
}

export function CatDot({ tone }: { tone: string }) {
  return <span className={`cat-dot ${tone}`} aria-hidden="true" />;
}

/** Date ISO UTC → heure locale du conteneur ; infobulle UTC. */
export function Dt({ value, mode = 'short' }: { value: string | null | undefined; mode?: 'short' | 'full' }) {
  const meta = useMeta();
  const f = formatDate(value, meta.data?.tz ?? null, mode);
  if (!f) return <>—</>;
  return (
    <time dateTime={value ?? undefined} title={f.title}>
      {f.text}
    </time>
  );
}

export function Banner({
  kind,
  children,
}: {
  kind: 'ok' | 'warn' | 'err' | 'info';
  children: React.ReactNode;
}) {
  return (
    <p className={`banner ${kind}`} role={kind === 'err' ? 'alert' : 'status'}>
      {children}
    </p>
  );
}

export function ErrorBanner({ error }: { error: unknown }) {
  if (!error) return null;
  return <Banner kind="err">{error instanceof Error ? error.message : String(error)}</Banner>;
}

export function Loading() {
  return (
    <p className="meta" aria-busy="true">
      Chargement…
    </p>
  );
}

/** Fenêtre : fermée par Échap, par la croix, ou par un clic sur le fond. */
export function Modal({
  title,
  wide,
  className,
  onClose,
  children,
}: {
  title: string;
  wide?: boolean;
  className?: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div
      className="modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className={`modal card${wide ? ' wide' : ''}${className ? ` ${className}` : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="modal-title"
      >
        <button type="button" className="modal-close" aria-label="Fermer" title="Fermer" onClick={onClose}>
          ×
        </button>
        <h2 id="modal-title">{title}</h2>
        {children}
      </div>
    </div>
  );
}

/** Confirmation d'une action (jamais de suppression sans confirmation). */
export function Confirm({
  title,
  detail,
  label,
  danger,
  irreversible,
  onConfirm,
  onClose,
}: {
  title: string;
  detail: string;
  label: string;
  danger?: boolean;
  irreversible?: boolean;
  onConfirm: () => Promise<unknown>;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  return (
    <Modal title={title} onClose={onClose}>
      <p className="meta">{detail}</p>
      {irreversible && (
        <p>
          <span className="tag err">Action irréversible</span>
        </p>
      )}
      <ErrorBanner error={error} />
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          try {
            await onConfirm();
          } catch (err) {
            setError(err);
            setBusy(false);
          }
        }}
      >
        <div className="form-actions">
          <button type="button" className="secondary" autoFocus onClick={onClose}>
            Annuler
          </button>
          <button type="submit" className={danger ? 'danger' : undefined} disabled={busy}>
            {label}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Bouton Copier (presse-papiers) : « Copié » pendant 1,5 s. */
export function CopyButton({ text, small }: { text: string; small?: boolean }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className={`secondary${small ? ' small' : ''}`}
      aria-live="polite"
      onClick={() => {
        if (!navigator.clipboard) return;
        navigator.clipboard.writeText(text.trim()).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        });
      }}
    >
      {done ? 'Copié' : 'Copier'}
    </button>
  );
}

export function EmptyState({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="empty-state">
      <strong>{title}</strong>
      {children}
    </div>
  );
}

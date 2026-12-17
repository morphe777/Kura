// Arborescence (E53), notes non classées, conflits signalés par les agents.
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useBlocker, useNavigate, useSearch } from '@tanstack/react-router';
import { useMemo, useState } from 'react';
import { flash } from '../components/flash.ts';
import { Confirm, Dt, EmptyState, ErrorBanner, Info, Loading, Status } from '../components/ui.tsx';
import { get, patch, put, qs } from '../lib/api.ts';
import { useCategories, useMeta } from '../lib/hooks.ts';

type Any = any;

function useCatLabels() {
  const cats = useCategories();
  const meta = useMeta();
  const list = cats.data?.categories ?? [];
  const find = (name: string | null | undefined) =>
    list.find((c) => c.name.toLowerCase() === (name ?? '').toLowerCase());
  return {
    list,
    label: (name: string | null | undefined) => find(name)?.label ?? name ?? '',
    tone: (name: string | null | undefined) => {
      const c = find(name);
      return c ? (meta.data?.level_tone[String(c.level)] ?? '') : '';
    },
  };
}

export function FoldersPage() {
  const q = useQuery({ queryKey: ['folders'], queryFn: () => get<Any>('/folders') });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  return <Folders data={q.data} />;
}

// Dossier parent d'un chemin canonique ('a/b' → 'a', 'docs:a/b' → 'docs:a', 'a' → null).
function parentOf(path: string): string | null {
  const i = path.lastIndexOf('/');
  return i < 0 ? null : path.slice(0, i);
}

// Dossiers dépliés de l'Arborescence : gardés dans le navigateur, tout replié au départ.
const OPEN_KEY = 'kura.tree.open';

function loadOpen(): Set<string> {
  try {
    const v = JSON.parse(localStorage.getItem(OPEN_KEY) ?? '[]');
    return new Set(Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []);
  } catch {
    return new Set();
  }
}

function saveOpen(open: Set<string>) {
  try {
    localStorage.setItem(OPEN_KEY, JSON.stringify([...open]));
  } catch {
    // Stockage refusé (navigation privée) : le repli reste valable pour cette page seulement.
  }
}

function Folders({ data }: { data: Any }) {
  const cats = useCatLabels();
  const qc = useQueryClient();
  // Seuls les choix en attente sont gardés ici : le reste vient toujours du serveur (E93).
  const [edits, setEdits] = useState<Record<string, string>>({});
  const saved: Record<string, string> = Object.fromEntries(
    data.rows.map((r: Any) => [r.path, ownName(r.own, cats.list)]),
  );
  const pending = Object.fromEntries(Object.entries(edits).filter(([p, v]) => v !== (saved[p] ?? '')));
  const dirty = Object.keys(pending).length > 0;
  const blocker = useBlocker({
    shouldBlockFn: ({ current, next }) => dirty && current.pathname !== next.pathname,
    enableBeforeUnload: () => dirty,
    withResolver: true,
  });
  const [error, setError] = useState<unknown>(null);
  const [open, setOpenState] = useState<Set<string>>(loadOpen);
  const setOpen = (next: Set<string>) => {
    setOpenState(next);
    saveOpen(next);
  };
  const parents = useMemo(() => {
    const out = new Set<string>();
    for (const r of data.rows as Any[]) {
      const p = parentOf(r.path);
      if (p) out.add(p);
    }
    return out;
  }, [data.rows]);
  // Une ligne se voit si tous ses dossiers parents sont dépliés.
  const shown = (data.rows as Any[]).filter((r) => {
    for (let p = parentOf(r.path); p; p = parentOf(p)) if (!open.has(p)) return false;
    return true;
  });
  const missing = (data.rows as Any[]).filter((r) => r.missing && r.own);
  const inbox = Object.values(data.inbox as Record<string, number>).reduce((a, b) => a + b, 0);
  const an = data.anomalies;
  return (
    <>
      <div className="page-head">
        <h1 className="lbl">
          Arborescence
          <Info k="page_folders" />
        </h1>
        <nav className="segmented" aria-label="Sections">
          <a href="#dossiers">Dossiers</a>
          <a href="#incoherences">Incohérences</a>
        </nav>
      </div>
      <ErrorBanner error={error} />
      <section className="kpis" aria-label="Rangement">
        <div className={`kpi${inbox > data.inbox_threshold ? ' kpi-alert' : ''}`}>
          <div className="kpi-label">Inbox des agents</div>
          <div className="kpi-value">
            {inbox}
            <span className="kpi-of"> / {data.inbox_threshold}</span>
          </div>
          <div className="kpi-sub">seuil d'alerte</div>
        </div>
        <div className={`kpi${an.mismatch.length ? ' kpi-alert' : ''}`}>
          <div className="kpi-label">Notes hors catégorie du dossier</div>
          <div className="kpi-value">{an.mismatch.length}</div>
          <div className="kpi-sub">à vérifier</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Dossiers sans catégorie</div>
          <div className="kpi-value">{an.unclassified_folders.length}</div>
          <div className="kpi-sub">noms cachés aux agents</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Dossiers</div>
          <div className="kpi-value">{data.rows.length}</div>
          <div className="kpi-sub">hors exclusions</div>
        </div>
      </section>

      <form
        className="form tree-form"
        id="dossiers"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            setError(null);
            await put('/folders', { values: pending });
            await qc.invalidateQueries({ queryKey: ['folders'] });
            setEdits({});
            flash('Catégories des dossiers enregistrées.', '/folders');
            window.scrollTo(0, 0);
          } catch (err) {
            setError(err);
            window.scrollTo(0, 0);
          }
        }}
      >
        <section className="card flush">
          <div className="card-head">
            <h2 className="lbl">
              Dossiers
              <Info k="folders_table" />
            </h2>
            <div className="btn-row">
              {missing.length > 0 && (
                <button
                  type="button"
                  className="small secondary"
                  title="Retire la catégorie des dossiers absents du disque : ils quittent la liste à l'enregistrement."
                  onClick={() =>
                    setEdits({ ...edits, ...Object.fromEntries(missing.map((r: Any) => [r.path, ''])) })
                  }
                >
                  Retirer les dossiers absents ({missing.length})
                </button>
              )}
              <button type="button" className="small secondary" onClick={() => setOpen(new Set(parents))}>
                Tout déplier
              </button>
              <button type="button" className="small secondary" onClick={() => setOpen(new Set())}>
                Tout replier
              </button>
            </div>
          </div>
          {data.rows.length ? (
            <div className="scroll">
              <table className="tree fixed">
                <colgroup>
                  <col className="w-folder" />
                  <col className="w-cat" />
                  <col className="w-eff" />
                  <col className="w-n" />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">Dossier</th>
                    <th scope="col">
                      Catégorie <Info k="folder_category" />
                    </th>
                    <th scope="col">Effective</th>
                    <th scope="col" className="num">
                      Notes
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r: Any) => (
                    <tr key={r.path} className={r.missing ? 'missing' : undefined}>
                      <td className={`folder d${Math.min(r.depth, 5)}`} title={r.path}>
                        {parents.has(r.path) ? (
                          <button
                            type="button"
                            className="twisty"
                            aria-expanded={open.has(r.path)}
                            aria-label={`${open.has(r.path) ? 'Replier' : 'Déplier'} ${r.path}`}
                            onClick={() => {
                              const next = new Set(open);
                              if (next.has(r.path)) next.delete(r.path);
                              else next.add(r.path);
                              setOpen(next);
                            }}
                          >
                            {open.has(r.path) ? '▾' : '▸'}
                          </button>
                        ) : (
                          <span className="twisty-gap" />
                        )}
                        {r.name}
                        {r.source && r.depth === 0 && (
                          <>
                            {' '}
                            <span className="tag">{r.source}</span>
                          </>
                        )}
                        {r.missing && (
                          <>
                            {' '}
                            <span className="tag warn">absent du disque</span>
                          </>
                        )}
                      </td>
                      <td>
                        <select
                          name={`cat:${r.path}`}
                          aria-label={`Catégorie de ${r.path}`}
                          value={edits[r.path] ?? saved[r.path] ?? ''}
                          onChange={(e) => setEdits({ ...edits, [r.path]: e.target.value })}
                        >
                          <option value="">{r.inherited_from ? '(héritée)' : '—'}</option>
                          {cats.list.map((c) => (
                            <option key={c.name} value={c.name}>
                              {c.label}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        {r.effective ? (
                          <>
                            <span className={`tag ${cats.tone(r.effective)}`}>{cats.label(r.effective)}</span>
                            {r.inherited_from && (
                              <>
                                {' '}
                                <span className="meta" title={`Héritée de ${r.inherited_from}`}>
                                  héritée
                                </span>
                              </>
                            )}
                          </>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="num">{r.notes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="Aucun dossier">Le prochain scan de l'index les relèvera.</EmptyState>
          )}
        </section>
        {data.rows.length > 0 && (
          <div className={`savebar${dirty ? ' dirty' : ''}`}>
            <span className="meta">{dirty ? 'Modifications non enregistrées.' : 'Aucune modification.'}</span>
            <button type="submit">Enregistrer</button>
          </div>
        )}
      </form>
      {blocker.status === 'blocked' && (
        <Confirm
          title="Quitter sans enregistrer ?"
          detail="Les catégories choisies ne sont pas enregistrées : elles seront perdues."
          label="Quitter sans enregistrer"
          danger
          onConfirm={async () => blocker.proceed()}
          onClose={blocker.reset}
        />
      )}

      <div className="grid split-2-1" id="incoherences">
        <section className="card flush">
          <div className="card-head">
            <h2>Notes hors catégorie de leur dossier</h2>
            <span className={`tag ${an.mismatch.length ? 'warn' : 'ok'}`}>{an.mismatch.length}</span>
          </div>
          {an.mismatch.length ? (
            <div className="scroll">
              <table className="fixed">
                <colgroup>
                  <col className="w-mnote" />
                  <col className="w-mcat" />
                  <col className="w-mfold" />
                  <col className="w-morig" />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">Note</th>
                    <th scope="col">Catégorie de la note</th>
                    <th scope="col">Catégorie du dossier</th>
                    <th scope="col">Portée par</th>
                  </tr>
                </thead>
                <tbody>
                  {an.mismatch.map((m: Any) => (
                    <tr key={m.path}>
                      <td className="path" title={m.path}>
                        {m.path}
                      </td>
                      <td>
                        <span className="tag">{cats.label(m.note)}</span>
                      </td>
                      <td>
                        <span className="tag warn">{cats.label(m.folder)}</span>
                      </td>
                      <td className="path" title={m.origin}>
                        {m.origin}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="Aucune incohérence">
              Chaque note a la catégorie de son dossier (ou son dossier n'en a pas).
            </EmptyState>
          )}
        </section>
        <section className="card flush">
          <div className="card-head">
            <h2 className="lbl">
              Dossiers sans catégorie
              <Info k="unclassified_folders" />
            </h2>
            <span className="tag">{an.unclassified_folders.length}</span>
          </div>
          {an.unclassified_folders.length ? (
            <div className="card-body">
              <div className="tags">
                {an.unclassified_folders.map((d: Any) => (
                  <code key={d.path}>{d.path}</code>
                ))}
              </div>
            </div>
          ) : (
            <EmptyState title="Aucun dossier sans catégorie">
              Tous les dossiers ont une catégorie (propre ou héritée).
            </EmptyState>
          )}
        </section>
      </div>
    </>
  );
}

/** Catégorie propre d'un dossier → nom exact du catalogue (sans la casse, E60). */
function ownName(own: string | null, list: { name: string }[]): string {
  if (!own) return '';
  return list.find((c) => c.name.toLowerCase() === own.toLowerCase())?.name ?? own;
}

export function UnclassifiedPage() {
  const q = useQuery({ queryKey: ['unclassified'], queryFn: () => get<Any>('/unclassified') });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  return (
    <>
      <div className="page-head">
        <h1 className="lbl">
          Notes non classées <span className={`tag ${d.total ? 'warn' : 'ok'}`}>{d.total}</span>
          <Info k="page_unclassified" />
        </h1>
      </div>
      {d.groups.map((g: Any) => (
        <section key={g.folder} className="card flush">
          <div className="card-head">
            <h2 className="path">{g.folder}</h2>
            <span className="tag">{g.notes.length}</span>
          </div>
          <div className="scroll">
            <table className="fixed">
              <colgroup>
                <col className="w-note" />
                <col className="w-title" />
                <col className="w-issue" />
              </colgroup>
              <thead>
                <tr>
                  <th scope="col">Note</th>
                  <th scope="col">Titre</th>
                  <th scope="col">Problème</th>
                </tr>
              </thead>
              <tbody>
                {g.notes.map((n: Any) => (
                  <tr key={n.path}>
                    <td className="path" title={n.path}>
                      {n.path.startsWith(`${g.folder}/`) ? n.path.slice(g.folder.length + 1) : n.path}
                    </td>
                    <td>{n.title}</td>
                    <td>
                      {n.parse_error ? (
                        <span className="tag err">{n.parse_error}</span>
                      ) : n.sensitivity === null ? (
                        <span className="tag warn">kura_category absente</span>
                      ) : (
                        <span className="tag warn">kura_category inconnue : {n.sensitivity}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
      {d.groups.length === 0 && <p className="banner ok">Toutes les notes sont classées.</p>}
    </>
  );
}

const CONFLICT_TABS: [string, string][] = [
  ['open', 'Ouverts'],
  ['resolved', 'Résolus'],
  ['dismissed', 'Ignorés'],
  ['all', 'Tous'],
];

export function ConflictsPage() {
  const search = useSearch({ strict: false }) as { status?: string };
  const navigate = useNavigate();
  const q = useQuery({
    queryKey: ['conflicts', search.status ?? ''],
    queryFn: () => get<Any>(`/conflicts${qs({ status: search.status })}`),
  });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="lbl">
            Conflits signalés
            <Info k="page_conflicts" />
          </h1>
        </div>
        <nav className="segmented" aria-label="Filtrer par statut">
          {CONFLICT_TABS.map(([st, label]) => (
            <a
              key={st}
              href={`?status=${st}`}
              aria-current={st === d.status ? 'page' : undefined}
              onClick={(e) => {
                e.preventDefault();
                navigate({ to: '/conflicts', search: { status: st } });
              }}
            >
              {label}
            </a>
          ))}
        </nav>
      </div>
      {d.rows.map((c: Any) => (
        <Conflict key={c.id} c={c} />
      ))}
      {d.rows.length === 0 && (
        <div className="card empty-state">
          <strong>Aucun conflit{d.status === 'open' ? ' ouvert' : ''}</strong>
        </div>
      )}
    </>
  );
}

function Conflict({ c }: { c: Any }) {
  const qc = useQueryClient();
  const [note, setNote] = useState(c.admin_note ?? '');
  const [error, setError] = useState<unknown>(null);
  const set = async (status: string) => {
    try {
      await patch(`/conflicts/${c.id}`, { status, admin_note: note });
      flash('Conflit mis à jour.', '/conflicts');
      await qc.invalidateQueries({ queryKey: ['conflicts'] });
    } catch (err) {
      setError(err);
    }
  };
  return (
    <section className="card">
      <div className="card-head">
        <h2 className="path">{c.path}</h2>
        <Status v={c.status} />
      </div>
      <ErrorBanner error={error} />
      <p className="meta">
        #{c.id} · <Dt value={c.ts} /> · <strong>{c.token_name || '?'}</strong>
        {c.written_to_note ? ' · écrit dans la note' : ''}
        {c.commit_sha && (
          <>
            {' · '}
            <Link to="/commit/$sha" params={{ sha: c.commit_sha }}>
              <code>{c.commit_sha.slice(0, 8)}</code>
            </Link>
          </>
        )}
      </p>
      <blockquote className="quote">{c.description}</blockquote>
      {(c.evidence || c.admin_note) && (
        <dl>
          {c.evidence && (
            <>
              <dt>Preuve</dt>
              <dd>{c.evidence}</dd>
            </>
          )}
          {c.admin_note && (
            <>
              <dt>Note admin</dt>
              <dd>{c.admin_note}</dd>
            </>
          )}
        </dl>
      )}
      <form
        className="row form-actions"
        onSubmit={(e) => {
          // Entrée : première action proposée (comme le premier bouton de l'ancien formulaire).
          e.preventDefault();
          set(['resolved', 'dismissed', 'open'].find((s) => s !== c.status) ?? 'open');
        }}
      >
        <label className="field grow">
          Note admin
          <input name="admin_note" value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        {c.status !== 'resolved' && (
          <button type="button" onClick={() => set('resolved')}>
            Marquer résolu
          </button>
        )}
        {c.status !== 'dismissed' && (
          <button type="button" className="secondary" onClick={() => set('dismissed')}>
            Ignorer
          </button>
        )}
        {c.status !== 'open' && (
          <button type="button" className="secondary" onClick={() => set('open')}>
            Rouvrir
          </button>
        )}
      </form>
    </section>
  );
}

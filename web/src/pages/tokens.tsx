// Jetons : liste, actions (avec confirmation), formulaire, secret affiché une seule fois, aperçu de visibilité.
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useParams, useSearch } from '@tanstack/react-router';
import { useState } from 'react';
import { flash } from '../components/flash.ts';
import { Pager } from '../components/shell.tsx';
import {
  CatDot,
  Confirm,
  CopyButton,
  Dt,
  EmptyState,
  ErrorBanner,
  Info,
  Lbl,
  Loading,
  Status,
} from '../components/ui.tsx';
import { del, get, post, put, qs } from '../lib/api.ts';
import { toLocalInput } from '../lib/format.ts';
import { rightsOf, useCategories, useMeta, useRoles } from '../lib/hooks.ts';

type Any = any;

// Secret d'un jeton créé ou tourné : gardé en mémoire le temps d'un affichage, jamais dans l'URL.
let pendingSecret: Any = null;

const DONE: Record<string, string> = {
  revoke: 'Jeton révoqué.',
  suspend: 'Jeton suspendu.',
  reactivate: 'Jeton réactivé.',
  delete: 'Jeton supprimé.',
};

export function TokensPage() {
  const q = useQuery({ queryKey: ['tokens'], queryFn: () => get<Any>('/tokens') });
  const meta = useMeta();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState<{ token: Any; action: string } | null>(null);
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const tokens: Any[] = q.data.tokens;
  const nActive = tokens.filter((t) => t.status === 'active').length;
  const nSusp = tokens.filter((t) => t.status === 'suspended').length;
  const act = (token: Any, action: string) => {
    for (const d of document.querySelectorAll('details.menu[open]')) d.removeAttribute('open');
    setConfirm({ token, action });
  };
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Jetons</h1>
          <p className="meta">
            {nActive} actif{nActive === 1 ? '' : 's'} · {nSusp} suspendu{nSusp === 1 ? '' : 's'}
          </p>
        </div>
        <div className="btn-row">
          <Link className="button" to="/tokens/new">
            Nouveau jeton
          </Link>
        </div>
      </div>
      <section className="card flush">
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">Jeton</th>
                <th scope="col" className="opt">
                  Agent · LLM
                </th>
                <th scope="col">Rôles</th>
                <th scope="col">Statut</th>
                <th scope="col">Dernière utilisation</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {tokens.map((t) => (
                <tr key={t.id} className={`status-${t.status}`}>
                  <td>
                    <span className="cell-main">{t.name}</span>
                    <div className="meta">
                      <code>kura_{t.token_prefix}…</code>
                    </div>
                  </td>
                  <td className="opt">
                    {t.agent}
                    {t.llm && <div className="meta">{t.llm}</div>}
                  </td>
                  <td>
                    <div className="tags">
                      {t.roles.length ? (
                        t.roles.map((r: string) => (
                          <span key={r} className="tag accent">
                            {r}
                          </span>
                        ))
                      ) : (
                        <span className="tag warn">aucun rôle</span>
                      )}
                      {(t.sources as string[])
                        .filter((s) => s !== 'vault')
                        .map((s) => (
                          <span key={s} className="tag info" title="source">
                            {s}:
                          </span>
                        ))}
                    </div>
                  </td>
                  <td>
                    <Status v={t.status} />
                    {t.status_reason && <div className="meta">{t.status_reason}</div>}
                  </td>
                  <td>
                    <Dt value={t.last_used_at} />
                    {t.last_ip && q.data.trust_source_ip && <div className="meta">{t.last_ip}</div>}
                    {t.expires_at && (
                      <div className="meta">
                        expire le <Dt value={t.expires_at} />
                      </div>
                    )}
                  </td>
                  <td className="actions">
                    <div className="btn-row">
                      {t.status !== 'revoked' ? (
                        <>
                          <Link
                            className="button small secondary icon"
                            to="/tokens/$id/edit"
                            params={{ id: t.id }}
                            aria-label={`Modifier ${t.name}`}
                            title="Modifier"
                          >
                            ✎
                          </Link>
                          <Link
                            className="button small secondary"
                            to="/tokens/$id/preview"
                            params={{ id: t.id }}
                          >
                            Aperçu
                          </Link>
                          <details className="menu">
                            <summary
                              className="button small secondary icon"
                              aria-label={`Autres actions pour ${t.name}`}
                              title="Autres actions"
                            >
                              ⋯
                            </summary>
                            <div className="menu-list" role="menu">
                              {t.status === 'active' && (
                                <button
                                  type="button"
                                  className="small secondary"
                                  role="menuitem"
                                  onClick={() => act(t, 'suspend')}
                                >
                                  Suspendre
                                </button>
                              )}
                              {t.status === 'suspended' && (
                                <button
                                  type="button"
                                  className="small secondary"
                                  role="menuitem"
                                  onClick={() => act(t, 'reactivate')}
                                >
                                  Réactiver
                                </button>
                              )}
                              <button
                                type="button"
                                className="small secondary"
                                role="menuitem"
                                onClick={() => act(t, 'rotate')}
                              >
                                Rotation
                              </button>
                              <button
                                type="button"
                                className="small danger ghost"
                                role="menuitem"
                                onClick={() => act(t, 'revoke')}
                              >
                                Révoquer
                              </button>
                            </div>
                          </details>
                        </>
                      ) : (
                        <>
                          <Link
                            className="button small secondary"
                            to="/tokens/$id/preview"
                            params={{ id: t.id }}
                          >
                            Aperçu
                          </Link>
                          <button
                            type="button"
                            className="small danger ghost"
                            onClick={() => act(t, 'delete')}
                          >
                            Supprimer
                          </button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {tokens.length === 0 && (
                <tr>
                  <td colSpan={6}>
                    <EmptyState title="Aucun jeton">
                      <Link className="button" to="/tokens/new">
                        Créer le premier jeton
                      </Link>
                    </EmptyState>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
      {confirm && meta.data && (
        <Confirm
          title={`${meta.data.token_actions[confirm.action].label} le jeton « ${confirm.token.name} » ?`}
          detail={meta.data.token_actions[confirm.action].detail}
          label={meta.data.token_actions[confirm.action].label}
          danger={['revoke', 'rotate', 'delete'].includes(confirm.action)}
          irreversible={['revoke', 'delete'].includes(confirm.action)}
          onClose={() => setConfirm(null)}
          onConfirm={async () => {
            const { token, action } = confirm;
            if (action === 'delete') await del(`/tokens/${token.id}`);
            else {
              const r = await post<Any>(`/tokens/${token.id}/${action}`);
              if (action === 'rotate') {
                pendingSecret = r;
                await qc.invalidateQueries({ queryKey: ['tokens'] });
                await navigate({ to: '/tokens/secret' });
                return;
              }
            }
            setConfirm(null);
            flash(DONE[action], '/tokens');
            await qc.invalidateQueries({ queryKey: ['tokens'] });
          }}
        />
      )}
    </>
  );
}

/** Secret d'un jeton (création ou rotation) : affiché une seule fois. */
export function TokenSecretPage() {
  const [data] = useState(() => {
    const d = pendingSecret;
    pendingSecret = null;
    return d;
  });
  if (!data) {
    return (
      <section className="card narrow">
        <h1>Secret déjà affiché</h1>
        <p className="meta">Un secret de jeton ne s'affiche qu'une fois.</p>
        <div className="form-actions">
          <Link className="button" to="/tokens">
            Retour aux jetons
          </Link>
        </div>
      </section>
    );
  }
  const cli = `claude mcp add --transport http kb ${data.url} --header "Authorization: Bearer ${data.plain}"`;
  const json = `{ "mcpServers": { "kb": { "type": "http", "url": "${data.url}",\n  "headers": { "Authorization": "Bearer \${KB_MCP_TOKEN}" } } } }`;
  return (
    <>
      <div className="page-head">
        <h1>
          Jeton « {data.token.name} » <span className="tag ok">créé</span>
        </h1>
      </div>
      <p className="banner warn" role="alert">
        <strong>Ce jeton ne sera plus jamais affiché.</strong> Copiez-le maintenant ; seul son hash est
        conservé.
      </p>
      <section className="card">
        <h2>Jeton</h2>
        <div className="copy-group">
          <pre id="tok" className="secret">
            {data.plain}
          </pre>
          <CopyButton text={data.plain} />
        </div>
      </section>
      <section className="card">
        <h2>Configurer un client</h2>
        <h3>Claude Code</h3>
        <div className="copy-group">
          <pre id="snip-cli">{cli}</pre>
          <CopyButton text={cli} small />
        </div>
        <h3>
          <code>.mcp.json</code>
        </h3>
        <div className="copy-group">
          <pre id="snip-json">{json}</pre>
          <CopyButton text={json} small />
        </div>
        <p className="hint">
          Avec <code>.mcp.json</code>, exporter <code>KB_MCP_TOKEN</code> dans l'environnement de l'agent
          (jamais dans un fichier versionné).
        </p>
        <div className="form-actions">
          <Link className="button" to="/tokens">
            Terminé, retour aux jetons
          </Link>
        </div>
      </section>
    </>
  );
}

const QUOTAS: [string, string][] = [
  ['rate_per_min', 'Requêtes / min'],
  ['rate_per_day', 'Requêtes / jour'],
  ['bytes_per_hour', 'Octets / heure'],
  ['breaker_notes', 'Coupe-circuit : notes'],
  ['breaker_window_min', 'Fenêtre (min)'],
];

function selected(e: React.ChangeEvent<HTMLSelectElement>): string[] {
  return Array.from(e.target.selectedOptions, (o) => o.value);
}

export function TokenFormPage({ edit }: { edit?: boolean }) {
  const params = useParams({ strict: false }) as { id?: string };
  const id = edit ? params.id : undefined;
  const q = useQuery({
    queryKey: ['token-form', id ?? 'new'],
    queryFn: () => get<Any>(id ? `/tokens/${id}` : '/tokens/form'),
    gcTime: 0,
  });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  return <TokenForm data={q.data} id={id} />;
}

function TokenForm({ data, id }: { data: Any; id?: string }) {
  const meta = useMeta();
  const cats = useCategories();
  const roles = useRoles();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const tz = meta.data?.tz ?? null;
  const s = data.spec;
  const [f, setF] = useState<Any>(() => ({
    name: s.name,
    agent: s.agent,
    llm: s.llm,
    description: s.description,
    roles: s.roles as number[],
    sources: s.sources as string[],
    allowed_cidrs: (s.allowed_cidrs as string[]).join('\n'),
    expires_at: toLocalInput(s.expires_at, tz),
    path_allow: (s.path_allow as string[]).join('\n'),
    path_deny: (s.path_deny as string[]).join('\n'),
    allow_folders: [] as string[],
    deny_folders: [] as string[],
    projects_allow: (s.projects_allow as string[]).join(', '),
    ...Object.fromEntries(QUOTAS.map(([k]) => [k, s[k] ?? ''])),
  }));
  const [error, setError] = useState<unknown>(null);
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setF({ ...f, [k]: e.target.value });
  const toggle = (k: 'roles' | 'sources', v: Any) =>
    setF({ ...f, [k]: f[k].includes(v) ? f[k].filter((x: Any) => x !== v) : [...f[k], v] });
  const defaults = data.defaults;
  const categories = cats.data?.categories ?? [];
  const rights = meta.data?.rights ?? [];
  return (
    <>
      <div className="page-head">
        <div>
          <Link className="back" to="/tokens">
            ← Jetons
          </Link>
          <h1>{data.token ? `Modifier le jeton « ${data.token.name} »` : 'Nouveau jeton'}</h1>
        </div>
      </div>
      <ErrorBanner error={error} />
      <form
        className="card form"
        onSubmit={async (e) => {
          e.preventDefault();
          setError(null);
          const body = { ...f };
          try {
            if (id) {
              await put(`/tokens/${id}`, body);
              await qc.invalidateQueries({ queryKey: ['tokens'] });
              flash('Enregistré.', '/tokens');
              await navigate({ to: '/tokens' });
            } else {
              pendingSecret = await post<Any>('/tokens', body);
              await qc.invalidateQueries({ queryKey: ['tokens'] });
              await navigate({ to: '/tokens/secret' });
            }
          } catch (err) {
            setError(err);
            window.scrollTo(0, 0);
          }
        }}
      >
        <div className="fs-grid">
          <fieldset className="wide">
            <legend>Identité</legend>
            <div className="form-grid cols-id">
              <label htmlFor="k-name">
                <Lbl text="Nom" k="token_name" />
                <input
                  id="k-name"
                  name="name"
                  value={f.name}
                  onChange={set('name')}
                  required
                  placeholder="ava@claude-sonnet"
                  pattern="[A-Za-z0-9][A-Za-z0-9._@+\-]{0,63}"
                  title="Lettres, chiffres, . _ @ + -"
                />
              </label>
              <label htmlFor="k-agent">
                <Lbl text="Agent" k="token_agent" />
                <input id="k-agent" name="agent" value={f.agent} onChange={set('agent')} required />
              </label>
              <label htmlFor="k-llm">
                <Lbl text="LLM" k="token_llm" />
                <input id="k-llm" name="llm" value={f.llm} onChange={set('llm')} />
              </label>
              <label htmlFor="k-desc">
                <Lbl text="Description" k="token_description" />
                <input id="k-desc" name="description" value={f.description} onChange={set('description')} />
              </label>
            </div>
          </fieldset>
          <fieldset className="wide">
            <legend className="lbl">
              Rôles
              <Info k="token_roles" />
            </legend>
            <div className="checks stack">
              {(roles.data?.roles ?? []).map((r) => (
                <label key={r.id} className="check role-pick">
                  <input
                    type="checkbox"
                    name="roles"
                    value={r.id}
                    checked={f.roles.includes(r.id)}
                    onChange={() => toggle('roles', r.id)}
                  />{' '}
                  <span>
                    <strong>{r.name}</strong>
                    {r.description && <span className="meta"> {r.description}</span>}
                    <span className="rights-sum">
                      {categories.map((c) => {
                        const rs = rightsOf(r, c.name.toLowerCase(), rights);
                        return rs.length ? (
                          <span key={c.name} className="tag">
                            <CatDot tone={meta.data?.level_tone[String(c.level)] ?? ''} />
                            {c.label} {rs.map((x) => meta.data?.right_short[x]).join('')}
                          </span>
                        ) : null;
                      })}
                      {(() => {
                        const rs = rightsOf(r, meta.data?.unclassified ?? '_unclassified', rights);
                        return rs.length ? (
                          <span className="tag warn">
                            Non classée {rs.map((x) => meta.data?.right_short[x]).join('')}
                          </span>
                        ) : null;
                      })()}
                      {[...r.caps].sort().map((cap) => (
                        <span key={cap} className="tag accent">
                          {meta.data?.cap_label[cap]}
                        </span>
                      ))}
                    </span>
                  </span>
                </label>
              ))}
              {roles.data && roles.data.roles.length === 0 && (
                <p className="meta">
                  Aucun rôle : créez-en un dans <Link to="/roles">Rôles</Link>.
                </p>
              )}
            </div>
          </fieldset>
          <fieldset>
            <legend className="lbl">
              Sources
              <Info k="token_sources" />
            </legend>
            <div className="checks stack">
              {data.sources.map((src: Any) => (
                <label key={src.name} className="check">
                  <input
                    type="checkbox"
                    name="sources"
                    value={src.name}
                    checked={f.sources.includes(src.name)}
                    onChange={() => toggle('sources', src.name)}
                  />{' '}
                  <code>{src.name}</code>
                  {src.description && ` ${src.description}`}{' '}
                  <span className={`tag${src.writable ? ' warn' : ''}`}>
                    {src.writable ? 'read-write' : 'read-only'}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend>Réseau et expiration</legend>
            <div className="pair">
              <label htmlFor="k-cidr">
                <span className="lbl">
                  CIDR autorisés
                  <Info k="token_cidrs" />
                  {!data.trust_source_ip && (
                    <>
                      {' '}
                      <span className="tag warn" title="contrôles IP désactivés (Administration › Réseau)">
                        ignorés
                      </span>
                    </>
                  )}
                </span>
                <textarea
                  id="k-cidr"
                  className="one-line"
                  name="allowed_cidrs"
                  rows={1}
                  placeholder="198.51.100.0/24"
                  value={f.allowed_cidrs}
                  onChange={set('allowed_cidrs')}
                />
              </label>
              <label htmlFor="k-exp">
                <Lbl text="Expiration (heure locale)" k="token_expires" />
                <input
                  id="k-exp"
                  className="full"
                  type="datetime-local"
                  name="expires_at"
                  value={f.expires_at}
                  onChange={set('expires_at')}
                />
              </label>
            </div>
          </fieldset>
          <fieldset className="wide">
            <legend>Dossiers</legend>
            <div className="form-grid lists">
              <label htmlFor="k-allow">
                <Lbl text="Dossiers autorisés" k="token_path_allow" />
                <textarea
                  id="k-allow"
                  name="path_allow"
                  rows={5}
                  value={f.path_allow}
                  onChange={set('path_allow')}
                />
              </label>
              <label htmlFor="k-allow-pick">
                <Lbl text="Ajouter des dossiers autorisés" k="token_folder_pick" uid="allow" />
                <select
                  id="k-allow-pick"
                  name="allow_folders"
                  multiple
                  size={5}
                  value={f.allow_folders}
                  onChange={(e) => setF({ ...f, allow_folders: selected(e) })}
                >
                  {data.folders.map((d: string) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
              </label>
              <label htmlFor="k-deny">
                <Lbl text="Dossiers interdits" k="token_path_deny" />
                <textarea
                  id="k-deny"
                  name="path_deny"
                  rows={5}
                  value={f.path_deny}
                  onChange={set('path_deny')}
                />
              </label>
              <label htmlFor="k-deny-pick">
                <Lbl text="Ajouter des dossiers interdits" k="token_folder_pick" uid="deny" />
                <select
                  id="k-deny-pick"
                  name="deny_folders"
                  multiple
                  size={5}
                  value={f.deny_folders}
                  onChange={(e) => setF({ ...f, deny_folders: selected(e) })}
                >
                  {data.folders.map((d: string) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label htmlFor="k-proj">
              <Lbl text="Projets autorisés (séparés par des virgules)" k="token_projects" />
              <input
                id="k-proj"
                name="projects_allow"
                value={f.projects_allow}
                onChange={set('projects_allow')}
              />
            </label>
          </fieldset>
          <fieldset className="wide">
            <legend className="lbl">
              Quotas
              <Info k="token_quotas" />
            </legend>
            <div className="form-grid">
              {QUOTAS.map(([k, label]) => (
                <label key={k}>
                  {label}{' '}
                  <input
                    name={k}
                    inputMode="numeric"
                    value={f[k]}
                    onChange={set(k)}
                    placeholder={String(defaults[k])}
                  />
                </label>
              ))}
            </div>
          </fieldset>
        </div>
        <div className="form-actions sticky">
          <button type="submit">{data.token ? 'Enregistrer' : 'Créer le jeton'}</button>
          <Link className="button secondary" to="/tokens">
            Annuler
          </Link>
        </div>
      </form>
    </>
  );
}

export function PreviewPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const search = useSearch({ strict: false }) as Record<string, string | undefined>;
  const navigate = useNavigate();
  const meta = useMeta();
  const cats = useCategories();
  const q = useQuery({
    queryKey: ['preview', id, search],
    queryFn: () => get<Any>(`/tokens/${id}/preview${qs(search)}`),
  });
  const [testPath, setTestPath] = useState(search.test_path ?? '');
  const [folder, setFolder] = useState(search.folder ?? '');
  const [sens, setSens] = useState(search.sensitivity ?? '');
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  const categories = cats.data?.categories ?? [];
  const catOf = (name: string | null) =>
    categories.find((c) => c.name.toLowerCase() === (name ?? '').toLowerCase());
  const go = (s: Record<string, string | undefined>) =>
    navigate({
      to: '/tokens/$id/preview',
      params: { id },
      search: Object.fromEntries(Object.entries(s).filter(([, v]) => v)) as Record<string, string>,
    });
  return (
    <>
      <div className="page-head">
        <div>
          <Link className="back" to="/tokens">
            ← Jetons
          </Link>
          <h1 className="lbl">
            Visibilité de « {d.token.name} »
            <Info k="page_preview" />
          </h1>
        </div>
      </div>
      <div className="preview-top">
        <div className="kpi">
          <div className="kpi-label">Notes visibles</div>
          <div className="kpi-value" id="visible-count">
            {d.total}
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">Inscriptibles</div>
          <div className="kpi-value" id="writable-count">
            {d.writable_count}
          </div>
        </div>
        <section className="card test-path">
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              go({ ...search, test_path: testPath, page: undefined });
            }}
          >
            <label className="field grow">
              Tester un chemin
              <input
                name="test_path"
                className="mono"
                value={testPath}
                onChange={(e) => setTestPath(e.target.value)}
                placeholder="2. Perso/Santé/Bilan.md ou docs:guides/x.md"
              />
            </label>
            <button type="submit" className="secondary">
              Tester
            </button>
          </form>
          {d.explain && (
            <p className={`banner ${d.explain.visible ? 'ok' : 'err'}`} role="status">
              <code>{d.explain.path}</code> : {d.explain.reason}
              {d.explain.visible && (
                <>
                  {' — '}
                  {d.explain.writable ? (
                    <span className="tag warn">inscriptible</span>
                  ) : (
                    <span className="meta">{d.explain.write_reason}</span>
                  )}
                </>
              )}
            </p>
          )}
        </section>
      </div>
      <form
        className="card filters"
        onSubmit={(e) => {
          e.preventDefault();
          go({ folder, sensitivity: sens });
        }}
      >
        <label className="field">
          Dossier
          <select name="folder" value={folder} onChange={(e) => setFolder(e.target.value)}>
            <option value="">(tous)</option>
            {d.folders.map((x: string) => (
              <option key={x} value={x}>
                {x}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          Catégorie
          <select name="sensitivity" value={sens} onChange={(e) => setSens(e.target.value)}>
            <option value="">(toutes)</option>
            {categories.map((c) => (
              <option key={c.name} value={c.name}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        <div className="btn-row">
          <button type="submit">Filtrer</button>
          <button
            type="button"
            className="secondary"
            title="Réinitialiser les filtres"
            onClick={() => {
              setFolder('');
              setSens('');
              setTestPath('');
              go({});
            }}
          >
            Effacer
          </button>
        </div>
      </form>
      <section className="card flush">
        <div className="scroll">
          <table id="preview">
            <thead>
              <tr>
                <th scope="col">Chemin</th>
                <th scope="col">Catégorie</th>
                <th scope="col">Inscriptible</th>
              </tr>
            </thead>
            <tbody>
              {d.items.map((it: Any) => {
                const c = catOf(it.category);
                return (
                  <tr key={it.path}>
                    <td className="path">{it.path}</td>
                    <td>
                      <span className={`tag ${c ? (meta.data?.level_tone[String(c.level)] ?? '') : ''}`}>
                        {c ? c.label : it.category}
                      </span>
                    </td>
                    <td>
                      {it.writable ? (
                        <span className="tag warn">oui</span>
                      ) : (
                        <span className="muted">non</span>
                      )}
                    </td>
                  </tr>
                );
              })}
              {d.items.length === 0 && (
                <tr>
                  <td colSpan={3}>
                    <EmptyState title="Aucune note visible pour ces filtres" />
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <Pager
          total={d.filtered}
          page={d.page}
          pages={d.pages}
          go={(p) => go({ ...search, page: String(p) })}
        />
      </section>
    </>
  );
}

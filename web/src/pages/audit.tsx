// Journal d'audit : filtres, pagination, export CSV, détail d'une entrée, diff d'un commit.
import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useParams, useSearch } from '@tanstack/react-router';
import { useState } from 'react';
import { Pager } from '../components/shell.tsx';
import { Dt, EmptyState, ErrorBanner, Info, KindTag, Loading, Status } from '../components/ui.tsx';
import { API, get, qs } from '../lib/api.ts';
import { useMeta } from '../lib/hooks.ts';

type Any = any;
const FILTERS = ['since', 'until', 'token', 'kind', 'tool', 'status', 'path'] as const;

export function AuditPage() {
  const search = useSearch({ strict: false }) as Record<string, string | undefined>;
  const navigate = useNavigate();
  const meta = useMeta();
  const q = useQuery({ queryKey: ['audit', search], queryFn: () => get<Any>(`/audit${qs(search)}`) });
  const [f, setF] = useState<Record<string, string>>(() =>
    Object.fromEntries(FILTERS.map((k) => [k, search[k] ?? ''])),
  );
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  const filterQs = Object.fromEntries(FILTERS.map((k) => [k, d.filters[k]]));
  const go = (s: Record<string, string | number | undefined>) =>
    navigate({
      to: '/audit',
      search: Object.fromEntries(
        Object.entries(s)
          .filter(([, v]) => v !== undefined && v !== '')
          .map(([k, v]) => [k, String(v)]),
      ),
    });
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setF({ ...f, [k]: e.target.value });
  const statuses: string[] = meta.data?.audit_statuses ?? [];
  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="lbl">
            Journal d'audit
            <Info k="page_audit" />
          </h1>
        </div>
        <div className="btn-row">
          <a className="button secondary" href={`${API}/audit/export.csv${qs(filterQs)}`}>
            Export CSV
          </a>
        </div>
      </div>
      <form
        className="card filters"
        onSubmit={(e) => {
          e.preventDefault();
          go({ ...f, n: d.size === 100 ? undefined : d.size });
        }}
      >
        <label className="field">
          Depuis
          <input type="date" name="since" value={f.since} onChange={set('since')} />
        </label>
        <label className="field">
          Jusqu'au
          <input type="date" name="until" value={f.until} onChange={set('until')} />
        </label>
        <label className="field">
          Jeton
          <select name="token" value={f.token} onChange={set('token')}>
            <option value="">(tous)</option>
            {d.tokens.map((t: Any) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          Type
          <select name="kind" value={f.kind} onChange={set('kind')}>
            <option value="">(tous)</option>
            {(meta.data?.audit_kinds ?? []).map((k) => (
              <option key={k}>{k}</option>
            ))}
          </select>
        </label>
        <label className="field">
          Outil / action
          <input name="tool" value={f.tool} onChange={set('tool')} placeholder="read_note" />
        </label>
        <label className="field">
          Statut
          <select name="status" value={f.status} onChange={set('status')}>
            <option value="">(tous)</option>
            {statuses.map((s) => (
              <option key={s}>{s}</option>
            ))}
            {f.status && !statuses.includes(f.status) && <option>{f.status}</option>}
          </select>
        </label>
        <label className="field">
          Chemin contient
          <input name="path" value={f.path} onChange={set('path')} />
        </label>
        <div className="btn-row">
          <button type="submit">Filtrer</button>
          <button
            type="button"
            className="secondary"
            title="Réinitialiser les filtres"
            onClick={() => {
              setF(Object.fromEntries(FILTERS.map((k) => [k, ''])));
              go({});
            }}
          >
            Effacer
          </button>
        </div>
      </form>
      <section className="card flush">
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col" className="num opt">
                  #
                </th>
                <th scope="col">Date</th>
                <th scope="col">Type</th>
                <th scope="col">Jeton</th>
                {d.trust_source_ip && <th scope="col">IP</th>}
                <th scope="col">Outil / action</th>
                <th scope="col">Statut</th>
                <th scope="col">Notes</th>
                <th scope="col" className="num">
                  Octets
                </th>
                <th scope="col" className="num opt">
                  Durée
                </th>
                <th scope="col">Commit</th>
              </tr>
            </thead>
            <tbody>
              {d.rows.map((r: Any) => {
                const kind = r.kind === 'mcp' && r.channel ? r.channel : r.kind;
                return (
                  <tr key={r.id}>
                    <td className="num opt">
                      <Link to="/audit/$id" params={{ id: String(r.id) }}>
                        {r.id}
                      </Link>
                    </td>
                    <td className="nowrap">
                      <Link className="row-link" to="/audit/$id" params={{ id: String(r.id) }}>
                        <Dt value={r.ts} />
                      </Link>
                    </td>
                    <td>
                      <KindTag kind={kind} />
                    </td>
                    <td className="nowrap">{r.token_name || '—'}</td>
                    {d.trust_source_ip && <td>{r.ip || '—'}</td>}
                    <td>
                      <code>{r.tool_or_action}</code>
                    </td>
                    <td>
                      <Status v={r.status} />
                    </td>
                    <td className="path trunc" title={r.notes.join('\n')}>
                      {r.notes.length > 0 && (
                        <>
                          {r.notes[0]}
                          {r.notes.length > 1 && <span className="meta"> +{r.notes.length - 1}</span>}
                        </>
                      )}
                    </td>
                    <td className="num" title={`${r.bytes_out} octets`}>
                      {r.bytes_h}
                    </td>
                    <td className="num opt">{r.duration_ms} ms</td>
                    <td className="nowrap">
                      {r.commit_sha && (
                        <Link to="/commit/$sha" params={{ sha: r.commit_sha }}>
                          <code>{r.commit_sha.slice(0, 7)}</code>
                        </Link>
                      )}
                    </td>
                  </tr>
                );
              })}
              {d.rows.length === 0 && (
                <tr>
                  <td colSpan={11}>
                    <EmptyState title="Aucune entrée pour ces filtres">
                      <Link to="/audit">Réinitialiser</Link>
                    </EmptyState>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <Pager
          total={d.total}
          page={d.page}
          pages={d.pages}
          go={(p) => go({ ...filterQs, n: d.size, page: p })}
          size={d.size}
          sizes={meta.data?.page_sizes}
          setSize={(n) => go({ ...filterQs, n, page: 1 })}
        />
      </section>
    </>
  );
}

export function AuditDetailPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const q = useQuery({ queryKey: ['audit-entry', id], queryFn: () => get<Any>(`/audit/${id}`) });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const e = q.data;
  const kind = e.kind === 'mcp' && e.channel ? e.channel : e.kind;
  return (
    <>
      <div className="page-head">
        <div>
          <Link className="back" to="/audit">
            ← Journal d'audit
          </Link>
          <h1>
            Événement #{e.id} <Status v={e.status} />
          </h1>
          <p className="meta">
            <Dt value={e.ts} mode="full" />
          </p>
        </div>
      </div>
      <div className="grid">
        <section className="card">
          <h2>Requête</h2>
          <dl className="rows">
            <dt>Date</dt>
            <dd>
              <Dt value={e.ts} mode="full" />
            </dd>
            <dt>Type</dt>
            <dd>
              <KindTag kind={kind} />
            </dd>
            <dt>Jeton</dt>
            <dd>
              {e.token_name || '—'}
              {e.token_id && (
                <div className="meta">
                  <code>{e.token_id}</code>
                </div>
              )}
            </dd>
            <dt>IP</dt>
            <dd>
              {e.ip || '—'}
              {!e.trust_source_ip && (
                <div className="meta">vue par le conteneur (contrôles IP désactivés)</div>
              )}
            </dd>
            <dt>Outil / action</dt>
            <dd>
              <code>{e.tool_or_action}</code>
            </dd>
            <dt>Statut</dt>
            <dd>
              <Status v={e.status} />
            </dd>
            <dt>request_id</dt>
            <dd>{e.request_id ? <code>{e.request_id}</code> : '—'}</dd>
            <dt>Octets renvoyés</dt>
            <dd title={`${e.bytes_out} octets`}>{e.bytes_h}</dd>
            <dt>Durée</dt>
            <dd>{e.duration_ms} ms</dd>
          </dl>
        </section>
        <section className="card">
          <h2>Effets</h2>
          <dl className="rows">
            <dt>Notes touchées</dt>
            <dd>
              {e.notes.length ? (
                <ul className="plain">
                  {e.notes.map((n: string) => (
                    <li key={n}>
                      <span className="path">{n}</span>
                      {e.commit_sha && (
                        <>
                          {' '}
                          <Link
                            className="button small secondary"
                            to="/commit/$sha"
                            params={{ sha: e.commit_sha }}
                            search={{ path: n }}
                          >
                            Voir le diff
                          </Link>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                '—'
              )}
            </dd>
            <dt>Commit</dt>
            <dd>
              {e.commit_sha ? (
                <Link to="/commit/$sha" params={{ sha: e.commit_sha }}>
                  <code>{e.commit_sha}</code>
                </Link>
              ) : (
                '—'
              )}
            </dd>
          </dl>
          <details open>
            <summary>Arguments (sans contenu)</summary>
            <pre>{JSON.stringify(e.args, null, 2)}</pre>
          </details>
        </section>
      </div>
    </>
  );
}

function diffClass(l: string): string | undefined {
  if (l.startsWith('+++') || l.startsWith('---') || l.startsWith('diff ') || l.startsWith('index '))
    return 'd-meta';
  if (l.startsWith('+')) return 'd-add';
  if (l.startsWith('-')) return 'd-del';
  if (l.startsWith('@@')) return 'd-hunk';
  return undefined;
}

export function CommitPage() {
  const { sha } = useParams({ strict: false }) as { sha: string };
  const { path } = useSearch({ strict: false }) as { path?: string };
  const q = useQuery({
    queryKey: ['commit', sha, path],
    queryFn: () => get<Any>(`/commits/${encodeURIComponent(sha)}${qs({ path })}`),
  });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  return (
    <>
      <div className="page-head">
        <div>
          <Link className="back" to="/audit">
            ← Journal d'audit
          </Link>
          <h1>
            Commit <code>{d.sha.slice(0, 12)}</code>
          </h1>
          {d.path && <p className="meta path">{d.path}</p>}
        </div>
      </div>
      <section className="card flush">
        <pre className="diff">
          {d.text.split('\n').map((l: string, i: number) => (
            <span key={i} className={diffClass(l)}>
              {l}
            </span>
          ))}
        </pre>
      </section>
    </>
  );
}

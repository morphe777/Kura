// Tableau de bord : alertes, indicateurs, activité (SVG calculé par le serveur), appelants, index, git.
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useSearch } from '@tanstack/react-router';
import { AlertKind, Dt, ErrorBanner, Loading } from '../components/ui.tsx';
import { get, post, qs } from '../lib/api.ts';

type Any = any;

export function DashboardPage() {
  const search = useSearch({ strict: false }) as { p?: string };
  const navigate = useNavigate();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ['dashboard', search.p ?? ''],
    queryFn: () => get<Any>(`/dashboard${qs({ p: search.p })}`),
  });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  return (
    <>
      <div className="page-head">
        <h1>Tableau de bord</h1>
        <nav className="segmented" aria-label="Période">
          {d.periods.map((p: Any) => (
            <a
              key={p.key}
              href={`/admin/?p=${p.key}`}
              aria-current={p.key === d.period.key ? 'true' : undefined}
              onClick={(e) => {
                e.preventDefault();
                navigate({ to: '/', search: { p: p.key } });
              }}
            >
              {p.label}
            </a>
          ))}
        </nav>
      </div>

      {d.alerts.length > 0 && (
        <section className="card flush alerting">
          <div className="card-head">
            <h2>Alertes non acquittées</h2>
            <span className="tag err">{d.alerts.length}</span>
          </div>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Date</th>
                  <th scope="col">Type</th>
                  <th scope="col">Détail</th>
                  <th scope="col">
                    <span className="visually-hidden">Action</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {d.alerts.map((a: Any) => (
                  <tr key={a.id}>
                    <td>
                      <Dt value={a.ts} />
                    </td>
                    <td>
                      <AlertKind k={a.kind} />
                    </td>
                    <td>{a.detail}</td>
                    <td className="actions">
                      <button
                        type="button"
                        className="small secondary"
                        onClick={async () => {
                          await post(`/alerts/${a.id}/ack`);
                          await qc.invalidateQueries({ queryKey: ['dashboard'] });
                        }}
                      >
                        Acquitter
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section className="kpis" aria-label={`Indicateurs sur ${d.period.label}`}>
        {d.tiles.map((t: Any) => (
          <div key={t.label} className={`kpi${t.alert ? ' kpi-alert' : ''}`}>
            <div className="kpi-label">{t.label}</div>
            <div className="kpi-value">
              {t.value}
              {t.label === 'Agents actifs' && <span className="kpi-of"> / {d.active_tokens}</span>}
            </div>
            <div className="kpi-sub">
              {t.delta ? (
                <>
                  <span className="delta">
                    {t.delta.sign === 'up' ? '▲' : t.delta.sign === 'down' ? '▼' : '='}{' '}
                    {Math.abs(t.delta.pct)} %
                  </span>{' '}
                  vs {d.period.label} préc.
                </>
              ) : t.sub ? (
                <>
                  {t.sub}
                  {t.hint && (
                    <>
                      {' · '}
                      <span title={t.hint}>{t.hint}</span>
                    </>
                  )}
                </>
              ) : t.label === 'Agents actifs' ? (
                'jetons actifs ayant appelé'
              ) : (
                ' '
              )}
            </div>
          </div>
        ))}
      </section>

      <section className="card">
        <div className="card-head">
          <h2>
            Activité ({d.period.label}, heure {d.tz_name})
          </h2>
          <span className="legend">
            <span className="sw sw-ok" />
            succès <span className="sw sw-ko" />
            échecs
          </span>
        </div>
        {d.chart.empty ? (
          <div className="empty-state">
            <strong>Aucune requête sur la période</strong>
          </div>
        ) : (
          <svg
            className="chart"
            viewBox={`0 0 ${d.chart.w} ${d.chart.h}`}
            role="img"
            aria-label="Requêtes MCP par tranche, succès et échecs"
          >
            {d.chart.ticks.map((t: Any, i: number) => (
              <g key={`t${i}`}>
                <line className="grid" x1={d.chart.pad_l} x2={d.chart.w} y1={t.y} y2={t.y} />
                <text className="axis" x={d.chart.pad_l - 6} y={t.y + 4} textAnchor="end">
                  {t.label}
                </text>
              </g>
            ))}
            {d.chart.bars.map((b: Any, i: number) => (
              <g key={`b${i}`}>
                <title>{b.title}</title>
                <rect className="hit" x={b.x} y={0} width={b.w} height={d.chart.base_y} />
                {b.ok_h ? (
                  <rect className="bar-ok" x={b.x} y={b.ok_y} width={b.w} height={b.ok_h} rx={1.5} />
                ) : null}
                {b.ko_h ? (
                  <rect className="bar-ko" x={b.x} y={b.ko_y} width={b.w} height={b.ko_h} rx={1.5} />
                ) : null}
              </g>
            ))}
            {d.chart.xlabels.map((l: Any, i: number) => (
              <text key={`x${i}`} className="axis" x={l.x} y={d.chart.h - 4} textAnchor="middle">
                {l.label}
              </text>
            ))}
          </svg>
        )}
      </section>

      <section className="card flush">
        <div className="card-head">
          <h2>Qui appelle ({d.period.label})</h2>
          {d.alerts.length === 0 && <span className="tag ok dot">Aucune alerte</span>}
        </div>
        {d.callers.length ? (
          <div className="scroll">
            <table className="callers">
              <thead>
                <tr>
                  <th scope="col">Jeton</th>
                  <th scope="col" className="col-bar">
                    Part des requêtes
                  </th>
                  <th scope="col" className="num">
                    Requêtes
                  </th>
                  <th scope="col" className="num">
                    Échecs
                  </th>
                  <th scope="col" className="num">
                    Écritures
                  </th>
                  <th scope="col" className="num" title="Notes distinctes lues">
                    Notes lues
                  </th>
                  <th scope="col" className="num">
                    Dernier appel
                  </th>
                </tr>
              </thead>
              <tbody>
                {d.callers.map((t: Any) => (
                  <tr key={t.name}>
                    <td className="cell-main">{t.name}</td>
                    <td className="col-bar">
                      <svg className="hbar" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
                        <rect className="track" width="100" height="8" rx="2" />
                        <rect className="fill" width={t.w} height="8" rx="2" />
                      </svg>
                      <span className="meta">{t.share} %</span>
                    </td>
                    <td className="num">{t.requests}</td>
                    <td className={`num${t.failed ? ' warn-text' : ''}`}>{t.failed}</td>
                    <td className="num">{t.writes}</td>
                    <td className="num">{t.distinct}</td>
                    <td className="num">
                      <Dt value={t.last_ts} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty-state">
            <strong>Aucune requête sur la période</strong>Les appels MCP des agents apparaîtront ici.
          </div>
        )}
      </section>

      <section className="grid">
        <BarList title="Outils les plus appelés" items={d.tools} code />
        <BarList title="Notes les plus lues" items={d.top_notes} />
      </section>

      <section className="grid">
        <div className="card">
          <h2>Index</h2>
          <dl className="rows">
            <dt>Notes</dt>
            <dd>{d.counts.notes}</dd>
            <dt>Visibles par ≥ 1 jeton actif</dt>
            <dd>{d.visible_any}</dd>
            <dt>Non classées</dt>
            <dd>
              {d.counts.unclassified ? (
                <Link to="/unclassified">
                  <span className="tag warn">{d.counts.unclassified}</span>
                </Link>
              ) : (
                <span className="tag ok">0</span>
              )}
            </dd>
            <dt>Inbox des agents</dt>
            <dd>
              <Link to="/folders">
                <span className={`tag ${d.inbox > d.inbox_threshold ? 'warn' : 'ok'}`}>{d.inbox}</span>
              </Link>{' '}
              <span className="meta">seuil {d.inbox_threshold}</span>
            </dd>
            <dt>Chunks</dt>
            <dd>{d.counts.chunks}</dd>
            <dt>Sources</dt>
            <dd>
              <div className="tags">
                {d.sources.map((s: Any) => (
                  <span
                    key={s.name}
                    className={`tag${s.writable ? ' accent' : ''}`}
                    title={`${s.description || s.root} (${s.writable ? 'read-write' : 'read-only'})`}
                  >
                    {s.name}
                  </span>
                ))}
              </div>
            </dd>
            <dt>Dernier scan</dt>
            <dd>
              <Dt value={d.last_scan} />
              {d.last_stats && <span className="meta"> ({d.last_stats.duration_s} s)</span>}
            </dd>
          </dl>
        </div>
        <div className="card">
          <h2>Git</h2>
          <dl className="rows">
            <dt>Dernier commit</dt>
            <dd>
              {d.git_last ? (
                <>
                  <Link to="/commit/$sha" params={{ sha: d.git_last.sha }}>
                    <code>{d.git_last.sha.slice(0, 10)}</code>
                  </Link>
                  <div className="meta">
                    {d.git_last.author} · {d.git_last.subject}
                  </div>
                </>
              ) : (
                '—'
              )}
            </dd>
            <dt>Commits en attente</dt>
            <dd>
              {d.git_pending ? (
                <span className="tag warn">{d.git_pending}</span>
              ) : (
                <span className="tag ok">0</span>
              )}
            </dd>
            <dt>Dernière erreur</dt>
            <dd>
              {d.git_error ? (
                <span className="tag err">{d.git_error}</span>
              ) : (
                <span className="tag ok">aucune</span>
              )}
            </dd>
          </dl>
        </div>
        <div className="card">
          <h2>Serveur</h2>
          <dl className="rows">
            <dt>Version</dt>
            <dd>{d.version}</dd>
            <dt>Uptime</dt>
            <dd>{d.uptime}</dd>
            <dt>Contrôles IP applicatifs</dt>
            <dd>
              {d.trust_source_ip ? (
                <span className="tag ok">actifs</span>
              ) : (
                <>
                  <span className="tag">désactivés</span>{' '}
                  <Link to="/settings" className="meta">
                    détails
                  </Link>
                </>
              )}
            </dd>
          </dl>
        </div>
      </section>
    </>
  );
}

function BarList({ title, items, code }: { title: string; items: Any[]; code?: boolean }) {
  return (
    <div className="card">
      <h2>{title}</h2>
      {items.length ? (
        <ul className="barlist">
          {items.map((b: Any) => (
            <li key={b.label}>
              {code ? (
                <code>{b.label}</code>
              ) : (
                <span className="path" title={b.label}>
                  {b.label}
                </span>
              )}
              <svg className="hbar" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
                <rect className="fill" width={b.w} height="8" rx="2" />
              </svg>
              <span className="num">{b.value}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">—</p>
      )}
    </div>
  );
}

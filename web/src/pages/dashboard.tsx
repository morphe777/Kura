// Tableau de bord (refonte E101) : titre, alertes à acquitter, six tuiles, activité, qui appelle, outils et
// notes, Index / Git / Serveur. Tous les chiffres viennent de /dashboard ; ici, seulement le dessin (SVG, sans
// style inline : CSP).
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useSearch } from '@tanstack/react-router';
import { useEffect, useRef, useState } from 'react';
import { Confirm, Dt, ErrorBanner, Info, Loading } from '../components/ui.tsx';
import { get, post, qs } from '../lib/api.ts';
import { parseIso, plural, timeOf } from '../lib/format.ts';
import { useMeta } from '../lib/hooks.ts';

type Any = any;
type Delta = { pct: number; sign: 'up' | 'down' | 'flat' } | null;

const fr1 = (n: number) => n.toLocaleString('fr-FR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** Largeur réelle d'un élément (graphiques dessinés à la bonne taille : texte net, ronds ronds). */
function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

/** « il y a 13 min » (par rapport à l'heure du serveur). */
function ago(ts: string | null, now: string): string {
  const a = parseIso(ts);
  const b = parseIso(now);
  if (!a || !b) return '—';
  const min = Math.max(0, Math.floor((b.getTime() - a.getTime()) / 60000));
  if (min < 1) return "à l'instant";
  if (min < 60) return `il y a ${min} min`;
  const h = Math.floor(min / 60);
  if (h < 24) return `il y a ${h} h`;
  return `il y a ${Math.floor(h / 24)} j`;
}

/** Deux initiales : première lettre, puis celle qui suit « _ » (ou une majuscule interne), sinon la deuxième. */
export function initials(name: string): string {
  const letters = name.replace(/[^\p{L}\p{N}_]/gu, '');
  const first = letters.match(/[\p{L}\p{N}]/u)?.[0] ?? '?';
  const rest = letters.slice(letters.indexOf(first) + 1);
  const second =
    rest.match(/_([\p{L}\p{N}])/u)?.[1] ??
    rest.match(/\p{Lu}/u)?.[0] ??
    rest.match(/[\p{L}\p{N}]/u)?.[0] ??
    '';
  return (first + second).toUpperCase();
}

export function DashboardPage() {
  const search = useSearch({ strict: false }) as { p?: string };
  const navigate = useNavigate();
  const meta = useMeta();
  const q = useQuery({
    queryKey: ['dashboard', search.p ?? ''],
    queryFn: () => get<Any>(`/dashboard${qs({ p: search.p })}`),
  });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  const tz = meta.data?.tz ?? null;
  const tzLabel = tz === 'Europe/Paris' ? 'heure de Paris' : `heure ${d.tz_name}`;
  return (
    <div className="dash">
      <div className="dash-head">
        <div>
          <h1>Tableau de bord</h1>
          <p className="dash-sub">
            {d.period.key === '7d' ? '7 derniers jours' : 'Dernières 24 h'} · relu à {timeOf(d.now, tz)},{' '}
            {tzLabel}
          </p>
        </div>
        <div className="dash-head-actions">
          {d.alerts.length === 0 && <span className="tag ok dot">Aucune alerte</span>}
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
      </div>

      {d.alerts.length > 0 && <Alerts alerts={d.alerts} telegram={d.telegram_alerts} />}
      <Tiles d={d} />
      <Activity d={d} tzLabel={tzLabel} />
      <Callers d={d} />
      <div className="dash-pair">
        <Tools d={d} />
        <Notes d={d} />
      </div>
      <div className="dash-trio">
        <IndexCard d={d} />
        <GitCard d={d} />
        <ServerCard d={d} />
      </div>
    </div>
  );
}

// -- 2. Alertes à acquitter --------------------------------------------------------------------------------
function AlertIcon({ kind }: { kind: string }) {
  if (kind === 'read_watch')
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z" />
        <circle cx="12" cy="12" r="3" />
      </svg>
    );
  if (kind === 'git_revert')
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M9 14 4 9l5-5" />
        <path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
      </svg>
    );
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" />
      <path d="M12 9v4M12 17h.01" />
    </svg>
  );
}

function Alerts({ alerts, telegram }: { alerts: Any[]; telegram: boolean }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const refresh = async () => {
    await qc.invalidateQueries({ queryKey: ['dashboard'] });
    await qc.invalidateQueries({ queryKey: ['status'] });
  };
  return (
    <section className="card flush dash-alerts" aria-label="Alertes à acquitter">
      <div className="card-head">
        <h2>
          <span className="dot-am" aria-hidden="true" />
          {plural(alerts.length, 'alerte')} à acquitter
          {telegram && <span className="meta"> · aussi envoyées sur Telegram</span>}
        </h2>
        <button type="button" className="secondary" onClick={() => setConfirm(true)}>
          Tout acquitter
        </button>
      </div>
      <ul className="alert-list">
        {alerts.map((a: Any) => (
          <li key={a.id}>
            <span className="alert-icon">
              <AlertIcon kind={a.kind} />
            </span>
            <div className="alert-body">
              <div className="alert-line">
                <code className="alert-kind">{a.kind}</code>
                {a.subject && <strong>{a.subject}</strong>}
                <span className="meta">
                  <Dt value={a.ts} />
                </span>
              </div>
              <p className="meta">{a.detail}</p>
              {a.link?.to === 'audit' && (
                <Link to="/audit" search={{ token: a.link.token }}>
                  Voir dans l'audit
                </Link>
              )}
              {a.link?.to === 'commit' && (
                <Link to="/commit/$sha" params={{ sha: a.link.sha }} search={{ path: a.link.path }}>
                  Voir le diff
                </Link>
              )}
            </div>
            <button
              type="button"
              onClick={async () => {
                await post(`/alerts/${a.id}/ack`);
                await refresh();
              }}
            >
              Acquitter
            </button>
          </li>
        ))}
      </ul>
      {confirm && (
        <Confirm
          title="Tout acquitter ?"
          detail={`${plural(alerts.length, 'alerte')} ser${alerts.length > 1 ? 'ont' : 'a'} acquittée${alerts.length > 1 ? 's' : ''}, chacune tracée dans l'audit.`}
          label="Tout acquitter"
          onConfirm={async () => {
            await post('/alerts/ack-all');
            setConfirm(false);
            await refresh();
          }}
          onClose={() => setConfirm(false)}
        />
      )}
    </section>
  );
}

// -- 3. Tuiles ---------------------------------------------------------------------------------------------
function DeltaLine({ delta, label }: { delta: Delta; label: string }) {
  if (!delta) return <>rien à comparer avant</>;
  const arrow = delta.sign === 'up' ? '▲' : delta.sign === 'down' ? '▼' : '=';
  return (
    <>
      <span className="delta">
        {arrow} {Math.abs(delta.pct)} %
      </span>{' '}
      vs {label} préc.
    </>
  );
}

function Spark({ values }: { values: number[] }) {
  const top = Math.max(1, ...values);
  const n = values.length;
  return (
    <svg className="spark" viewBox={`0 0 ${n * 4} 30`} preserveAspectRatio="none" aria-hidden="true">
      {values.map((v, i) => {
        const h = v ? Math.max(1.5, (30 * v) / top) : 0;
        return (
          <rect
            key={i}
            className={i === n - 1 ? 'last' : undefined}
            x={i * 4 + 0.5}
            y={30 - h}
            width={3}
            height={h}
            rx={0.8}
          />
        );
      })}
    </svg>
  );
}

function Tile({
  label,
  value,
  unit,
  badge,
  visual,
  foot,
}: {
  label: string;
  value: React.ReactNode;
  unit?: string;
  badge?: React.ReactNode;
  visual: React.ReactNode;
  foot: React.ReactNode;
}) {
  return (
    <div className="tile">
      <div className="tile-label">
        <span>{label}</span>
        {badge}
      </div>
      <div className="tile-value">
        {value}
        {unit && <span className="tile-unit"> {unit}</span>}
      </div>
      <div className="tile-visual">{visual}</div>
      <div className="tile-foot">{foot}</div>
    </div>
  );
}

function splitUnit(s: string): [string, string] {
  const i = s.lastIndexOf(' ');
  return i > 0 ? [s.slice(0, i), s.slice(i + 1)] : [s, ''];
}

function Tiles({ d }: { d: Any }) {
  const k = d.kpis;
  const f = k.failures;
  const per = d.period.label;
  const [bv, bu] = splitUnit(k.bytes.value);
  const total = Math.max(1, f.value);
  return (
    <section className="tiles" aria-label={`Indicateurs sur ${per}`}>
      <Tile
        label="Requêtes"
        value={k.requests.value}
        visual={<Spark values={k.requests.spark} />}
        foot={<DeltaLine delta={k.requests.delta} label={per} />}
      />
      <Tile
        label="Agents actifs"
        value={k.agents.value}
        unit={`/ ${k.agents.of}`}
        visual={
          <div className="segs" aria-hidden="true">
            {k.agents.tokens.map((t: Any) => (
              <span key={t.name} className={t.called ? 'on' : undefined} title={t.name} />
            ))}
          </div>
        }
        foot="jetons actifs ayant appelé"
      />
      <Tile
        label="Échecs"
        value={f.value}
        badge={f.value > 0 ? <span className="tag err">{fr1(f.rate)} %</span> : undefined}
        visual={
          <svg className="stack" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
            <rect className="track" width="100" height="8" rx="2" />
            {f.value > 0 && (
              <>
                <rect className="refusal" width={(100 * f.refusals) / total} height="8" />
                <rect
                  className="quota"
                  x={(100 * f.refusals) / total}
                  width={(100 * f.quotas) / total}
                  height="8"
                />
                <rect
                  className="error"
                  x={(100 * (f.refusals + f.quotas)) / total}
                  width={(100 * f.errors) / total}
                  height="8"
                />
              </>
            )}
          </svg>
        }
        foot={`${f.refusals} refus · ${f.quotas} quota${f.quotas > 1 ? 's' : ''} · ${plural(f.errors, 'erreur')}`}
      />
      <Tile
        label="Écritures"
        value={k.writes.value}
        visual={<Spark values={k.writes.spark} />}
        foot={<DeltaLine delta={k.writes.delta} label={per} />}
      />
      <Tile
        label="Latence p95"
        value={k.latency.p95}
        unit="ms"
        visual={<Ruler p50={k.latency.p50} p95={k.latency.p95} scale={k.latency.scale} />}
        foot={`médiane ${k.latency.p50} ms`}
      />
      <Tile
        label="Données servies"
        value={bv}
        unit={bu}
        visual={<Spark values={k.bytes.spark} />}
        foot={<DeltaLine delta={k.bytes.delta} label={per} />}
      />
    </section>
  );
}

/** Réglette 0 → scale ms : rond = médiane, trait = p95. */
function Ruler({ p50, p95, scale }: { p50: number; p95: number; scale: number }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const x = (v: number) => 5 + ((w - 10) * Math.min(v, scale)) / scale;
  return (
    <div ref={ref} className="ruler">
      {w > 0 && (
        <svg width={w} height={30} viewBox={`0 0 ${w} 30`} aria-hidden="true">
          <rect className="track" x={0} y={11} width={w} height={6} rx={3} />
          <rect className="fill" x={0} y={11} width={x(p95)} height={6} rx={3} />
          <line className="p95" x1={x(p95)} x2={x(p95)} y1={5} y2={23} />
          <circle className="p50" cx={x(p50)} cy={14} r={5} />
          <text className="axis" x={0} y={30}>
            0
          </text>
          <text className="axis" x={w} y={30} textAnchor="end">
            {scale} ms
          </text>
        </svg>
      )}
    </div>
  );
}

// -- 4. Activité ---------------------------------------------------------------------------------------------
const CH = { h: 200, padL: 40, padB: 24, padT: 8, gap: 5, r: 4 };

/** Barre à coins hauts arrondis (rayon r), de (x, y) à la base. */
function topRounded(x: number, y: number, w: number, h: number, r: number): string {
  const rr = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + rr}Q${x},${y} ${x + rr},${y}H${x + w - rr}Q${x + w},${y} ${x + w},${y + rr}V${y + h}Z`;
}

function Activity({ d, tzLabel }: { d: Any; tzLabel: string }) {
  const c = d.chart;
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const unit = d.period.key === '7d' ? `par tranche de ${c.step_h} h` : 'par heure';
  const plotW = Math.max(0, w - CH.padL);
  const n = c.bars.length;
  const slot = n ? plotW / n : 0;
  const barW = Math.max(2, slot - CH.gap);
  const base = CH.padT + CH.h;
  const y = (v: number) => base - (CH.h * v) / c.max;
  const summary = `${c.total} requêtes sur ${d.period.label}${c.peak.label ? `, pic à ${c.peak.label} (${c.peak.value})` : ''}`;
  return (
    <section className="card dash-activity">
      <div className="card-head">
        <div>
          <h2>Activité</h2>
          <p className="meta">
            requêtes {unit}, {tzLabel}
            {c.peak.label && (
              <>
                {' '}
                · pic à {c.peak.label} ({c.peak.value})
              </>
            )}
          </p>
        </div>
        <span className="legend">
          <span className="sw sw-ok" />
          Succès <span className="sw sw-ko" />
          Échecs
        </span>
      </div>
      {c.empty ? (
        <div className="empty-state">
          <strong>Aucune requête sur la période</strong>
        </div>
      ) : (
        <figure ref={ref} className="chart" aria-label={summary}>
          {w > 0 && (
            <svg width={w} height={base + CH.padB} viewBox={`0 0 ${w} ${base + CH.padB}`} aria-hidden="true">
              {c.ticks.map((t: number, i: number) => (
                <g key={`t${i}`}>
                  <line className={i === 0 ? 'grid base' : 'grid'} x1={CH.padL} x2={w} y1={y(t)} y2={y(t)} />
                  <text className="axis" x={CH.padL - 8} y={y(t) + 4} textAnchor="end">
                    {t}
                  </text>
                </g>
              ))}
              {c.bars.map((b: Any, i: number) => {
                const x = CH.padL + i * slot + (slot - barW) / 2;
                const tot = b.ok + b.ko;
                const h = tot ? Math.max(2, (CH.h * tot) / c.max) : 0;
                const hKo = tot ? (h * b.ko) / tot : 0;
                const hOk = h - hKo;
                return (
                  <g key={`b${i}`} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
                    <rect className="hit" x={CH.padL + i * slot} y={CH.padT} width={slot} height={CH.h} />
                    {hOk > 0 && (
                      <path
                        className="bar-ok"
                        d={
                          hKo > 0
                            ? `M${x},${base}V${base - hOk}H${x + barW}V${base}Z`
                            : topRounded(x, base - hOk, barW, hOk, CH.r)
                        }
                      />
                    )}
                    {hKo > 0 && <path className="bar-ko" d={topRounded(x, base - h, barW, hKo, CH.r)} />}
                  </g>
                );
              })}
              {c.bars.map((b: Any, i: number) =>
                b.axis ? (
                  <text
                    key={`x${i}`}
                    className="axis"
                    x={CH.padL + i * slot + slot / 2}
                    y={base + 17}
                    textAnchor="middle"
                  >
                    {b.axis}
                  </text>
                ) : null,
              )}
              {hover !== null && <ChartTip b={c.bars[hover]} x={CH.padL + hover * slot + slot / 2} w={w} />}
            </svg>
          )}
        </figure>
      )}
    </section>
  );
}

function ChartTip({ b, x, w }: { b: Any; x: number; w: number }) {
  const text = `${b.label} · ${plural(b.ok + b.ko, 'requête')} · ${plural(b.ko, 'échec')}`;
  const tw = text.length * 6.6 + 20;
  const left = Math.min(Math.max(CH.padL, x - tw / 2), w - tw);
  return (
    <g className="chart-tip" pointerEvents="none">
      <rect x={left} y={0} width={tw} height={26} rx={6} />
      <text x={left + tw / 2} y={17} textAnchor="middle">
        {text}
      </text>
    </g>
  );
}

// -- 5. Qui appelle ------------------------------------------------------------------------------------------
function Callers({ d }: { d: Any }) {
  return (
    <section className="card flush">
      <div className="card-head">
        <div>
          <h2>Qui appelle</h2>
          <p className="meta">{plural(d.callers.length, 'jeton')} sur la période</p>
        </div>
        <Link to="/audit">Ouvrir l'audit →</Link>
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
                <th scope="col">Dernier appel</th>
              </tr>
            </thead>
            <tbody>
              {d.callers.map((t: Any) => (
                <tr key={t.name}>
                  <td>
                    <span className="who">
                      <span className="avatar" aria-hidden="true">
                        {initials(t.name)}
                      </span>
                      <span className="cell-main">{t.name}</span>
                    </span>
                  </td>
                  <td className="col-bar">
                    <span className="share">
                      <svg className="hbar" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
                        <rect className="track" width="100" height="8" rx="3" />
                        <rect className="fill" width={t.w} height="8" rx="3" />
                      </svg>
                      <span className="meta">{t.share} %</span>
                    </span>
                  </td>
                  <td className="num strong">{t.requests}</td>
                  <td className={`num${t.fail_alert ? ' fail' : ''}`}>
                    {t.failed} <span className="small-rate">{fr1(t.fail_rate)} %</span>
                  </td>
                  <td className="num">{t.writes}</td>
                  <td className="num">{t.distinct}</td>
                  <td>
                    <span className="last-call">
                      <span className={`dot${t.recent ? ' on' : ''}`} aria-hidden="true" />
                      {ago(t.last_ts, d.now)}
                    </span>
                    <span className="meta block">
                      <Dt value={t.last_ts} />
                    </span>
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
  );
}

// -- 6. Outils et notes --------------------------------------------------------------------------------------
function Bar({ w }: { w: number }) {
  return (
    <svg className="hbar" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
      <rect className="track" width="100" height="8" rx="3" />
      <rect className="fill" width={w} height="8" rx="3" />
    </svg>
  );
}

function Tools({ d }: { d: Any }) {
  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>Outils les plus appelés</h2>
          <p className="meta">sur {plural(d.tools_total, 'appel')}</p>
        </div>
      </div>
      {d.tools.length ? (
        <ul className="rank tools">
          {d.tools.map((b: Any) => (
            <li key={b.label}>
              <code>{b.label}</code>
              <Bar w={b.w} />
              <span className="num strong">{b.value}</span>
              <span className="num meta">{b.pct} %</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">—</p>
      )}
    </section>
  );
}

function Notes({ d }: { d: Any }) {
  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>Notes les plus lues</h2>
          <p className="meta">lectures complètes réussies</p>
        </div>
      </div>
      {d.top_notes.length ? (
        <ol className="rank notes">
          {d.top_notes.map((b: Any, i: number) => (
            <li key={b.label}>
              <span className="rank-no">{i + 1}</span>
              <span className="note-id" title={b.label}>
                <strong>{b.title}</strong>
                <span className="path">{b.folder || '(racine)'}</span>
              </span>
              <Bar w={b.w} />
              <span className="num strong">{b.value}</span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="muted">—</p>
      )}
    </section>
  );
}

// -- 7. Index, Git, Serveur ----------------------------------------------------------------------------------
function StateCard({
  title,
  tone,
  label,
  children,
}: {
  title: string;
  tone: 'ok' | 'warn' | 'err';
  label: string;
  children: React.ReactNode;
}) {
  return (
    <section className="card state-card">
      <div className="card-head">
        <h2>{title}</h2>
        <span className={`tag dot ${tone}`}>{label}</span>
      </div>
      <dl className="kv">{children}</dl>
    </section>
  );
}

function IndexCard({ d }: { d: Any }) {
  const meta = useMeta();
  const inboxFull = d.inbox > d.inbox_threshold;
  const warn = d.counts.unclassified > 0 || inboxFull || d.index_missing > 0;
  return (
    <StateCard title="Index" tone={warn ? 'warn' : 'ok'} label={warn ? 'À vérifier' : 'OK'}>
      <div>
        <dt>Notes</dt>
        <dd>{d.counts.notes}</dd>
      </div>
      <div>
        <dt>Visibles par ≥ 1 jeton actif</dt>
        <dd>{d.visible_any}</dd>
      </div>
      <div>
        <dt>Non classées</dt>
        <dd>
          {d.counts.unclassified ? (
            <Link to="/unclassified">
              <span className="tag warn">{d.counts.unclassified}</span>
            </Link>
          ) : (
            '0'
          )}
        </dd>
      </div>
      <div>
        <dt>Inbox des agents</dt>
        <dd>
          <Link to="/folders" className={inboxFull ? 'warn-link' : 'plain-link'}>
            {d.inbox} / seuil {d.inbox_threshold}
          </Link>
        </dd>
      </div>
      {d.index_missing > 0 && (
        <div>
          <dt>Fichiers non indexés</dt>
          <dd>
            <span className="tag warn">{d.index_missing}</span>
          </dd>
        </div>
      )}
      <div>
        <dt>Chunks</dt>
        <dd>{d.counts.chunks}</dd>
      </div>
      <div>
        <dt>Sources</dt>
        <dd className="tags">
          {d.sources.map((s: Any) => (
            <code
              key={s.name}
              className="src-chip"
              title={`${s.description || s.root} (${s.writable ? 'read-write' : 'read-only'})`}
            >
              {s.name}
            </code>
          ))}
        </dd>
      </div>
      <div>
        <dt>Dernier scan</dt>
        <dd>
          {timeOf(d.last_scan, meta.data?.tz ?? null) ?? '—'}
          {d.last_stats && (
            <span className="meta"> · {String(d.last_stats.duration_s).replace('.', ',')} s</span>
          )}
        </dd>
      </div>
    </StateCard>
  );
}

function GitCard({ d }: { d: Any }) {
  const tone = d.git_error ? 'err' : d.git_pending ? 'warn' : 'ok';
  const label = d.git_error ? 'Erreur' : d.git_pending ? 'En attente' : 'OK';
  const g = d.git_last;
  return (
    <section className="card state-card">
      <div className="card-head">
        <h2>Git</h2>
        <span className={`tag dot ${tone}`}>{label}</span>
      </div>
      {g ? (
        <div className="commit-box">
          <div className="commit-line">
            <Link to="/commit/$sha" params={{ sha: g.sha }}>
              <code>{g.sha.slice(0, 7)}</code>
            </Link>
            <span className="meta">
              {g.author} · <Dt value={g.date} />
            </span>
          </div>
          <code className="commit-msg">{g.subject}</code>
        </div>
      ) : (
        <p className="muted">Aucun commit.</p>
      )}
      <dl className="kv">
        <div>
          <dt>Commits en attente</dt>
          <dd>{d.git_pending ? <span className="tag warn">{d.git_pending}</span> : '0'}</dd>
        </div>
        <div>
          <dt>Dernière erreur</dt>
          <dd>{d.git_error ? <span className="tag err">{d.git_error}</span> : 'aucune'}</dd>
        </div>
      </dl>
    </section>
  );
}

function ServerCard({ d }: { d: Any }) {
  const ipOff = !d.trust_source_ip;
  return (
    <StateCard title="Serveur" tone={ipOff ? 'warn' : 'ok'} label={ipOff ? "1 point d'attention" : 'OK'}>
      <div>
        <dt>Version</dt>
        <dd>
          <code>{d.version}</code>
        </dd>
      </div>
      <div>
        <dt>Uptime</dt>
        <dd>{d.uptime}</dd>
      </div>
      <div>
        <dt>
          <span className="lbl">
            Contrôles IP applicatifs
            <Info k="ip_controls" uid="dash" />
          </span>
        </dt>
        <dd>
          {ipOff ? (
            <>
              <span className="tag warn">désactivés</span>{' '}
              <Link to="/settings" className="meta">
                Réglages
              </Link>
            </>
          ) : (
            <span className="tag ok">actifs</span>
          )}
        </dd>
      </div>
      <div>
        <dt>
          <span className="lbl">
            Surveillance des lectures
            <Info k="settings_watch" uid="dash" />
          </span>
        </dt>
        <dd>{d.read_watch ? <span className="tag ok">active</span> : <span className="tag">coupée</span>}</dd>
      </div>
    </StateCard>
  );
}

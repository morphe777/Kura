// Administration (E74) : Réglages = un formulaire, sommaire à gauche, un seul bouton Enregistrer collant,
// tout ou rien ; Compte = mot de passe, TOTP, sessions (actions immédiates).
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from '@tanstack/react-router';
import { useState } from 'react';
import { flash } from '../components/flash.ts';
import { Confirm, CopyButton, Dt, ErrorBanner, Info, Lbl, Loading } from '../components/ui.tsx';
import { del, get, post, put } from '../lib/api.ts';
import { useCategories, useMeta } from '../lib/hooks.ts';

type Any = any;

function SettingsHead() {
  const { pathname } = useLocation();
  return (
    <div className="page-head">
      <h1>Administration</h1>
      <nav className="segmented" aria-label="Pages de l'administration">
        <Link
          to="/settings"
          activeOptions={{ exact: true }}
          aria-current={pathname === '/settings' ? 'page' : undefined}
        >
          Réglages
        </Link>
        <Link
          to="/settings/account"
          activeOptions={{ exact: true }}
          aria-current={pathname === '/settings/account' ? 'page' : undefined}
        >
          Compte
        </Link>
      </nav>
    </div>
  );
}

export function SettingsPage() {
  const q = useQuery({ queryKey: ['settings'], queryFn: () => get<Any>('/settings'), gcTime: 0 });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  return <SettingsForm key={q.dataUpdatedAt} data={q.data} />;
}

const LIMITS: [string, string, string][] = [
  ['rate_per_min', 'Requêtes / min', 'f-rpm'],
  ['rate_per_day', 'Requêtes / jour', 'f-rpd'],
  ['bytes_per_hour', 'Octets / heure', 'f-bph'],
  ['breaker_notes', 'Coupe-circuit : notes', 'f-brk'],
  ['breaker_window_min', 'Coupe-circuit : fenêtre (min)', 'f-win'],
];

// Surveillance des lectures (E98) : 0 = coupé.
const WATCH: [string, string, string][] = [
  ['watch_notes_day', 'Notes différentes lues en 24 h', 'f-wnd'],
  ['watch_notes_week', 'Notes différentes lues en 7 jours', 'f-wnw'],
  ['watch_folders_hour', 'Dossiers différents lus en 1 h', 'f-wfh'],
  ['watch_categories_hour', 'Catégories différentes lues en 1 h', 'f-wch'],
];

function initial(d: Any) {
  return {
    inbox_dir: d.inbox_dir,
    inbox_alert_threshold: String(d.inbox_alert_threshold),
    rescan_seconds: String(d.rescan_seconds),
    extra_excludes: d.extra_excludes.join('\n'),
    archive_dirs: d.archive_dirs.join('\n'),
    obsidian_name: d.obsidian_name,
    guide_path: d.guide_path,
    projects_root: d.projects_root,
    templates_dir: d.templates_dir,
    protected_fields: d.protected_fields.join('\n'),
    auto_frontmatter: d.auto_frontmatter,
    ip_controls: d.ip_controls,
    trusted_proxies: d.trusted_proxies.join('\n'),
    agent_allowed_cidrs: d.agent_allowed_cidrs.join('\n'),
    admin_allowed_cidrs: d.admin_allowed_cidrs.join('\n'),
    ...Object.fromEntries(LIMITS.map(([k]) => [k, String(d.limits[k])])),
    audit_retention_days: String(d.audit_retention_days),
    ...Object.fromEntries(WATCH.map(([k]) => [k, String(d[k])])),
    telegram: {
      enabled: d.telegram.enabled,
      alerts: d.telegram.alerts,
      report: d.telegram.report,
      bot_token: '',
      chat_id: d.telegram.chat_id,
      report_weekday: String(d.telegram.weekday),
      report_hour: String(d.telegram.hour),
    },
    new_source: { folder: '', name: '', description: '', category: '' },
  };
}

function SettingsForm({ data }: { data: Any }) {
  const meta = useMeta();
  const cats = useCategories();
  const qc = useQueryClient();
  const [f, setF] = useState<Any>(() => initial(data));
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const change = (next: Any) => {
    setF(next);
    setDirty(true);
  };
  const set =
    (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
      change({ ...f, [k]: e.target.value });
  const setTg = (k: string, v: Any) => change({ ...f, telegram: { ...f.telegram, [k]: v } });
  const setSrc = (k: string, v: string) => change({ ...f, new_source: { ...f.new_source, [k]: v } });
  const tg = data.telegram;
  const reload = () => qc.invalidateQueries({ queryKey: ['settings'] });
  const tgAction = async (action: string, msg: string) => {
    try {
      await post(`/settings/telegram/${action}`);
      flash(msg, '/settings');
      await reload();
    } catch (err) {
      setError(err);
      window.scrollTo(0, 0);
    }
  };
  return (
    <>
      <SettingsHead />
      <ErrorBanner error={error} />
      {!data.ip_controls && (
        <p className="banner warn">
          Contrôles IP applicatifs <strong>désactivés</strong> : la barrière IP est <code>pf</code> sur
          l'hôte. Pour les appliquer : <a href="#reseau">Réglages › Réseau</a>.
        </p>
      )}
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="Sections des réglages">
          <a href="#vault">Vault</a>
          <a href="#front-matter">Front matter</a>
          <a href="#notifications">Notifications</a>
          <a href="#sources">Sources</a>
          <a href="#reseau">Réseau</a>
          <a href="#quotas">Quotas et audit</a>
          <a href="#surveillance">Surveillance</a>
        </nav>
        <form
          className="form settings-form"
          id="parametres"
          onSubmit={async (e) => {
            e.preventDefault();
            setError(null);
            const lines = (s: string) =>
              s
                .split('\n')
                .map((x) => x.trim())
                .filter(Boolean);
            const body = {
              ...f,
              extra_excludes: lines(f.extra_excludes),
              archive_dirs: lines(f.archive_dirs),
              protected_fields: lines(f.protected_fields),
              trusted_proxies: lines(f.trusted_proxies),
              agent_allowed_cidrs: lines(f.agent_allowed_cidrs),
              admin_allowed_cidrs: lines(f.admin_allowed_cidrs),
            };
            try {
              const r = await put<{ restart_needed: boolean }>('/settings', body);
              flash(
                r.restart_needed
                  ? 'Enregistré. Nouvelle source : redémarrer le conteneur pour la servir.'
                  : 'Enregistré.',
                '/settings',
              );
              window.scrollTo(0, 0);
              await reload();
            } catch (err) {
              setError(err);
              window.scrollTo(0, 0);
            }
          }}
        >
          <section className="card set" id="vault" aria-labelledby="t-vault">
            <div className="set-head">
              <h2 id="t-vault" className="lbl">
                Vault
                <Info k="settings_vault" />
              </h2>
              <p className="meta">
                Dossiers utilisés par les agents, dossiers ignorés et fréquence du scan de l'index.
              </p>
            </div>
            <div className="pair">
              <label htmlFor="f-inbox">
                <Lbl text="Inbox des agents" k="inbox_dir" />
                <input
                  id="f-inbox"
                  name="inbox_dir"
                  value={f.inbox_dir}
                  onChange={set('inbox_dir')}
                  required
                />
              </label>
              <label htmlFor="f-inbox-max">
                <Lbl text="Seuil d'alerte Inbox (notes)" k="inbox_alert_threshold" />
                <input
                  id="f-inbox-max"
                  name="inbox_alert_threshold"
                  value={f.inbox_alert_threshold}
                  onChange={set('inbox_alert_threshold')}
                  inputMode="numeric"
                />
              </label>
            </div>
            <div className="pair">
              <label htmlFor="f-obs">
                <Lbl text="Nom du vault dans Obsidian" k="obsidian_name" />
                <input
                  id="f-obs"
                  name="obsidian_name"
                  value={f.obsidian_name}
                  onChange={set('obsidian_name')}
                />
              </label>
              <label htmlFor="f-guide">
                <Lbl text="Guide des agents" k="guide_path" />
                <input
                  id="f-guide"
                  name="guide_path"
                  value={f.guide_path}
                  onChange={set('guide_path')}
                  placeholder={data.guide_file}
                />
              </label>
            </div>
            <div className="pair">
              <label htmlFor="f-proj">
                <Lbl text="Dossier des projets" k="projects_root" />
                <input
                  id="f-proj"
                  name="projects_root"
                  value={f.projects_root}
                  onChange={set('projects_root')}
                  required
                />
              </label>
              <label htmlFor="f-tpl">
                <Lbl text="Dossier des modèles" k="templates_dir" />
                <input
                  id="f-tpl"
                  name="templates_dir"
                  value={f.templates_dir}
                  onChange={set('templates_dir')}
                  required
                />
              </label>
            </div>
            <div className="pair">
              <label htmlFor="f-rescan">
                <Lbl text="Scan de l'index (secondes)" k="rescan_seconds" />
                <input
                  id="f-rescan"
                  name="rescan_seconds"
                  inputMode="numeric"
                  value={f.rescan_seconds}
                  onChange={set('rescan_seconds')}
                  disabled={data.rescan_watch}
                  required
                />
              </label>
              <p className="meta">
                {data.rescan_watch
                  ? "Surveillance des fichiers active (config.toml) : scan de secours toutes les 600 s, ce réglage n'agit pas."
                  : `Entre ${data.rescan_bounds[0]} et ${data.rescan_bounds[1]} s, appliqué sans redémarrage. Un scan ne relit que les fichiers modifiés.`}
              </p>
            </div>
            <div className="pair align-top">
              <div className="field">
                <span>Exclusions intégrées</span>
                <div className="tags">
                  {data.builtin_excludes.map((x: string) => (
                    <code key={x}>{x}</code>
                  ))}
                </div>
              </div>
              <label htmlFor="f-excl">
                <Lbl text="Exclusions supplémentaires" k="extra_excludes" />
                <textarea
                  id="f-excl"
                  name="extra_excludes"
                  rows={4}
                  placeholder="Brouillons/**"
                  value={f.extra_excludes}
                  onChange={set('extra_excludes')}
                />
              </label>
            </div>
            <label htmlFor="f-arch">
              <Lbl text="Archives (hors recherche courante)" k="archive_dirs" />
              <textarea
                id="f-arch"
                name="archive_dirs"
                rows={3}
                placeholder="4. Archives/**"
                value={f.archive_dirs}
                onChange={set('archive_dirs')}
              />
            </label>
          </section>

          <section className="card set" id="front-matter" aria-labelledby="t-fm">
            <div className="set-head">
              <h2 id="t-fm" className="lbl">
                Front matter
                <Info k="settings_guardian" />
              </h2>
              <p className="meta">Champs que les agents ne modifient jamais, et ajout automatique.</p>
            </div>
            <div className="check-line">
              <label className="check" htmlFor="f-autofm">
                <input
                  type="checkbox"
                  id="f-autofm"
                  name="auto_frontmatter"
                  checked={f.auto_frontmatter}
                  onChange={(e) => change({ ...f, auto_frontmatter: e.target.checked })}
                />{' '}
                Ajout automatique du front matter
              </label>
              <Info k="auto_frontmatter" />
              <span className={`tag${data.frontmatter_pending ? ' warn' : ' ok'}`}>
                {data.frontmatter_pending} note(s) à compléter
              </span>
            </div>
            <div className="pair align-top">
              <div className="field">
                <span>Champs protégés intégrés</span>
                <div className="tags">
                  {data.core_protected.map((x: string) => (
                    <code key={x}>{x}</code>
                  ))}
                </div>
              </div>
              <label htmlFor="f-prot">
                <Lbl text="Champs protégés en plus" k="protected_fields" />
                <textarea
                  id="f-prot"
                  name="protected_fields"
                  rows={3}
                  placeholder="status"
                  value={f.protected_fields}
                  onChange={set('protected_fields')}
                />
              </label>
            </div>
          </section>

          <section className="card set" id="notifications" aria-labelledby="t-tg">
            <div className="set-head">
              <h2 id="t-tg">
                Notifications Telegram{' '}
                {tg.enabled ? (
                  <span className="tag ok dot">activées</span>
                ) : (
                  <span className="tag">désactivées</span>
                )}
              </h2>
              <p className="meta">Alertes et rapport hebdomadaire. Seul appel sortant de Kura.</p>
            </div>
            <div className="checks">
              {(
                [
                  ['t-on', 'enabled', 'Activer Telegram', 'telegram_enabled'],
                  ['t-alerts', 'alerts', 'Envoyer les alertes', 'telegram_alerts'],
                  ['t-report', 'report', 'Rapport hebdomadaire', 'telegram_report'],
                ] as const
              ).map(([id, k, label, help]) => (
                <label key={id} className="check" htmlFor={id}>
                  <input
                    type="checkbox"
                    id={id}
                    checked={f.telegram[k]}
                    onChange={(e) => setTg(k, e.target.checked)}
                  />{' '}
                  {label} <Info k={help} />
                </label>
              ))}
            </div>
            <div className="form-grid four">
              <label htmlFor="t-token">
                <Lbl text="Jeton du bot" k="telegram_bot_token" />
                <input
                  id="t-token"
                  name="telegram_bot_token"
                  type="password"
                  autoComplete="off"
                  placeholder={tg.has_token ? `configuré ${tg.token_hint}` : '123456789:ABC…'}
                  value={f.telegram.bot_token}
                  onChange={(e) => setTg('bot_token', e.target.value)}
                />
              </label>
              <label htmlFor="t-chat">
                <Lbl text="chat_id" k="telegram_chat_id" />
                <input
                  id="t-chat"
                  name="telegram_chat_id"
                  placeholder="ex. 123456789"
                  value={f.telegram.chat_id}
                  onChange={(e) => setTg('chat_id', e.target.value)}
                />
              </label>
              <label htmlFor="t-day">
                <Lbl text="Jour du rapport" k="report_slot" />
                <select
                  id="t-day"
                  name="report_weekday"
                  value={f.telegram.report_weekday}
                  onChange={(e) => setTg('report_weekday', e.target.value)}
                >
                  {(meta.data?.weekdays ?? []).map((d, i) => (
                    <option key={d} value={i}>
                      {d}
                    </option>
                  ))}
                </select>
              </label>
              <label htmlFor="t-hour">
                Heure du rapport
                <select
                  id="t-hour"
                  name="report_hour"
                  value={f.telegram.report_hour}
                  onChange={(e) => setTg('report_hour', e.target.value)}
                >
                  {Array.from({ length: 24 }, (_, h) => (
                    <option key={h} value={h}>
                      {String(h).padStart(2, '0')}:00
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {tg.has_token && (
              <div className="btn-row set-actions">
                <span className="meta">Avec les réglages enregistrés :</span>
                {tg.chat_id && (
                  <>
                    <button
                      type="button"
                      className="secondary small"
                      onClick={() => tgAction('test', 'Message de test envoyé.')}
                    >
                      Envoyer un test
                    </button>
                    <button
                      type="button"
                      className="secondary small"
                      onClick={() => tgAction('report', 'Rapport envoyé.')}
                    >
                      Envoyer le rapport maintenant
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="danger ghost small"
                  onClick={() => tgAction('forget', 'Jeton du bot oublié, Telegram désactivé.')}
                >
                  Oublier le jeton
                </button>
              </div>
            )}
          </section>

          <section className="card set flush" id="sources" aria-labelledby="t-src">
            <div className="set-head">
              <h2 id="t-src" className="lbl">
                Sources
                <Info k="settings_sources" />
              </h2>
              <p className="meta">
                Dossiers servis aux agents en plus du vault. Un ajout ou un retrait s'applique au redémarrage
                du conteneur.
              </p>
            </div>
            <div className="scroll">
              <table className="sources">
                <thead>
                  <tr>
                    <th scope="col">Nom</th>
                    <th scope="col">Chemin (conteneur)</th>
                    <th scope="col">Mode</th>
                    <th scope="col">Description</th>
                    <th scope="col">Origine</th>
                    <th scope="col">État</th>
                    <th scope="col">
                      <span className="visually-hidden">Action</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.sources.map((s: Any) => (
                    <tr key={s.name}>
                      <td className="nowrap">
                        <code>
                          {s.name}
                          {s.name === 'vault' ? '' : ':'}
                        </code>
                      </td>
                      <td className="path">{s.root}</td>
                      <td>
                        <span className={`tag${s.writable ? ' warn' : ''}`}>
                          {s.writable ? 'read-write' : 'read-only'}
                        </span>
                      </td>
                      <td>
                        {s.description || (s.name === 'vault' ? 'vault Obsidian principal' : '—')}
                        {s.category && (
                          <>
                            <br />
                            <span className="meta">catégorie par défaut : {s.category}</span>
                          </>
                        )}
                      </td>
                      <td className="nowrap">
                        {
                          (
                            { vault: '—', config: 'config.toml', admin: 'Administration' } as Record<
                              string,
                              string
                            >
                          )[s.origin]
                        }
                      </td>
                      <td className="nowrap">
                        {s.state === 'active' ? (
                          <span className="tag ok dot">servie</span>
                        ) : s.state === 'pending' ? (
                          <span className="tag warn">au redémarrage</span>
                        ) : s.state === 'removed' ? (
                          <span className="tag warn">retirée au redémarrage</span>
                        ) : (
                          <span className="tag err">dossier absent</span>
                        )}
                      </td>
                      <td className="actions">
                        {s.origin === 'admin' && s.state !== 'removed' && (
                          <button
                            type="button"
                            className="small danger ghost"
                            onClick={() => setRemoving(s.name)}
                          >
                            Retirer
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="set-body">
              <h3>Ajouter une source</h3>
              {data.source_folders.length ? (
                <>
                  <p className="meta">
                    Sous-dossiers de <code>{data.sources_dir}</code> pas encore servis. La source est toujours
                    en lecture seule.
                  </p>
                  <div className="form-grid four">
                    <label htmlFor="s-folder">
                      <Lbl text="Dossier" k="new_source_folder" />
                      <select
                        id="s-folder"
                        name="new_source_folder"
                        value={f.new_source.folder}
                        onChange={(e) => setSrc('folder', e.target.value)}
                      >
                        <option value="">—</option>
                        {data.source_folders.map((d: string) => (
                          <option key={d} value={d}>
                            {d}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label htmlFor="s-name">
                      <Lbl text="Nom" k="new_source_name" />
                      <input
                        id="s-name"
                        name="new_source_name"
                        pattern="[a-z][a-z0-9_\-]{1,31}"
                        placeholder="docs"
                        autoComplete="off"
                        value={f.new_source.name}
                        onChange={(e) => setSrc('name', e.target.value)}
                      />
                    </label>
                    <label htmlFor="s-desc">
                      Description
                      <input
                        id="s-desc"
                        name="new_source_description"
                        maxLength={200}
                        placeholder="Docs techniques"
                        value={f.new_source.description}
                        onChange={(e) => setSrc('description', e.target.value)}
                      />
                    </label>
                    <label htmlFor="s-cat">
                      <Lbl text="Catégorie par défaut" k="new_source_category" />
                      <select
                        id="s-cat"
                        name="new_source_category"
                        value={f.new_source.category}
                        onChange={(e) => setSrc('category', e.target.value)}
                      >
                        <option value="">aucune</option>
                        {(cats.data?.categories ?? []).map((c) => (
                          <option key={c.name} value={c.name}>
                            {c.label}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                </>
              ) : (
                <p className="meta">
                  Aucun sous-dossier libre dans <code>{data.sources_dir}</code>. Monter une fois pour toutes
                  le dossier parent de vos sources sur <code>{data.sources_dir}</code> (variable{' '}
                  <code>KURA_SOURCES_DIR</code> du compose), y ranger les dossiers à servir, puis recharger
                  cette page.
                </p>
              )}
            </div>
          </section>

          <section className="card set" id="reseau" aria-labelledby="t-net">
            <div className="set-head">
              <h2 id="t-net" className="lbl">
                Réseau applicatif
                <Info k="settings_network" />
                {data.ip_controls ? (
                  <span className="tag ok dot">appliqués</span>
                ) : (
                  <span className="tag warn">non appliqués</span>
                )}
              </h2>
              <p className="meta">
                Adresses autorisées à joindre Kura. Noms d'hôte MCP :{' '}
                {data.public_hostnames.map((h: string) => (
                  <span key={h}>
                    <code>{h}</code>{' '}
                  </span>
                ))}
                · port <code>{data.port}</code>
              </p>
            </div>
            <div className="check-line">
              <label className="check" htmlFor="f-ipc">
                <input
                  type="checkbox"
                  id="f-ipc"
                  name="ip_controls"
                  checked={f.ip_controls}
                  onChange={(e) => change({ ...f, ip_controls: e.target.checked })}
                />{' '}
                Appliquer les contrôles IP
              </label>
              <Info k="ip_controls" />
            </div>
            <dl className="conn">
              <dt>IP de la connexion</dt>
              <dd>
                <code>{data.conn.peer || '—'}</code>
              </dd>
              <dt>X-Forwarded-For reçu</dt>
              <dd>{data.conn.xff ? <code>{data.conn.xff}</code> : <span className="muted">aucun</span>}</dd>
              <dt>IP retenue</dt>
              <dd>
                <code>{data.conn.ip || '—'}</code>{' '}
                {data.conn.admin_ok ? (
                  <span className="tag ok">dans les CIDR admin</span>
                ) : (
                  <span className="tag warn">hors des CIDR admin</span>
                )}
              </dd>
            </dl>
            <div className="form-grid three lists-3">
              <label htmlFor="f-proxy">
                <Lbl text="Proxys de confiance" k="trusted_proxies" />
                <textarea
                  id="f-proxy"
                  name="trusted_proxies"
                  rows={3}
                  placeholder="192.168.65.1"
                  value={f.trusted_proxies}
                  onChange={set('trusted_proxies')}
                />
              </label>
              <label htmlFor="f-acidr">
                <Lbl text="CIDR agents" k="agent_cidrs" />
                <textarea
                  id="f-acidr"
                  name="agent_allowed_cidrs"
                  rows={3}
                  value={f.agent_allowed_cidrs}
                  onChange={set('agent_allowed_cidrs')}
                />
              </label>
              <label htmlFor="f-dcidr">
                <Lbl text="CIDR admin" k="admin_cidrs" />
                <textarea
                  id="f-dcidr"
                  name="admin_allowed_cidrs"
                  rows={3}
                  value={f.admin_allowed_cidrs}
                  onChange={set('admin_allowed_cidrs')}
                />
              </label>
            </div>
          </section>

          <section className="card set" id="quotas" aria-labelledby="t-q">
            <div className="set-head">
              <h2 id="t-q" className="lbl">
                Quotas et audit
                <Info k="settings_quotas" />
              </h2>
              <p className="meta">Valeurs par défaut des jetons.</p>
            </div>
            <div className="form-grid three">
              {LIMITS.map(([k, label, id]) => (
                <label key={k} htmlFor={id}>
                  <Lbl text={label} k={k} />
                  <input id={id} name={k} value={f[k]} onChange={set(k)} inputMode="numeric" />
                </label>
              ))}
              <label htmlFor="f-ret">
                <Lbl text="Rétention de l'audit (jours)" k="audit_retention_days" />
                <input
                  id="f-ret"
                  name="audit_retention_days"
                  value={f.audit_retention_days}
                  onChange={set('audit_retention_days')}
                  inputMode="numeric"
                />
              </label>
            </div>
          </section>

          <section className="card set" id="surveillance" aria-labelledby="t-w">
            <div className="set-head">
              <h2 id="t-w" className="lbl">
                Surveillance des lectures
                <Info k="settings_watch" />
              </h2>
              <p className="meta">Alerte par jeton au-delà du seuil. 0 = coupé.</p>
            </div>
            <div className="form-grid two">
              {WATCH.map(([k, label, id]) => (
                <label key={k} htmlFor={id}>
                  <Lbl text={label} k={k} />
                  <input id={id} name={k} value={f[k]} onChange={set(k)} inputMode="numeric" />
                </label>
              ))}
            </div>
          </section>

          <div className={`savebar${dirty ? ' dirty' : ''}`}>
            <span className="meta">{dirty ? 'Modifications non enregistrées.' : 'Aucune modification.'}</span>
            <button type="submit">Enregistrer</button>
          </div>
        </form>
      </div>
      {removing && (
        <Confirm
          title={`Retirer la source « ${removing} » ?`}
          detail="Les agents ne la verront plus après le redémarrage du conteneur. Le dossier n'est pas touché."
          label="Retirer"
          danger
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            await del(`/settings/sources/${encodeURIComponent(removing)}`);
            setRemoving(null);
            flash("Source retirée : redémarrer le conteneur pour l'appliquer.", '/settings');
            await reload();
          }}
        />
      )}
    </>
  );
}

export function AccountPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['account'], queryFn: () => get<Any>('/account') });
  const [error, setError] = useState<unknown>(null);
  const [setup, setSetup] = useState<{ secret: string; svg: string } | null>(null);
  const [pwd, setPwd] = useState({ old: '', new: '', confirm: '' });
  const [code, setCode] = useState('');
  const [off, setOff] = useState({ password: '', code: '' });
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const d = q.data;
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err);
      window.scrollTo(0, 0);
    }
  };
  const reload = () => qc.invalidateQueries({ queryKey: ['account'] });
  return (
    <>
      <SettingsHead />
      <ErrorBanner error={error} />
      <div className="account">
        <section className="card form" id="mot-de-passe" aria-labelledby="t-pwd">
          <div className="set-head">
            <h2 id="t-pwd">Mot de passe</h2>
            <p className="meta">Changer le mot de passe ferme toutes les sessions.</p>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              run(async () => {
                await post('/account/password', pwd);
                // Sessions fermées : retour à la connexion, avec le message.
                sessionStorage.setItem('kura:notice', 'Mot de passe modifié : reconnectez-vous.');
                qc.clear();
                await qc.invalidateQueries({ queryKey: ['session'] });
              });
            }}
          >
            <div className="form-grid three">
              <label htmlFor="p-old">
                Ancien
                <input
                  id="p-old"
                  type="password"
                  name="old"
                  autoComplete="current-password"
                  required
                  value={pwd.old}
                  onChange={(e) => setPwd({ ...pwd, old: e.target.value })}
                />
              </label>
              <label htmlFor="p-new">
                <Lbl text="Nouveau" k="password_new" />
                <input
                  id="p-new"
                  type="password"
                  name="new"
                  autoComplete="new-password"
                  minLength={14}
                  required
                  value={pwd.new}
                  onChange={(e) => setPwd({ ...pwd, new: e.target.value })}
                />
              </label>
              <label htmlFor="p-conf">
                Confirmation
                <input
                  id="p-conf"
                  type="password"
                  name="confirm"
                  autoComplete="new-password"
                  minLength={14}
                  required
                  value={pwd.confirm}
                  onChange={(e) => setPwd({ ...pwd, confirm: e.target.value })}
                />
              </label>
            </div>
            <div className="btn-row end">
              <button type="submit">Changer le mot de passe</button>
            </div>
          </form>
        </section>

        <section className="card" id="totp" aria-labelledby="t-totp">
          {setup ? (
            <>
              <div className="set-head">
                <h2 id="t-totp">
                  TOTP <span className="tag warn">activation en cours</span>
                </h2>
                <p className="meta">
                  Scanner ce QR code avec l'application d'authentification, puis saisir le code affiché.
                </p>
              </div>
              <div className="totp-setup">
                {/* SVG produit par le serveur (segno), sans script ni style. */}
                <div className="qr" dangerouslySetInnerHTML={{ __html: setup.svg }} />
                <div>
                  <p className="hint">Clé manuelle :</p>
                  <div className="copy-group">
                    <pre id="totp-secret">{setup.secret}</pre>
                    <CopyButton text={setup.secret} small />
                  </div>
                  <form
                    className="row"
                    onSubmit={(e) => {
                      e.preventDefault();
                      run(async () => {
                        try {
                          await post('/account/totp/confirm', { code });
                        } catch (err) {
                          setSetup(null); // code faux : l'activation est à recommencer
                          throw err;
                        }
                        setSetup(null);
                        setCode('');
                        flash('TOTP activé.', '/settings/account');
                        await reload();
                      });
                    }}
                  >
                    <label className="field">
                      Code
                      <input
                        name="code"
                        className="otp"
                        inputMode="numeric"
                        autoComplete="one-time-code"
                        required
                        value={code}
                        onChange={(e) => setCode(e.target.value)}
                      />
                    </label>
                    <button type="submit">Activer</button>
                  </form>
                </div>
              </div>
            </>
          ) : d.totp_enabled ? (
            <>
              <div className="set-head">
                <h2 id="t-totp">
                  TOTP <span className="tag ok dot">activé</span>
                </h2>
                <p className="meta">Un code à usage unique est demandé à chaque connexion.</p>
              </div>
              <details>
                <summary>Désactiver le TOTP</summary>
                <form
                  className="form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    run(async () => {
                      await post('/account/totp/disable', off);
                      setOff({ password: '', code: '' });
                      flash('TOTP désactivé.', '/settings/account');
                      await reload();
                    });
                  }}
                >
                  <div className="form-grid three">
                    <label htmlFor="d-pwd">
                      Mot de passe
                      <input
                        id="d-pwd"
                        type="password"
                        name="password"
                        autoComplete="current-password"
                        required
                        value={off.password}
                        onChange={(e) => setOff({ ...off, password: e.target.value })}
                      />
                    </label>
                    <label htmlFor="d-code">
                      Code TOTP
                      <input
                        id="d-code"
                        name="code"
                        inputMode="numeric"
                        autoComplete="one-time-code"
                        required
                        value={off.code}
                        onChange={(e) => setOff({ ...off, code: e.target.value })}
                      />
                    </label>
                    <div className="field">
                      <span className="visually-hidden">Action</span>
                      <button type="submit" className="danger">
                        Désactiver
                      </button>
                    </div>
                  </div>
                </form>
              </details>
            </>
          ) : (
            <>
              <div className="set-head">
                <h2 id="t-totp">
                  TOTP <span className="tag warn">désactivé</span>
                </h2>
              </div>
              <div className="banner warn">
                TOTP désactivé (fortement recommandé).
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    run(async () =>
                      setSetup(await post<{ secret: string; svg: string }>('/account/totp/start')),
                    );
                  }}
                >
                  <button type="submit">Activer le TOTP</button>
                </form>
              </div>
            </>
          )}
        </section>

        <section className="card flush" id="sessions" aria-labelledby="t-sess">
          <div className="card-head">
            <h2 id="t-sess">Sessions actives</h2>
          </div>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Créée</th>
                  <th scope="col">Dernière activité</th>
                  <th scope="col">IP</th>
                  <th scope="col">Navigateur</th>
                  <th scope="col">
                    <span className="visually-hidden">Action</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {d.sessions.map((s: Any) => (
                  <tr key={s.id}>
                    <td>
                      <Dt value={s.created_at} />
                    </td>
                    <td>
                      <Dt value={s.last_seen_at} />
                    </td>
                    <td>{s.ip}</td>
                    <td className="trunc" title={s.user_agent}>
                      {s.user_agent}
                    </td>
                    <td className="actions">
                      {s.id === d.current ? (
                        <span className="tag accent">cette session</span>
                      ) : (
                        <button
                          type="button"
                          className="small danger ghost"
                          onClick={() =>
                            run(async () => {
                              await del(`/account/sessions/${s.id}`);
                              flash('Session révoquée.', '/settings/account');
                              await reload();
                            })
                          }
                        >
                          Révoquer
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </>
  );
}

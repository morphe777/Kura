// Barre du haut (icône à gauche, menu, thème et déconnexion à droite), contenu, pied de page (version · commit ·
// état du scan de l'index, E78).
import { useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from '@tanstack/react-router';
import { useEffect, useState } from 'react';
import { post } from '../lib/api.ts';
import { timeOf } from '../lib/format.ts';
import { type Meta, useMeta, useStatus } from '../lib/hooks.ts';
import { ChangelogModal } from './changelog.tsx';
import { clearFlashUnless, useFlash } from './flash.ts';
import { Banner } from './ui.tsx';

type NavItem = {
  to: string;
  label: string;
  match: (p: string) => boolean;
  count?: 'unclassified' | 'conflicts';
};
// Navigation regroupée (E101), groupes séparés par un trait vertical.
const NAV: NavItem[][] = [
  [
    { to: '/', label: 'Tableau de bord', match: (p) => p === '/' },
    { to: '/audit', label: 'Audit', match: (p) => p.startsWith('/audit') || p.startsWith('/commit') },
  ],
  [
    { to: '/tokens', label: 'Jetons', match: (p) => p.startsWith('/tokens') },
    { to: '/roles', label: 'Rôles', match: (p) => p.startsWith('/roles') },
  ],
  [
    { to: '/categories', label: 'Catégories', match: (p) => p.startsWith('/categories') },
    { to: '/folders', label: 'Arborescence', match: (p) => p.startsWith('/folders') },
    {
      to: '/unclassified',
      label: 'Non classées',
      match: (p) => p.startsWith('/unclassified'),
      count: 'unclassified',
    },
    { to: '/conflicts', label: 'Conflits', match: (p) => p.startsWith('/conflicts'), count: 'conflicts' },
  ],
  [{ to: '/settings', label: 'Administration', match: (p) => p.startsWith('/settings') }],
];

type Theme = 'auto' | 'light' | 'dark';
const THEMES: Record<Theme, [string, string]> = {
  auto: ['◐', 'automatique'],
  light: ['☀', 'clair'],
  dark: ['☾', 'sombre'],
};
const NEXT: Record<Theme, Theme> = { auto: 'light', light: 'dark', dark: 'auto' };

/** Bascule auto → clair → sombre ; choix gardé dans un cookie non sensible (lu par theme.js au chargement). */
export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(() => {
    const t = document.documentElement.getAttribute('data-theme');
    return t === 'light' || t === 'dark' ? t : 'auto';
  });
  const [icon, label] = THEMES[theme];
  return (
    <button
      type="button"
      className="theme-toggle"
      data-theme-current={theme}
      title={`Thème : ${label} (cliquer pour changer)`}
      aria-label={`Thème : ${label}`}
      onClick={() => {
        const next = NEXT[theme];
        const root = document.documentElement;
        if (next === 'auto') root.removeAttribute('data-theme');
        else root.setAttribute('data-theme', next);
        // biome-ignore lint/suspicious/noDocumentCookie: cookie non sensible du thème, posé comme avant
        document.cookie = `kura_theme=${next}; Path=/admin; Max-Age=31536000; SameSite=Strict; Secure`;
        setTheme(next);
      }}
    >
      {icon}
    </button>
  );
}

export function FlashBanner() {
  const f = useFlash();
  const { pathname } = useLocation();
  useEffect(() => clearFlashUnless(pathname), [pathname]);
  if (!f || f.path !== pathname) return null;
  return <Banner kind={f.kind}>{f.text}</Banner>;
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const { pathname } = useLocation();
  const meta = useMeta();
  const status = useStatus();
  const qc = useQueryClient();
  const nav = status.data?.nav;
  return (
    <>
      <a className="skip" href="#main">
        Aller au contenu
      </a>
      <header className="top">
        <Link className="brand" to="/">
          <img src="/admin/icon.svg" alt="" width="26" height="26" />
          Kura
        </Link>
        <nav aria-label="Navigation principale">
          {NAV.map((group, gi) => (
            <span key={group[0].to} className="nav-group">
              {gi > 0 && <span className="nav-sep" aria-hidden="true" />}
              {group.map((n) => {
                const count = n.count && nav ? nav[n.count] : 0;
                return (
                  <Link key={n.to} to={n.to} aria-current={n.match(pathname) ? 'page' : undefined}>
                    {n.label}
                    {count > 0 && (
                      <span className="nav-count">
                        <span className="visually-hidden"> (</span>
                        {count}
                        <span className="visually-hidden">)</span>
                      </span>
                    )}
                  </Link>
                );
              })}
            </span>
          ))}
        </nav>
        <div className="top-actions">
          <ThemeToggle />
          <form
            className="inline"
            onSubmit={async (e) => {
              e.preventDefault();
              await post('/auth/logout').catch(() => undefined);
              qc.clear();
              await qc.invalidateQueries({ queryKey: ['session'] });
            }}
          >
            <button type="submit" className="secondary">
              Déconnexion
            </button>
          </form>
        </div>
      </header>
      <main id="main">
        <FlashBanner />
        {children}
      </main>
      {meta.data && <Footer meta={meta.data} />}
    </>
  );
}

/** Relu à chaque changement de page et au retour sur l'onglet (useStatus), jamais en boucle. */
function Footer({ meta }: { meta: Meta }) {
  const { pathname } = useLocation();
  const qc = useQueryClient();
  const status = useStatus();
  const [news, setNews] = useState(false);
  useEffect(() => {
    void pathname;
    qc.invalidateQueries({ queryKey: ['status'] });
  }, [pathname, qc]);
  const s = status.data;
  // Le serveur a changé de version (ou de build) depuis le chargement de cet onglet.
  const outdated = s !== undefined && (s.version !== meta.version || s.commit !== meta.commit);
  const ix = s?.index;
  const at = ix ? timeOf(ix.last_scan, meta.tz) : null;
  const every = ix ? `toutes les ${ix.interval_s} s` : '';
  let index: React.ReactNode = null;
  if (ix?.state === 'ok')
    index = (
      <span className="foot-ok" title="Scan de l'index réussi">
        index ✓ {ix.notes} notes · scan {at} ({every})
      </span>
    );
  else if (ix?.state === 'ko')
    index = (
      <Link to="/" className="foot-ko" title="Voir le tableau de bord">
        index ✗{' '}
        {ix.late
          ? `en retard · dernier scan ${at ?? 'jamais'}`
          : `${ix.missing} fichier${ix.missing > 1 ? 's' : ''} non indexé${ix.missing > 1 ? 's' : ''} · scan ${at}`}{' '}
        ({every})
      </Link>
    );
  else if (ix) index = <span>index : premier scan en cours ({every})</span>;
  return (
    <>
      <footer>
        <span className="foot-line">
          Kura{' '}
          <button
            type="button"
            className="foot-version"
            title="Nouveautés de cette version"
            onClick={() => setNews(true)}
          >
            {meta.version}
          </button>
          {meta.commit && <> · {meta.commit}</>}
          {index && <> · {index}</>}
        </span>
        {outdated && (
          <button type="button" className="foot-reload" onClick={() => window.location.reload()}>
            ● Kura {s.version}
            {s.version === meta.version && s.commit ? ` (${s.commit})` : ''} disponible : recharger la page
          </button>
        )}
      </footer>
      {news && <ChangelogModal onClose={() => setNews(false)} />}
    </>
  );
}

/** Écrans sans session (connexion, TOTP) : thème en haut à droite, pied de page réduit au nom. */
export function BareShell({ children }: { children: React.ReactNode }) {
  return (
    <>
      <a className="skip" href="#main">
        Aller au contenu
      </a>
      <div className="top-actions floating">
        <ThemeToggle />
      </div>
      <main id="main">{children}</main>
      {/* Avant connexion : le nom seul, ni version, ni commit, ni état (E78). */}
      <footer>Kura</footer>
    </>
  );
}

/** Pagination : « N entrées · page p / n », lignes par page (facultatif), précédente / suivante. */
export function Pager({
  total,
  page,
  pages,
  go,
  size,
  sizes,
  setSize,
}: {
  total: number;
  page: number;
  pages: number;
  go: (page: number) => void;
  size?: number;
  sizes?: number[];
  setSize?: (n: number) => void;
}) {
  return (
    <nav className="pager" aria-label="Pagination">
      <span className="meta">
        {total} entrée{total === 1 ? '' : 's'} · page {page} / {pages}
      </span>
      {sizes && setSize && (
        <span className="per-page">
          <span className="meta">Lignes par page</span>
          <span className="segmented small">
            {sizes.map((n) => (
              <a
                key={n}
                href={`?n=${n}`}
                aria-current={n === size ? 'true' : undefined}
                onClick={(e) => {
                  e.preventDefault();
                  setSize(n);
                }}
              >
                {n}
              </a>
            ))}
          </span>
        </span>
      )}
      <span className="btn-row">
        {page > 1 ? (
          <button type="button" className="secondary small" onClick={() => go(page - 1)}>
            ← Précédente
          </button>
        ) : (
          <span className="button secondary small" aria-disabled="true">
            ← Précédente
          </span>
        )}
        {page < pages ? (
          <button type="button" className="secondary small" onClick={() => go(page + 1)}>
            Suivante →
          </button>
        ) : (
          <span className="button secondary small" aria-disabled="true">
            Suivante →
          </span>
        )}
      </span>
    </nav>
  );
}

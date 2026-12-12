// Barre du haut (icône à gauche, menu, thème et déconnexion à droite), contenu, pied de page avec la version.
import { useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from '@tanstack/react-router';
import { useEffect, useState } from 'react';
import { post } from '../lib/api.ts';
import { useMeta } from '../lib/hooks.ts';
import { clearFlashUnless, useFlash } from './flash.ts';
import { Banner } from './ui.tsx';

const NAV: { to: string; label: string; match: (p: string) => boolean }[] = [
  { to: '/', label: 'Tableau de bord', match: (p) => p === '/' },
  { to: '/tokens', label: 'Jetons', match: (p) => p.startsWith('/tokens') },
  { to: '/roles', label: 'Rôles', match: (p) => p.startsWith('/roles') },
  { to: '/audit', label: 'Audit', match: (p) => p.startsWith('/audit') || p.startsWith('/commit') },
  { to: '/categories', label: 'Catégories', match: (p) => p.startsWith('/categories') },
  { to: '/folders', label: 'Arborescence', match: (p) => p.startsWith('/folders') },
  { to: '/unclassified', label: 'Non classées', match: (p) => p.startsWith('/unclassified') },
  { to: '/conflicts', label: 'Conflits', match: (p) => p.startsWith('/conflicts') },
  { to: '/settings', label: 'Administration', match: (p) => p.startsWith('/settings') },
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
  const qc = useQueryClient();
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
          {NAV.map((n) => (
            <Link key={n.to} to={n.to} aria-current={n.match(pathname) ? 'page' : undefined}>
              {n.label}
            </Link>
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
            <button type="submit" className="link">
              Déconnexion
            </button>
          </form>
        </div>
      </header>
      <main id="main">
        <FlashBanner />
        {children}
      </main>
      <footer>Kura {meta.data?.version ?? ''}</footer>
    </>
  );
}

/** Écrans sans session (connexion, TOTP) : thème en haut à droite, pied de page. */
export function BareShell({ version, children }: { version?: string; children: React.ReactNode }) {
  return (
    <>
      <a className="skip" href="#main">
        Aller au contenu
      </a>
      <div className="top-actions floating">
        <ThemeToggle />
      </div>
      <main id="main">{children}</main>
      <footer>Kura {version ?? ''}</footer>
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

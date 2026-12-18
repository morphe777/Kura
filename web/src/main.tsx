// Front d'administration de Kura (E77) : React + TanStack Router / Query, n'appelle que /admin/api/v1.
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import {
  createRootRoute,
  createRoute,
  createRouter,
  Link,
  Outlet,
  RouterProvider,
} from '@tanstack/react-router';
import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
// Police de toute l'admin (E101) : Geist et Geist Mono, embarquées (aucune police d'un autre site).
import '@fontsource-variable/geist';
import '@fontsource-variable/geist-mono';
import './admin.css';
import { AppShell } from './components/shell.tsx';
import { Loading } from './components/ui.tsx';
import { ApiError, get, setCsrf } from './lib/api.ts';
import type { SessionState } from './lib/hooks.ts';
import { AuditDetailPage, AuditPage, CommitPage } from './pages/audit.tsx';
import { LoginPage, TotpPage } from './pages/auth.tsx';
import { CategoriesPage, RolesPage } from './pages/catalog.tsx';
import { DashboardPage } from './pages/dashboard.tsx';
import { AccountPage, SettingsPage } from './pages/settings.tsx';
import { PreviewPage, TokenFormPage, TokenSecretPage, TokensPage } from './pages/tokens.tsx';
import { ConflictsPage, FoldersPage, UnclassifiedPage } from './pages/vault.tsx';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
      refetchOnWindowFocus: false,
    },
  },
});
// Session expirée ou fermée ailleurs : retour à la connexion.
window.addEventListener('kura:unauthenticated', () => {
  queryClient.invalidateQueries({ queryKey: ['session'] });
});

function Root() {
  const session = useQuery({ queryKey: ['session'], queryFn: () => get<SessionState>('/auth/session') });
  const [notice, setNotice] = useState<string | undefined>();
  const stage = session.data?.stage;
  useEffect(() => {
    if (session.data?.csrf) setCsrf(session.data.csrf);
    if (stage === 'none') {
      const n = sessionStorage.getItem('kura:notice');
      if (n) {
        sessionStorage.removeItem('kura:notice');
        setNotice(n);
      }
    }
  }, [session.data]);
  if (session.error) {
    return (
      <main id="main">
        <p className="banner err" role="alert">
          {session.error.message}
        </p>
      </main>
    );
  }
  if (!session.data) return <Loading />;
  if (stage === 'totp') return <TotpPage session={session.data} />;
  if (stage !== 'ok') return <LoginPage session={session.data} notice={notice} />;
  setCsrf(session.data.csrf ?? '');
  return (
    <AppShell>
      <Outlet />
    </AppShell>
  );
}

function NotFound() {
  return (
    <section className="card narrow">
      <h1>Introuvable</h1>
      <p className="meta">HTTP 404</p>
      <p className="banner err" role="alert">
        Page introuvable.
      </p>
      <div className="form-actions">
        <Link className="button" to="/">
          Retour au tableau de bord
        </Link>
      </div>
    </section>
  );
}

// Les paramètres de requête restent des chaînes (filtres, pages) : la page les passe tels quels à l'API.
const strings = (s: Record<string, unknown>): Record<string, string> =>
  Object.fromEntries(
    Object.entries(s)
      .filter(([, v]) => v !== undefined && v !== '')
      .map(([k, v]) => [k, String(v)]),
  );

const rootRoute = createRootRoute({ component: Root, notFoundComponent: NotFound });
const page = <P extends string>(path: P, component: () => React.ReactNode) =>
  createRoute({ getParentRoute: () => rootRoute, path, component, validateSearch: strings });

const routeTree = rootRoute.addChildren([
  page('/', DashboardPage),
  page('/tokens', TokensPage),
  page('/tokens/new', () => <TokenFormPage />),
  page('/tokens/secret', TokenSecretPage),
  page('/tokens/$id/edit', () => <TokenFormPage edit />),
  page('/tokens/$id/preview', PreviewPage),
  page('/roles', RolesPage),
  page('/audit', AuditPage),
  page('/audit/$id', AuditDetailPage),
  page('/commit/$sha', CommitPage),
  page('/categories', CategoriesPage),
  page('/folders', FoldersPage),
  page('/unclassified', UnclassifiedPage),
  page('/conflicts', ConflictsPage),
  page('/settings', SettingsPage),
  page('/settings/account', AccountPage),
]);

const router = createRouter({ routeTree, basepath: '/admin', defaultNotFoundComponent: NotFound });

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);

// Connexion et second facteur : même parcours qu'avant (nonce de connexion, TOTP, verrouillage).
import { useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { BareShell } from '../components/shell.tsx';
import { ErrorBanner } from '../components/ui.tsx';
import { api, setCsrf } from '../lib/api.ts';
import type { SessionState } from '../lib/hooks.ts';

function AuthCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="card narrow auth">
      <div className="auth-brand">
        <img src="/admin/icon.svg" alt="" width="40" height="40" />
        Kura
      </div>
      <h1>{title}</h1>
      {children}
    </section>
  );
}

export function LoginPage({ session, notice }: { session: SessionState; notice?: string }) {
  const qc = useQueryClient();
  const [password, setPassword] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  return (
    <BareShell>
      <AuthCard title="Connexion à l'administration">
        {notice && !error && (
          <p className="banner ok" role="status">
            {notice}
          </p>
        )}
        <ErrorBanner error={error} />
        {session.no_password && (
          <p className="banner warn">
            Aucun mot de passe défini : exécuter <code>kura admin set-password</code> sur l'hôte.
          </p>
        )}
        <form
          className="form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            try {
              const r = await api<{ stage: string; csrf: string }>('/auth/login', {
                method: 'POST',
                body: { password },
                csrf: session.login_csrf,
              });
              setCsrf(r.csrf);
            } catch (err) {
              setError(err);
              setPassword('');
            } finally {
              setBusy(false);
              await qc.invalidateQueries({ queryKey: ['session'] });
            }
          }}
        >
          {/* Identifiant fixe, masqué : aide les gestionnaires de mots de passe à rattacher l'entrée. */}
          <input
            type="text"
            name="username"
            value="admin"
            autoComplete="username"
            className="pm-only"
            tabIndex={-1}
            aria-hidden="true"
            readOnly
          />
          <label>
            Mot de passe{' '}
            <input
              type="password"
              name="password"
              autoComplete="current-password"
              required
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <button type="submit" className="block" disabled={busy}>
            Se connecter
          </button>
        </form>
      </AuthCard>
    </BareShell>
  );
}

// Code collé « 123-456 » ou « 123 456 » (Strongbox copie le code dans le presse-papiers) : chiffres seuls.
const otpDigits = (value: string) => value.replace(/[\s-]/g, '');

export function TotpPage({ session }: { session: SessionState }) {
  const qc = useQueryClient();
  const [code, setCode] = useState('');
  const [error, setError] = useState<unknown>(null);
  const busy = useRef(false);
  const submit = async (value: string) => {
    if (busy.current) return; // validation automatique + clic : un seul envoi
    busy.current = true;
    try {
      const r = await api<{ csrf: string }>('/auth/totp', {
        method: 'POST',
        body: { code: value },
        csrf: session.csrf,
      });
      setCsrf(r.csrf);
      await qc.invalidateQueries({ queryKey: ['session'] });
    } catch (err) {
      setError(err);
      setCode('');
      // Verrouillé : la session « totp » est détruite, retour à la connexion.
      await qc.invalidateQueries({ queryKey: ['session'] });
    } finally {
      busy.current = false;
    }
  };
  return (
    <BareShell>
      <AuthCard title="Vérification en deux étapes">
        <ErrorBanner error={error} />
        <form
          className="form"
          id="totp-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit(otpDigits(code));
          }}
        >
          {/* Reconnu par les gestionnaires de mots de passe : autocomplete=one-time-code + id/name « totp ». */}
          <input
            type="text"
            name="username"
            value="admin"
            autoComplete="username"
            className="pm-only"
            tabIndex={-1}
            aria-hidden="true"
            readOnly
          />
          <div className="field">
            <label htmlFor="totp">
              Code à 6 chiffres <span className="hint">De votre application d'authentification.</span>
            </label>
            <input
              id="totp"
              name="totp"
              type="text"
              className="otp"
              inputMode="numeric"
              pattern="[0-9 \-]{6,7}"
              maxLength={7}
              autoComplete="one-time-code"
              required
              autoFocus
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
                // 6 chiffres saisis ou collés : validation automatique, sans cliquer sur Valider.
                const digits = otpDigits(e.target.value);
                if (/^\d{6}$/.test(digits)) void submit(digits);
              }}
            />
          </div>
          <button type="submit" className="block">
            Valider
          </button>
        </form>
        <p className="center">
          <a
            href="/admin/"
            onClick={async (e) => {
              e.preventDefault();
              await api('/auth/logout', { method: 'POST', csrf: session.csrf }).catch(() => undefined);
              await qc.invalidateQueries({ queryKey: ['session'] });
            }}
          >
            Revenir à la connexion
          </a>
        </p>
      </AuthCard>
    </BareShell>
  );
}

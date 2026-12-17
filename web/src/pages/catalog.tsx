// Catégories (E50, E60, E69) et rôles (E61) : tableau + crayon + fenêtre Enregistrer / Annuler / Supprimer.
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { flash } from '../components/flash.ts';
import {
  CatDot,
  Confirm,
  EmptyState,
  ErrorBanner,
  Info,
  Lbl,
  LevelTag,
  Loading,
  Modal,
} from '../components/ui.tsx';
import { del, post, put } from '../lib/api.ts';
import { type Category, type Role, rightsOf, useCategories, useMeta, useRoles } from '../lib/hooks.ts';

/** Nom technique proposé depuis le libellé (E60) : accents retirés, une majuscule par mot, tirets. */
export function techName(text: string): string {
  const words = text
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .split(/[^A-Za-z0-9]+/)
    .filter(Boolean);
  return words
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
    .join('-')
    .slice(0, 32)
    .replace(/-+$/, '');
}

export function CategoriesPage() {
  const q = useCategories();
  const [edit, setEdit] = useState<Category | 'new' | null>(null);
  if (q.error) return <ErrorBanner error={q.error} />;
  if (!q.data) return <Loading />;
  const { categories, usage } = q.data;
  const label = (name: string) => categories.find((c) => c.name === name)?.label ?? name;
  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="lbl">
            Catégories <span className="tag">{categories.length}</span>
            <Info k="page_categories" />
          </h1>
        </div>
        <div className="btn-row">
          <button type="button" onClick={() => setEdit('new')}>
            Nouvelle catégorie
          </button>
        </div>
      </div>
      <section className="card flush">
        <div className="scroll">
          <table className="cats">
            <thead>
              <tr>
                <th scope="col">Catégorie</th>
                <th scope="col">Niveau</th>
                <th scope="col" className="num">
                  Notes
                </th>
                <th scope="col" className="num">
                  Rôles
                </th>
                <th scope="col" className="num">
                  Dossiers
                </th>
                <th scope="col" className="opt">
                  Remplacée par
                </th>
                <th scope="col">
                  <span className="visually-hidden">Modifier</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {categories.map((c) => {
                const u = usage[c.name] ?? {};
                return (
                  <tr key={c.name}>
                    <td>
                      <span className="cell-main">
                        <LevelDot level={c.level} /> {c.label}
                        {c.ai_hidden && (
                          <>
                            {' '}
                            <span className="tag err">jamais exposée aux IA</span>
                          </>
                        )}
                      </span>
                      {c.description && <div className="meta clamp">{c.description}</div>}
                    </td>
                    <td>
                      <LevelTag level={c.level} />
                    </td>
                    <td className="num">{u.notes ?? 0}</td>
                    <td className="num">{u.roles ?? 0}</td>
                    <td className="num">{u.folders ?? 0}</td>
                    <td className="opt">
                      {c.replaced_by ? <span className="tag warn">{label(c.replaced_by)}</span> : '—'}
                    </td>
                    <td className="actions">
                      <button
                        type="button"
                        className="small secondary icon"
                        aria-label={`Modifier ${c.label}`}
                        title="Modifier"
                        onClick={() => setEdit(c)}
                      >
                        ✎
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
      {edit && (
        <CategoryModal
          cat={edit === 'new' ? null : edit}
          categories={categories}
          usage={edit === 'new' ? {} : (usage[edit.name] ?? {})}
          onClose={() => setEdit(null)}
        />
      )}
    </>
  );
}

function LevelDot({ level }: { level: number }) {
  const meta = useMeta();
  return <CatDot tone={meta.data?.level_tone[String(level)] ?? ''} />;
}

function CategoryModal({
  cat,
  categories,
  usage,
  onClose,
}: {
  cat: Category | null;
  categories: Category[];
  usage: Record<string, number>;
  onClose: () => void;
}) {
  const meta = useMeta();
  const qc = useQueryClient();
  const [f, setF] = useState({
    label: cat?.label ?? '',
    name: '',
    description: cat?.description ?? '',
    level: String(cat?.level ?? 2),
    replaced_by: cat?.replaced_by ?? '',
    ai_hidden: cat?.ai_hidden ?? false,
  });
  const [nameTouched, setNameTouched] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [confirm, setConfirm] = useState(false);
  const used = Boolean(usage.notes || usage.roles || usage.folders);
  const done = async (msg: string) => {
    await qc.invalidateQueries({ queryKey: ['categories'] });
    flash(msg, '/categories');
    onClose();
  };
  if (confirm && cat) {
    return (
      <Confirm
        title={`Supprimer la catégorie « ${cat.label} » ?`}
        detail="Refusé tant qu'une note, un rôle, un dossier ou une catégorie l'utilise encore."
        label="Supprimer"
        danger
        onClose={onClose}
        onConfirm={async () => {
          await del(`/categories/${encodeURIComponent(cat.name)}`);
          await done('Catégorie supprimée.');
        }}
      />
    );
  }
  return (
    <Modal title={cat ? `Catégorie « ${cat.label} »` : 'Nouvelle catégorie'} wide onClose={onClose}>
      <ErrorBanner error={error} />
      <form
        className="form"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            if (cat) await put(`/categories/${encodeURIComponent(cat.name)}`, { ...f, name: undefined });
            else
              await post('/categories', {
                name: f.name,
                label: f.label,
                description: f.description,
                level: f.level,
                ai_hidden: f.ai_hidden,
              });
            await done('Catégorie enregistrée.');
          } catch (err) {
            setError(err);
          }
        }}
      >
        <div className="pair align-top">
          <label htmlFor="m-label">
            <Lbl text="Libellé" k="category_label" uid="m" />
            <input
              id="m-label"
              name="label"
              value={f.label}
              required
              maxLength={64}
              placeholder="ex. Sécurité Sensible"
              autoFocus
              onChange={(e) =>
                setF({
                  ...f,
                  label: e.target.value,
                  name: !cat && !nameTouched ? techName(e.target.value) : f.name,
                })
              }
            />
          </label>
          {cat ? (
            <div className="field">
              <span className="lbl">
                Nom technique
                <Info k="category_name" uid="m" />
              </span>
              <p className="static">
                <code>{cat.name}</code>
              </p>
              <p className="hint">
                Écrit dans <code>kura_category:</code>, figé.
              </p>
            </div>
          ) : (
            <label htmlFor="m-name">
              <Lbl text="Nom technique" k="category_name" uid="m" />
              <input
                id="m-name"
                name="name"
                value={f.name}
                pattern="[A-Za-z][A-Za-z0-9\-]{1,31}"
                placeholder="ex. Security-Sensitive"
                maxLength={32}
                onChange={(e) => {
                  setNameTouched(Boolean(e.target.value));
                  setF({ ...f, name: e.target.value });
                }}
              />
            </label>
          )}
        </div>
        <label htmlFor="m-desc">
          <Lbl text="Description" k="category_description" uid="m" />
          <textarea
            id="m-desc"
            name="description"
            className="prose"
            rows={14}
            maxLength={meta.data?.description_max}
            placeholder="Ce que la catégorie contient, ce qu'elle exclut, exemples de notes, cas limites…"
            value={f.description}
            onChange={(e) => setF({ ...f, description: e.target.value })}
          />
        </label>
        <div className="pair align-top">
          <label htmlFor="m-level">
            <Lbl text="Niveau" k="category_level" uid="m" />
            <select
              id="m-level"
              name="level"
              value={f.level}
              onChange={(e) => setF({ ...f, level: e.target.value })}
            >
              {(meta.data?.levels ?? []).map((l) => (
                <option key={l.level} value={l.level}>
                  {l.level} · {l.label}
                </option>
              ))}
            </select>
          </label>
          {cat && (
            <label htmlFor="m-repl">
              <Lbl text="Remplacée par" k="category_replaced_by" uid="m" />
              <select
                id="m-repl"
                name="replaced_by"
                value={f.replaced_by}
                onChange={(e) => setF({ ...f, replaced_by: e.target.value })}
              >
                <option value="">—</option>
                {categories
                  .filter((o) => o.name !== cat.name && !o.ai_hidden)
                  .map((o) => (
                    <option key={o.name} value={o.name}>
                      {o.label}
                    </option>
                  ))}
              </select>
            </label>
          )}
        </div>
        <div className="check-line">
          <label className="check" htmlFor="m-hidden">
            <input
              type="checkbox"
              id="m-hidden"
              name="ai_hidden"
              checked={f.ai_hidden}
              onChange={(e) => setF({ ...f, ai_hidden: e.target.checked })}
            />{' '}
            Jamais exposée aux IA
          </label>
          <Info k="category_ai_hidden" uid="m" />
        </div>
        {cat && (
          <p className="meta">
            {usage.notes ?? 0} note(s) · {usage.roles ?? 0} rôle(s) · {usage.folders ?? 0} dossier(s)
          </p>
        )}
        <div className="form-actions spread">
          {cat ? (
            <button
              type="button"
              className="danger ghost"
              disabled={used}
              title={used ? 'Encore utilisée' : undefined}
              onClick={() => setConfirm(true)}
            >
              Supprimer
            </button>
          ) : (
            <span />
          )}
          <span className="btn-row">
            <button type="button" className="secondary" onClick={onClose}>
              Annuler
            </button>
            <button type="submit">Enregistrer</button>
          </span>
        </div>
      </form>
    </Modal>
  );
}

export function RolesPage() {
  const roles = useRoles();
  const cats = useCategories();
  const meta = useMeta();
  const [edit, setEdit] = useState<Role | 'new' | null>(null);
  if (roles.error) return <ErrorBanner error={roles.error} />;
  if (!roles.data || !cats.data || !meta.data) return <Loading />;
  const m = meta.data;
  const list = roles.data.roles;
  const abbr = (rs: string[]) => (
    <abbr title={rs.map((x) => m.right_label[x]).join(', ')}>{rs.map((x) => m.right_short[x]).join('')}</abbr>
  );
  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="lbl">
            Rôles <span className="tag">{list.length}</span>
            <Info k="page_roles" />
          </h1>
        </div>
        <div className="btn-row">
          <button type="button" onClick={() => setEdit('new')}>
            Nouveau rôle
          </button>
        </div>
      </div>
      <section className="card flush">
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">Rôle</th>
                <th scope="col">Droits par catégorie</th>
                <th scope="col">Capacités</th>
                <th scope="col" className="opt">
                  Jetons
                </th>
                <th scope="col">
                  <span className="visually-hidden">Modifier</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.map((r) => {
                const un = rightsOf(r, m.unclassified, m.rights);
                return (
                  <tr key={r.id}>
                    <td>
                      <span className="cell-main">{r.name}</span>
                      {r.description && <div className="meta">{r.description}</div>}
                    </td>
                    <td>
                      <div className="rights-sum">
                        {cats.data.categories.map((c) => {
                          const rs = rightsOf(r, c.name.toLowerCase(), m.rights);
                          return rs.length ? (
                            <span key={c.name} className="tag">
                              <CatDot tone={m.level_tone[String(c.level)] ?? ''} />
                              {c.label} {abbr(rs)}
                            </span>
                          ) : null;
                        })}
                        {un.length > 0 && <span className="tag warn">Non classée {abbr(un)}</span>}
                        {r.grants.length === 0 && <span className="meta">aucun droit</span>}
                      </div>
                    </td>
                    <td>
                      {r.caps.length
                        ? [...r.caps].sort().map((cap) => (
                            <span key={cap}>
                              <span className="tag accent">{m.cap_label[cap]}</span>{' '}
                            </span>
                          ))
                        : '—'}
                    </td>
                    <td className="opt">
                      {r.tokens.length ? (
                        r.tokens.map((t) => (
                          <span key={t}>
                            <span className="tag">{t}</span>{' '}
                          </span>
                        ))
                      ) : (
                        <span className="meta">aucun</span>
                      )}
                    </td>
                    <td className="actions">
                      <button
                        type="button"
                        className="small secondary icon"
                        aria-label={`Modifier ${r.name}`}
                        title="Modifier"
                        onClick={() => setEdit(r)}
                      >
                        ✎
                      </button>
                    </td>
                  </tr>
                );
              })}
              {list.length === 0 && (
                <tr>
                  <td colSpan={5}>
                    <EmptyState title="Aucun rôle">
                      <button type="button" onClick={() => setEdit('new')}>
                        Créer le premier rôle
                      </button>
                    </EmptyState>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
      {edit && (
        <RoleModal
          role={edit === 'new' ? null : edit}
          categories={cats.data.categories}
          onClose={() => setEdit(null)}
        />
      )}
    </>
  );
}

function RoleModal({
  role,
  categories,
  onClose,
}: {
  role: Role | null;
  categories: Category[];
  onClose: () => void;
}) {
  const meta = useMeta();
  const qc = useQueryClient();
  const m = meta.data!;
  const [name, setName] = useState(role?.name ?? '');
  const [description, setDescription] = useState(role?.description ?? '');
  const [caps, setCaps] = useState<string[]>(role?.caps ?? []);
  const [grants, setGrants] = useState<Set<string>>(
    () => new Set((role?.grants ?? []).map(([k, r]) => `${k}|${r}`)),
  );
  const [error, setError] = useState<unknown>(null);
  const [confirm, setConfirm] = useState(false);
  // Une catégorie jamais exposée aux IA n'accorde aucun droit (E94) : pas de ligne dans la matrice.
  const rows: [string, string, string][] = [
    ...categories
      .filter((c) => !c.ai_hidden)
      .map((c): [string, string, string] => [
        c.name.toLowerCase(),
        c.label,
        m.level_tone[String(c.level)] ?? '',
      ]),
    [m.unclassified, 'Non classée', 'warn'],
  ];
  const done = async (msg: string) => {
    await qc.invalidateQueries({ queryKey: ['roles'] });
    await qc.invalidateQueries({ queryKey: ['categories'] });
    flash(msg, '/roles');
    onClose();
  };
  if (confirm && role) {
    return (
      <Confirm
        title={`Supprimer le rôle « ${role.name} » ?`}
        detail="Refusé tant qu'un jeton porte ce rôle."
        label="Supprimer"
        danger
        onClose={onClose}
        onConfirm={async () => {
          await del(`/roles/${role.id}`);
          await done('Rôle supprimé.');
        }}
      />
    );
  }
  return (
    <Modal title={role ? `Rôle « ${role.name} »` : 'Nouveau rôle'} wide onClose={onClose}>
      <ErrorBanner error={error} />
      <form
        className="form"
        onSubmit={async (e) => {
          e.preventDefault();
          const body = { name, description, caps, grants: [...grants].map((g) => g.split('|')) };
          try {
            if (role) await put(`/roles/${role.id}`, body);
            else await post('/roles', body);
            await done('Rôle enregistré.');
          } catch (err) {
            setError(err);
          }
        }}
      >
        <div className="pair align-top">
          <label htmlFor="r-name">
            <Lbl text="Nom" k="role_name" />
            <input
              id="r-name"
              name="name"
              value={name}
              required
              maxLength={64}
              placeholder="ex. Classifier"
              autoFocus
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label htmlFor="r-desc">
            <Lbl text="Description" k="role_description" />
            <input
              id="r-desc"
              name="description"
              value={description}
              maxLength={500}
              onChange={(e) => setDescription(e.target.value)}
            />
          </label>
        </div>
        <fieldset>
          <legend>
            Droits par catégorie <Info k="role_rights" />
          </legend>
          <div className="scroll">
            <table className="matrix">
              <thead>
                <tr>
                  <th scope="col">Catégorie</th>
                  {m.rights.map((r) => (
                    <th key={r} scope="col" className="c">
                      <abbr title={m.right_label[r]}>{m.right_label[r]}</abbr>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map(([key, label, tone]) => (
                  <tr key={key}>
                    <th scope="row">
                      <CatDot tone={tone} /> {label}
                    </th>
                    {m.rights.map((r) => {
                      const v = `${key}|${r}`;
                      return (
                        <td key={r} className="c">
                          <input
                            type="checkbox"
                            name="g"
                            value={v}
                            aria-label={`${m.right_label[r]} — ${label}`}
                            checked={grants.has(v)}
                            onChange={(e) => {
                              const next = new Set(grants);
                              if (e.target.checked) {
                                next.add(v);
                                // Écriture, Déplacement, Suppression… cochent la Lecture de la même catégorie (E61).
                                if (r !== 'read' && r !== 'create') next.add(`${key}|read`);
                              } else next.delete(v);
                              setGrants(next);
                            }}
                          />
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </fieldset>
        <fieldset>
          <legend>
            Capacités <Info k="role_caps" />
          </legend>
          <div className="checks stack">
            {[
              ['tree', 'Arborescence', 'créer des sous-dossiers (jamais au 1er niveau)'],
              ['classify', 'Classement', "changer la catégorie d'une note ou d'un dossier (classifier)"],
            ].map(([cap, label, hint]) => (
              <label key={cap} className="check">
                <input
                  type="checkbox"
                  name="caps"
                  value={cap}
                  checked={caps.includes(cap)}
                  onChange={(e) => setCaps(e.target.checked ? [...caps, cap] : caps.filter((x) => x !== cap))}
                />{' '}
                {label} <span className="meta">{hint}</span>
              </label>
            ))}
          </div>
        </fieldset>
        {role && role.tokens.length > 0 && <p className="meta">Porté par : {role.tokens.join(', ')}</p>}
        <div className="form-actions spread">
          {role ? (
            <button
              type="button"
              className="danger ghost"
              disabled={role.tokens.length > 0}
              title={role.tokens.length ? 'Porté par un jeton' : undefined}
              onClick={() => setConfirm(true)}
            >
              Supprimer
            </button>
          ) : (
            <span />
          )}
          <span className="btn-row">
            <button type="button" className="secondary" onClick={onClose}>
              Annuler
            </button>
            <button type="submit">Enregistrer</button>
          </span>
        </div>
      </form>
    </Modal>
  );
}

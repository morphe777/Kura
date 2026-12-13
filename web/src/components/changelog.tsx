// Fenêtre « Nouveautés » (E78) : le CHANGELOG du dépôt, embarqué au build (aucun appel réseau),
// chargé à la demande. Rendu Markdown minimal en éléments React (aucun HTML injecté).
import { useEffect, useState } from 'react';
import { Modal } from './ui.tsx';

type Block = { kind: 'h2' | 'h3' | 'p'; text: string } | { kind: 'ul'; items: string[] };
type Release = { title: string; blocks: Block[] };

/** Découpe le CHANGELOG en versions (`## [x.y.z] - date`), chacune en titres, paragraphes et listes. */
export function parseChangelog(src: string): Release[] {
  const out: Release[] = [];
  let cur: Release | null = null;
  let list: string[] | null = null;
  let para: string[] = [];
  const flush = () => {
    if (!cur) return;
    if (para.length) cur.blocks.push({ kind: 'p', text: para.join(' ') });
    para = [];
    list = null;
  };
  for (const raw of src.split('\n')) {
    const line = raw.trimEnd();
    if (line.startsWith('## ')) {
      flush();
      cur = { title: line.slice(3).replace(/[[\]]/g, ''), blocks: [] };
      out.push(cur);
    } else if (!cur) {
    } else if (line.startsWith('### ')) {
      flush();
      cur.blocks.push({ kind: 'h3', text: line.slice(4) });
    } else if (line.startsWith('- ')) {
      if (para.length) flush();
      if (!list) {
        list = [];
        cur.blocks.push({ kind: 'ul', items: list });
      }
      list.push(line.slice(2));
    } else if (line.startsWith('  ') && list) {
      list[list.length - 1] += ` ${line.trim()}`;
    } else if (!line.trim()) {
      flush();
    } else {
      list = null;
      para.push(line.trim());
    }
  }
  flush();
  return out;
}

/** `code`, **gras**, *italique*, [texte](lien) → texte. */
function Inline({ text }: { text: string }) {
  const parts = text.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/);
  return (
    <>
      {parts.map((p, i) => {
        const key = `${i}-${p}`;
        if (p.startsWith('`') && p.endsWith('`') && p.length > 1)
          return <code key={key}>{p.slice(1, -1)}</code>;
        if (p.startsWith('**') && p.endsWith('**') && p.length > 3)
          return <strong key={key}>{p.slice(2, -2)}</strong>;
        if (p.startsWith('*') && p.endsWith('*') && p.length > 1) return <em key={key}>{p.slice(1, -1)}</em>;
        return p;
      })}
    </>
  );
}

function ReleaseView({ r }: { r: Release }) {
  return (
    <section className="release">
      <h3>{r.title}</h3>
      {r.blocks.map((b, i) => {
        const key = `${r.title}-${i}`;
        if (b.kind === 'ul')
          return (
            <ul key={key}>
              {b.items.map((it) => (
                <li key={it}>
                  <Inline text={it} />
                </li>
              ))}
            </ul>
          );
        if (b.kind === 'h3' || b.kind === 'h2')
          return (
            <h4 key={key}>
              <Inline text={b.text} />
            </h4>
          );
        return (
          <p key={key}>
            <Inline text={b.text} />
          </p>
        );
      })}
    </section>
  );
}

export function ChangelogModal({ version, onClose }: { version: string; onClose: () => void }) {
  const [releases, setReleases] = useState<Release[] | null>(null);
  const [all, setAll] = useState(false);
  useEffect(() => {
    import('../../../CHANGELOG.md?raw').then((m) => setReleases(parseChangelog(m.default)));
  }, []);
  const current = releases?.filter((r) => r.title.startsWith(`${version} `)) ?? [];
  const shown = all || current.length === 0 ? (releases ?? []) : current;
  return (
    <Modal title={all ? 'Historique des versions' : `Nouveautés de Kura ${version}`} wide onClose={onClose}>
      <div className="changelog">
        {releases === null ? (
          <p className="meta">Chargement…</p>
        ) : (
          shown.map((r) => <ReleaseView key={r.title} r={r} />)
        )}
      </div>
      {releases !== null && current.length > 0 && (
        <div className="form-actions">
          <button type="button" className="link" onClick={() => setAll(!all)}>
            {all ? `Revenir à la ${version}` : 'Historique complet'}
          </button>
        </div>
      )}
    </Modal>
  );
}

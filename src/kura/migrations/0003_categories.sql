-- 0.4 (docs/ECARTS.md E50, E53, E55, E57).

-- Catalogue des catégories : Kura en est propriétaire (E50). Le niveau est VISUEL : il ne donne
-- aucun droit (un jeton voit les catégories cochées, rien d'autre).
CREATE TABLE categories (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    level       INTEGER NOT NULL DEFAULT 1 CHECK (level BETWEEN 0 AND 4),
    replaced_by TEXT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
INSERT INTO categories (name, label, description, level, created_at, updated_at) VALUES
    ('technical', 'Technique', 'Documentation technique, projets, procédures sans donnée personnelle.', 1,
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('personal', 'Personnel', 'Vie personnelle, famille, contacts.', 2,
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('security-sensitive', 'Sécurité', 'Architecture de sécurité, accès, inventaires sensibles.', 3,
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('finance', 'Finances', 'Comptes, revenus, patrimoine, impôts.', 3,
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('health', 'Santé', 'Données de santé (sensibles au sens du RGPD).', 4,
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

-- Catégorie d'un dossier (E53) : héritée par ses sous-dossiers. Elle rend le NOM du dossier visible
-- aux jetons de cette catégorie et sert à signaler les incohérences ; elle ne filtre aucune note.
CREATE TABLE folder_categories (
    path       TEXT PRIMARY KEY,
    category   TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Canal d'un appel d'outil : 'mcp' ou 'api' (E55). kind reste 'mcp' (= appel d'agent).
ALTER TABLE audit_log ADD COLUMN channel TEXT NOT NULL DEFAULT 'mcp';

-- Notification Telegram des alertes (E57) : les alertes existantes sont considérées comme notifiées.
ALTER TABLE alerts ADD COLUMN notified_at TEXT NULL;
UPDATE alerts SET notified_at = ts;

-- 0.5 (docs/ECARTS.md E60 à E67) : rôles, journal des changements, liens, dates des notes.

-- Rôles (E61) : matrice catégorie × droits + capacités. Un jeton porte un ou plusieurs rôles
-- (union des droits). La catégorie '_unclassified' désigne les notes non classées.
CREATE TABLE roles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    caps        TEXT NOT NULL DEFAULT '[]',   -- JSON : 'tree', 'classify'
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE role_rights (
    role_id  INTEGER NOT NULL REFERENCES roles (id) ON DELETE CASCADE,
    category TEXT NOT NULL,                   -- nom de catégorie en minuscules, ou '_unclassified'
    "right"  TEXT NOT NULL CHECK ("right" IN ('read', 'write', 'create', 'move', 'delete')),
    PRIMARY KEY (role_id, category, "right")
);
CREATE TABLE token_roles (
    token_id TEXT NOT NULL REFERENCES tokens (id) ON DELETE CASCADE,
    role_id  INTEGER NOT NULL REFERENCES roles (id),
    PRIMARY KEY (token_id, role_id)
);

-- Reprise : chaque jeton non révoqué reçoit un rôle qui reproduit EXACTEMENT ses droits 0.4.
-- La création (0.4 : dans l'Inbox avec une catégorie du jeton) garde l'Inbox : création
-- « non classée » en plus (la note créée sans dossier hérite de la catégorie de son dossier).
INSERT INTO roles (name, description, caps, created_at, updated_at)
SELECT 'Jeton ' || name, 'Reprise automatique des droits du jeton ' || name || ' (0.4).', '[]',
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
FROM tokens WHERE status <> 'revoked';
INSERT INTO token_roles (token_id, role_id)
SELECT t.id, r.id FROM tokens t JOIN roles r ON r.name = 'Jeton ' || t.name WHERE t.status <> 'revoked';
INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, lower(j.value), 'read' FROM tokens t JOIN roles r ON r.name = 'Jeton ' || t.name, json_each(t.sensitivities) j
WHERE t.status <> 'revoked' AND t.can_read = 1;
INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, lower(j.value), 'write' FROM tokens t JOIN roles r ON r.name = 'Jeton ' || t.name, json_each(t.sensitivities) j
WHERE t.status <> 'revoked' AND t.can_read = 1 AND t.can_write = 1;
INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, lower(j.value), 'create' FROM tokens t JOIN roles r ON r.name = 'Jeton ' || t.name, json_each(t.sensitivities) j
WHERE t.status <> 'revoked' AND t.can_create = 1;
INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, '_unclassified', 'create' FROM tokens t JOIN roles r ON r.name = 'Jeton ' || t.name
WHERE t.status <> 'revoked' AND t.can_create = 1;

-- Noms de catégorie comparés sans tenir compte de la casse (E60).
CREATE UNIQUE INDEX categories_name_nocase ON categories (lower(name));

-- Dates des notes (E63), lues dans le front matter (created / updated), en UTC ISO.
ALTER TABLE notes ADD COLUMN created_ts TEXT NULL;
ALTER TABLE notes ADD COLUMN updated_ts TEXT NULL;
ALTER TABLE notes ADD COLUMN updated_by TEXT NULL;

-- Liens sortants des notes (E65) : cible brute + clé de recherche (dernier composant, minuscules, sans .md).
CREATE TABLE links (
    src        TEXT NOT NULL,
    target     TEXT NOT NULL,
    target_key TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('wiki', 'md'))
);
CREATE INDEX links_src ON links (src);
CREATE INDEX links_key ON links (target_key);

-- Journal des changements faits par Kura (E64) : déplacements, suppressions, dossiers créés.
CREATE TABLE change_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('moved', 'deleted', 'folder_created', 'category_set')),
    path       TEXT NOT NULL,
    old_path   TEXT NULL,
    category   TEXT NULL,                   -- clé de catégorie de la note (filtrage par droits)
    token_name TEXT NULL
);
CREATE INDEX change_log_ts ON change_log (ts);

-- Les notes déjà indexées seront relues (dates et liens) au prochain scan.
UPDATE notes SET mtime = 0, content_hash = '';

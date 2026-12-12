-- Rôles standard (docs/ECARTS.md E72), créés UNE fois. Rôles ordinaires ensuite : modifiables,
-- supprimables, jamais recréés. Un rôle du même nom (sans la casse) déjà présent n'est pas touché.
-- Lecteur, Rédacteur, Rangement : catégories de niveau 1 et 2 (non remplacées) présentes à cette
-- migration ; jamais les niveaux 3 et 4, jamais la Suppression.
CREATE TEMP TABLE _std_roles (name TEXT PRIMARY KEY, description TEXT NOT NULL, caps TEXT NOT NULL);
INSERT INTO _std_roles (name, description, caps) VALUES
    ('Classifier', 'Jeton du classifier : lit toutes les notes et ne pose que le classement. Seul rôle de son jeton.', '["classify"]'),
    ('Lecteur', 'Consulter les notes des catégories de niveau 1 et 2.', '[]'),
    ('Rédacteur', 'Lire, écrire, compléter le front matter et créer des notes (niveaux 1 et 2, et Inbox des agents).', '[]'),
    ('Rangement', 'Ranger : lire, compléter le front matter, déplacer des notes, créer des sous-dossiers (niveaux 1 et 2).', '["tree"]');
DELETE FROM _std_roles WHERE lower(name) IN (SELECT lower(name) FROM roles);

INSERT INTO roles (name, description, caps, created_at, updated_at)
SELECT name, description, caps, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
FROM _std_roles;

CREATE TEMP TABLE _std_rights (role TEXT NOT NULL, "right" TEXT NOT NULL);
INSERT INTO _std_rights (role, "right") VALUES
    ('Lecteur', 'read'),
    ('Rédacteur', 'read'), ('Rédacteur', 'write'), ('Rédacteur', 'meta'), ('Rédacteur', 'create'),
    ('Rangement', 'read'), ('Rangement', 'meta'), ('Rangement', 'move');

INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, lower(c.name), s."right"
FROM _std_rights s
JOIN _std_roles t ON t.name = s.role
JOIN roles r ON r.name = s.role
JOIN categories c ON c.level IN (1, 2) AND c.replaced_by IS NULL;

-- Rédacteur crée aussi dans l'Inbox des agents (note sans catégorie, cf. 0004).
INSERT OR IGNORE INTO role_rights (role_id, category, "right")
SELECT r.id, '_unclassified', 'create' FROM _std_roles t JOIN roles r ON r.name = t.name WHERE t.name = 'Rédacteur';

DROP TABLE _std_rights;
DROP TABLE _std_roles;

-- 0.9 (docs/ECARTS.md E82, E87, E88).

-- Journal des changements : renommages de notes et de dossiers (la contrainte CHECK impose de recréer la table).
CREATE TABLE change_log_new (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN
               ('moved', 'deleted', 'folder_created', 'category_set', 'renamed', 'folder_renamed')),
    path       TEXT NOT NULL,
    old_path   TEXT NULL,
    category   TEXT NULL,
    token_name TEXT NULL
);
INSERT INTO change_log_new (id, ts, kind, path, old_path, category, token_name)
SELECT id, ts, kind, path, old_path, category, token_name FROM change_log;
DROP TABLE change_log;
ALTER TABLE change_log_new RENAME TO change_log;
CREATE INDEX change_log_ts ON change_log (ts);

-- Commits en attente : TOUS les chemins du commit (JSON), fichiers retirés ou déplacés compris.
ALTER TABLE git_pending ADD COLUMN paths TEXT NULL;

-- Les liens du front matter entrent dans l'index : toutes les notes sont relues au prochain passage.
UPDATE notes SET content_hash = '', mtime = 0;

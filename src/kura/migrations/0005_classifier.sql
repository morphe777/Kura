-- 0.6 (docs/ECARTS.md E70) : droit « Métadonnées », données du classifier dans l'index.

-- Droit « meta » (Métadonnées : front matter hors kura_*) séparé de « write » (corps de la note).
-- SQLite ne modifie pas une contrainte CHECK : la table est recréée.
CREATE TABLE role_rights_new (
    role_id  INTEGER NOT NULL REFERENCES roles (id) ON DELETE CASCADE,
    category TEXT NOT NULL,                   -- nom de catégorie en minuscules, ou '_unclassified'
    "right"  TEXT NOT NULL CHECK ("right" IN ('read', 'write', 'meta', 'create', 'move', 'delete')),
    PRIMARY KEY (role_id, category, "right")
);
INSERT INTO role_rights_new (role_id, category, "right") SELECT role_id, category, "right" FROM role_rights;
-- Reprise : un rôle qui écrivait garde le droit de modifier les métadonnées.
INSERT OR IGNORE INTO role_rights_new (role_id, category, "right")
SELECT role_id, category, 'meta' FROM role_rights WHERE "right" = 'write';
DROP TABLE role_rights;
ALTER TABLE role_rights_new RENAME TO role_rights;

-- Données du classifier lues dans le front matter, et empreinte du contenu hors kura_* (E70).
ALTER TABLE notes ADD COLUMN class_hash TEXT NULL;
ALTER TABLE notes ADD COLUMN author TEXT NULL;
ALTER TABLE notes ADD COLUMN class_source TEXT NULL;
-- Les clés lues changent (kura_*) : toutes les notes sont réindexées au prochain passage.
UPDATE notes SET mtime = 0;

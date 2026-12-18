-- 0.12 (E97) : dates tenues par Kura pour les notes modifiées hors de Kura.
-- etag : version vue par les agents (corps + front matter libre, sans clés kura_* ni dates).
-- dated_etag : etag à la dernière écriture de Kura, ou à la première lecture ; un etag différent = note
--   modifiée hors de Kura.
-- changed_ts : date (mtime du fichier, UTC) du dernier changement d'etag vu par l'index.
ALTER TABLE notes ADD COLUMN etag TEXT;
ALTER TABLE notes ADD COLUMN dated_etag TEXT;
ALTER TABLE notes ADD COLUMN changed_ts TEXT;
-- Toutes les notes sont relues au prochain scan : il pose la référence (dated_etag) sans écrire aucun fichier.
UPDATE notes SET content_hash = '', mtime = 0;

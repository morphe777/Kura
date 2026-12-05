-- 0.6.1 : 0005 mettait seulement mtime à 0, et le scan incrémental ne relit pas une note dont le
-- contenu est inchangé : class_hash restait NULL et les colonnes lues dans le front matter gardaient
-- les anciennes clés. Toutes les notes sont relues au prochain passage.
UPDATE notes SET content_hash = '', mtime = 0;

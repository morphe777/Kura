-- 0.11 (E94) : catégorie jamais exposée aux IA (ni son nom, ni ses notes, ni ses dossiers).
ALTER TABLE categories ADD COLUMN ai_hidden INTEGER NOT NULL DEFAULT 0;

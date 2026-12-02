-- Sources annexes (docs/ECARTS.md E46).
-- Jetons : sources visibles (deny by default) ; les jetons existants gardent le vault principal.
ALTER TABLE tokens ADD COLUMN sources TEXT NOT NULL DEFAULT '["vault"]';
-- Commits en attente : dépôt git de la source concernée.
ALTER TABLE git_pending ADD COLUMN source TEXT NOT NULL DEFAULT 'vault';

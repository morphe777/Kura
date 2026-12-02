-- Kura V1 — schéma initial (docs/specs/04-modele-donnees.md)

CREATE TABLE tokens (
    id                 TEXT PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,
    agent              TEXT NOT NULL,
    llm                TEXT NOT NULL DEFAULT '',
    description        TEXT NOT NULL DEFAULT '',
    token_hash         TEXT NOT NULL UNIQUE,
    token_prefix       TEXT NOT NULL,
    sensitivities      TEXT NOT NULL DEFAULT '["technical"]',
    path_allow         TEXT NOT NULL DEFAULT '[]',
    path_deny          TEXT NOT NULL DEFAULT '[]',
    projects_allow     TEXT NULL,
    can_read           INTEGER NOT NULL DEFAULT 1,
    can_write          INTEGER NOT NULL DEFAULT 0,
    can_create         INTEGER NOT NULL DEFAULT 0,
    allowed_cidrs      TEXT NOT NULL DEFAULT '[]',
    rate_per_min       INTEGER NULL,
    rate_per_day       INTEGER NULL,
    bytes_per_hour     INTEGER NULL,
    breaker_notes      INTEGER NULL,
    breaker_window_min INTEGER NULL,
    status             TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'revoked')),
    status_reason      TEXT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT NULL,
    revoked_at         TEXT NULL,
    last_used_at       TEXT NULL,
    last_ip            TEXT NULL
);

-- Une révocation est définitive.
CREATE TRIGGER tokens_revocation_final BEFORE UPDATE OF status ON tokens
WHEN OLD.status = 'revoked' AND NEW.status <> 'revoked'
BEGIN
    SELECT RAISE(ABORT, 'revocation is final');
END;

CREATE TABLE audit_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ts             TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('mcp', 'admin', 'security')),
    token_id       TEXT NULL,
    token_name     TEXT NULL,
    ip             TEXT NULL,
    tool_or_action TEXT NOT NULL,
    args_json      TEXT NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL,
    notes_json     TEXT NOT NULL DEFAULT '[]',
    bytes_out      INTEGER NOT NULL DEFAULT 0,
    duration_ms    INTEGER NOT NULL DEFAULT 0,
    commit_sha     TEXT NULL,
    request_id     TEXT NULL
);
CREATE INDEX audit_ts ON audit_log (ts);
CREATE INDEX audit_token_ts ON audit_log (token_id, ts);
CREATE INDEX audit_kind_status ON audit_log (kind, status);

-- Append-only : aucune mise à jour ; suppression réservée à la purge de rétention (> 30 jours).
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TRIGGER audit_log_no_recent_delete BEFORE DELETE ON audit_log
WHEN OLD.ts > strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-30 days')
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only (retention purge only)');
END;

CREATE TABLE conflicts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    token_id        TEXT NULL,
    token_name      TEXT NULL,
    path            TEXT NOT NULL,
    description     TEXT NOT NULL,
    evidence        TEXT NULL,
    written_to_note INTEGER NOT NULL DEFAULT 0,
    commit_sha      TEXT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    resolved_at     TEXT NULL,
    admin_note      TEXT NULL
);
CREATE INDEX conflicts_status ON conflicts (status, ts);

CREATE TABLE admin (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash       TEXT NULL,
    totp_secret         TEXT NULL,
    totp_enabled        INTEGER NOT NULL DEFAULT 0,
    totp_last_step      INTEGER NULL,
    password_changed_at TEXT NULL
);
INSERT INTO admin (id) VALUES (1);

CREATE TABLE admin_sessions (
    id           TEXT PRIMARY KEY,          -- sha256 de l'identifiant aléatoire (32 octets)
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ip           TEXT NULL,
    user_agent   TEXT NULL,
    csrf_token   TEXT NOT NULL,
    stage        TEXT NOT NULL DEFAULT 'ok' CHECK (stage IN ('totp', 'ok')),
    pending_totp_secret TEXT NULL
);

CREATE TABLE login_attempts (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ip      TEXT NOT NULL,
    ts      TEXT NOT NULL,
    success INTEGER NOT NULL
);
CREATE INDEX login_attempts_ip_ts ON login_attempts (ip, ts);

CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE alerts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    kind            TEXT NOT NULL,
    token_id        TEXT NULL,
    detail          TEXT NOT NULL DEFAULT '',
    acknowledged_at TEXT NULL
);
CREATE INDEX alerts_open ON alerts (acknowledged_at, ts);

-- Index des notes : toutes les .md hors exclusions, y compris non classées.
CREATE TABLE notes (
    path             TEXT PRIMARY KEY,      -- relatif au vault, NFC, séparateur '/'
    id               TEXT NULL,
    title            TEXT NOT NULL DEFAULT '',
    sensitivity      TEXT NULL,
    type             TEXT NULL,
    domain           TEXT NULL,
    projects         TEXT NOT NULL DEFAULT '[]',
    agent_edit       TEXT NOT NULL DEFAULT 'true',  -- JSON de la valeur brute
    status           TEXT NULL,
    updated          TEXT NULL,
    size             INTEGER NOT NULL DEFAULT 0,
    mtime            INTEGER NOT NULL DEFAULT 0,    -- ns
    content_hash     TEXT NOT NULL DEFAULT '',
    frontmatter_json TEXT NULL,
    parse_error      TEXT NULL,
    indexed_at       TEXT NOT NULL
);
CREATE INDEX notes_id ON notes (id);
CREATE INDEX notes_sensitivity ON notes (sensitivity);

-- Unité de recherche (et future unité d'embedding, V2).
CREATE TABLE chunks (
    rid            INTEGER PRIMARY KEY AUTOINCREMENT,  -- rowid stable pour FTS5 (content_rowid)
    chunk_id       TEXT NOT NULL UNIQUE,               -- sha1(path + heading_path)
    path           TEXT NOT NULL REFERENCES notes (path) ON DELETE CASCADE,
    title          TEXT NOT NULL DEFAULT '',
    heading_path   TEXT NOT NULL DEFAULT '',
    ord            INTEGER NOT NULL,
    text           TEXT NOT NULL,
    text_hash      TEXT NOT NULL,
    token_estimate INTEGER NOT NULL
);
CREATE INDEX chunks_path ON chunks (path, ord);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    title, heading_path, text,
    content = 'chunks', content_rowid = 'rid',
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts (rowid, title, heading_path, text)
    VALUES (new.rid, new.title, new.heading_path, new.text);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts (chunks_fts, rowid, title, heading_path, text)
    VALUES ('delete', old.rid, old.title, old.heading_path, old.text);
END;
CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts (chunks_fts, rowid, title, heading_path, text)
    VALUES ('delete', old.rid, old.title, old.heading_path, old.text);
    INSERT INTO chunks_fts (rowid, title, heading_path, text)
    VALUES (new.rid, new.title, new.heading_path, new.text);
END;

-- Commits d'agent en échec, rejoués au prochain cycle (avant le balayage horaire).
CREATE TABLE git_pending (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    path       TEXT NOT NULL,
    token_id   TEXT NULL,
    token_name TEXT NOT NULL,
    tool       TEXT NOT NULL,
    request_id TEXT NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 1,
    last_error TEXT NULL
);

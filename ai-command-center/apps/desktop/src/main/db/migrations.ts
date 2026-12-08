import type Database from 'better-sqlite3';

// Versioned SQL migrations tracked with PRAGMA user_version. schema.ts mirrors v1.
// FTS5 isn't modelled by Drizzle, so the search index lives here as plain SQL.

const ftsTriggers = (
  table: string,
  kind: string,
  title: string,
  body: string,
  tags: string,
  where = '1',
) => `
CREATE TRIGGER ${table}_fts_ai AFTER INSERT ON ${table} BEGIN
  INSERT INTO search_fts(title, body, tags, kind, ref_id)
    SELECT ${title.replaceAll('$', 'new.')}, ${body.replaceAll('$', 'new.')}, ${tags.replaceAll('$', 'new.')}, '${kind}', new.id
    WHERE ${where.replaceAll('$', 'new.')};
END;
CREATE TRIGGER ${table}_fts_au AFTER UPDATE ON ${table} BEGIN
  DELETE FROM search_fts WHERE kind = '${kind}' AND ref_id = old.id;
  INSERT INTO search_fts(title, body, tags, kind, ref_id)
    SELECT ${title.replaceAll('$', 'new.')}, ${body.replaceAll('$', 'new.')}, ${tags.replaceAll('$', 'new.')}, '${kind}', new.id
    WHERE ${where.replaceAll('$', 'new.')};
END;
CREATE TRIGGER ${table}_fts_ad AFTER DELETE ON ${table} BEGIN
  DELETE FROM search_fts WHERE kind = '${kind}' AND ref_id = old.id;
END;`;

const V1 = `
CREATE TABLE profiles (
  id TEXT PRIMARY KEY NOT NULL,
  name TEXT NOT NULL,
  color TEXT NOT NULL,
  partition TEXT NOT NULL UNIQUE,
  is_default INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE providers (
  id TEXT PRIMARY KEY NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('builtin', 'custom')),
  home_url TEXT NOT NULL,
  origin TEXT NOT NULL,
  color TEXT NOT NULL,
  icon_data_url TEXT,
  capabilities TEXT NOT NULL,
  capability_override TEXT,
  last_preflight TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  sort_key TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE spaces (
  id TEXT PRIMARY KEY NOT NULL,
  name TEXT NOT NULL,
  icon TEXT NOT NULL,
  color TEXT NOT NULL,
  default_profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  sort_key TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE folders (
  id TEXT PRIMARY KEY NOT NULL,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  collapsed INTEGER NOT NULL DEFAULT 0,
  sort_key TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX folders_space_idx ON folders(space_id, sort_key);

CREATE TABLE tabs (
  id TEXT PRIMARY KEY NOT NULL,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  folder_id TEXT REFERENCES folders(id) ON DELETE SET NULL,
  provider_id TEXT NOT NULL REFERENCES providers(id) ON DELETE RESTRICT,
  profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  isolated INTEGER NOT NULL DEFAULT 0,
  url TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  favicon_url TEXT,
  pinned INTEGER NOT NULL DEFAULT 0,
  keep_alive INTEGER NOT NULL DEFAULT 0,
  zoom_factor REAL NOT NULL DEFAULT 1,
  snapshot_path TEXT,
  sort_key TEXT NOT NULL,
  last_active_at INTEGER NOT NULL,
  last_visible_at INTEGER NOT NULL,
  closed_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX tabs_space_idx ON tabs(space_id, closed_at, sort_key);
CREATE INDEX tabs_session_idx ON tabs(provider_id, profile_id);

CREATE TABLE pinned_chats (
  id TEXT PRIMARY KEY NOT NULL,
  provider_id TEXT NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
  profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
  url TEXT NOT NULL,
  chat_key TEXT NOT NULL,
  title TEXT NOT NULL,
  favorite INTEGER NOT NULL DEFAULT 0,
  sort_key TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  last_opened_at INTEGER
);
CREATE UNIQUE INDEX pinned_chats_unique ON pinned_chats(profile_id, chat_key);

CREATE TABLE favorites (
  id TEXT PRIMARY KEY NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('session', 'pinned-chat', 'prompt', 'note')),
  ref_id TEXT NOT NULL,
  profile_id TEXT,
  space_id TEXT,
  sort_key TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX favorites_unique ON favorites(space_id, kind, ref_id, profile_id);

CREATE TABLE notes (
  id TEXT PRIMARY KEY NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  body_md TEXT NOT NULL DEFAULT '',
  scope TEXT NOT NULL CHECK (scope IN ('global', 'space', 'provider', 'chat')),
  space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
  provider_id TEXT REFERENCES providers(id) ON DELETE SET NULL,
  chat_key TEXT,
  tags TEXT NOT NULL DEFAULT '[]',
  archived INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX notes_chat_idx ON notes(chat_key);
CREATE INDEX notes_scope_idx ON notes(scope, space_id);

CREATE TABLE prompt_templates (
  id TEXT PRIMARY KEY NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  variables TEXT NOT NULL DEFAULT '[]',
  tags TEXT NOT NULL DEFAULT '[]',
  favorite INTEGER NOT NULL DEFAULT 0,
  usage_count INTEGER NOT NULL DEFAULT 0,
  last_used_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE prompt_history (
  id TEXT PRIMARY KEY NOT NULL,
  body TEXT NOT NULL,
  template_id TEXT REFERENCES prompt_templates(id) ON DELETE SET NULL,
  variables TEXT,
  action TEXT NOT NULL CHECK (action IN ('staged', 'copied', 'dispatched', 'deep-linked')),
  targets TEXT NOT NULL DEFAULT '[]',
  created_at INTEGER NOT NULL
);
CREATE INDEX prompt_history_created_idx ON prompt_history(created_at);

CREATE TABLE drafts (
  id TEXT PRIMARY KEY NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  template_id TEXT,
  variables TEXT NOT NULL DEFAULT '{}',
  updated_at INTEGER NOT NULL
);

CREATE TABLE clips (
  id TEXT PRIMARY KEY NOT NULL,
  body_text TEXT NOT NULL,
  body_md TEXT,
  source_provider_id TEXT REFERENCES providers(id) ON DELETE SET NULL,
  source_profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  source_url TEXT,
  source_title TEXT,
  chat_key TEXT,
  capture_method TEXT NOT NULL CHECK (capture_method IN ('context-menu', 'shortcut', 'clipboard', 'manual', 'extension')),
  tags TEXT NOT NULL DEFAULT '[]',
  note TEXT,
  favorite INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX clips_created_idx ON clips(created_at);
CREATE INDEX clips_chat_idx ON clips(chat_key);

CREATE TABLE site_permissions (
  id TEXT PRIMARY KEY NOT NULL,
  profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  origin TEXT NOT NULL,
  permission TEXT NOT NULL CHECK (permission IN ('media', 'notifications', 'clipboard-read')),
  decision TEXT NOT NULL CHECK (decision IN ('allow', 'deny')),
  updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX site_permissions_unique ON site_permissions(profile_id, origin, permission);

CREATE TABLE settings (
  key TEXT PRIMARY KEY NOT NULL,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE VIRTUAL TABLE search_fts USING fts5(
  title, body, tags, kind UNINDEXED, ref_id UNINDEXED,
  tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3'
);
${ftsTriggers('notes', 'note', '$title', '$body_md', '$tags', '$archived = 0')}
${ftsTriggers('prompt_templates', 'prompt', '$title', '$body', '$tags')}
${ftsTriggers('prompt_history', 'history', "''", '$body', "''")}
${ftsTriggers('clips', 'clip', "coalesce($source_title, '')", '$body_text', '$tags')}
${ftsTriggers('pinned_chats', 'chat', '$title', '$url', "''")}
${ftsTriggers('tabs', 'tab', '$title', '$url', "''", '$closed_at IS NULL')}
`;

// v2: a clip's own note is searchable too; folders get a lookup index for tab moves.
const V2 = `
DROP TRIGGER clips_fts_ai;
DROP TRIGGER clips_fts_au;
DROP TRIGGER clips_fts_ad;
${ftsTriggers('clips', 'clip', "coalesce($source_title, '')", "$body_text || char(10) || coalesce($note, '')", '$tags')}
DELETE FROM search_fts WHERE kind = 'clip';
INSERT INTO search_fts(title, body, tags, kind, ref_id)
  SELECT coalesce(source_title, ''), body_text || char(10) || coalesce(note, ''), tags, 'clip', id FROM clips;
CREATE INDEX tabs_folder_idx ON tabs(folder_id);
`;

export const MIGRATIONS: readonly string[] = [V1, V2];

export function migrate(sqlite: Database.Database): void {
  const current = sqlite.pragma('user_version', { simple: true }) as number;
  for (let v = current; v < MIGRATIONS.length; v++) {
    const sql = MIGRATIONS[v];
    if (!sql) continue;
    sqlite.transaction(() => {
      sqlite.exec(sql);
      sqlite.pragma(`user_version = ${v + 1}`);
    })();
  }
}

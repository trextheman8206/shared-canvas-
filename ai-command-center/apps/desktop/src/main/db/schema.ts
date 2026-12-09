import { index, integer, real, sqliteTable, text, uniqueIndex } from 'drizzle-orm/sqlite-core';
import type {
  DispatchTargetRecord,
  PreflightResult,
  PromptVariable,
  ProviderCapabilities,
} from '@acc/contracts';

// Drizzle mirror of migrations.ts (v1). The repository returns these rows as the
// @acc/contracts domain types, so the compiler checks the two stay in sync.

const pk = () => text('id').primaryKey();
const ms = (name: string) => integer(name, { mode: 'number' });
const bool = (name: string) => integer(name, { mode: 'boolean' });
const json = <T>(name: string) => text(name, { mode: 'json' }).$type<T>();

export const profiles = sqliteTable('profiles', {
  id: pk(),
  name: text('name').notNull(),
  color: text('color').notNull(),
  partition: text('partition').notNull().unique(),
  isDefault: bool('is_default').notNull().default(false),
  createdAt: ms('created_at').notNull(),
  updatedAt: ms('updated_at').notNull(),
});

export const providers = sqliteTable('providers', {
  id: pk(),
  slug: text('slug').notNull().unique(),
  name: text('name').notNull(),
  kind: text('kind', { enum: ['builtin', 'custom'] }).notNull(),
  homeUrl: text('home_url').notNull(),
  origin: text('origin').notNull(),
  color: text('color').notNull(),
  iconDataUrl: text('icon_data_url'),
  capabilities: json<ProviderCapabilities>('capabilities').notNull(),
  capabilityOverride: json<Partial<ProviderCapabilities>>('capability_override'),
  lastPreflight: json<PreflightResult>('last_preflight'),
  enabled: bool('enabled').notNull().default(true),
  sortKey: text('sort_key').notNull(),
  createdAt: ms('created_at').notNull(),
  updatedAt: ms('updated_at').notNull(),
});

export const spaces = sqliteTable('spaces', {
  id: pk(),
  name: text('name').notNull(),
  icon: text('icon').notNull(),
  color: text('color').notNull(),
  defaultProfileId: text('default_profile_id').references(() => profiles.id, { onDelete: 'set null' }),
  sortKey: text('sort_key').notNull(),
  createdAt: ms('created_at').notNull(),
  updatedAt: ms('updated_at').notNull(),
});

export const folders = sqliteTable(
  'folders',
  {
    id: pk(),
    spaceId: text('space_id')
      .notNull()
      .references(() => spaces.id, { onDelete: 'cascade' }),
    name: text('name').notNull(),
    collapsed: bool('collapsed').notNull().default(false),
    sortKey: text('sort_key').notNull(),
    createdAt: ms('created_at').notNull(),
    updatedAt: ms('updated_at').notNull(),
  },
  (t) => [index('folders_space_idx').on(t.spaceId, t.sortKey)],
);

export const tabs = sqliteTable(
  'tabs',
  {
    id: pk(),
    spaceId: text('space_id')
      .notNull()
      .references(() => spaces.id, { onDelete: 'cascade' }),
    folderId: text('folder_id').references(() => folders.id, { onDelete: 'set null' }),
    providerId: text('provider_id')
      .notNull()
      .references(() => providers.id, { onDelete: 'restrict' }),
    profileId: text('profile_id')
      .notNull()
      .references(() => profiles.id, { onDelete: 'cascade' }),
    isolated: bool('isolated').notNull().default(false),
    url: text('url').notNull(),
    title: text('title').notNull().default(''),
    faviconUrl: text('favicon_url'),
    pinned: bool('pinned').notNull().default(false),
    keepAlive: bool('keep_alive').notNull().default(false),
    zoomFactor: real('zoom_factor').notNull().default(1),
    snapshotPath: text('snapshot_path'),
    sortKey: text('sort_key').notNull(),
    lastActiveAt: ms('last_active_at').notNull(),
    lastVisibleAt: ms('last_visible_at').notNull(),
    closedAt: ms('closed_at'),
    createdAt: ms('created_at').notNull(),
    updatedAt: ms('updated_at').notNull(),
  },
  (t) => [
    index('tabs_space_idx').on(t.spaceId, t.closedAt, t.sortKey),
    index('tabs_session_idx').on(t.providerId, t.profileId),
  ],
);

export const pinnedChats = sqliteTable(
  'pinned_chats',
  {
    id: pk(),
    providerId: text('provider_id')
      .notNull()
      .references(() => providers.id, { onDelete: 'cascade' }),
    profileId: text('profile_id')
      .notNull()
      .references(() => profiles.id, { onDelete: 'cascade' }),
    spaceId: text('space_id').references(() => spaces.id, { onDelete: 'set null' }),
    url: text('url').notNull(),
    chatKey: text('chat_key').notNull(),
    title: text('title').notNull(),
    favorite: bool('favorite').notNull().default(false),
    sortKey: text('sort_key').notNull(),
    createdAt: ms('created_at').notNull(),
    lastOpenedAt: ms('last_opened_at'),
  },
  (t) => [uniqueIndex('pinned_chats_unique').on(t.profileId, t.chatKey)],
);

export const favorites = sqliteTable(
  'favorites',
  {
    id: pk(),
    kind: text('kind', { enum: ['session', 'pinned-chat', 'prompt', 'note'] }).notNull(),
    refId: text('ref_id').notNull(),
    profileId: text('profile_id'),
    spaceId: text('space_id'),
    sortKey: text('sort_key').notNull(),
    createdAt: ms('created_at').notNull(),
  },
  (t) => [uniqueIndex('favorites_unique').on(t.spaceId, t.kind, t.refId, t.profileId)],
);

export const notes = sqliteTable(
  'notes',
  {
    id: pk(),
    title: text('title').notNull().default(''),
    bodyMd: text('body_md').notNull().default(''),
    scope: text('scope', { enum: ['global', 'space', 'provider', 'chat'] }).notNull(),
    spaceId: text('space_id').references(() => spaces.id, { onDelete: 'set null' }),
    providerId: text('provider_id').references(() => providers.id, { onDelete: 'set null' }),
    chatKey: text('chat_key'),
    tags: json<string[]>('tags')
      .notNull()
      .$defaultFn(() => []),
    archived: bool('archived').notNull().default(false),
    createdAt: ms('created_at').notNull(),
    updatedAt: ms('updated_at').notNull(),
  },
  (t) => [index('notes_chat_idx').on(t.chatKey), index('notes_scope_idx').on(t.scope, t.spaceId)],
);

export const promptTemplates = sqliteTable('prompt_templates', {
  id: pk(),
  title: text('title').notNull(),
  body: text('body').notNull(),
  variables: json<PromptVariable[]>('variables')
    .notNull()
    .$defaultFn(() => []),
  tags: json<string[]>('tags')
    .notNull()
    .$defaultFn(() => []),
  favorite: bool('favorite').notNull().default(false),
  usageCount: integer('usage_count').notNull().default(0),
  lastUsedAt: ms('last_used_at'),
  createdAt: ms('created_at').notNull(),
  updatedAt: ms('updated_at').notNull(),
});

export const promptHistory = sqliteTable(
  'prompt_history',
  {
    id: pk(),
    body: text('body').notNull(),
    templateId: text('template_id').references(() => promptTemplates.id, { onDelete: 'set null' }),
    variables: json<Record<string, string>>('variables'),
    action: text('action', { enum: ['staged', 'copied', 'dispatched', 'deep-linked'] }).notNull(),
    targets: json<DispatchTargetRecord[]>('targets')
      .notNull()
      .$defaultFn(() => []),
    createdAt: ms('created_at').notNull(),
  },
  (t) => [index('prompt_history_created_idx').on(t.createdAt)],
);

export const drafts = sqliteTable('drafts', {
  id: pk(),
  body: text('body').notNull().default(''),
  templateId: text('template_id'),
  variables: json<Record<string, string>>('variables')
    .notNull()
    .$defaultFn(() => ({})),
  updatedAt: ms('updated_at').notNull(),
});

export const clips = sqliteTable(
  'clips',
  {
    id: pk(),
    bodyText: text('body_text').notNull(),
    bodyMd: text('body_md'),
    sourceProviderId: text('source_provider_id').references(() => providers.id, { onDelete: 'set null' }),
    sourceProfileId: text('source_profile_id').references(() => profiles.id, { onDelete: 'set null' }),
    sourceUrl: text('source_url'),
    sourceTitle: text('source_title'),
    chatKey: text('chat_key'),
    captureMethod: text('capture_method', {
      enum: ['context-menu', 'shortcut', 'clipboard', 'manual', 'extension'],
    }).notNull(),
    tags: json<string[]>('tags')
      .notNull()
      .$defaultFn(() => []),
    note: text('note'),
    favorite: bool('favorite').notNull().default(false),
    createdAt: ms('created_at').notNull(),
    updatedAt: ms('updated_at').notNull(),
  },
  (t) => [index('clips_created_idx').on(t.createdAt), index('clips_chat_idx').on(t.chatKey)],
);

export const sitePermissions = sqliteTable(
  'site_permissions',
  {
    id: pk(),
    profileId: text('profile_id')
      .notNull()
      .references(() => profiles.id, { onDelete: 'cascade' }),
    origin: text('origin').notNull(),
    permission: text('permission', { enum: ['media', 'notifications', 'clipboard-read'] }).notNull(),
    decision: text('decision', { enum: ['allow', 'deny'] }).notNull(),
    updatedAt: ms('updated_at').notNull(),
  },
  (t) => [uniqueIndex('site_permissions_unique').on(t.profileId, t.origin, t.permission)],
);

export const settings = sqliteTable('settings', {
  key: text('key').primaryKey(),
  value: json<unknown>('value').notNull(),
  updatedAt: ms('updated_at').notNull(),
});

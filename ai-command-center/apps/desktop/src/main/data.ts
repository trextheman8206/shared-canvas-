import Database from 'better-sqlite3';
import fs from 'node:fs';
import path from 'node:path';
import { z } from 'zod';
import {
  AccError,
  EXPORT_FORMAT,
  type BackupInfo,
  type Clip,
  type ExportFileV1,
  type Note,
  type PromptTemplate,
  type Space,
} from '@acc/contracts';
import { MIGRATIONS } from './db/migrations';
import type { ImportData, Repo } from './db/repo';

// Export (JSON / Markdown), import, database backup and restore. Exports never include cookies,
// sign-ins or snapshots: those stay in the Chromium partitions on this computer.

/** Local time stamp for file names: 20261208-143005. */
export function fileStamp(d = new Date()): string {
  const p = (n: number, w = 2) => String(n).padStart(w, '0');
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

/* ── JSON ───────────────────────────────────────────────────────────── */

export async function writeJsonExport(repo: Repo, file: string): Promise<void> {
  const doc: ExportFileV1 = { format: EXPORT_FORMAT, version: 1, exportedAt: Date.now(), data: repo.exportData() };
  // Written beside the target and renamed, so a full disk never leaves a half-written export.
  const part = `${file}.part`;
  try {
    await fs.promises.writeFile(part, JSON.stringify(doc, null, 2), 'utf8');
    await fs.promises.rename(part, file);
  } catch (err) {
    await fs.promises.rm(part, { force: true });
    throw err;
  }
}

const idS = z.string().min(1).max(64);
const ms = z.number().int().nonnegative();
const nullableId = idS.nullable();
const tags = z.array(z.string().max(40)).max(50);
const text = (max: number) => z.string().max(max);

const capabilities = z.object({
  embedMode: z.enum(['native', 'iframe', 'external', 'browser']),
  authRestricted: z.enum(['google-embedded-signin', 'user-reported']).nullable(),
  authPopupHosts: z.array(text(253)).max(50),
  authBlockedPatterns: z.array(text(500)).max(50),
  chatUrlPattern: text(500).nullable(),
  promptUrlTemplate: text(2048).nullable(),
  dispatchMode: z.enum(['paste', 'insertText', 'disabled']),
  multiSession: z.boolean(),
});

const importSchema = z.object({
  format: z.literal(EXPORT_FORMAT),
  version: z.literal(1),
  exportedAt: ms,
  data: z.object({
    profiles: z.array(z.object({ id: idS, name: text(40), color: text(16), partition: text(100), isDefault: z.boolean(), createdAt: ms, updatedAt: ms })),
    providers: z.array(
      z.object({
        id: idS,
        slug: text(80),
        name: text(60),
        kind: z.enum(['builtin', 'custom']),
        homeUrl: z.string().url().max(4096).refine((u) => /^https?:/i.test(u)),
        origin: text(4096),
        color: text(16),
        iconDataUrl: text(200_000).nullable(),
        capabilities,
        capabilityOverride: capabilities.partial().nullable(),
        lastPreflight: z.unknown(),
        enabled: z.boolean(),
        sortKey: text(200),
        createdAt: ms,
        updatedAt: ms,
      }),
    ),
    spaces: z.array(
      z.object({ id: idS, name: text(40), icon: text(8), color: text(16), defaultProfileId: nullableId, sortKey: text(200), createdAt: ms, updatedAt: ms }),
    ),
    folders: z.array(z.object({ id: idS, spaceId: idS, name: text(60), collapsed: z.boolean(), sortKey: text(200), createdAt: ms, updatedAt: ms })),
    tabs: z.array(
      z.object({
        id: idS,
        spaceId: idS,
        folderId: nullableId,
        providerId: idS,
        profileId: idS,
        isolated: z.boolean(),
        url: text(4096),
        title: text(1000),
        faviconUrl: text(4096).nullable(),
        pinned: z.boolean(),
        keepAlive: z.boolean(),
        zoomFactor: z.number().min(0.25).max(5),
        snapshotPath: z.unknown(),
        sortKey: text(200),
        lastActiveAt: ms,
        lastVisibleAt: ms,
        closedAt: z.unknown(),
        createdAt: ms,
        updatedAt: ms,
      }),
    ),
    pinnedChats: z.array(
      z.object({
        id: idS,
        providerId: idS,
        profileId: idS,
        spaceId: nullableId,
        url: text(4096),
        chatKey: text(4096),
        title: text(1000),
        favorite: z.boolean(),
        sortKey: text(200),
        createdAt: ms,
        lastOpenedAt: ms.nullable(),
      }),
    ),
    favorites: z.array(
      z.object({
        id: idS,
        kind: z.enum(['session', 'pinned-chat', 'prompt', 'note']),
        refId: idS,
        profileId: nullableId,
        spaceId: nullableId,
        sortKey: text(200),
        createdAt: ms,
      }),
    ),
    notes: z.array(
      z.object({
        id: idS,
        title: text(200),
        bodyMd: text(1_000_000),
        scope: z.enum(['global', 'space', 'provider', 'chat']),
        spaceId: nullableId,
        providerId: nullableId,
        chatKey: text(4096).nullable(),
        tags,
        archived: z.boolean(),
        createdAt: ms,
        updatedAt: ms,
      }),
    ),
    promptTemplates: z.array(
      z.object({
        id: idS,
        title: text(120),
        body: text(200_000),
        variables: z.array(z.object({ name: text(64), label: text(120).nullable(), defaultValue: text(10_000), multiline: z.boolean() })).max(100),
        tags,
        favorite: z.boolean(),
        usageCount: z.number().int().nonnegative(),
        lastUsedAt: ms.nullable(),
        createdAt: ms,
        updatedAt: ms,
      }),
    ),
    promptHistory: z.array(
      z.object({
        id: idS,
        body: text(200_000),
        templateId: nullableId,
        variables: z.record(z.string(), z.string()).nullable(),
        action: z.enum(['staged', 'copied', 'dispatched', 'deep-linked']),
        targets: z
          .array(
            z.object({
              tabId: idS,
              providerId: idS,
              profileId: idS,
              url: text(4096),
              result: z.enum(['pasted', 'inserted', 'failed', 'skipped']),
            }),
          )
          .max(8),
        createdAt: ms,
      }),
    ),
    drafts: z.array(z.object({ id: idS, body: text(200_000), templateId: nullableId, variables: z.record(z.string(), z.string()), updatedAt: ms })),
    clips: z.array(
      z.object({
        id: idS,
        bodyText: text(1_000_000),
        bodyMd: text(1_000_000).nullable(),
        sourceProviderId: nullableId,
        sourceProfileId: nullableId,
        sourceUrl: text(4096).nullable(),
        sourceTitle: text(300).nullable(),
        chatKey: text(4096).nullable(),
        captureMethod: z.enum(['context-menu', 'shortcut', 'clipboard', 'manual', 'extension']),
        tags,
        note: text(100_000).nullable(),
        favorite: z.boolean(),
        createdAt: ms,
        updatedAt: ms,
      }),
    ),
  }),
});

/** Parses and validates an export file. Unknown fields are dropped; anything malformed rejects the whole file. */
export function parseImport(raw: string): ImportData {
  let json: unknown;
  try {
    json = JSON.parse(raw);
  } catch {
    throw new AccError('INVALID_IMPORT', "That file isn't valid JSON.");
  }
  const parsed = importSchema.safeParse(json);
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    const where = issue ? issue.path.join('.') : '';
    throw new AccError('INVALID_IMPORT', `That file isn't an AI Command Center export${where ? ` (problem at ${where})` : ''}.`);
  }
  return parsed.data.data as unknown as ImportData;
}

/* ── Markdown ───────────────────────────────────────────────────────── */

const RESERVED = /^(con|prn|aux|nul|com\d|lpt\d)$/i;

function slugify(title: string): string {
  const s = title
    .normalize('NFKD')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
    .replace(/-+$/, '');
  const out = s || 'untitled';
  return RESERVED.test(out) ? `${out}-note` : out;
}

function frontMatter(fields: Record<string, unknown>): string {
  // JSON scalars and arrays are valid YAML flow values, so every value is quoted safely.
  const lines = Object.entries(fields)
    .filter(([, v]) => v !== undefined)
    .map(([k, v]) => `${k}: ${JSON.stringify(v)}`);
  return `---\n${lines.join('\n')}\n---\n\n`;
}

const iso = (t: number) => new Date(t).toISOString();

class UniqueNames {
  private readonly used = new Map<string, Set<string>>();
  take(dir: string, slug: string, id: string): string {
    const set = this.used.get(dir) ?? new Set<string>();
    this.used.set(dir, set);
    const name = set.has(slug) ? `${slug}-${id.slice(-6).toLowerCase()}` : slug;
    set.add(name);
    return `${name}.md`;
  }
}

export async function writeMarkdownExport(repo: Repo, parentDir: string): Promise<{ root: string; files: number }> {
  const data = repo.exportData();
  const root = path.join(parentDir, `ai-command-center-export-${fileStamp()}`);
  const names = new UniqueNames();
  const spaces = new Map<string, Space>(data.spaces.map((s) => [s.id, s]));
  const providerName = (id: string | null) => (id ? (data.providers.find((p) => p.id === id)?.name ?? null) : null);
  let files = 0;

  const write = async (dir: string, slug: string, id: string, body: string) => {
    const full = path.join(root, dir);
    await fs.promises.mkdir(full, { recursive: true });
    await fs.promises.writeFile(path.join(full, names.take(dir, slug, id)), body, 'utf8');
    files++;
  };

  const noteDir = (n: Note) => {
    if (n.scope === 'space') return path.join('notes', slugify(spaces.get(n.spaceId ?? '')?.name ?? 'space'));
    if (n.scope === 'chat') return path.join('notes', 'chats');
    if (n.scope === 'provider') return path.join('notes', 'providers');
    return path.join('notes', 'global');
  };
  for (const n of data.notes) {
    const fm = frontMatter({
      id: n.id,
      title: n.title,
      scope: n.scope,
      space: n.spaceId ? (spaces.get(n.spaceId)?.name ?? null) : undefined,
      provider: providerName(n.providerId) ?? undefined,
      chat_url: n.chatKey ?? undefined,
      tags: n.tags,
      archived: n.archived || undefined,
      created: iso(n.createdAt),
      updated: iso(n.updatedAt),
    });
    await write(noteDir(n), slugify(n.title), n.id, `${fm}${n.bodyMd}\n`);
  }

  for (const c of data.clips as Clip[]) {
    const d = new Date(c.createdAt);
    const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    const fm = frontMatter({
      id: c.id,
      source_title: c.sourceTitle ?? undefined,
      source_url: c.sourceUrl ?? undefined,
      provider: providerName(c.sourceProviderId) ?? undefined,
      tags: c.tags,
      favorite: c.favorite || undefined,
      captured: iso(c.createdAt),
      method: c.captureMethod,
    });
    const body = c.bodyMd ?? c.bodyText;
    const note = c.note ? `\n\n## Note\n\n${c.note}` : '';
    const title = c.sourceTitle ? `${c.sourceTitle} ${c.bodyText.slice(0, 40)}` : c.bodyText.slice(0, 60);
    await write(path.join('clips', month), slugify(title), c.id, `${fm}${body}${note}\n`);
  }

  for (const p of data.promptTemplates as PromptTemplate[]) {
    const fm = frontMatter({
      id: p.id,
      title: p.title,
      tags: p.tags,
      variables: p.variables.map((v) => ({ name: v.name, default: v.defaultValue })),
      favorite: p.favorite || undefined,
      created: iso(p.createdAt),
      updated: iso(p.updatedAt),
    });
    await write('prompts', slugify(p.title), p.id, `${fm}${p.body}\n`);
  }

  await fs.promises.mkdir(root, { recursive: true });
  await fs.promises.writeFile(
    path.join(root, 'README.md'),
    `# AI Command Center export\n\nExported ${new Date().toString()}.\n\n- \`notes/\`: your notes, one folder per space, plus \`chats/\` (notes attached to a chat) and \`global/\`.\n- \`clips/\`: text you saved from AI pages, by month.\n- \`prompts/\`: your prompt templates; \`{{name}}\` marks a variable.\n\nEach file starts with YAML front matter (id, dates, tags, source). Sign-ins and cookies are never exported.\n`,
    'utf8',
  );
  return { root, files: files + 1 };
}

/* ── Backup & restore ───────────────────────────────────────────────── */

const BACKUP_RE = /^acc-(\d{8})-(\d{6})\.sqlite$/;

/** Online copy of the live database (consistent even while the app writes), then prunes old copies. */
export async function backupTo(sqlite: Database.Database, dir: string, keepDaily: number): Promise<string> {
  await fs.promises.mkdir(dir, { recursive: true });
  const file = path.join(dir, `acc-${fileStamp()}.sqlite`);
  const part = `${file}.part`;
  await sqlite.backup(part);
  await fs.promises.rename(part, file);
  pruneBackups(dir, keepDaily);
  return file;
}

/** Keeps the newest backup of each day for the last `keepDaily` days that have one. Touches only our own files. */
export function pruneBackups(dir: string, keepDaily: number): string[] {
  const files = fs
    .readdirSync(dir)
    .map((name) => ({ name, m: BACKUP_RE.exec(name) }))
    .filter((f): f is { name: string; m: RegExpExecArray } => !!f.m)
    .sort((a, b) => (a.name < b.name ? 1 : -1)); // newest first
  const keptDays = new Set<string>();
  const removed: string[] = [];
  for (const f of files) {
    const day = f.m[1] ?? '';
    if (!keptDays.has(day) && keptDays.size < keepDaily) {
      keptDays.add(day); // newest copy of this day
      continue;
    }
    // An older copy from a day we keep, or a day past the limit.
    fs.rmSync(path.join(dir, f.name), { force: true });
    removed.push(f.name);
  }
  return removed;
}

/** Checks that a file is a database this app can open, and counts what's in it. */
export function inspectBackupFile(file: string): Omit<BackupInfo, 'token'> {
  let db: Database.Database | null = null;
  try {
    const stat = fs.statSync(file);
    db = new Database(file, { readonly: true, fileMustExist: true });
    const version = db.pragma('user_version', { simple: true }) as number;
    if (version < 1) throw new Error('not ours');
    if (version > MIGRATIONS.length) {
      throw new AccError('BACKUP_TOO_NEW', 'That backup comes from a newer version of AI Command Center. Update the app first.');
    }
    const check = db.pragma('quick_check', { simple: true });
    if (check !== 'ok') throw new AccError('BACKUP_DAMAGED', 'That backup file is damaged.');
    const count = (sql: string) => (db?.prepare(sql).get() as { n: number }).n;
    return {
      fileName: path.basename(file),
      modifiedAt: stat.mtimeMs,
      bytes: stat.size,
      counts: {
        tabs: count('SELECT count(*) AS n FROM tabs WHERE closed_at IS NULL'),
        notes: count('SELECT count(*) AS n FROM notes'),
        clips: count('SELECT count(*) AS n FROM clips'),
        templates: count('SELECT count(*) AS n FROM prompt_templates'),
      },
    };
  } catch (err) {
    if (err instanceof AccError) throw err;
    throw new AccError('INVALID_BACKUP', "That file isn't a backup of AI Command Center.");
  } finally {
    db?.close();
  }
}

/** Replaces the database file. The caller must have closed the live connection. */
export function replaceDatabase(dbFile: string, backupFile: string): void {
  for (const suffix of ['-wal', '-shm']) fs.rmSync(`${dbFile}${suffix}`, { force: true });
  fs.copyFileSync(backupFile, `${dbFile}.restore`);
  fs.renameSync(`${dbFile}.restore`, dbFile);
}

export function fileBytes(...files: string[]): number {
  let total = 0;
  for (const f of files) {
    try {
      total += fs.statSync(f).size;
    } catch {
      // missing
    }
  }
  return total;
}

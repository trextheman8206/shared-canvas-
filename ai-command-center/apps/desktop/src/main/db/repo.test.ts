import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { EXPORT_FORMAT, SEARCH_MARK_OPEN } from '@acc/contracts';
import { parseImport, pruneBackups } from '../data';
import { openDatabase } from './client';
import { Repo } from './repo';

function fresh(): Repo {
  const repo = new Repo(openDatabase(':memory:').db);
  repo.seed();
  return repo;
}

function setup() {
  const repo = fresh();
  const space = repo.listSpaces()[0]!;
  const profile = repo.listProfiles()[0]!;
  const provider = repo.saveProvider({ name: 'Local', homeUrl: 'http://127.0.0.1:3000/', color: '#112233' });
  const open = (url: string) => repo.openTab({ providerId: provider.id, profileId: profile.id, spaceId: space.id, url });
  return { repo, space, profile, provider, open };
}

const order = (repo: Repo, spaceId: string, folderId: string | null) =>
  repo
    .listOpenTabs()
    .filter((t) => t.spaceId === spaceId && t.folderId === folderId)
    .map((t) => t.url.split('/').pop());

describe('folders', () => {
  it('moves tabs in and out and dissolves cleanly', () => {
    const { repo, space, open } = setup();
    const [a, b, c] = [open('http://127.0.0.1:3000/a'), open('http://127.0.0.1:3000/b'), open('http://127.0.0.1:3000/c')];
    const folder = repo.createFolder(space.id, '  Research  ');
    expect(folder.name).toBe('Research');
    repo.moveTab(c!.id, space.id, folder.id, null);
    repo.moveTab(a!.id, space.id, folder.id, c!.id);
    expect(order(repo, space.id, folder.id)).toEqual(['a', 'c']);
    expect(order(repo, space.id, null)).toEqual(['b']);
    const moved = repo.deleteFolder(folder.id);
    expect(moved.map((t) => t.folderId)).toEqual([null, null]);
    expect(order(repo, space.id, null)).toEqual(['b', 'a', 'c']);
    const keys = repo.listOpenTabs().map((t) => t.sortKey);
    expect(new Set(keys).size).toBe(keys.length);
    // Moving before a sibling still works after the folder's keys were merged in.
    repo.moveTab(c!.id, space.id, null, b!.id);
    expect(order(repo, space.id, null)).toEqual(['c', 'b', 'a']);
  });

  it('refuses a folder from another space', () => {
    const { repo, space, open } = setup();
    const other = repo.createSpace({ name: 'Other', icon: 'O', color: '#445566', defaultProfileId: null });
    const folder = repo.createFolder(other.id, 'X');
    const tab = open('http://127.0.0.1:3000/x');
    expect(() => repo.moveTab(tab.id, space.id, folder.id, null)).toThrow(/another space/);
  });
});

describe('favorites', () => {
  it('dedupes and disappears with what it points at', () => {
    const { repo, profile, provider } = setup();
    const f1 = repo.addFavorite('session', provider.id, profile.id);
    const f2 = repo.addFavorite('session', provider.id, profile.id);
    expect(f2.id).toBe(f1.id);
    expect(() => repo.addFavorite('session', provider.id, null)).toThrow(/profile/);
    repo.deleteProvider(provider.id, true);
    expect(repo.listFavorites()).toEqual([]);
  });
});

describe('clips and search', () => {
  it('stores the chat key and finds clips by their note', () => {
    const { repo, provider, profile } = setup();
    const clip = repo.saveClip({
      bodyText: 'Paris is the capital of France.  \n',
      bodyMd: '**Paris** is the capital of France.',
      sourceProviderId: provider.id,
      sourceProfileId: profile.id,
      sourceUrl: 'http://127.0.0.1:3000/chat/42?x=1',
      sourceTitle: 'Geography chat',
      captureMethod: 'shortcut',
      tags: ['#geo', 'Geo', ' facts '],
    });
    expect(clip.bodyText).toBe('Paris is the capital of France.');
    expect(clip.chatKey).toBe('http://127.0.0.1:3000/chat/42');
    expect(clip.tags).toEqual(['geo', 'facts']);
    repo.updateClip(clip.id, { note: 'check the population figure' });
    const hits = repo.search('populat');
    expect(hits.map((h) => [h.kind, h.refId])).toEqual([['clip', clip.id]]);
    expect(hits[0]!.snippet).toContain(SEARCH_MARK_OPEN);
    expect(repo.search('"*')).toEqual([]);
    expect(() => repo.saveClip({ bodyText: '   ', captureMethod: 'manual' })).toThrow(/empty/);
  });

  it('returns history bodies so they can go back into the composer', () => {
    const repo = fresh();
    repo.addHistory({ body: 'Summarize the meeting notes', templateId: null, variables: null, action: 'staged', targets: [] });
    const [hit] = repo.search('meeting');
    expect(hit?.kind).toBe('history');
    expect(hit?.body).toBe('Summarize the meeting notes');
  });
});

describe('export and import', () => {
  it('round-trips into another install, mapping built-in providers by slug', () => {
    const { repo, space, profile, provider, open } = setup();
    const claude = repo.listProviders().find((p) => p.slug === 'claude')!;
    const tab = repo.openTab({ providerId: claude.id, profileId: profile.id, spaceId: space.id });
    open('http://127.0.0.1:3000/local');
    repo.saveNote({ title: 'Plan', bodyMd: 'steps', scope: 'chat', providerId: claude.id, chatKey: tab.url });
    repo.addFavorite('session', claude.id, profile.id);
    const data = parseImport(JSON.stringify({ format: EXPORT_FORMAT, version: 1, exportedAt: Date.now(), data: repo.exportData() }));

    const other = fresh();
    const res = other.importData(data);
    expect(res.added).toBeGreaterThan(5);
    const otherClaude = other.listProviders().find((p) => p.slug === 'claude')!;
    expect(otherClaude.id).not.toBe(claude.id);
    const imported = other.listOpenTabs();
    expect(imported).toHaveLength(2);
    expect(imported.find((t) => t.id === tab.id)?.providerId).toBe(otherClaude.id);
    expect(other.listProviders().some((p) => p.id === provider.id && p.kind === 'custom')).toBe(true);
    expect(other.listNotes()[0]?.providerId).toBe(otherClaude.id);
    expect(other.listFavorites()[0]?.refId).toBe(otherClaude.id);
    expect(other.listProfiles().filter((p) => p.isDefault)).toHaveLength(1);

    // Importing the same file again changes nothing.
    const again = other.importData(data);
    expect(again.added + again.updated).toBe(0);
  });

  it('rejects files that are not exports', () => {
    expect(() => parseImport('{')).toThrow(/valid JSON/);
    expect(() => parseImport(JSON.stringify({ format: 'other' }))).toThrow(/isn't an AI Command Center export/);
  });
});

describe('backup rotation', () => {
  it('keeps the newest copy per day for the last N days and nothing else', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-backups-'));
    const names = [
      'acc-20261201-090000.sqlite',
      'acc-20261202-090000.sqlite',
      'acc-20261203-080000.sqlite',
      'acc-20261203-200000.sqlite',
      'acc-20261204-100000.sqlite',
      'notes.txt',
    ];
    for (const n of names) fs.writeFileSync(path.join(dir, n), 'x');
    const removed = pruneBackups(dir, 2);
    expect(removed.sort()).toEqual(['acc-20261201-090000.sqlite', 'acc-20261202-090000.sqlite', 'acc-20261203-080000.sqlite']);
    expect(fs.readdirSync(dir).sort()).toEqual(['acc-20261203-200000.sqlite', 'acc-20261204-100000.sqlite', 'notes.txt']);
    fs.rmSync(dir, { recursive: true, force: true });
  });
});

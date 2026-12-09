import { call } from './accounts';

// The Code Hub's projects, kept by the launcher in your cloud pool ("AI Command Center/Code/<project>").

export interface Commit {
  hash: string;
  date: string;
  author: string;
  subject: string;
}
export interface ProjectMeta {
  name?: string;
  source?: string | null;
  updatedAt?: string;
  files?: number;
  bytes?: number;
  git?: { branch: string; commits: Commit[] };
}
export interface CodeProject {
  name: string;
  account: string;
  label: string;
  meta?: ProjectMeta;
}
export interface CodeFile {
  path: string;
  size: number;
}

export async function listProjects(): Promise<{ projects: CodeProject[]; error: string | null }> {
  const r = await call({ type: 'code-projects' });
  return r.ok ? { projects: (r['projects'] as CodeProject[]) ?? [], error: null } : { projects: [], error: r.error };
}

/** Opens Windows' folder picker (on top of the browser); null if you cancel. */
export async function pickFolder(): Promise<string | null> {
  const r = await call({ type: 'code-pick-folder' });
  return r.ok ? ((r['folder'] as string | null) ?? null) : null;
}

/** Copies a project folder from this PC into the pool (skips node_modules, .git, build output…). */
export async function addProjectFolder(folder: string, name?: string): Promise<string> {
  const r = await call({ type: 'code-add-folder', folder, ...(name ? { name } : {}) });
  return r.ok ? `Added ${String(r['name'])} (${String(r['files'])} files) to ${String(r['account'])}.` : r.error;
}

/** Saves text files as a project (code from chats). */
export async function saveCodeProject(project: string, files: Array<{ path: string; text: string }>): Promise<string> {
  const r = await call({ type: 'code-save-files', project, files });
  return r.ok ? `Saved ${String(r['files'])} code files as "${project}" in the Code Hub (${String(r['account'])}).` : r.error;
}

export async function projectTree(p: CodeProject): Promise<{ files: CodeFile[]; meta: ProjectMeta | null } | { error: string }> {
  const r = await call({ type: 'code-tree', account: p.account, project: p.name });
  return r.ok ? { files: (r['files'] as CodeFile[]) ?? [], meta: (r['meta'] as ProjectMeta | null) ?? null } : { error: r.error };
}

export async function readCodeFile(p: CodeProject, path: string): Promise<{ text?: string; binary?: boolean; truncated?: boolean } | { error: string }> {
  const r = await call({ type: 'code-read', account: p.account, project: p.name, path });
  if (!r.ok) return { error: r.error };
  const out: { text?: string; binary?: boolean; truncated?: boolean } = { truncated: !!r['truncated'] };
  if (typeof r['text'] === 'string') out.text = r['text'];
  if (r['binary']) out.binary = true;
  return out;
}

export function openCodeHub(): void {
  void chrome.tabs.create({ url: chrome.runtime.getURL('hub.html') });
}

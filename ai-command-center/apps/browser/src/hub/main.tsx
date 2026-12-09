import hljs from 'highlight.js/lib/common';
import { ChevronRight, Cloud, Code2, File as FileIcon, Folder, FolderPlus, GitCommit, RefreshCw } from 'lucide-react';
import { StrictMode, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { size } from '../shared/cloud';
import { addProjectFolder, listProjects, pickFolder, projectTree, readCodeFile, type CodeFile, type CodeProject, type ProjectMeta } from '../shared/code';
import { Toast } from '../ui/common';
import { useToast } from '../ui/hooks';

// Code Hub: like a small GitHub for everything kept in your cloud pool's "AI Command Center/Code".

const LANG: Record<string, string> = {
  ts: 'typescript', tsx: 'typescript', js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript', py: 'python', cs: 'csharp', ps1: 'powershell',
  sh: 'bash', json: 'json', md: 'markdown', html: 'xml', xml: 'xml', css: 'css', rs: 'rust', go: 'go', java: 'java', kt: 'kotlin', cpp: 'cpp', c: 'c', h: 'c',
  sql: 'sql', yml: 'yaml', yaml: 'yaml', rb: 'ruby', php: 'php', swift: 'swift', lua: 'lua', toml: 'ini', ini: 'ini',
};

/** highlight.js's HTML (code already escaped) as lines; a colour that runs over several lines (a long comment) carries on. */
function splitLines(html: string): string[] {
  const lines: string[] = [];
  const open: string[] = [];
  let cur = '';
  for (const m of html.matchAll(/(<span[^>]*>)|(<\/span>)|(\n)|([^<\n]+|<)/g)) {
    if (m[1]) {
      open.push(m[1]);
      cur += m[1];
    } else if (m[2]) {
      open.pop();
      cur += m[2];
    } else if (m[3]) {
      lines.push(cur + '</span>'.repeat(open.length));
      cur = open.join('');
    } else cur += m[4];
  }
  lines.push(cur);
  return lines;
}

function CodeView({ path, text }: { path: string; text: string }) {
  const html = useMemo(() => {
    const ext = (/\.([a-z0-9]+)$/i.exec(path)?.[1] ?? '').toLowerCase();
    const lang = LANG[ext];
    try {
      return (lang ? hljs.highlight(text, { language: lang, ignoreIllegals: true }) : hljs.highlightAuto(text.slice(0, 200_000))).value;
    } catch {
      return text.replace(/[<&>]/g, (c) => ({ '<': '&lt;', '&': '&amp;', '>': '&gt;' })[c]!);
    }
  }, [path, text]);
  const lines = useMemo(() => splitLines(html), [html]);
  return (
    <div className="code-view" data-testid="code-view">
      <table>
        <tbody>
          {lines.map((l, i) => (
            <tr key={i}>
              <td className="n">{i + 1}</td>
              <td className="c" dangerouslySetInnerHTML={{ __html: l || ' ' }} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Project({ project, toast }: { project: CodeProject; toast: (m: string) => void }) {
  const [files, setFiles] = useState<CodeFile[] | null>(null);
  const [meta, setMeta] = useState<ProjectMeta | null>(project.meta ?? null);
  const [dir, setDir] = useState('');
  const [open, setOpen] = useState<{ path: string; text?: string; note?: string } | null>(null);
  const [view, setView] = useState<'code' | 'commits'>('code');
  const [readme, setReadme] = useState<string | null>(null);
  const [filter, setFilter] = useState('');

  useEffect(() => {
    setFiles(null);
    setDir('');
    setOpen(null);
    setReadme(null);
    void projectTree(project).then((r) => {
      if ('error' in r) return toast(r.error);
      setFiles(r.files);
      if (r.meta) setMeta(r.meta);
    });
  }, [project.account, project.name]);

  // What's in the current folder: sub-folders first, then files.
  const listing = useMemo(() => {
    if (!files) return { dirs: [] as string[], files: [] as CodeFile[] };
    if (filter.trim()) {
      const q = filter.trim().toLowerCase();
      return { dirs: [], files: files.filter((f) => f.path.toLowerCase().includes(q)).slice(0, 300) };
    }
    const prefix = dir ? `${dir}/` : '';
    const dirs = new Set<string>();
    const here: CodeFile[] = [];
    for (const f of files) {
      if (!f.path.startsWith(prefix)) continue;
      const rest = f.path.slice(prefix.length);
      const slash = rest.indexOf('/');
      if (slash >= 0) dirs.add(rest.slice(0, slash));
      else here.push(f);
    }
    return { dirs: [...dirs].sort((a, b) => a.localeCompare(b)), files: here };
  }, [files, dir, filter]);

  // The folder's README, like GitHub shows it.
  useEffect(() => {
    setReadme(null);
    const r = listing.files.find((f) => /^readme\.md$/i.test(f.path.split('/').pop() ?? ''));
    if (r && !filter) void readCodeFile(project, r.path).then((x) => 'text' in x && x.text !== undefined && setReadme(x.text));
  }, [listing, project.account, project.name]);

  const openFile = (path: string) => {
    setOpen({ path, note: 'Loading…' });
    void readCodeFile(project, path).then((r) => {
      if ('error' in r) setOpen({ path, note: r.error });
      else if (r.binary) setOpen({ path, note: 'This is a binary file (not text).' });
      else setOpen({ path, text: r.text ?? '', ...(r.truncated ? { note: 'Only the start of this big file is shown.' } : {}) });
    });
  };

  const crumbs = (open?.path ?? dir).split('/').filter(Boolean);
  return (
    <>
      <div className="row">
        <Code2 size={18} className="accent" />
        <h2 className="grow">{project.name}</h2>
        <small className="muted">
          <Cloud size={12} /> {project.label}
          {meta?.files ? ` · ${meta.files} files · ${size(meta.bytes ?? 0)}` : ''}
          {meta?.updatedAt ? ` · updated ${new Date(meta.updatedAt).toLocaleString()}` : ''}
        </small>
      </div>
      {meta?.source ? <small className="muted">From {meta.source}{meta.git ? ` · branch ${meta.git.branch}` : ''}</small> : null}
      <div className="tabs-row">
        <button type="button" className={view === 'code' ? 'primary' : ''} onClick={() => setView('code')} data-testid="hub-code">
          <Code2 size={14} /> Code
        </button>
        <button type="button" className={view === 'commits' ? 'primary' : ''} onClick={() => setView('commits')} data-testid="hub-commits">
          <GitCommit size={14} /> Commits {meta?.git ? `(${meta.git.commits.length})` : ''}
        </button>
        <input className="grow" placeholder="Find a file…" value={filter} onChange={(e) => setFilter(e.target.value)} data-testid="hub-filter" />
      </div>
      {view === 'commits' ? (
        <div className="stack commits" data-testid="hub-commit-list">
          {meta?.git?.commits.length ? (
            meta.git.commits.map((c) => (
              <div key={c.hash} className="row list-row">
                <code className="muted">{c.hash}</code>
                <span className="grow">{c.subject}</span>
                <small className="muted">
                  {c.author} · {c.date}
                </small>
              </div>
            ))
          ) : (
            <small className="muted">No commit history: this project wasn't a git repository (or git isn't installed).</small>
          )}
        </div>
      ) : (
        <>
          <div className="crumbs">
            <button type="button" className="ghost" onClick={() => (setDir(''), setOpen(null))}>
              {project.name}
            </button>
            {crumbs.map((c, i) => (
              <span key={i} className="row" style={{ gap: 4 }}>
                <ChevronRight size={13} className="muted" />
                <button type="button" className="ghost" disabled={!!open && i === crumbs.length - 1} onClick={() => (setDir(crumbs.slice(0, i + 1).join('/')), setOpen(null))}>
                  {c}
                </button>
              </span>
            ))}
          </div>
          {open ? (
            <>
              {open.note ? <small className="muted">{open.note}</small> : null}
              {open.text !== undefined ? <CodeView path={open.path} text={open.text} /> : null}
            </>
          ) : !files ? (
            <small className="muted">Loading files…</small>
          ) : (
            <>
              <div className="files" data-testid="hub-files">
                {listing.dirs.map((d) => (
                  <button key={d} type="button" onClick={() => setDir(dir ? `${dir}/${d}` : d)}>
                    <Folder size={14} className="accent" /> {d}
                  </button>
                ))}
                {listing.files.map((f) => (
                  <button key={f.path} type="button" onClick={() => openFile(f.path)} data-testid="hub-file">
                    <FileIcon size={14} className="muted" /> <span className="grow">{filter ? f.path : f.path.split('/').pop()}</span>
                    <small className="muted">{size(f.size)}</small>
                  </button>
                ))}
                {!listing.dirs.length && !listing.files.length ? <small className="muted" style={{ padding: 10 }}>Nothing here.</small> : null}
              </div>
              {readme ? (
                <div className="readme" data-testid="hub-readme">
                  <Markdown remarkPlugins={[remarkGfm]}>{readme}</Markdown>
                </div>
              ) : null}
            </>
          )}
        </>
      )}
    </>
  );
}

function Hub() {
  const [projects, setProjects] = useState<CodeProject[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [current, setCurrent] = useState<CodeProject | null>(null);
  const [folder, setFolder] = useState('');
  const [busy, setBusy] = useState(false);
  const [toastMsg, toast] = useToast();

  const refresh = () =>
    void listProjects().then((r) => {
      setError(r.error);
      setProjects(r.projects);
      setCurrent((cur) => (cur ? (r.projects.find((p) => p.name === cur.name && p.account === cur.account) ?? null) : (r.projects[0] ?? null)));
    });
  useEffect(refresh, []);

  const add = async (path: string) => {
    if (!path.trim()) return;
    setBusy(true);
    toast('Copying the project into your clouds…');
    const msg = await addProjectFolder(path.trim());
    setBusy(false);
    toast(msg);
    setFolder('');
    refresh();
  };

  return (
    <div className="hub">
      <aside className="hub-side">
        <h1>
          <Code2 size={20} className="accent" /> Code Hub
        </h1>
        <small className="muted">Your code, kept in your clouds.</small>
        <div className="stack">
          <div className="row">
            <input className="grow" placeholder="Project folder on this PC" value={folder} onChange={(e) => setFolder(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void add(folder)} data-testid="hub-folder" />
          </div>
          <div className="row">
            <button type="button" disabled={busy} onClick={() => void pickFolder().then((f) => f && void add(f))}>
              <FolderPlus size={14} /> Pick a folder…
            </button>
            <button type="button" className="primary" disabled={busy || !folder.trim()} onClick={() => void add(folder)} data-testid="hub-add">
              Add
            </button>
            <button type="button" className="ghost" title="Check again" onClick={refresh}>
              <RefreshCw size={14} />
            </button>
          </div>
          <small className="muted">Copies the folder's code (not node_modules, .git or build output) to your biggest cloud with room. Add it again to update it.</small>
        </div>
        {error ? <small className="danger">{error}</small> : null}
        {!projects ? <small className="muted">Loading your projects…</small> : null}
        {projects?.map((p) => (
          <button key={`${p.account}/${p.name}`} type="button" className={`project${current?.name === p.name && current.account === p.account ? ' on' : ''}`} onClick={() => setCurrent(p)} data-testid="hub-project">
            <strong className="clamp-1">{p.name}</strong>
            <small className="muted clamp-1">
              {p.label}
              {p.meta?.files ? ` · ${p.meta.files} files` : ''}
            </small>
          </button>
        ))}
        {projects && !projects.length && !error ? <small className="muted">No projects yet: add a folder above, or use "Code to Code Hub" on a dataset.</small> : null}
      </aside>
      <main className="hub-main">{current ? <Project key={`${current.account}/${current.name}`} project={current} toast={toast} /> : <p className="muted">Pick a project.</p>}</main>
      <Toast message={toastMsg} />
    </div>
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Hub />
  </StrictMode>,
);

import { BookText, Code2, Database, Download, FileText, Home as HomeIcon, Keyboard, MessageSquare, Pin, PinOff, Scissors, Search as SearchIcon, Settings as SettingsIcon, Upload } from 'lucide-react';
import { StrictMode, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { chatKey, type PromptTemplate } from '@acc/contracts';
import { openAi, openUrl, pinPage, type PanelTab } from '../shared/actions';
import { update, type Settings } from '../shared/db';
import { aiForUrl, allAis, isWebUrl } from '../shared/providers';
import { searchAll, type Hit } from '../shared/search';
import { exportAll, importAll } from '../shared/transfer';
import { AiBadge, Empty, Marked, Toast } from '../ui/common';
import { useCurrentPage, useStore, useToast } from '../ui/hooks';
import { Composer, Prompts } from './composer';
import { AccountsPanel, ChatTools } from './extras';
import { PanelHeader, PanelSidePicker, useSiteStates } from './header';
import { allowSite, siteFor, switchSiteAccount } from '../shared/site-accounts';
import { AiControlPanel } from './ai-control';
import { CloudPanel, CloudSearch, CloudTiles } from './cloud';
import { DatasetsTab } from './datasets';
import { OtherBrowsers } from './browsers';
import { openCodeHub } from '../shared/code';
import { AddAiForm, AddAiTile } from '../ui/add-ai';
import { Clips, Notes } from './library';
import { QuietpostSettings, QuietpostSignin } from './quietpost';

const TABS: Array<{ id: PanelTab; label: string; icon: typeof HomeIcon }> = [
  { id: 'home', label: 'AIs', icon: HomeIcon },
  { id: 'composer', label: 'Composer', icon: MessageSquare },
  { id: 'notes', label: 'Notes', icon: FileText },
  { id: 'clips', label: 'Clips', icon: Scissors },
  { id: 'prompts', label: 'Prompts', icon: BookText },
  { id: 'search', label: 'Search', icon: SearchIcon },
  { id: 'datasets', label: 'Datasets', icon: Database },
  { id: 'settings', label: 'Settings', icon: SettingsIcon },
];

/* ── Home: the AIs and the page you're on ───────────────────────── */

function Home({ toast, go }: { toast: (m: string) => void; go: (t: PanelTab) => void }) {
  const custom = useStore('customProviders');
  const pinned = useStore('pinned');
  const notes = useStore('notes');
  const page = useCurrentPage();
  const ais = useMemo(() => allAis(custom), [custom]);
  const ai = page?.url ? aiForUrl(page.url, ais) : null;
  const key = page?.url && isWebUrl(page.url) ? chatKey(page.url) : null;
  const isPinned = !!key && pinned.some((p) => p.chatKey === key);
  const chatNotes = key ? notes.filter((n) => n.chatKey === key).length : 0;
  const [adding, setAdding] = useState(false);
  const siteStates = useSiteStates();

  return (
    <section className="stack" data-testid="home">
      {page ? (
        <div className="card stack" data-testid="current-page">
          <div className="row">
            <AiBadge ai={ai} />
            <div className="grow">
              <div className="clamp-1">
                <strong>{page.title || page.url}</strong>
              </div>
              <small className="muted">{ai ? ai.name : new URL(page.url!).host}</small>
            </div>
          </div>
          <div className="row">
            <button
              type="button"
              data-testid="pin-chat"
              onClick={() =>
                void (isPinned
                  ? update('pinned', (list) => list.filter((p) => p.chatKey !== key)).then(() => toast('Unpinned.'))
                  : pinPage(page, ai?.id ?? null).then(() => toast('Pinned this chat.')))
              }
            >
              {isPinned ? <PinOff size={14} /> : <Pin size={14} />} {isPinned ? 'Unpin' : 'Pin chat'}
            </button>
            <button type="button" data-testid="save-selection" onClick={() => void chrome.runtime.sendMessage({ type: 'save-selection-in', tabId: page.id }).then((r: { clipId: string | null }) => toast(r?.clipId ? 'Saved to Clips.' : 'Select some text on the page first.'))}>
              <Scissors size={14} /> Save selection
            </button>
            <button type="button" className="ghost" onClick={() => go('notes')}>
              <FileText size={14} /> Notes ({chatNotes})
            </button>
          </div>
          <ChatTools page={page} ai={ai} ais={ais} toast={toast} />
        </div>
      ) : null}
      {page ? <QuietpostSignin page={page} onAiSite={!!ai} toast={toast} /> : null}

      <h3>Open an AI</h3>
      <div className="ai-grid">
        {ais.flatMap((a) => {
          // More than one account on this AI's site: a tile per account, each opening with its own sign-in.
          const site = siteFor(a.homeUrl);
          const state = site ? siteStates[site.key] : undefined;
          const slots = state && state.slots.length > 1 ? state.slots : [null];
          return slots.map((slot) => (
            <button
              key={`${a.id}/${slot?.id ?? ''}`}
              type="button"
              className={`ai-tile${slot && slot.id === state?.active ? ' on' : ''}`}
              data-testid={slot ? 'ai-account-tile' : `ai-tile-${a.slug}`}
              title={`${a.homeUrl}${slot ? `\nSigned in as ${slot.name}` : ''}\nSwitches to it if it's already open. Ctrl+click: open another one.`}
              onClick={(e) => {
                const newTab = e.ctrlKey || e.shiftKey;
                void (async () => {
                  if (slot && site && state?.active !== slot.id) {
                    if (!(await allowSite(site))) return toast(`Switching accounts needs your OK for ${a.name}.`);
                    const err = await switchSiteAccount(site, slot.id);
                    if (err) return toast(err);
                  }
                  await openAi(a, { newTab });
                })();
              }}
            >
              <AiBadge ai={a} size={26} />
              <span className="clamp-1">
                {a.name}
                {slot ? <small className="muted"> · {slot.name}</small> : null}
              </span>
            </button>
          ));
        })}
        <AddAiTile open={adding} onClick={() => setAdding((v) => !v)} />
      </div>
      {adding ? <AddAiForm ais={ais} onClose={() => setAdding(false)} toast={toast} /> : null}

      <h3>Your clouds</h3>
      <CloudTiles toast={toast} />
      <button type="button" onClick={openCodeHub} data-testid="open-hub">
        <Code2 size={14} /> Open the Code Hub (your code in your clouds)
      </button>

      <h3>Your other browsers</h3>
      <OtherBrowsers toast={toast} />

      <h3>Pinned chats</h3>
      {pinned.map((p) => {
        const pAi = p.providerId ? (ais.find((a) => a.id === p.providerId) ?? null) : aiForUrl(p.url, ais);
        return (
          <div key={p.id} className="row list-row" data-testid="pinned-item">
            <AiBadge ai={pAi} size={18} />
            <button type="button" className="link grow clamp-1" title={p.url} onClick={() => void openUrl(p.url)}>
              {p.title}
            </button>
            <button type="button" className="ghost" title="Unpin" onClick={() => void update('pinned', (list) => list.filter((x) => x.id !== p.id))}>
              <PinOff size={13} />
            </button>
          </div>
        );
      })}
      {!pinned.length ? <Empty>Pin a chat to come back to it in one click.</Empty> : null}

      {custom.length ? <h3>AIs you added</h3> : null}
      {custom.map((c) => (
        <div key={c.id} className="row list-row">
          <AiBadge ai={c} size={18} />
          <span className="grow clamp-1">{c.name}</span>
          <small className="muted clamp-1">{c.homeUrl}</small>
          <button type="button" className="ghost danger" onClick={() => void update('customProviders', (list) => list.filter((x) => x.id !== c.id))}>
            Remove
          </button>
        </div>
      ))}
    </section>
  );
}

/* ── Search ─────────────────────────────────────────────────────── */

const KIND_LABEL: Record<Hit['kind'], string> = { note: 'Notes', clip: 'Clips', prompt: 'Prompts', history: 'Prompt history', pinned: 'Pinned chats' };

function Search({ open, toast }: { open: (hit: Hit) => void; toast: (m: string) => void }) {
  const notes = useStore('notes');
  const clips = useStore('clips');
  const templates = useStore('templates');
  const history = useStore('history');
  const pinned = useStore('pinned');
  const [q, setQ] = useState('');
  const hits = useMemo(() => searchAll(q, { notes, clips, templates, history, pinned }), [q, notes, clips, templates, history, pinned]);
  const groups = (Object.keys(KIND_LABEL) as Hit['kind'][]).map((k) => [k, hits.filter((h) => h.kind === k)] as const).filter(([, list]) => list.length);
  return (
    <section className="stack" data-testid="search">
      <input autoFocus placeholder="Search notes, clips, prompts and history…" value={q} onChange={(e) => setQ(e.target.value)} data-testid="search-input" />
      {groups.map(([kind, list]) => (
        <div key={kind} className="stack">
          <h3>{KIND_LABEL[kind]}</h3>
          {list.map((h) => (
            <button key={h.id} type="button" className="list-item hit" data-testid="search-hit" data-kind={h.kind} onClick={() => open(h)}>
              <strong className="clamp-1">{h.title}</strong>
              <span className="muted clamp-2">
                <Marked text={h.snippet} />
              </span>
            </button>
          ))}
        </div>
      ))}
      {q.trim() && !hits.length ? <Empty>Nothing matches.</Empty> : null}
      <CloudSearch q={q} toast={toast} />
    </section>
  );
}

/* ── Settings & data ────────────────────────────────────────────── */

const ENGINES: Array<[string, string]> = [
  ['Google', 'https://www.google.com/search?q=%s'],
  ['Bing', 'https://www.bing.com/search?q=%s'],
  ['DuckDuckGo', 'https://duckduckgo.com/?q=%s'],
  ['Brave Search', 'https://search.brave.com/search?q=%s'],
  ['Startpage', 'https://www.startpage.com/do/search?q=%s'],
  ['Ecosia', 'https://www.ecosia.org/search?q=%s'],
  ['Perplexity', 'https://www.perplexity.ai/search?q=%s'],
  ['Yahoo', 'https://search.yahoo.com/search?p=%s'],
];

function SettingsTab({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
  const page = useCurrentPage();
  const [version, setVersion] = useState('');
  useEffect(() => {
    void (navigator as Navigator & { userAgentData?: { getHighEntropyValues(h: string[]): Promise<{ fullVersionList?: Array<{ brand: string; version: string }> }> } }).userAgentData
      ?.getHighEntropyValues(['fullVersionList'])
      .then((v) => setVersion(v.fullVersionList?.find((b) => b.brand === 'Chromium')?.version ?? ''));
  }, []);

  const doExport = async () => {
    const file = await exportAll();
    const blob = new Blob([JSON.stringify(file, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `ai-command-center-browser-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast('Exported to your Downloads folder.');
  };

  const doImport = async (file: File | undefined) => {
    if (!file) return;
    try {
      const counts = await importAll(JSON.parse(await file.text()));
      toast(`Imported: ${counts.added} new, ${counts.updated} updated, ${counts.skipped} already here.`);
    } catch (err) {
      toast(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <section className="stack" data-testid="settings">
      <h3>Your data</h3>
      <p className="hint">Notes, clips, prompts and pinned chats stay on this PC. Sign-ins and passwords are the browser's own and are never exported.</p>
      <div className="row">
        <button type="button" onClick={() => void doExport()} data-testid="export-json">
          <Download size={14} /> Export (JSON)
        </button>
        <label className="button">
          <Upload size={14} /> Import…
          <input type="file" accept="application/json,.json" hidden data-testid="import-file" onChange={(e) => void doImport(e.target.files?.[0])} />
        </label>
      </div>
      <p className="hint">Import works with exports from the AI Command Center desktop app too: export there (Settings → Export JSON), then import the file here.</p>

      <h3>Quiet Post</h3>
      <QuietpostSettings toast={toast} />

      <h3>New tab search</h3>
      <p className="hint">For the search box on the new tab page. The address bar has its own choice in Chromium's settings:</p>
      <button type="button" onClick={() => void chrome.tabs.create({ url: 'chrome://settings/searchEngines' })}>
        <SearchIcon size={14} /> Change the address bar's search engine
      </button>
      <select
        value={settings.searchUrl}
        onChange={(e) => {
          const searchUrl = e.target.value; // read it now: the menu snaps back until the setting is saved
          void update('settings', (s): Settings => ({ ...s, searchUrl }));
        }}
        aria-label="Search engine for the new tab page"
        data-testid="search-engine"
      >
        {ENGINES.map(([label, url]) => (
          <option key={url} value={url}>
            {label}
          </option>
        ))}
      </select>

      <h3>AI control</h3>
      <AiControlPanel toast={toast} />

      <h3>Cloud pool</h3>
      <CloudPanel toast={toast} />

      <h3>Panel side</h3>
      <PanelSidePicker toast={toast} />

      <h3>Separate browser profiles</h3>
      <p className="hint">For several accounts on a site, use the account picker at the top of the panel: it switches right in your tab. A profile is a whole separate browser (its own window, sign-ins, notes and clips).</p>
      <AccountsPanel page={page} toast={toast} />

      <h3>Keyboard shortcuts</h3>
      <p className="hint">Ctrl+Shift+K opens this panel · Ctrl+Shift+S saves the selection to Clips · Ctrl+Shift+. opens the composer.</p>
      <button type="button" onClick={() => void chrome.tabs.create({ url: 'chrome://extensions/shortcuts' })}>
        <Keyboard size={14} /> Change shortcuts
      </button>

      <h3>About</h3>
      <p className="hint">
        AI Command Center Browser runs on Chromium {version || '(version unknown)'}, the open-source browser Google Chrome is built from. It doesn't update by itself: use
        “Update AI Command Center Browser” in the Start menu now and then.
      </p>
    </section>
  );
}

/* ── App ────────────────────────────────────────────────────────── */

function App() {
  const [tab, setTab] = useState<PanelTab>('home');
  const [focusClipId, setFocusClipId] = useState<string | null>(null);
  const [selectNoteId, setSelectNoteId] = useState<string | null>(null);
  const [seed, setSeed] = useState<Settings['draft'] | null>(null);
  const [toastMsg, toast] = useToast();

  // Shortcuts and the right-click menu ask for a tab through session storage.
  useEffect(() => {
    const apply = (panel: { tab?: PanelTab; focusClipId?: string | null } | undefined) => {
      if (!panel?.tab) return;
      setTab(panel.tab);
      setFocusClipId(panel.focusClipId ?? null);
    };
    void chrome.storage.session.get('panel').then((v) => apply(v['panel'] as never));
    const onChange = (changes: Record<string, chrome.storage.StorageChange>, area: string) => {
      if (area === 'session' && changes['panel']) apply(changes['panel'].newValue as never);
    };
    chrome.storage.onChanged.addListener(onChange);
    return () => chrome.storage.onChanged.removeListener(onChange);
  }, []);

  const toComposer = (body: string, templateId: string | null = null) => {
    setSeed({ body, templateId, vars: {} });
    setTab('composer');
  };
  const useTemplate = (t: PromptTemplate) => toComposer(t.body, t.id);

  const openHit = (hit: Hit) => {
    if (hit.kind === 'note') {
      setSelectNoteId(hit.id);
      setTab('notes');
    } else if (hit.kind === 'clip') {
      setFocusClipId(hit.id);
      setTab('clips');
    } else if (hit.kind === 'prompt') {
      void chrome.storage.local.get('templates').then((v) => {
        const t = (v['templates'] as PromptTemplate[] | undefined)?.find((x) => x.id === hit.id);
        if (t) useTemplate(t);
      });
    } else if (hit.kind === 'history') {
      void chrome.storage.local.get('history').then((v) => {
        const h = (v['history'] as Array<{ id: string; body: string }> | undefined)?.find((x) => x.id === hit.id);
        if (h) toComposer(h.body);
      });
    } else {
      void chrome.storage.local.get('pinned').then((v) => {
        const p = (v['pinned'] as Array<{ id: string; url: string }> | undefined)?.find((x) => x.id === hit.id);
        if (p) void openUrl(p.url);
      });
    }
  };

  return (
    <div className="panel">
      <div className="panel-top">
      <PanelHeader toast={toast} />
      <nav className="tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} className={tab === t.id ? 'tab on' : 'tab'} title={t.label} onClick={() => setTab(t.id)} data-testid={`tab-${t.id}`}>
            <t.icon size={15} />
            <span>{t.label}</span>
          </button>
        ))}
      </nav>
      </div>
      <main className="panel-body">
        {tab === 'home' ? <Home toast={toast} go={setTab} /> : null}
        {tab === 'composer' ? <Composer toast={toast} seed={seed} /> : null}
        {tab === 'notes' ? <Notes selectId={selectNoteId} /> : null}
        {tab === 'clips' ? <Clips focusClipId={focusClipId} toComposer={(t) => toComposer(t)} toast={toast} /> : null}
        {tab === 'prompts' ? <Prompts toast={toast} use={useTemplate} /> : null}
        {tab === 'search' ? <Search open={openHit} toast={toast} /> : null}
        {tab === 'datasets' ? <DatasetsTab toast={toast} /> : null}
        {tab === 'settings' ? <SettingsTab toast={toast} /> : null}
      </main>
      <Toast message={toastMsg} />
    </div>
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

import { PanelRight, Search } from 'lucide-react';
import { StrictMode, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { openAi, openUrl } from '../shared/actions';
import { addressOrSearch, aiForUrl, allAis } from '../shared/providers';
import { AddAiForm, AddAiTile } from '../ui/add-ai';
import { useSiteStates } from '../sidepanel/header';
import { allowSite, siteFor, switchSiteAccount } from '../shared/site-accounts';
import { AiBadge, Empty, timeAgo, Toast } from '../ui/common';
import { useStore, useToast } from '../ui/hooks';

// The new tab page: search or type an address, or jump straight into an AI.

function NewTab() {
  const custom = useStore('customProviders');
  const pinned = useStore('pinned');
  const clips = useStore('clips');
  const settings = useStore('settings');
  const ais = useMemo(() => allAis(custom), [custom]);
  const [q, setQ] = useState('');
  const [adding, setAdding] = useState(false);
  const [toastMsg, toast] = useToast();
  const siteStates = useSiteStates();

  const go = () => {
    const url = addressOrSearch(q, settings.searchUrl);
    if (url) void openUrl(url, true);
  };

  return (
    <div className="newtab">
      <h1>
        AI Command Center <span className="muted">Browser</span>
      </h1>
      <form
        className="search-box"
        onSubmit={(e) => {
          e.preventDefault();
          go();
        }}
      >
        <Search size={18} className="muted" />
        <input autoFocus data-testid="newtab-search" placeholder="Search the web or type an address" value={q} onChange={(e) => setQ(e.target.value)} />
      </form>

      <div className="ai-row">
        {ais.flatMap((a) => {
          // More than one account on this AI's site: a tile per account, each opening with its own sign-in.
          const site = siteFor(a.homeUrl);
          const state = site ? siteStates[site.key] : undefined;
          const slots = state && state.slots.length > 1 ? state.slots : [null];
          return slots.map((slot) => (
            <button
              key={`${a.id}/${slot?.id ?? ''}`}
              type="button"
              className={`ai-big${slot && slot.id === state?.active ? ' on' : ''}`}
              data-testid={slot ? 'newtab-ai-account' : `newtab-ai-${a.slug}`}
              title={`${a.homeUrl}${slot ? `\nSigned in as ${slot.name}` : ''}\nSwitches to it if it's already open. Ctrl+click: open another one.`}
              onClick={(e) => {
                const newTab = e.ctrlKey || e.shiftKey;
                void (async () => {
                  if (slot && site && state?.active !== slot.id) {
                    if (!(await allowSite(site))) return toast(`Switching accounts needs your OK for ${a.name}.`);
                    const err = await switchSiteAccount(site, slot.id);
                    if (err) return toast(err);
                  }
                  const self = await chrome.tabs.getCurrent();
                  await openAi(a, { newTab, ...(self?.id !== undefined && !newTab ? { fromTabId: self.id } : {}) });
                })();
              }}
            >
              <AiBadge ai={a} size={40} />
              <span className="clamp-1">{a.name}</span>
              {slot ? <small className="muted clamp-1">{slot.name}</small> : null}
            </button>
          ));
        })}
        <AddAiTile big open={adding} onClick={() => setAdding((v) => !v)} />
      </div>
      {adding ? <AddAiForm ais={ais} onClose={() => setAdding(false)} toast={toast} /> : null}
      <Toast message={toastMsg} />

      <div className="columns">
        <section>
          <h3>Pinned chats</h3>
          {pinned.slice(0, 8).map((p) => (
            <button key={p.id} type="button" className="list-item" onClick={() => void openUrl(p.url, true)}>
              <span className="row">
                <AiBadge ai={p.providerId ? (ais.find((a) => a.id === p.providerId) ?? null) : aiForUrl(p.url, ais)} size={16} />
                <span className="clamp-1">{p.title}</span>
              </span>
            </button>
          ))}
          {!pinned.length ? <Empty>Pin a chat from the side panel to see it here.</Empty> : null}
        </section>
        <section>
          <h3>Recent clips</h3>
          {clips.slice(0, 5).map((c) => (
            <div key={c.id} className="list-item static">
              <span className="clamp-2">{c.bodyText}</span>
              <small>{timeAgo(c.createdAt)}</small>
            </div>
          ))}
          {!clips.length ? <Empty>Right-click selected text → Save selection to Clips.</Empty> : null}
        </section>
      </div>

      <button
        type="button"
        className="panel-button"
        onClick={() => {
          void chrome.windows.getCurrent().then(async (w) => {
            if (w.id !== undefined) await chrome.sidePanel.open({ windowId: w.id });
          });
        }}
      >
        <PanelRight size={16} /> Open the AI Command Center panel (Ctrl+Shift+K)
      </button>
    </div>
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <NewTab />
  </StrictMode>,
);

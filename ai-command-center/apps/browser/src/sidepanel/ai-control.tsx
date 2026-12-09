import { Bot } from 'lucide-react';
import { useEffect, useState } from 'react';
import { AI_LIVE_KEY, AI_LOG_KEY } from '../shared/bridge';
import { update, type Settings } from '../shared/db';
import { useStore } from '../ui/hooks';

interface LogEntry {
  at: number;
  tool: string;
  summary: string;
  ok: boolean;
}

function useLocal<T>(key: string, fallback: T): T {
  const [value, setValue] = useState<T>(fallback);
  useEffect(() => {
    void chrome.storage.local.get(key).then((got) => setValue((got[key] as T | undefined) ?? fallback));
    const on = (changes: Record<string, chrome.storage.StorageChange>, area: string) => {
      if (area === 'local' && changes[key]) setValue((changes[key].newValue as T | undefined) ?? fallback);
    };
    chrome.storage.onChanged.addListener(on);
    return () => chrome.storage.onChanged.removeListener(on);
  }, [key]);
  return value;
}

/** Settings → AI control: let Gemini CLI / Claude Desktop use this browser (off unless you switch it on). */
export function AiControlPanel({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
  const live = useLocal<boolean>(AI_LIVE_KEY, false);
  const log = useLocal<LogEntry[]>(AI_LOG_KEY, []);

  const toggle = async (on: boolean) => {
    if (on) {
      // AI tools work on any website you open, so Chromium asks once for all sites.
      const ok = await chrome.permissions.request({ origins: ['<all_urls>'] }).catch(() => false);
      if (!ok) toast('Without access to all sites, AI tools can only use the AI sites this browser already knows.');
    }
    await update('settings', (s): Settings => ({ ...s, aiControl: on }));
    toast(on ? 'AI tools on this PC can now use this browser. The toolbar button shows "AI" while they can.' : 'AI control is off.');
  };

  return (
    <div className="stack" data-testid="ai-control">
      <label className="row">
        <input type="checkbox" style={{ width: 'auto' }} checked={!!settings.aiControl} onChange={(e) => void toggle(e.target.checked)} data-testid="ai-control-toggle" />
        <span className="grow">Let AI tools control this browser</span>
        <small className={live ? 'accent' : 'muted'}>{live ? 'connected' : 'off'}</small>
      </label>
      <p className="hint">
        For Gemini CLI and the Claude desktop app (both free): they can open pages, read them, click and type here when you ask them to. They never get passwords or card numbers, and can't touch browser or settings pages. Ask them to check with you before sending, posting or buying anything.
      </p>
      {log.length ? (
        <>
          <small className="muted">What AI tools did recently:</small>
          {log.slice(0, 8).map((l) => (
            <div key={l.at + l.tool} className="row list-row">
              <Bot size={13} className={l.ok ? 'muted' : 'danger'} />
              <span className="grow clamp-1" title={l.summary}>
                <b>{l.tool}</b> {l.summary}
              </span>
              <small className="muted">{new Date(l.at).toLocaleTimeString()}</small>
            </div>
          ))}
        </>
      ) : null}
    </div>
  );
}

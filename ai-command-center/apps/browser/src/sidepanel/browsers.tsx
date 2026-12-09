import { Download, ExternalLink } from 'lucide-react';
import { useEffect, useState } from 'react';
import { cachedBrowsers, colorOf, KNOWN_BROWSERS, listBrowsers, openInBrowser, type OtherBrowser } from '../shared/browsers';
import { isWebUrl } from '../shared/providers';
import { AiBadge } from '../ui/common';
import { useCurrentPage } from '../ui/hooks';

/** AIs tab → "Your other browsers": open the page you're on in Edge, Firefox, Brave, Tor… */
export function OtherBrowsers({ toast }: { toast: (m: string) => void }) {
  const page = useCurrentPage();
  const [list, setList] = useState<OtherBrowser[] | null>(null);
  useEffect(() => {
    void cachedBrowsers().then((c) => c.length && setList((cur) => cur ?? c));
    void listBrowsers().then((l) => l && setList(l));
  }, []);
  if (!list) return null;
  const url = page?.url && isWebUrl(page.url) ? page.url : undefined;
  const missing = KNOWN_BROWSERS.filter((k) => !list.some((b) => k.match.test(b.name)));

  return (
    <div className="stack" data-testid="other-browsers">
      <div className="ai-grid">
        {list.map((b) => (
          <button
            key={b.id}
            type="button"
            className="ai-tile"
            title={url ? `Open this page in ${b.name}` : `Open ${b.name}`}
            onClick={() => void openInBrowser(b.id, url).then((e) => toast(e ?? (url ? `Opened this page in ${b.name}.` : `Opened ${b.name}.`)))}
            data-testid="browser-tile"
          >
            <AiBadge ai={{ name: b.name, color: colorOf(b.name) }} size={26} />
            <span className="clamp-1">{b.name}</span>
            <ExternalLink size={12} className="muted" />
          </button>
        ))}
      </div>
      {url ? <small className="muted">Click one to open the page you're on in it. Right-click any link for "Open link in…".</small> : null}
      {missing.length ? (
        <div className="row wrap">
          <small className="muted">Get:</small>
          {missing.map((k) => (
            <button key={k.name} type="button" className="ghost" title={`Open ${k.name}'s official download page`} onClick={() => void chrome.tabs.create({ url: k.download })} data-testid="browser-get">
              <Download size={12} /> {k.name}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

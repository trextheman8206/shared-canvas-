import {
  shell,
  type BrowserWindow,
  type HandlerDetails,
  type WebContents,
  type WindowOpenHandlerResponse,
} from 'electron';
import { effectiveCapabilities, sameSite, type ID, type ViewEvent } from '@acc/contracts';
import type { Repo } from '../db/repo';
import { BG_COLOR } from '../env';

// window.open / target=_blank policy for provider views:
//  1. auth hosts (OAuth/SSO) or same-site "new-window" popups → child window in the SAME partition
//  2. links to a known provider → new tab in the same profile (the shell decides where)
//  3. anything else http(s) → the system browser
//  4. other schemes → denied

export function safeExternal(url: string): boolean {
  try {
    const u = new URL(url);
    return u.protocol === 'http:' || u.protocol === 'https:' || u.protocol === 'mailto:';
  } catch {
    return false;
  }
}

export function openExternal(url: string): void {
  if (safeExternal(url)) void shell.openExternal(url);
}

interface PopupContext {
  tabId: ID;
  providerId: ID;
  profileId: ID;
  partition: string;
}

export class PopupPolicy {
  constructor(
    private readonly repo: Repo,
    private readonly win: BrowserWindow,
    private readonly emit: (e: ViewEvent) => void,
    private readonly hidden: boolean,
  ) {}

  handle(ctx: PopupContext, details: HandlerDetails): WindowOpenHandlerResponse {
    let target: URL;
    try {
      target = new URL(details.url);
    } catch {
      return { action: 'deny' };
    }
    if (target.protocol === 'mailto:') {
      openExternal(target.href);
      return { action: 'deny' };
    }
    if (target.protocol !== 'http:' && target.protocol !== 'https:') return { action: 'deny' };

    const provider = this.repo.getProvider(ctx.providerId);
    const caps = effectiveCapabilities(provider);
    const isAuthHost = caps.authPopupHosts.includes(target.hostname);
    const isOwnSite = sameSite(target.href, provider.homeUrl);

    if (isAuthHost || (isOwnSite && details.disposition === 'new-window')) {
      return {
        action: 'allow',
        overrideBrowserWindowOptions: {
          width: 520,
          height: 720,
          parent: this.win,
          show: !this.hidden,
          autoHideMenuBar: true,
          backgroundColor: BG_COLOR,
          webPreferences: {
            partition: ctx.partition,
            sandbox: true,
            contextIsolation: true,
            nodeIntegration: false,
            webviewTag: false,
          },
        },
      };
    }

    const known = isOwnSite ? provider : this.repo.listProviders().find((p) => p.enabled && sameSite(target.href, p.homeUrl));
    if (known) {
      this.emit({ type: 'open-request', tabId: ctx.tabId, url: target.href, providerId: known.id, profileId: ctx.profileId });
    } else {
      openExternal(target.href);
    }
    return { action: 'deny' };
  }

  /** Child (auth) windows: their own popups go to the system browser. */
  wireChild(child: BrowserWindow): void {
    child.setMenu(null);
    child.webContents.setWindowOpenHandler(({ url }) => {
      openExternal(url);
      return { action: 'deny' };
    });
  }
}

export function denyAllPopups(wc: WebContents): void {
  wc.setWindowOpenHandler(({ url }) => {
    openExternal(url);
    return { action: 'deny' };
  });
}

import { dialog, session, type BrowserWindow, type Session } from 'electron';
import type { ID, Profile, SitePermissionName } from '@acc/contracts';
import type { Repo } from '../db/repo';

// One persistent partition per profile (plus optional per-tab isolated partitions).
// Each partition gets a deny-by-default permission policy the first time a view uses it.

const ALWAYS_ALLOW = new Set(['clipboard-sanitized-write', 'fullscreen', 'pointerLock']);
const ASKABLE = new Set<SitePermissionName>(['media', 'notifications', 'clipboard-read']);

function originOf(url: string): string | null {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}

export function partitionFor(profile: Profile, providerId: ID, isolated: boolean): string {
  return isolated ? `${profile.partition}-${providerId}` : profile.partition;
}

export class SessionRegistry {
  private readonly configured = new Set<string>();

  constructor(
    private readonly repo: Repo,
    private readonly window: () => BrowserWindow | null,
    private readonly interactive: boolean,
  ) {}

  configure(partition: string, profileId: ID): Session {
    const ses = session.fromPartition(partition);
    if (this.configured.has(partition)) return ses;
    this.configured.add(partition);

    ses.setPermissionRequestHandler((_wc, permission, callback, details) => {
      if (ALWAYS_ALLOW.has(permission)) return callback(true);
      const origin = originOf(details.requestingUrl);
      if (!origin || !ASKABLE.has(permission as SitePermissionName)) return callback(false);
      const perm = permission as SitePermissionName;
      const saved = this.repo.getSitePermission(profileId, origin, perm);
      if (saved) return callback(saved === 'allow');
      if (!this.interactive) return callback(false);
      const mediaTypes = (details as { mediaTypes?: Array<'video' | 'audio'> }).mediaTypes ?? [];
      void this.ask(profileId, origin, perm, mediaTypes).then(callback, () => callback(false));
    });

    ses.setPermissionCheckHandler((_wc, permission, requestingOrigin) => {
      if (ALWAYS_ALLOW.has(permission)) return true;
      if (!ASKABLE.has(permission as SitePermissionName)) return false;
      const origin = originOf(requestingOrigin) ?? requestingOrigin;
      return this.repo.getSitePermission(profileId, origin, permission as SitePermissionName) === 'allow';
    });

    return ses;
  }

  private async ask(
    profileId: ID,
    origin: string,
    permission: SitePermissionName,
    mediaTypes: Array<'video' | 'audio'>,
  ): Promise<boolean> {
    const profile = this.repo.getProfile(profileId);
    const what =
      permission === 'media'
        ? mediaTypes.includes('video')
          ? 'camera and microphone'
          : 'microphone'
        : permission === 'notifications'
          ? 'notifications'
          : 'clipboard (read)';
    const win = this.window();
    const opts = {
      type: 'question' as const,
      buttons: ['Allow', 'Block'],
      defaultId: 1,
      cancelId: 1,
      title: 'Permission request',
      message: `${origin} wants to use your ${what}.`,
      detail: `Profile: ${profile.name}. You can change this later by deleting the site's data in Settings.`,
      checkboxLabel: 'Remember for this site',
      checkboxChecked: true,
    };
    const res = win ? await dialog.showMessageBox(win, opts) : await dialog.showMessageBox(opts);
    const allowed = res.response === 0;
    if (res.checkboxChecked) this.repo.setSitePermission(profileId, origin, permission, allowed ? 'allow' : 'deny');
    return allowed;
  }

  /** Wipes cookies, storage and cache for a profile's partitions (shared + isolated ones). */
  async clearProfile(profile: Profile, providerIds: ID[]): Promise<void> {
    const partitions = [profile.partition, ...providerIds.map((id) => `${profile.partition}-${id}`)];
    for (const p of partitions) {
      const ses = session.fromPartition(p);
      await ses.clearStorageData();
      await ses.clearCache();
      this.configured.delete(p);
    }
  }
}

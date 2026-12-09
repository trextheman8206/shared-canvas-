import type {
  AppSettings,
  DeepPartial,
  ID,
  Provider,
  ProviderInput,
  Space,
  TemplateInput,
} from '@acc/contracts';
import { getState, setState, tabsInSpace } from '@/core/store';
import { api } from '@/shared/api';
import { switchSpace } from './tabs';
import { showToast, toastError } from './toast';

// Provider registry, profiles, spaces, settings and the prompt library.

function upsertProvider(p: Provider): void {
  setState((s) => {
    const exists = s.providers.some((x) => x.id === p.id);
    return { providers: exists ? s.providers.map((x) => (x.id === p.id ? p : x)) : [...s.providers, p] };
  });
}

export async function saveProvider(input: ProviderInput): Promise<Provider | null> {
  try {
    const p = await api('providers.save', input);
    upsertProvider(p);
    if (p.kind === 'custom' && p.lastPreflight) {
      const pf = p.lastPreflight;
      if (!pf.reachable) showToast(`Saved, but ${p.name} isn't reachable right now (${pf.error ?? 'no response'}).`, 'error', 6000);
      else showToast(`Saved ${p.name}. It responded with HTTP ${pf.status}.`, 'ok');
    } else showToast(`Saved ${p.name}.`, 'ok');
    return p;
  } catch (err) {
    toastError(err);
    return null;
  }
}

export async function recheckProvider(id: ID): Promise<void> {
  try {
    const p = await api('providers.recheck', { id });
    upsertProvider(p);
    const pf = p.lastPreflight;
    showToast(pf?.reachable ? `${p.name} is reachable (HTTP ${pf.status}).` : `${p.name} isn't reachable (${pf?.error ?? '?'}).`, pf?.reachable ? 'ok' : 'error');
  } catch (err) {
    toastError(err);
  }
}

export async function deleteProvider(id: ID): Promise<void> {
  try {
    await api('providers.delete', { id, closeTabs: true });
    setState((s) => {
      const tabs = Object.fromEntries(Object.entries(s.tabs).filter(([, t]) => t.providerId !== id));
      const panes = s.panes.map((p) => (p.kind === 'tab' && !tabs[p.tabId] ? { kind: 'page', page: 'new-session' } : p)) as typeof s.panes;
      return { providers: s.providers.filter((p) => p.id !== id), tabs, panes, pinned: s.pinned.filter((p) => p.providerId !== id) };
    });
  } catch (err) {
    toastError(err);
  }
}

export async function createProfile(name: string, color: string): Promise<void> {
  try {
    const p = await api('profiles.create', { name, color });
    setState((s) => ({ profiles: [...s.profiles, p] }));
    showToast(`Created profile ${p.name}. Sign in to sites separately in it.`, 'ok');
  } catch (err) {
    toastError(err);
  }
}

export async function deleteProfile(id: ID): Promise<void> {
  try {
    await api('profiles.delete', { id });
    setState((s) => {
      const tabs = Object.fromEntries(Object.entries(s.tabs).filter(([, t]) => t.profileId !== id));
      const panes = s.panes.map((p) => (p.kind === 'tab' && !tabs[p.tabId] ? { kind: 'page', page: 'new-session' } : p)) as typeof s.panes;
      return {
        profiles: s.profiles.filter((p) => p.id !== id),
        tabs,
        panes,
        pinned: s.pinned.filter((p) => p.profileId !== id),
        spaces: s.spaces.map((sp) => (sp.defaultProfileId === id ? { ...sp, defaultProfileId: null } : sp)),
      };
    });
    showToast('Profile deleted and its sign-ins cleared.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

export async function createSpace(input: { name: string; icon: string; color: string; defaultProfileId: ID | null }): Promise<Space | null> {
  try {
    const space = await api('spaces.create', input);
    setState((s) => ({ spaces: [...s.spaces, space] }));
    switchSpace(space.id);
    return space;
  } catch (err) {
    toastError(err);
    return null;
  }
}

export async function updateSpace(id: ID, patch: Partial<Pick<Space, 'name' | 'icon' | 'color' | 'defaultProfileId'>>): Promise<void> {
  try {
    const space = await api('spaces.update', { id, patch });
    setState((s) => ({ spaces: s.spaces.map((sp) => (sp.id === id ? space : sp)) }));
  } catch (err) {
    toastError(err);
  }
}

export async function deleteSpace(id: ID): Promise<void> {
  const s = getState();
  const other = s.spaces.find((sp) => sp.id !== id);
  if (!other) {
    showToast('Keep at least one space.');
    return;
  }
  try {
    const doomed = new Set(tabsInSpace(s, id).map((t) => t.id));
    if (s.activeSpaceId === id) switchSpace(other.id);
    await api('spaces.delete', { id });
    setState((st) => {
      const spacePanes = { ...st.spacePanes };
      delete spacePanes[id];
      return {
        spaces: st.spaces.filter((sp) => sp.id !== id),
        tabs: Object.fromEntries(Object.entries(st.tabs).filter(([tid]) => !doomed.has(tid))),
        spacePanes,
      };
    });
  } catch (err) {
    toastError(err);
  }
}

export async function updateSettings(patch: DeepPartial<AppSettings>): Promise<void> {
  try {
    const settings = await api('settings.update', patch);
    setState({ settings });
  } catch (err) {
    toastError(err);
  }
}

export async function saveTemplate(input: TemplateInput): Promise<ID | null> {
  try {
    const tpl = await api('templates.save', input);
    setState((s) => {
      const exists = s.templates.some((t) => t.id === tpl.id);
      return {
        templates: exists ? s.templates.map((t) => (t.id === tpl.id ? tpl : t)) : [...s.templates, tpl],
        selectedTemplateId: tpl.id,
      };
    });
    return tpl.id;
  } catch (err) {
    toastError(err);
    return null;
  }
}

export async function deleteTemplate(id: ID): Promise<void> {
  try {
    await api('templates.delete', { id });
    setState((s) => ({
      templates: s.templates.filter((t) => t.id !== id),
      selectedTemplateId: s.selectedTemplateId === id ? null : s.selectedTemplateId,
      composer: s.composer.templateId === id ? { ...s.composer, templateId: null } : s.composer,
    }));
  } catch (err) {
    toastError(err);
  }
}

import { useEffect, useState } from 'react';
import { DEFAULTS, load, type StoreKey, type Stores } from '../shared/db';

/** Live value of one store; updates when any page of the extension changes it. */
export function useStore<K extends StoreKey>(key: K): Stores[K] {
  const [value, setValue] = useState<Stores[K]>(() => structuredClone(DEFAULTS[key]));
  useEffect(() => {
    let alive = true;
    const refresh = () =>
      void load(key).then((v) => {
        if (alive) setValue(v);
      });
    refresh();
    const onChange = (changes: Record<string, chrome.storage.StorageChange>, area: string) => {
      if (area === 'local' && key in changes) refresh();
    };
    chrome.storage.onChanged.addListener(onChange);
    return () => {
      alive = false;
      chrome.storage.onChanged.removeListener(onChange);
    };
  }, [key]);
  return value;
}

/** The web page the panel is next to (follows tab switches and navigation). */
export function useCurrentPage(): chrome.tabs.Tab | null {
  const [tab, setTab] = useState<chrome.tabs.Tab | null>(null);
  useEffect(() => {
    let alive = true;
    const refresh = async () => {
      const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
      let page = active && /^https?:/.test(active.url ?? '') ? active : null;
      if (!page) {
        const { lastWebTab } = (await chrome.storage.session.get('lastWebTab')) as { lastWebTab?: number };
        if (lastWebTab !== undefined) page = await chrome.tabs.get(lastWebTab).catch(() => null);
      }
      if (alive) setTab(page);
    };
    void refresh();
    const onActivated = () => void refresh();
    const onUpdated = (_id: number, info: { url?: string; title?: string; status?: string }) => {
      if (info.url || info.title || info.status === 'complete') void refresh();
    };
    chrome.tabs.onActivated.addListener(onActivated);
    chrome.tabs.onUpdated.addListener(onUpdated);
    return () => {
      alive = false;
      chrome.tabs.onActivated.removeListener(onActivated);
      chrome.tabs.onUpdated.removeListener(onUpdated);
    };
  }, []);
  return tab;
}

/** A short-lived message at the bottom of the page. */
export function useToast(): [string | null, (msg: string) => void] {
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (!msg) return;
    const t = setTimeout(() => setMsg(null), 3200);
    return () => clearTimeout(t);
  }, [msg]);
  return [msg, setMsg];
}

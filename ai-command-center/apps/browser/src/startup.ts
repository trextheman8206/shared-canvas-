// A window's first tab arrives here once the extension has loaded (from the launcher's local start
// page). It notes which account (Chromium profile) this window is, then either goes on to the page
// the launcher asked for (`then`), or swaps itself for a fresh new tab: ours, with a clean address bar.
void (async () => {
  const params = new URLSearchParams(location.search);
  const profile = params.get('profile');
  if (profile && /^(Default|Profile \d{1,3})$/.test(profile)) await chrome.storage.local.set({ account: profile });
  const then = params.get('then');
  const self = await chrome.tabs.getCurrent();
  if (then && /^https?:\/\//i.test(then)) {
    location.replace(then);
    return;
  }
  if (self?.id === undefined) {
    location.replace('newtab.html');
    return;
  }
  await chrome.tabs.create({ windowId: self.windowId, index: self.index, active: true, url: 'chrome://newtab/' });
  await chrome.tabs.remove(self.id);
})();

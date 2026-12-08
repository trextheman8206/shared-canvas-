// The browser's first tab arrives here once the extension has loaded (from the launcher's local
// start page). Swap this tab for a fresh new tab in the same spot: the new-tab page is ours now,
// and the address bar shows a normal new tab instead of this page's address.
void (async () => {
  const self = await chrome.tabs.getCurrent();
  if (self?.id === undefined) {
    location.replace('newtab.html');
    return;
  }
  await chrome.tabs.create({ windowId: self.windowId, index: self.index, active: true, url: 'chrome://newtab/' });
  await chrome.tabs.remove(self.id);
})();

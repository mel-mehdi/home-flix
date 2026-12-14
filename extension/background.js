importScripts("sites.js");

const isHomeflix = (url) => {
  try { return self.HOMEFLIX_HOSTS.includes(new URL(url).hostname); } catch { return false; }
};

// Safety net for pop-ups that slip past guard.js: close a tab opened by a
// HomeFlix tab within moments of creation. Tabs the viewer opens on purpose
// (ctrl/middle-click on a HomeFlix link) go to HomeFlix, so they are kept.
chrome.tabs.onCreated.addListener(async (tab) => {
  if (tab.openerTabId == null) return;
  try {
    const opener = await chrome.tabs.get(tab.openerTabId);
    if (!isHomeflix(opener.url || "")) return;
    const target = tab.pendingUrl || tab.url || "";
    if (target && isHomeflix(target)) return;
    await chrome.tabs.remove(tab.id);
  } catch {}
});

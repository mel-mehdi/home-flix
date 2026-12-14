// Runs in the page's own JS world in every frame, so it also covers the video
// player's iframe. Does nothing unless the top page is HomeFlix.
(() => {
  const hosts = self.HOMEFLIX_HOSTS || [];
  const topHost = (() => {
    try {
      if (window === window.top) return location.hostname;
      const origins = location.ancestorOrigins;
      return new URL(origins[origins.length - 1]).hostname;
    } catch { return ""; }
  })();
  if (!hosts.includes(topHost)) return;

  // Pop-ups: the player's own window.open calls return nothing.
  const blocked = () => null;
  try {
    Object.defineProperty(window, "open", { value: blocked, writable: false, configurable: false });
  } catch {}

  // Redirects: inside the player frame, drop target=_blank link clicks
  // (the usual invisible-overlay trick).
  if (window !== window.top) {
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest("a[target=_blank], a[target=_top]");
      if (a) { e.preventDefault(); e.stopImmediatePropagation(); }
    }, true);
  }
})();

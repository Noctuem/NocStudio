// The push worker: shows what the Studio's server pushes (push.py) when no page is open, and a tap opens the card.
// It handles no fetches: the pages load from the network as they always have.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

self.addEventListener('push', (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : '' }; }
  const scope = self.registration.scope;
  let url = scope;
  try { url = new URL(d.url || '', scope).href; } catch (err) { /* the menu, then */ }
  e.waitUntil(self.registration.showNotification(d.title || 'NocStudio', {
    body: d.body || '', tag: d.tag || undefined, renotify: !!d.tag, data: { url },
    icon: new URL('web/icon-256.png', scope).href, badge: new URL('web/icon-256.png', scope).href,
  }));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const url = (e.notification.data || {}).url || self.registration.scope;
  e.waitUntil((async () => {
    const want = new URL(url), scope = self.registration.scope;
    const wins = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true })).filter((c) => c.url.startsWith(scope));
    const at = (c) => { const u = new URL(c.url); return u.origin === want.origin && u.pathname === want.pathname; };
    // that Studio's own page when it is open, else any page of the app (the menu, another project), the one in front first
    const win = wins.find(at) || wins.find((c) => c.focused) || wins.find((c) => c.visibilityState === 'visible') || wins[0];
    if (win) {
      let shown = win;
      try { shown = (await win.focus()) || win; } catch (err) { /* it may not take focus */ }
      if (at(win)) { shown.postMessage({ studio: 'open', url }); return; }  // the same page: it moves to the card, nothing loads again
      try { if (await shown.navigate(url)) return; } catch (err) { /* a page this worker does not control cannot be sent */ }
      shown.postMessage({ studio: 'open', url });  // so it goes there itself (push.js)
      return;
    }
    if (self.clients.openWindow) await self.clients.openWindow(url);
  })());
});

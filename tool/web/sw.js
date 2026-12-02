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
    const want = new URL(url), wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const same = wins.find((c) => { const u = new URL(c.url); return u.origin === want.origin && u.pathname === want.pathname; });
    if (same) { // that Studio is open already: bring it forward and let it move to the card
      try { await same.focus(); } catch (err) { /* it may not take focus */ }
      same.postMessage({ studio: 'open', url });
      return;
    }
    if (self.clients.openWindow) await self.clients.openWindow(url);
  })());
});

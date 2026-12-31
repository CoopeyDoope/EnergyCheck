// Offline copy of the app (network first, so updates show straight away) and push alerts.
const CACHE = 'energycheck-1', FILES = ['./', 'index.html', 'app.css', 'app.js', 'store.js', 'config.json', 'manifest.webmanifest', 'icon-192.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES))); self.skipWaiting() });
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('energycheck-') && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET' || new URL(e.request.url).origin !== location.origin) return;
  e.respondWith(fetch(e.request).then(r => { if (r.ok) { const c = r.clone(); caches.open(CACHE).then(x => x.put(e.request, c)) } return r }).catch(() => caches.match(e.request, { ignoreSearch: true })));
});
self.addEventListener('push', e => {
  let m = {}; try { m = e.data.json() } catch (x) {}
  e.waitUntil(self.registration.showNotification(m.title || 'EnergyCheck', { body: m.body || 'Open the app for an update.', icon: 'icon-192.png', data: m.tab || 'home' }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close(); const url = './#' + (/^[a-z]+$/.test(e.notification.data) ? e.notification.data : 'home');
  e.waitUntil(self.clients.matchAll({ type: 'window' }).then(w => w[0] ? w[0].focus().then(c => c.navigate(url)) : self.clients.openWindow(url)));
});

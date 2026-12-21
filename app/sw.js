// Yalnızca uygulama kabuğunu önbelleğe alır. Render / Kaggle çağrılarına asla karışmaz.
const AD = 'gy3d-v1';
const KABUK = ['./', 'index.html', 'manifest.webmanifest', 'model-viewer.min.js', 'icon-192.png', 'icon-512.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(AD).then(c => c.addAll(KABUK)).then(() => self.skipWaiting())); });
self.addEventListener('activate', e => { e.waitUntil(caches.keys().then(k => Promise.all(k.filter(x => x !== AD).map(x => caches.delete(x)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || !u.pathname.startsWith('/app')) return;
  e.respondWith(fetch(e.request).then(r => { const k = r.clone(); if (r.ok) caches.open(AD).then(c => c.put(e.request, k)); return r; }).catch(() => caches.match(e.request).then(r => r || caches.match('index.html'))));
});

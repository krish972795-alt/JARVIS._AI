self.addEventListener('install', (e) => {
  e.waitUntil(caches.open('jarvis-mobile-v6').then((c) => c.addAll(['/', '/manifest.json', '/icon.svg']).catch(() => {})));
});
self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET' || e.request.url.includes('/api/')) return;
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});

/*==============================================================================
  SDN Downloader Ultra - Service Worker (PWA)
  ==============================================================================
  يجعل تطبيق الهاتف يعمل دون إنترنت ويخزن الموارد مؤقتاً لأداء أسرع.
==============================================================================*/

const CACHE_NAME = 'sdn-mobile-v1.0.90';
const ASSETS_TO_CACHE = [
  './',
  './index.html',
  './android_bridge.js',
  './manifest.json',
  './icons/icon.svg'
];

const EXTERNAL_ASSETS_TO_CACHE = [
  'https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800;900&family=Tajawal:wght@400;500;700;800;900&display=swap',
  'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css',
  'https://images.unsplash.com/photo-1511671782779-c97d3d27a1d4?w=100',
  'https://images.unsplash.com/photo-1611162617474-5b21e879e113?w=500',
  'https://images.unsplash.com/photo-1492691527719-9d1e07e534b4?w=300'
];

function _isAllowedCacheHost(hostname) {
  const h = (hostname || '').toLowerCase();
  return (
    h === 'unsplash.com' || h.endsWith('.unsplash.com') ||
    h === 'fonts.googleapis.com' || h === 'fonts.gstatic.com' ||
    h === 'cdnjs.cloudflare.com'
  );
}

// تثبيت Service Worker وتخزين الموارد الأساسية
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(async (cache) => {
        console.log('SDN SW: تخزين الموارد الأساسية');
        await Promise.allSettled(ASSETS_TO_CACHE.map((u) => cache.add(u)));
        await Promise.allSettled(EXTERNAL_ASSETS_TO_CACHE.map((u) => cache.add(u)));
      })
      .then(() => self.skipWaiting())
  );
});

// تفعيل Service Worker وحذف التخزين القديم
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.filter((name) => name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      );
    }).then(() => self.clients.claim())
  );
});

// اعتراض الطلبات: network-first لملفات HTML/JS لضمان وصول التحديثات فوراً
self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  let url;
  try {
    url = new URL(event.request.url);
  } catch (_) {
    return;
  }

  const isSameOrigin = url.origin === self.location.origin;
  const isAllowedExternal = _isAllowedCacheHost(url.hostname);
  if (!isSameOrigin && !isAllowedExternal) {
    return;
  }

  const isNavigationOrAppCode = (
    event.request.mode === 'navigate' ||
    (isSameOrigin && /\.(?:html?|js)$/i.test(url.pathname))
  );

  if (isNavigationOrAppCode) {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response && response.ok) {
            const responseClone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, responseClone));
          }
          return response;
        })
        .catch(() => caches.match(event.request).then((c) => c || (event.request.mode === 'navigate' ? caches.match('./index.html') : undefined)))
    );
    return;
  }

  event.respondWith(
    caches.match(event.request)
      .then((cachedResponse) => {
        if (cachedResponse) {
          return cachedResponse;
        }
        return fetch(event.request)
          .then((response) => {
            if (response && response.ok && (isSameOrigin || url.hostname.toLowerCase() === 'images.unsplash.com' || url.hostname.toLowerCase() === 'unsplash.com')) {
              const responseClone = response.clone();
              caches.open(CACHE_NAME).then((cache) => {
                cache.put(event.request, responseClone);
              });
            }
            return response;
          })
          .catch(() => {
            if (event.request.mode === 'navigate') {
              return caches.match('./index.html');
            }
          });
      })
  );
});

// معالجة الرسائل من التطبيق الرئيسي
self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
});

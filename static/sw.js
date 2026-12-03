/* Breadgram service worker — Web Push delivery and notification clicks.
 * Served from /sw.js so its scope covers the whole application.
 * Deliberately caches nothing: the app is private and always fetched fresh.
 */

const SW_VERSION = 'breadgram-sw-v1';

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

function safeText(value, fallback, max) {
  if (typeof value !== 'string' || !value.trim()) return fallback;
  return value.slice(0, max || 160);
}

function safeUrl(value) {
  if (typeof value !== 'string' || !value) return '/chat';
  try {
    const url = new URL(value, self.location.origin);
    if (url.origin !== self.location.origin) return '/chat';
    return url.pathname + url.search + url.hash;
  } catch (error) {
    return '/chat';
  }
}

self.addEventListener('push', (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (error) {
    try {
      payload = { body: event.data ? event.data.text() : '' };
    } catch (inner) {
      payload = {};
    }
  }

  const kind = typeof payload.kind === 'string' ? payload.kind : 'system';
  const isCall = kind === 'call';
  const title = safeText(payload.title, 'BreadGram', 80);
  const body = safeText(payload.body, isCall ? 'Incoming call' : 'You have a new notification', 180);
  const options = {
    body,
    icon: safeUrl(payload.icon) === '/chat' ? '/static/images/breadgram-icon.png' : payload.icon,
    badge: payload.badge || '/static/images/breadgram-badge.png',
    tag: safeText(payload.tag, 'breadgram-' + kind, 80),
    renotify: true,
    timestamp: Number.isFinite(payload.timestamp) ? payload.timestamp : Date.now(),
    data: { url: safeUrl(payload.url), kind, callId: payload.call_id || '' },
    requireInteraction: Boolean(payload.requireInteraction) || isCall,
    silent: payload.silent === true,
    vibrate: isCall ? [200, 100, 200, 100, 200] : [90],
  };
  if (Array.isArray(payload.actions) && payload.actions.length && 'actions' in Notification.prototype) {
    options.actions = payload.actions
      .filter((action) => action && typeof action.action === 'string')
      .slice(0, 2)
      .map((action) => ({ action: action.action.slice(0, 40), title: safeText(action.title, 'Open', 40) }));
  }

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const target = new URL(safeUrl(data.url), self.location.origin).href;

  event.waitUntil((async () => {
    const clientList = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const sameOrigin = clientList.filter((client) => client.url.startsWith(self.location.origin));
    for (const client of sameOrigin) {
      if ('focus' in client) {
        await client.focus();
        if ('navigate' in client && data.url) {
          try { await client.navigate(target); } catch (error) { /* cross-document navigation may be blocked */ }
        }
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});

self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil((async () => {
    try {
      const response = await fetch('/vapid-public-key', { credentials: 'same-origin' });
      if (!response.ok) return;
      const data = await response.json();
      const key = data && data.data && data.data.public_key;
      if (!key) return;
      const applicationServerKey = self.base64ToUint8Array(key);
      const subscription = await self.registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey,
      });
      await fetch('/api/push/subscribe', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subscription }),
      });
    } catch (error) {
      // The next page load re-registers the subscription.
    }
  })());
});

self.base64ToUint8Array = function base64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
  const raw = self.atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) output[i] = raw.charCodeAt(i);
  return output;
};

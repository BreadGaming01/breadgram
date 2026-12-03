/* Breadgram — Web Push client.
 * Registers the service worker, manages the browser subscription and keeps
 * the server's copy of it in sync. The permission prompt only ever appears
 * after the user presses a button.
 */
(function () {
  'use strict';

  var DISMISS_KEY = 'breadgram.pushBannerDismissed';
  var state = { supported: false, registration: null, subscription: null, server: null };

  function el(id) { return document.getElementById(id); }

  function jsonFetch(url, options) {
    return fetch(url, Object.assign({ credentials: 'same-origin', headers: { 'Content-Type': 'application/json' } }, options || {}))
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          if (!response.ok || body.ok === false) {
            var error = new Error((body.error && body.error.message) || body.message || 'Request failed');
            error.status = response.status;
            error.body = body;
            throw error;
          }
          return body.data || body;
        });
      });
  }

  function urlBase64ToUint8Array(base64String) {
    var padding = '='.repeat((4 - (base64String.length % 4)) % 4);
    var base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
    var raw = window.atob(base64);
    var output = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) output[i] = raw.charCodeAt(i);
    return output;
  }

  function detectSupport() {
    state.supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
    return state.supported;
  }

  function registerWorker() {
    if (!detectSupport()) return Promise.resolve(null);
    if (state.registration) return Promise.resolve(state.registration);
    return navigator.serviceWorker.register('/sw.js', { scope: '/' })
      .then(function (registration) { state.registration = registration; return registration; });
  }

  function currentSubscription() {
    return registerWorker().then(function (registration) {
      if (!registration) return null;
      return registration.pushManager.getSubscription();
    });
  }

  function syncToServer(subscription) {
    if (!subscription) return Promise.resolve(null);
    return jsonFetch('/api/push/subscribe', {
      method: 'POST',
      body: JSON.stringify({ subscription: subscription.toJSON() })
    });
  }

  function subscribe() {
    return registerWorker()
      .then(function (registration) {
        if (!registration) throw new Error('This browser does not support push notifications.');
        return jsonFetch('/vapid-public-key').then(function (data) {
          var key = data.public_key;
          if (!key) throw new Error('Push notifications are not configured on this server.');
          return registration.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: urlBase64ToUint8Array(key)
          });
        });
      })
      .then(function (subscription) {
        state.subscription = subscription;
        return syncToServer(subscription).then(function () { return subscription; });
      });
  }

  // Chrome and Safari never settle requestPermission() when the prompt is
  // dismissed without a choice, which would leave the button spinning forever.
  function requestPermission() {
    return new Promise(function (resolve, reject) {
      var settled = false;
      var timer = setTimeout(function () {
        if (settled) return;
        settled = true;
        reject(new Error('The browser did not answer. Allow notifications in the site settings, then press Enable push again.'));
      }, 25000);
      Notification.requestPermission().then(function (result) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(result);
      }, function (error) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(error);
      });
    });
  }

  function enable() {
    if (!detectSupport()) {
      return Promise.reject(new Error('This browser does not support push notifications. On iPhone, add BreadGram to your Home Screen first.'));
    }
    var permission = Notification.permission;
    var ask = permission === 'granted' ? Promise.resolve(permission) : requestPermission();
    return ask.then(function (result) {
      if (result !== 'granted') {
        var error = new Error('Notifications were blocked. Allow them in your browser site settings and try again.');
        error.code = 'denied';
        throw error;
      }
      return subscribe();
    });
  }

  function disable() {
    return currentSubscription().then(function (subscription) {
      if (!subscription) return { removed: 0 };
      var endpoint = subscription.endpoint;
      return subscription.unsubscribe().catch(function () { return true; }).then(function () {
        return jsonFetch('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint: endpoint }) });
      });
    });
  }

  function refreshStatus() {
    return jsonFetch('/api/push/status').then(function (data) {
      state.server = data;
      return data;
    });
  }

  /* ------------------------------------------------------------------ UI */

  function setStatusText(text, tone) {
    var node = el('pushStatusText');
    if (!node) return;
    node.textContent = text;
    node.dataset.tone = tone || '';
  }

  function paint(data) {
    var enabledBtn = el('pushEnableBtn');
    var disableBtn = el('pushDisableBtn');
    var testBtn = el('pushTestBtn');
    var banner = el('pushBanner');
    var permission = detectSupport() ? Notification.permission : 'unsupported';

    if (permission === 'unsupported') {
      setStatusText('This browser cannot receive push notifications.', 'warn');
    } else if (!data.configured) {
      setStatusText('Push is not configured on this server yet.', 'warn');
    } else if (permission === 'denied') {
      setStatusText('Blocked in your browser settings. Allow notifications for this site, then try again.', 'warn');
    } else if (permission === 'granted' && data.devices > 0) {
      setStatusText('Enabled on ' + data.devices + ' device' + (data.devices === 1 ? '' : 's') + '. Notifications arrive even when this tab is closed.', 'ok');
    } else if (permission === 'granted') {
      setStatusText('Permission granted — finish setup to receive notifications.', '');
    } else {
      setStatusText('Turn on push to get messages and calls when BreadGram is closed.', '');
    }

    if (enabledBtn) enabledBtn.hidden = permission === 'granted' && data.devices > 0;
    if (disableBtn) disableBtn.hidden = !(permission === 'granted' && data.devices > 0);
    if (testBtn) testBtn.hidden = data.devices === 0;

    var preview = el('pushPreview');
    if (preview && data.preferences) preview.checked = !!data.preferences.message_preview;

    if (banner) {
      var dismissed = false;
      try { dismissed = localStorage.getItem(DISMISS_KEY) === '1'; } catch (error) { dismissed = false; }
      var show = data.configured && permission === 'default' && data.devices === 0 && !dismissed;
      banner.hidden = !show;
    }
  }

  function refresh() {
    return refreshStatus().then(paint).catch(function (error) {
      if (error.status !== 401) setStatusText(error.message, 'warn');
    });
  }

  function toast(message, tone) {
    if (window.B && typeof window.B.toast === 'function') { window.B.toast(message, tone || 'info'); return; }
    if (window.Breadgram && typeof window.Breadgram.toast === 'function') { window.Breadgram.toast(message, tone || 'info'); }
  }

  function bind() {
    var enableBtn = el('pushEnableBtn');
    var disableBtn = el('pushDisableBtn');
    var testBtn = el('pushTestBtn');
    var bannerBtn = el('pushBannerEnable');
    var dismissBtn = el('pushBannerDismiss');
    var preview = el('pushPreview');

    function doEnable() {
      setStatusText('Requesting permission…', '');
      enable()
        .then(function () { toast('Push notifications enabled.', 'success'); return refresh(); })
        .catch(function (error) {
          toast(error.message, 'error');
          // Re-read the real permission state so the panel never stays stuck
          // on "Requesting permission…".
          refresh();
        });
    }

    if (enableBtn) enableBtn.addEventListener('click', doEnable);
    if (bannerBtn) bannerBtn.addEventListener('click', doEnable);

    if (disableBtn) {
      disableBtn.addEventListener('click', function () {
        disable()
          .then(function () { toast('Push notifications turned off for this device.', 'success'); return refresh(); })
          .catch(function (error) { toast(error.message, 'error'); });
      });
    }

    if (testBtn) {
      testBtn.addEventListener('click', function () {
        testBtn.disabled = true;
        jsonFetch('/api/push/test', { method: 'POST', body: '{}' })
          .then(function (data) {
            toast(data.delivered ? 'Test notification sent to ' + data.delivered + ' device(s).' : 'The push service rejected the test.', data.delivered ? 'success' : 'error');
          })
          .catch(function (error) { toast(error.message, 'error'); })
          .finally(function () { testBtn.disabled = false; });
      });
    }

    if (dismissBtn) {
      dismissBtn.addEventListener('click', function () {
        try { localStorage.setItem(DISMISS_KEY, '1'); } catch (error) { /* private mode */ }
        var banner = el('pushBanner');
        if (banner) banner.hidden = true;
      });
    }

    if (preview) {
      preview.addEventListener('change', function () {
        jsonFetch('/api/push/preferences', {
          method: 'POST',
          body: JSON.stringify({ message_preview: preview.checked })
        }).then(function () { toast('Notification previews updated.', 'success'); })
          .catch(function (error) { toast(error.message, 'error'); });
      });
    }
  }

  function boot() {
    if (!detectSupport()) {
      paint({ configured: false, devices: 0, preferences: {} });
      return;
    }
    registerWorker()
      .then(function () {
        return currentSubscription().then(function (subscription) {
          state.subscription = subscription;
          // Re-send an existing subscription so the server recovers if its
          // JSON file was restored from a backup or the endpoint rotated.
          if (subscription && Notification.permission === 'granted') {
            return syncToServer(subscription).catch(function () { return null; });
          }
          return null;
        });
      })
      .catch(function () { /* registration failures surface in settings */ })
      .then(refresh);
  }

  window.BreadgramPush = {
    enable: enable,
    disable: disable,
    refresh: refresh,
    status: refreshStatus,
    supported: detectSupport
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { bind(); boot(); });
  } else {
    bind();
    boot();
  }
})();

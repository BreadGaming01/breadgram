/* ==========================================================================
   Breadgram — client application
   Vanilla JS. No framework. All user data is inserted with textContent.
   ========================================================================== */

(function () {
  'use strict';

  /* ------------------------------------------------------------------ boot */

  var boot = JSON.parse(document.getElementById('bootstrap').textContent);
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  var state = {
    user: boot.user,
    token: boot.token,
    config: boot.config || {},
    conversations: [],
    messages: new Map(),
    activeId: null,
    activeConv: null,
    users: new Map(),
    typing: new Map(),
    replyTo: null,
    filter: 'all',
    query: '',
    selecting: false,
    selection: new Set(),
    socket: null,
    connected: false,
    loading: new Set(),
    previews: new Map(),
    hasMore: new Map(),
    sound: true,
    desktop: true,
    typingSent: 0,
    typingTimer: null,
    lastSync: 0
  };
  state.users.set(boot.user.id, boot.user);

  /* --------------------------------------------------------------- helpers */

  function el(tag, props) {
    var node = document.createElement(tag);
    var attrs = props || {};
    Object.keys(attrs).forEach(function (key) {
      var value = attrs[key];
      if (value === null || value === undefined || value === false) return;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'html') node.innerHTML = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key.slice(0, 2) === 'on' && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key in node) node[key] = value;
      else node.setAttribute(key, value);
    });
    for (var i = 2; i < arguments.length; i++) {
      append(node, arguments[i]);
    }
    return node;
  }

  function append(node, child) {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) { child.forEach(function (c) { append(node, c); }); return; }
    node.appendChild(child.nodeType ? child : document.createTextNode(String(child)));
  }

  function icon(name, extraClass) {
    return '<svg class="icon' + (extraClass ? ' ' + extraClass : '') + '" aria-hidden="true"><use href="#i-' + name + '"></use></svg>';
  }

  function api(path, options) {
    var opts = options || {};
    var init = { method: opts.method || 'GET', credentials: 'same-origin', headers: { Accept: 'application/json' } };
    if (opts.form) {
      init.body = opts.form;
    } else if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    init.headers.Authorization = 'Bearer ' + state.token;

    return fetch(path, init).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (payload) {
        if (!response.ok || !payload || payload.ok === false) {
          var error = new Error((payload && payload.error && payload.error.message) || 'Request failed (' + response.status + ')');
          error.status = response.status;
          error.fields = payload && payload.error && payload.error.fields;
          error.code = payload && payload.error && payload.error.code;
          if (response.status === 401) {
            window.location.href = '/login';
          }
          throw error;
        }
        return payload.data;
      });
    });
  }

  var AVATAR_COLORS = ['#0e7c6b', '#3a6ea5', '#8a5a9e', '#a2632c', '#4a7a4a', '#a04a5a', '#2f6f78', '#6b5aa8'];

  function colorFor(id) {
    var hash = 0;
    for (var i = 0; i < id.length; i++) hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
    return AVATAR_COLORS[hash % AVATAR_COLORS.length];
  }

  function initials(name) {
    var parts = String(name || '?').trim().split(/\s+/).slice(0, 2);
    return parts.map(function (p) { return p.charAt(0).toUpperCase(); }).join('') || '?';
  }

  function avatarSrc(user) {
    if (!user) return '';
    if (user.avatar_url) return user.avatar_url;
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96">' +
      '<rect width="96" height="96" fill="' + colorFor(user.id) + '"/>' +
      '<text x="48" y="49" font-family="-apple-system,Segoe UI,Roboto,sans-serif" font-size="36" font-weight="600" fill="#ffffff" text-anchor="middle" dominant-baseline="middle">' +
      initials(user.display_name) + '</text></svg>';
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }

  function setAvatar(img, user) {
    if (!img) return;
    img.src = avatarSrc(user);
    img.alt = user ? user.display_name : '';
  }

  function parseDate(value) {
    if (!value) return new Date();
    return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : value + 'Z');
  }

  var timeFmt = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
  var dateFmt = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' });

  function formatTime(value) {
    return timeFmt.format(parseDate(value));
  }

  function dayKey(value) {
    var d = parseDate(value);
    return d.getFullYear() + '-' + d.getMonth() + '-' + d.getDate();
  }

  function dayLabel(value) {
    var d = parseDate(value);
    var now = new Date();
    var a = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var b = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    var diff = Math.round((a - b) / 86400000);
    if (diff === 0) return 'Today';
    if (diff === 1) return 'Yesterday';
    if (diff > 1 && diff < 7) return d.toLocaleDateString(undefined, { weekday: 'long' });
    return d.toLocaleDateString(undefined, {
      day: 'numeric',
      month: 'long',
      year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric'
    });
  }

  function shortStamp(value) {
    if (!value) return '';
    var d = parseDate(value);
    var now = new Date();
    var a = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var b = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    var diff = Math.round((a - b) / 86400000);
    if (diff === 0) return formatTime(value);
    if (diff === 1) return 'Yesterday';
    if (diff < 7) return d.toLocaleDateString(undefined, { weekday: 'short' });
    return dateFmt.format(d);
  }

  function lastSeenText(user) {
    if (!user) return 'offline';
    if (user.in_call) return 'in a call';
    if (user.online) return 'online';
    if (!user.last_seen) return 'offline';
    var mins = Math.floor((Date.now() - parseDate(user.last_seen).getTime()) / 60000);
    if (mins < 1) return 'last seen just now';
    if (mins < 60) return 'last seen ' + mins + 'm ago';
    var hours = Math.floor(mins / 60);
    if (hours < 24) return 'last seen ' + hours + 'h ago';
    var days = Math.floor(hours / 24);
    if (days === 1) return 'last seen yesterday';
    if (days < 7) return 'last seen ' + days + 'd ago';
    return 'last seen ' + dateFmt.format(parseDate(user.last_seen));
  }

  function bytes(size) {
    if (!size && size !== 0) return '';
    if (size < 1024) return size + ' B';
    if (size < 1024 * 1024) return (size / 1024).toFixed(size < 10240 ? 1 : 0) + ' KB';
    return (size / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function extOf(name) {
    var m = String(name || '').match(/\.([a-z0-9]+)$/i);
    return m ? m[1].toUpperCase() : 'FILE';
  }

  function uid() {
    return 'c_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  function toast(message, kind, timeout) {
    var map = { error: 'alert', success: 'check-circle', info: 'info' };
    var node = el('div', { class: 'toast toast--' + (kind || 'info'), html: icon(map[kind] || 'info') });
    node.appendChild(el('span', { class: 'toast__text', text: message }));
    $('#toasts').appendChild(node);
    setTimeout(function () {
      node.classList.add('is-leaving');
      setTimeout(function () { node.remove(); }, 240);
    }, timeout || 4200);
  }

  /* ---------------------------------------------------------- modals/menus */

  var confirmResolve = null;

  function openModal(modal) {
    if (!modal) return;
    modal.hidden = false;
    var focusable = modal.querySelector('input:not([type=hidden]), textarea, button');
    if (focusable) setTimeout(function () { focusable.focus(); }, 60);
  }

  function closeModal(modal) {
    if (!modal) return;
    modal.hidden = true;
    if (modal.id === 'confirmModal' && confirmResolve) {
      var resolve = confirmResolve;
      confirmResolve = null;
      resolve(false);
    }
  }

  function confirmDialog(opts) {
    var modal = $('#confirmModal');
    $('#confirmTitle').textContent = opts.title || 'Are you sure?';
    $('#confirmText').textContent = opts.text || '';
    var ok = $('#confirmOk');
    ok.textContent = opts.ok || 'Confirm';
    ok.className = 'btn ' + (opts.danger === false ? 'btn--primary' : 'btn--danger');
    modal.hidden = false;
    return new Promise(function (resolve) {
      confirmResolve = resolve;
      ok.onclick = function () {
        confirmResolve = null;
        modal.hidden = true;
        resolve(true);
      };
    });
  }

  function closeAllPopovers() {
    ['#attachMenu', '#emojiPop', '#msgMenu', '#selfMenu'].forEach(function (sel) {
      var node = $(sel);
      if (node) node.hidden = true;
    });
  }

  function positionPopover(node, anchor, align) {
    var rect = anchor.getBoundingClientRect();
    var width = node.offsetWidth || 280;
    var left = align === 'right' ? rect.right - width : rect.left;
    left = Math.max(10, Math.min(left, window.innerWidth - width - 10));
    node.style.left = left + 'px';
    var spaceBelow = window.innerHeight - rect.bottom;
    if (spaceBelow < node.offsetHeight + 16) {
      node.style.top = Math.max(10, rect.top - node.offsetHeight - 8) + 'px';
    } else {
      node.style.top = rect.bottom + 8 + 'px';
    }
  }

  /* ------------------------------------------------------------- rendering */

  function mergeConversation(summary) {
    if (!summary) return;
    if (summary.peer) state.users.set(summary.peer.id, summary.peer);
    var index = state.conversations.findIndex(function (c) { return c.id === summary.id; });
    if (index >= 0) state.conversations[index] = summary;
    else state.conversations.push(summary);
    if (state.activeId === summary.id) state.activeConv = summary;
    sortConversations();
  }

  function sortConversations() {
    state.conversations.sort(function (a, b) {
      if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
      return String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
    });
  }

  function convAvatar(conv) {
    if (!conv) return {};
    if (conv.type === 'group') {
      return { id: conv.id, display_name: conv.title || 'Group', avatar_url: conv.avatar_url };
    }
    return conv.peer || { id: conv.id, display_name: conv.title || 'Unknown', username: '' };
  }

  function typingUsers(convId) {
    var entry = state.typing.get(convId);
    if (!entry) return [];
    return Object.keys(entry.users).map(function (key) { return entry.users[key]; });
  }

  function typingLabel(convId) {
    var names = typingUsers(convId).map(function (user) {
      return String(user.name || 'Someone').split(' ')[0];
    });
    if (!names.length) return '';
    if (names.length === 1) return names[0] + ' is typing…';
    if (names.length === 2) return names[0] + ' and ' + names[1] + ' are typing…';
    return names.length + ' people are typing…';
  }

  function tickIcon(status) {
    if (status === 'sending') return '<span class="ticks">' + icon('clock') + '</span>';
    if (status === 'read') return '<span class="ticks ticks--read">' + icon('check-double') + '</span>';
    if (status === 'delivered') return '<span class="ticks">' + icon('check-double') + '</span>';
    return '<span class="ticks">' + icon('check') + '</span>';
  }

  function conversationPreview(conv) {
    var msg = conv.last_message;
    if (!msg) return { text: 'No messages yet', prefix: '' };
    var prefix = '';
    if (msg.mine) prefix = tickIcon(msg.status);
    var text;
    if (msg.deleted) text = 'This message was deleted';
    else if (msg.type === 'image') text = 'Photo';
    else if (msg.type === 'video') text = 'Video';
    else if (msg.type === 'audio') text = 'Voice message';
    else if (msg.type === 'file') text = (msg.attachment && msg.attachment.original_name) || 'Document';
    else text = msg.content || '';
    return { text: text, prefix: prefix };
  }

  function renderConversations() {
    var list = $('#convList');
    var query = state.query.toLowerCase();
    var items = state.conversations.filter(function (conv) {
      if (state.filter === 'unread' && !(conv.unread > 0)) return false;
      if (!query) return true;
      var person = convAvatar(conv);
      var title = (conv.title || person.display_name || '').toLowerCase();
      var username = (person.username || '').toLowerCase();
      return title.indexOf(query) >= 0 || username.indexOf(query) >= 0 ||
        (conv.last_message && (conv.last_message.content || '').toLowerCase().indexOf(query) >= 0);
    });
    items.sort(function (a, b) {
      if (!!b.pinned !== !!a.pinned) return b.pinned ? 1 : -1;
      return String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
    });

    list.replaceChildren();
    if (!items.length) {
      var empty = el('div', { class: 'list-empty' });
      empty.appendChild(el('p', {
        class: 'list-empty__title',
        text: state.conversations.length ? 'Nothing matches' : 'No conversations yet'
      }));
      empty.appendChild(el('p', {
        class: 'list-empty__text',
        text: state.conversations.length ? 'Try another name or filter.' : 'Start one with the compose button above.'
      }));
      list.appendChild(empty);
    }

    items.forEach(function (conv) {
      var person = convAvatar(conv);
      var preview = conversationPreview(conv);
      var typing = typingUsers(conv.id).length > 0;
      var isGroup = conv.type === 'group';

      var row = el('button', {
        class: 'conv' + (conv.id === state.activeId ? ' is-active' : '') + (typing ? ' conv--typing' : ''),
        type: 'button',
        role: 'listitem',
        dataset: { id: conv.id }
      });

      var wrap = el('span', { class: 'avatar-wrap' });
      var img = el('img', { class: 'avatar' + (isGroup ? ' avatar--group' : ''), alt: '' });
      setAvatar(img, person);
      wrap.appendChild(img);
      if (!isGroup) {
        var dot = el('span', { class: 'dot' + (person.online ? ' dot--online' : '') });
        wrap.appendChild(dot);
      }
      row.appendChild(wrap);

      var body = el('span', { class: 'conv__body' });
      var top = el('span', { class: 'conv__top' });
      var nameWrap = el('span', { class: 'conv__namewrap' });
      if (conv.pinned) nameWrap.appendChild(el('span', { class: 'conv__pin', html: icon('pin'), title: 'Pinned' }));
      nameWrap.appendChild(el('strong', { class: 'conv__name', text: conv.title || person.display_name }));
      top.appendChild(nameWrap);
      var timeWrap = el('span', { class: 'conv__timewrap' });
      if (conv.muted) timeWrap.appendChild(el('span', { class: 'conv__muted', html: icon('bell-off'), title: 'Muted' }));
      timeWrap.appendChild(el('time', { class: 'conv__time', text: shortStamp(conv.updated_at) }));
      top.appendChild(timeWrap);
      body.appendChild(top);

      var bottom = el('span', { class: 'conv__bottom' });
      var previewNode = el('span', {
        class: 'conv__preview' + (conv.unread > 0 ? ' conv__preview--unread' : '')
      });
      if (typing) {
        previewNode.textContent = typingLabel(conv.id);
        previewNode.classList.add('conv__preview--typing');
      } else {
        if (preview.prefix) previewNode.insertAdjacentHTML('beforeend', preview.prefix);
        previewNode.appendChild(el('span', { class: 'conv__preview-text', text: preview.text }));
      }
      bottom.appendChild(previewNode);
      if (conv.unread > 0) bottom.appendChild(el('span', { class: 'badge', text: conv.unread > 99 ? '99+' : conv.unread }));
      body.appendChild(bottom);
      row.appendChild(body);

      row.addEventListener('click', function () { openConversation(conv.id); });
      row.addEventListener('contextmenu', function (event) {
        event.preventDefault();
        if (window.BreadgramFeatures) window.BreadgramFeatures.openChatMenu(conv, event.clientX, event.clientY);
      });
      list.appendChild(row);
    });
  }

  function updateUnreadTitle() {
    var total = state.conversations.reduce(function (sum, c) { return sum + (c.unread || 0); }, 0);
    document.title = total > 0 ? '(' + total + ') Breadgram' : 'Breadgram';
  }

  function visibleMessages() {
    var list = state.messages.get(state.activeId) || [];
    return list.filter(function (m) { return !m.hidden; });
  }

  function sameGroup(a, b) {
    if (!a || !b) return false;
    if (a.sender_id !== b.sender_id) return false;
    if (dayKey(a.created_at) !== dayKey(b.created_at)) return false;
    if (a.deleted || b.deleted) return false;
    return parseDate(b.created_at) - parseDate(a.created_at) < 5 * 60 * 1000;
  }

  function emptyConversation() {
    return el('div', { class: 'list-empty', style: 'margin:auto;text-align:center' },
      el('p', { class: 'list-empty__title', text: 'No messages yet' }),
      el('p', { class: 'list-empty__text', text: 'Say hello — your first message starts the conversation.' })
    );
  }

  function linkify(text) {
    var fragment = document.createDocumentFragment();
    var re = /((?:https?:\/\/|www\.)[^\s<>"']+)/gi;
    var last = 0;
    var match;
    while ((match = re.exec(text)) !== null) {
      if (match.index > last) fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
      var raw = match[0].replace(/[.,;:!?)]+$/, '');
      var trailing = match[0].slice(raw.length);
      var href = /^www\./i.test(raw) ? 'https://' + raw : raw;
      var anchor = el('a', { href: href, text: raw, target: '_blank', rel: 'noopener noreferrer' });
      fragment.appendChild(anchor);
      if (trailing) fragment.appendChild(document.createTextNode(trailing));
      last = match.index + match[0].length;
    }
    if (last < text.length) fragment.appendChild(document.createTextNode(text.slice(last)));
    return fragment;
  }

  function firstUrl(text) {
    var m = String(text || '').match(/(?:https?:\/\/|www\.)[^\s<>"']+/i);
    if (!m) return null;
    var url = m[0].replace(/[.,;:!?)]+$/, '');
    return /^www\./i.test(url) ? 'https://' + url : url;
  }

  function renderAttachment(msg) {
    var att = msg.attachment;
    if (!att) return null;
    var wrap = el('div', { class: 'attach' });

    if (msg.type === 'image') {
      var button = el('button', { class: 'attach-image', type: 'button', 'aria-label': 'Open image' });
      button.appendChild(el('img', { src: att.url, alt: att.original_name || 'Image', loading: 'lazy' }));
      button.addEventListener('click', function () { openLightbox(att.url, att.original_name, 'image'); });
      wrap.appendChild(button);
    } else if (msg.type === 'video') {
      wrap.appendChild(el('video', {
        class: 'attach-video',
        src: att.url,
        controls: true,
        preload: 'metadata',
        playsinline: true
      }));
    } else if (msg.type === 'audio') {
      wrap.appendChild(voicePlayer(att));
    } else {
      var card = el('a', {
        class: 'file-card',
        href: att.url,
        download: att.original_name || '',
        target: '_blank',
        rel: 'noopener noreferrer'
      });
      var iconWrap = el('span', { class: 'file-card__icon', html: icon('file') });
      card.appendChild(iconWrap);
      var body = el('span', { class: 'file-card__body' });
      body.appendChild(el('strong', { text: att.original_name || 'Document' }));
      body.appendChild(el('small', { text: extOf(att.original_name) + ' · ' + bytes(att.size) }));
      card.appendChild(body);
      card.appendChild(el('span', { class: 'file-card__dl', html: icon('download') }));
      wrap.appendChild(card);
    }
    return wrap;
  }

  function pseudoWave(seed, size) {
    var out = [];
    var hash = 0;
    var text = String(seed || 'voice');
    for (var i = 0; i < text.length; i++) hash = (hash * 31 + text.charCodeAt(i)) % 100000;
    for (var j = 0; j < size; j++) {
      hash = (hash * 1103515245 + 12345) % 2147483648;
      out.push(18 + Math.abs(hash % 78));
    }
    return out;
  }

  function voicePlayer(att) {
    var audio = el('audio', { src: att.url, preload: 'metadata' });
    var bars = (att.waveform && att.waveform.length) ? att.waveform : pseudoWave(att.filename || att.url, 48);
    var wave = el('div', { class: 'voice__wave', role: 'slider', 'aria-label': 'Seek in voice message' });
    var barNodes = bars.map(function (value) {
      var bar = el('span', { class: 'voice__bar' });
      bar.style.height = Math.max(3, Math.round(Number(value) * 0.30)) + 'px';
      wave.appendChild(bar);
      return bar;
    });
    var playBtn = el('button', { class: 'voice__play', type: 'button', 'aria-label': 'Play voice message', html: icon('play') });
    var time = el('span', { class: 'voice__time', text: '0:00' });
    var speed = el('button', { class: 'voice__speed', type: 'button', title: 'Playback speed', text: '1x' });
    var download = el('a', {
      class: 'voice__dl',
      href: att.url,
      download: att.original_name || 'voice-message.webm',
      title: 'Download',
      html: icon('download')
    });

    function fmt(sec) {
      if (!isFinite(sec)) return '0:00';
      var m = Math.floor(sec / 60);
      var s = Math.floor(sec % 60);
      return m + ':' + (s < 10 ? '0' : '') + s;
    }

    function paint(pct) {
      var upto = Math.round(barNodes.length * pct);
      barNodes.forEach(function (bar, index) { bar.classList.toggle('is-played', index < upto); });
    }

    var speeds = [1, 1.5, 2];
    var speedIndex = 0;
    speed.addEventListener('click', function () {
      speedIndex = (speedIndex + 1) % speeds.length;
      audio.playbackRate = speeds[speedIndex];
      speed.textContent = speeds[speedIndex] + 'x';
    });

    playBtn.addEventListener('click', function () {
      if (audio.paused) {
        $$('audio').forEach(function (other) {
          if (other !== audio) { other.pause(); }
        });
        audio.play().catch(function () { toast('Could not play this recording.', 'error'); });
      } else {
        audio.pause();
      }
    });
    audio.addEventListener('play', function () { playBtn.innerHTML = icon('pause'); });
    audio.addEventListener('pause', function () { playBtn.innerHTML = icon('play'); });
    audio.addEventListener('loadedmetadata', function () {
      if (att.duration) time.textContent = fmt(att.duration);
      else time.textContent = fmt(audio.duration);
    });
    if (att.duration) time.textContent = fmt(att.duration);
    audio.addEventListener('timeupdate', function () {
      var pct = audio.duration ? (audio.currentTime / audio.duration) : 0;
      paint(pct);
      time.textContent = fmt(audio.currentTime);
    });
    audio.addEventListener('ended', function () {
      paint(0);
      time.textContent = fmt(audio.duration || att.duration || 0);
    });
    wave.addEventListener('click', function (event) {
      var rect = wave.getBoundingClientRect();
      if (audio.duration) {
        audio.currentTime = ((event.clientX - rect.left) / rect.width) * audio.duration;
        paint((event.clientX - rect.left) / rect.width);
      }
    });

    return el('div', { class: 'voice' }, playBtn, wave, el('div', { class: 'voice__side' }, time, speed), download, audio);
  }

  function messageEl(msg, grouped, last) {
    if (msg.type === 'system') {
      var system = el('div', { class: 'msg-system', dataset: { id: msg.id } });
      system.appendChild(el('span', { text: msg.content }));
      return system;
    }

    var isGroup = state.activeConv && state.activeConv.type === 'group';
    var wrapper = el('div', {
      class: 'msg ' + (msg.mine ? 'msg--out' : 'msg--in') +
        (grouped ? ' msg--grouped' : '') + (last ? ' msg--last' : ''),
      dataset: { id: msg.id, clientId: msg.client_id || '' }
    });

    var check = el('button', { class: 'msg__check', type: 'button', 'aria-label': 'Select message' });
    check.addEventListener('click', function (event) {
      event.stopPropagation();
      toggleSelection(msg.id);
    });
    wrapper.appendChild(check);

    var row = el('div', { class: 'msg__row' });

    if (isGroup && !msg.mine && !grouped) {
      var avatar = el('img', { class: 'msg__avatar', alt: '' });
      setAvatar(avatar, msg.sender || {});
      avatar.addEventListener('click', function (event) {
        event.stopPropagation();
        if (window.BreadgramFeatures) window.BreadgramFeatures.openProfile(msg.sender_id);
      });
      row.appendChild(avatar);
    } else if (isGroup && !msg.mine) {
      row.appendChild(el('span', { class: 'msg__avatar msg__avatar--spacer' }));
    }

    var bubble = el('div', { class: 'bubble' + (msg.deleted ? ' bubble--deleted' : '') });

    if (isGroup && !msg.mine && !grouped) {
      bubble.appendChild(el('span', { class: 'bubble__sender', text: (msg.sender && msg.sender.display_name) || 'Member' }));
    }
    if (msg.forwarded) {
      bubble.appendChild(el('span', { class: 'bubble__fwd', text: 'Forwarded' }));
    }
    if (msg.pinned) {
      bubble.appendChild(el('span', { class: 'bubble__pinned', html: icon('pin') + '<span>Pinned</span>' }));
    }

    if (msg.reply_to) {
      var quote = el('div', { class: 'bubble__quote', title: 'Jump to quoted message' });
      quote.appendChild(el('strong', { text: msg.reply_to.sender_name }));
      quote.appendChild(el('span', { text: msg.reply_to.snippet }));
      quote.addEventListener('click', function () { scrollToMessage(msg.reply_to.id); });
      bubble.appendChild(quote);
    }

    if (msg.deleted) {
      var deleted = el('div', { class: 'bubble__text', html: icon('alert') });
      deleted.appendChild(document.createTextNode('This message was deleted'));
      bubble.appendChild(deleted);
    } else {
      var attachment = renderAttachment(msg);
      if (attachment) bubble.appendChild(attachment);

      if (msg.content) {
        var text = el('div', { class: 'bubble__text' + (attachment ? ' attach-caption' : '') });
        text.appendChild(linkify(msg.content));
        bubble.appendChild(text);
      }
    }

    var meta = el('div', { class: 'bubble__meta' });
    if (msg.edited_at && !msg.deleted) meta.appendChild(el('span', { class: 'bubble__edited', text: 'edited' }));
    meta.appendChild(el('span', { class: 'bubble__time', text: formatTime(msg.created_at) }));
    if (msg.mine && !msg.deleted) {
      if (isGroup && msg.read_count) {
        meta.insertAdjacentHTML('beforeend', tickIcon(msg.status));
        meta.appendChild(el('span', { class: 'bubble__reads', text: String(msg.read_count) }));
      } else {
        meta.insertAdjacentHTML('beforeend', tickIcon(msg.status));
      }
    }
    if (!state.selecting) {
      var menuBtn = el('button', { class: 'bubble__menu', type: 'button', 'aria-label': 'Message actions', html: icon('more') });
      menuBtn.addEventListener('click', function (event) {
        event.stopPropagation();
        openMessageMenu(msg, menuBtn);
      });
      meta.appendChild(menuBtn);
    }
    bubble.appendChild(meta);

    bubble.addEventListener('dblclick', function () { startReply(msg); });
    bubble.addEventListener('click', function () {
      if (state.selecting) toggleSelection(msg.id);
    });

    var column = el('div', { class: 'msg__col' });
    column.appendChild(bubble);
    if (msg.reactions && msg.reactions.length) column.appendChild(reactionBar(msg));
    row.appendChild(column);
    wrapper.appendChild(row);

    if (!msg.deleted && msg.type === 'text' && msg.content) {
      var url = firstUrl(msg.content);
      if (url) attachPreview(bubble, url);
    }
    return wrapper;
  }

  function attachPreview(bubble, url) {
    if (state.previews.has(url)) {
      var cached = state.previews.get(url);
      if (cached) bubble.appendChild(previewNode(cached));
      return;
    }
    state.previews.set(url, null);
    api('/api/link-preview?url=' + encodeURIComponent(url))
      .then(function (data) {
        state.previews.set(url, data.preview || null);
        if (data.preview) bubble.appendChild(previewNode(data.preview));
      })
      .catch(function () { /* link previews are optional */ });
  }

  function previewNode(preview) {
    var node = el('a', {
      class: 'link-preview',
      href: preview.url,
      target: '_blank',
      rel: 'noopener noreferrer'
    });
    if (preview.image) {
      node.appendChild(el('span', { class: 'link-preview__img', style: 'background-image:url("' + preview.image.replace(/"/g, '%22') + '")' }));
    }
    var body = el('span', { class: 'link-preview__body' });
    body.appendChild(el('small', { text: preview.site || '' }));
    body.appendChild(el('strong', { text: preview.title || preview.url }));
    if (preview.description) body.appendChild(el('span', { text: preview.description }));
    node.appendChild(body);
    return node;
  }

  function scrollToMessage(id) {
    var node = $('.msg[data-id="' + id + '"]');
    if (!node) return;
    node.scrollIntoView({ block: 'center', behavior: 'smooth' });
    var bubble = node.querySelector('.bubble');
    if (bubble) {
      bubble.style.transition = 'box-shadow .3s';
      bubble.style.boxShadow = '0 0 0 2px var(--accent)';
      setTimeout(function () { bubble.style.boxShadow = ''; }, 1200);
    }
  }

  function renderMessages(mode) {
    var list = $('#messages');
    var nearBottom = isNearBottom();
    var previousHeight = list.scrollHeight;
    var previousTop = list.scrollTop;

    list.replaceChildren();
    var messages = visibleMessages();

    if (!messages.length) {
      list.appendChild(emptyConversation());
      return;
    }

    var previous = null;
    messages.forEach(function (msg, index) {
      var day = dayKey(msg.created_at);
      if (!previous || dayKey(previous.created_at) !== day) {
        list.appendChild(el('div', { class: 'day-sep', text: dayLabel(msg.created_at) }));
        previous = null;
      }
      var next = messages[index + 1];
      var grouped = sameGroup(previous, msg);
      var last = !next || !sameGroup(msg, next);
      list.appendChild(messageEl(msg, grouped, last));
      previous = msg;
    });

    if (mode === 'preserve') {
      list.scrollTop = previousTop + (list.scrollHeight - previousHeight);
    } else if (mode === 'bottom' || (mode === 'auto' && nearBottom)) {
      stickBottom = true;
      pinToBottom();
      setTimeout(pinToBottom, 120);
      setTimeout(pinToBottom, 450);
    } else {
      list.scrollTop = previousTop;
    }
    updateScrollButton();
  }

  var stickBottom = true;
  var pinObserver = null;

  function pinToBottom() {
    if (!stickBottom) return;
    var list = $('#messages');
    if (list) list.scrollTop = list.scrollHeight;
  }

  function watchPinnedContent() {
    if (pinObserver || !window.MutationObserver) return;
    pinObserver = new MutationObserver(function () { requestAnimationFrame(pinToBottom); });
    pinObserver.observe($('#messages'), { childList: true, subtree: true });
  }

  function isNearBottom() {
    var list = $('#messages');
    return list.scrollHeight - list.scrollTop - list.clientHeight < 90;
  }

  function updateScrollButton() {
    var button = $('#scrollBottom');
    button.hidden = isNearBottom();
  }

  /* ------------------------------------------------------------- open chat */

  function findConversation(id) {
    return state.conversations.find(function (c) { return c.id === id; });
  }

  function openConversation(id) {
    var conv = findConversation(id);
    if (!conv) return;
    state.activeId = id;
    state.activeConv = conv;
    state.replyTo = null;
    hideReplyBar();
    cancelSelection(true);

    $('#chatEmpty').hidden = true;
    $('#chatView').hidden = false;
    $('#app').classList.add('is-chatting');
    $('#messageInput').focus({ preventScroll: true });
    renderConversations();
    updateHeader();

    if (!state.messages.has(id)) {
      $('#messages').replaceChildren(el('div', { class: 'list-empty', style: 'margin:auto' },
        el('p', { class: 'list-empty__text', text: 'Loading messages…' })));
      state.loading.add(id);
      api('/api/messages?conversation_id=' + encodeURIComponent(id))
        .then(function (data) {
          state.messages.set(id, data.messages || []);
          state.hasMore.set(id, !!data.has_more);
          if (state.activeId === id) renderMessages('bottom');
        })
        .catch(function (error) {
          toast(error.message, 'error');
          state.messages.set(id, []);
          if (state.activeId === id) renderMessages('bottom');
        })
        .then(function () { state.loading.delete(id); });
    } else {
      renderMessages('bottom');
    }

    markRead();
    refreshPinnedBar();
    if (!$('#infoPanel').hidden) refreshInfoPanel();
  }

  function refreshPinnedBar() {
    var bar = $('#pinnedBar');
    var conv = state.activeConv;
    if (!bar || !conv) { if (bar) bar.hidden = true; return; }
    api('/api/conversations/' + encodeURIComponent(conv.id) + '/pins')
      .then(function (data) {
        var pinned = (data.pinned || [])[0];
        if (!pinned) { bar.hidden = true; return; }
        $('#pinnedText').textContent = (pinned.content || 'Attachment').slice(0, 90);
        bar.hidden = false;
        $('#pinnedText').onclick = function () { scrollToMessage(pinned.id); };
      })
      .catch(function () { bar.hidden = true; });
  }

  function updateHeader() {
    var conv = state.activeConv;
    if (!conv) return;
    var person = convAvatar(conv);
    setAvatar($('#peerAvatar'), person);
    $('#peerName').textContent = conv.title || person.display_name || 'Conversation';
    $('#peerDot').hidden = conv.type === 'group' || !(conv.peer && conv.peer.online);
    $('#peerAvatar').classList.toggle('avatar--group', conv.type === 'group');
    var infoBtn = $('#peerInfoBtn');
    infoBtn.setAttribute('aria-label', conv.type === 'group' ? 'Group info' : 'Contact info');
    infoBtn.title = conv.type === 'group' ? 'Group info' : 'Contact info';
    refreshPeerStatus();
  }

  function refreshPeerStatus() {
    var conv = state.activeConv;
    if (!conv) return;
    var label = typingLabel(conv.id);
    var status = $('#peerStatus');
    var indicator = $('#typingIndicator');
    if (label) {
      status.textContent = label;
      status.classList.add('is-typing');
      $('#typingText').textContent = label.replace('…', '');
      indicator.hidden = false;
    } else {
      status.classList.remove('is-typing');
      if (conv.type === 'group') {
        var count = (conv.group && conv.group.member_count) || 1;
        status.textContent = count + (count === 1 ? ' member' : ' members');
      } else {
        status.textContent = lastSeenText(conv.peer);
      }
      indicator.hidden = true;
    }
    if (conv.peer) $('#peerDot').hidden = conv.type === 'group' || !conv.peer.online;
  }

  function markRead() {
    var id = state.activeId;
    if (!id) return;
    var conv = findConversation(id);
    if (conv && conv.unread) {
      conv.unread = 0;
      renderConversations();
      updateUnreadTitle();
    }
    if (document.hidden) return;
    if (state.connected) state.socket.emit('conversation:read', { conversation_id: id });
    else api('/api/messages/read', { method: 'POST', body: { conversation_id: id } }).catch(function () {});
  }

  function loadOlderMessages() {
    var id = state.activeId;
    if (!id || !state.hasMore.get(id) || state.loading.has(id)) return;
    var list = state.messages.get(id) || [];
    var first = list.filter(function (m) { return String(m.id).indexOf('tmp_') !== 0; })[0];
    if (!first) return;
    state.loading.add(id);
    api('/api/messages?conversation_id=' + encodeURIComponent(id) + '&before=' + encodeURIComponent(first.created_at))
      .then(function (data) {
        if (!data.messages.length) { state.hasMore.set(id, false); return; }
        state.messages.set(id, data.messages.concat(list));
        state.hasMore.set(id, !!data.has_more);
        if (state.activeId === id) renderMessages('preserve');
      })
      .catch(function (error) { toast(error.message, 'error'); })
      .then(function () { state.loading.delete(id); });
  }

  /* ---------------------------------------------------------------- socket */

  function setConnection(online) {
    state.connected = online;
    var node = $('#connState');
    node.classList.toggle('is-offline', !online);
    node.querySelector('.conn__label').textContent = online ? 'Connected' : 'Reconnecting';
    node.title = online ? 'Real-time connection active' : 'Connection lost — messages will sync when restored';
  }

  function connectSocket() {
    var socket = io({
      auth: { token: state.token },
      transports: ['websocket', 'polling'],
      reconnection: true,
      reconnectionDelay: 800,
      reconnectionDelayMax: 6000
    });
    state.socket = socket;

    socket.on('connect', function () {
      setConnection(true);
      sync();
    });
    socket.on('disconnect', function () { setConnection(false); });
    socket.on('connect_error', function () { setConnection(false); });

    socket.on('ready', function (data) {
      if (data.user) { state.user = Object.assign({}, state.user, data.user); paintSelf(); }
      state.conversations = data.conversations || [];
      state.conversations.forEach(function (conv) {
        if (conv.peer) state.users.set(conv.peer.id, conv.peer);
      });
      (data.online_users || []).forEach(function (id) {
        var user = state.users.get(id);
        if (user) user.online = true;
      });
      sortConversations();
      renderConversations();
      updateUnreadTitle();
      if (state.activeId) {
        state.activeConv = findConversation(state.activeId) || state.activeConv;
        updateHeader();
      }
      var params = new URLSearchParams(window.location.search);
      var wanted = params.get('c');
      var target = wanted && state.conversations.some(function (c) { return c.id === wanted; }) ? wanted : null;
      if (!state.activeId && (target || (state.conversations.length && window.innerWidth > 820))) {
        openConversation(target || state.conversations[0].id);
      }
      if (params.get('panel') === 'info' && state.activeId) {
        var panel = $('#infoPanel');
        if (panel.hidden) $('#peerInfoBtn').click();
      }
    });

    socket.on('message:new', onMessageNew);
    socket.on('message:status', onMessageStatus);
    socket.on('message:deleted', onMessageDeleted);
    socket.on('message:error', function (payload) {
      var temp = findTemp(payload.client_id);
      if (temp) temp.status = 'error';
      renderMessages('keep');
      toast(payload.error || 'Message could not be sent.', 'error');
    });
    socket.on('conversation:update', function (payload) {
      if (payload.conversation) {
        mergeConversation(payload.conversation);
        renderConversations();
        updateUnreadTitle();
        updateHeader();
      }
    });
    socket.on('typing', onTyping);
    socket.on('presence:update', onPresence);
    socket.on('profile:update', onProfileUpdate);
    socket.on('read:receipt', function (payload) {
      if (!payload || !payload.group) return;
      var list = state.messages.get(payload.conversation_id);
      if (list) {
        list.forEach(function (msg) {
          if ((payload.message_ids || []).indexOf(msg.id) >= 0) {
            msg.read_count = (msg.read_count || 0) + 1;
            msg.status = 'read';
          }
        });
        if (state.activeId === payload.conversation_id) renderMessages('keep');
      }
    });
    socket.on('message:update', function (payload) {
      if (!payload.message) return;
      var list = state.messages.get(payload.message.conversation_id);
      if (list) {
        var found = false;
        list.forEach(function (item, index) {
          if (item.id === payload.message.id) { list[index] = payload.message; found = true; }
        });
        if (!found) list.push(payload.message);
        if (state.activeId === payload.message.conversation_id) renderMessages('keep');
      }
      var conv = findConversation(payload.message.conversation_id);
      if (conv && conv.last_message && conv.last_message.id === payload.message.id) {
        conv.last_message = payload.message;
        renderConversations();
      }
    });
    socket.on('conversation:new', function (payload) {
      if (payload.conversation) {
        mergeConversation(payload.conversation);
        renderConversations();
        updateUnreadTitle();
      }
      if (window.BreadgramFeatures) window.BreadgramFeatures.onConversationNew(payload);
    });
    socket.on('group:update', function (payload) {
      if (payload.conversation) {
        mergeConversation(payload.conversation);
        renderConversations();
        updateHeader();
      }
      if (window.BreadgramFeatures) window.BreadgramFeatures.onGroupUpdate(payload);
    });
    socket.on('group:removed', function (payload) {
      state.conversations = state.conversations.filter(function (c) { return c.id !== payload.conversation_id; });
      if (state.activeId === payload.conversation_id) {
        state.activeId = null;
        state.activeConv = null;
        $('#chatView').hidden = true;
        $('#chatEmpty').hidden = false;
        $('#app').classList.remove('is-chatting');
      }
      renderConversations();
      toast('You were removed from the group.', 'error');
    });
    socket.on('group:deleted', function (payload) {
      state.conversations = state.conversations.filter(function (c) { return c.id !== payload.conversation_id; });
      if (state.activeId === payload.conversation_id) {
        state.activeId = null;
        state.activeConv = null;
        $('#chatView').hidden = true;
        $('#chatEmpty').hidden = false;
        $('#app').classList.remove('is-chatting');
      }
      renderConversations();
      toast('This group was deleted.', 'error');
    });
    socket.on('notification', function (payload) {
      if (window.BreadgramFeatures) window.BreadgramFeatures.onNotification(payload);
    });
    socket.on('status:new', function () {
      if (window.BreadgramFeatures) window.BreadgramFeatures.onStatusSignal();
    });
    socket.on('status:viewed', function (payload) {
      if (window.BreadgramFeatures) window.BreadgramFeatures.onStatusViewed(payload);
    });
    socket.on('session:end', function () { window.location.href = '/login'; });

    if (window.BreadgramCalls) {
      window.BreadgramCalls.init({
        socket: socket,
        config: state.config,
        userId: function () { return state.user.id; },
        me: function () { return state.user; },
        getPeer: function () { return state.activeConv ? state.activeConv.peer : null; },
        getConversationId: function () { return state.activeId; },
        avatarSrc: avatarSrc,
        toast: toast,
        onCallState: function (busy) {
          state.inCall = busy;
          document.body.classList.toggle('in-call', !!busy);
        }
      });
    }
  }

  function findTemp(clientId) {
    if (!clientId) return null;
    var found = null;
    state.messages.forEach(function (list) {
      var match = list.find(function (m) { return m.client_id === clientId && String(m.id).indexOf('tmp_') === 0; });
      if (match) found = match;
    });
    return found;
  }

  function onMessageNew(payload) {
    var msg = payload.message;
    if (!msg) return;
    mergeConversation(payload.conversation);

    var list = state.messages.get(msg.conversation_id);
    if (!list) { list = []; state.messages.set(msg.conversation_id, list); }
    var existing = list.findIndex(function (m) { return m.id === msg.id; });
    if (existing >= 0) {
      list[existing] = msg;
    } else {
      var tempIndex = msg.client_id
        ? list.findIndex(function (m) { return m.client_id === msg.client_id && String(m.id).indexOf('tmp_') === 0; })
        : -1;
      if (tempIndex >= 0) list[tempIndex] = msg;
      else list.push(msg);
    }

    if (msg.conversation_id === state.activeId) {
      renderMessages(msg.mine ? 'bottom' : 'auto');
      markRead();
    }
    if (!msg.mine) {
      if (state.connected) state.socket.emit('message:delivered', { message_ids: [msg.id] });
      if (document.hidden || msg.conversation_id !== state.activeId) {
        notify(msg, payload.conversation);
        playSound();
      }
    }
    renderConversations();
    updateUnreadTitle();
    if (state.activeId === msg.conversation_id) updateHeader();
  }

  function onMessageStatus(payload) {
    var list = state.messages.get(payload.conversation_id);
    if (list) {
      var changed = false;
      list.forEach(function (msg) {
        if (payload.message_ids.indexOf(msg.id) >= 0) {
          if (msg.status !== payload.status) { msg.status = payload.status; changed = true; }
        }
      });
      if (changed && payload.conversation_id === state.activeId) renderMessages('keep');
    }
    var conv = findConversation(payload.conversation_id);
    if (conv && conv.last_message && payload.message_ids.indexOf(conv.last_message.id) >= 0) {
      conv.last_message.status = payload.status;
      renderConversations();
    }
  }

  function onMessageDeleted(payload) {
    var list = state.messages.get(payload.conversation_id);
    if (!list) return;
    if (payload.scope === 'all') {
      list.forEach(function (msg) {
        if (msg.id === payload.message_id) {
          msg.deleted = true;
          msg.content = '';
          msg.attachment = null;
        }
      });
    } else {
      var index = list.findIndex(function (m) { return m.id === payload.message_id; });
      if (index >= 0) list.splice(index, 1);
    }
    if (payload.conversation_id === state.activeId) renderMessages('keep');
  }

  function onTyping(payload) {
    var convId = payload.conversation_id;
    var entry = state.typing.get(convId) || { users: {}, timers: {} };
    state.typing.set(convId, entry);
    if (entry.timers[payload.user_id]) clearTimeout(entry.timers[payload.user_id]);
    if (payload.typing) {
      entry.users[payload.user_id] = { name: payload.display_name || 'Someone' };
      entry.timers[payload.user_id] = setTimeout(function () {
        delete entry.users[payload.user_id];
        delete entry.timers[payload.user_id];
        if (!Object.keys(entry.users).length) state.typing.delete(convId);
        renderConversations();
        refreshPeerStatus();
      }, 4500);
    } else {
      delete entry.users[payload.user_id];
      delete entry.timers[payload.user_id];
      if (!Object.keys(entry.users).length) state.typing.delete(convId);
    }
    renderConversations();
    refreshPeerStatus();
  }

  function onPresence(payload) {
    var user = state.users.get(payload.user_id) || { id: payload.user_id };
    Object.assign(user, { online: payload.online, last_seen: payload.last_seen, in_call: payload.in_call });
    state.users.set(payload.user_id, user);
    state.conversations.forEach(function (conv) {
      if (conv.peer && conv.peer.id === payload.user_id) {
        conv.peer.online = payload.online;
        conv.peer.last_seen = payload.last_seen;
        conv.peer.in_call = payload.in_call;
      }
    });
    renderConversations();
    refreshPeerStatus();
    if (window.BreadgramCalls) window.BreadgramCalls.onPresence(payload);
  }

  function onProfileUpdate(payload) {
    if (!payload.user) return;
    var user = payload.user;
    state.users.set(user.id, user);
    if (user.id === state.user.id) {
      state.user = Object.assign({}, state.user, user);
      paintSelf();
      fillSettings();
    }
    state.conversations.forEach(function (conv) {
      if (conv.peer && conv.peer.id === user.id) conv.peer = Object.assign({}, conv.peer, user);
    });
    renderConversations();
    updateHeader();
  }

  /* --------------------------------------------------------------- sending */

  function snippetOf(msg) {
    if (!msg) return '';
    if (msg.deleted) return 'This message was deleted';
    if (msg.type === 'image') return 'Photo';
    if (msg.type === 'video') return 'Video';
    if (msg.type === 'audio') return 'Voice message';
    if (msg.type === 'file') return (msg.attachment && msg.attachment.original_name) || 'Document';
    var text = (msg.content || '').replace(/\n/g, ' ');
    return text.length > 120 ? text.slice(0, 120) + '…' : text;
  }

  function sendMessage(options) {
    if (!state.activeId) return;
    var payload = {
      conversation_id: state.activeId,
      type: options.type || 'text',
      content: options.content || '',
      attachment: options.attachment || null,
      reply_to: state.replyTo ? state.replyTo.id : null,
      client_id: uid()
    };
    var reply = state.replyTo;

    var list = state.messages.get(state.activeId);
    if (!list) { list = []; state.messages.set(state.activeId, list); }
    var temp = {
      id: 'tmp_' + payload.client_id,
      conversation_id: payload.conversation_id,
      sender_id: state.user.id,
      mine: true,
      type: payload.type,
      content: payload.content,
      attachment: payload.attachment,
      status: 'sending',
      created_at: new Date().toISOString(),
      client_id: payload.client_id,
      reply_to: reply ? { id: reply.id, sender_name: reply.sender_name, snippet: reply.snippet } : null,
      deleted: false
    };
    list.push(temp);
    renderMessages('bottom');

    state.replyTo = null;
    hideReplyBar();

    if (state.connected) {
      state.socket.emit('message:send', payload);
    } else {
      api('/api/messages/send', { method: 'POST', body: payload })
        .then(function (data) {
          var index = list.indexOf(temp);
          if (index >= 0) list[index] = data.message;
          mergeConversation(data.conversation);
          renderMessages('auto');
          renderConversations();
        })
        .catch(function (error) {
          temp.status = 'error';
          renderMessages('keep');
          toast(error.message, 'error');
        });
    }
  }

  function submitComposer() {
    var input = $('#messageInput');
    var text = input.value.trim();
    if (!text) {
      startRecording();
      return;
    }
    var limit = state.config.max_message_chars || 8000;
    if (text.length > limit) { toast('Message is too long.', 'error'); return; }
    sendMessage({ type: 'text', content: text });
    input.value = '';
    autoGrow();
    updateSendButton();
    stopTypingSignal();
  }

  function autoGrow() {
    var input = $('#messageInput');
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 132) + 'px';
  }

  function updateSendButton() {
    var input = $('#messageInput');
    var hasText = input.value.trim().length > 0;
    var button = $('#sendBtn');
    button.disabled = false;
    button.classList.toggle('is-empty', !hasText);
    button.setAttribute('aria-label', hasText ? 'Send message' : 'Record a voice message');
  }

  function emitTyping(on) {
    if (!state.connected || !state.activeId) return;
    state.socket.emit(on ? 'typing:start' : 'typing:stop', { conversation_id: state.activeId });
  }

  function stopTypingSignal() {
    clearTimeout(state.typingTimer);
    state.typingTimer = null;
    state.typingSent = 0;
    emitTyping(false);
  }

  function onComposerInput() {
    autoGrow();
    updateSendButton();
    var input = $('#messageInput');
    if (!state.activeId) return;
    var now = Date.now();
    if (input.value.trim() && now - state.typingSent > 1800) {
      state.typingSent = now;
      emitTyping(true);
    }
    clearTimeout(state.typingTimer);
    state.typingTimer = setTimeout(function () {
      state.typingSent = 0;
      emitTyping(false);
    }, 2500);
  }

  function startReply(msg) {
    if (state.selecting) return;
    var name = msg.mine ? 'You' : ((state.activeConv.peer && state.activeConv.peer.display_name) || 'Them');
    state.replyTo = { id: msg.id, sender_name: name, snippet: snippetOf(msg) };
    $('#replyBarLabel').textContent = 'Replying to ' + name;
    $('#replyBarText').textContent = snippetOf(msg);
    $('#replyBar').hidden = false;
    $('#messageInput').focus();
  }

  function hideReplyBar() {
    state.replyTo = null;
    $('#replyBar').hidden = true;
    $('#replyBarText').textContent = '';
  }

  /* ------------------------------------------------------------- selection */

  function updateSelectionCount() {
    $('#selectionCount').textContent = state.selection.size + ' selected';
    $('#selectionDelete').disabled = state.selection.size === 0;
  }

  function startSelection(id) {
    state.selecting = true;
    state.selection.clear();
    if (id) state.selection.add(id);
    $('#app').classList.add('is-selecting');
    $('#selectionBar').hidden = false;
    updateSelectionCount();
    renderMessages('keep');
  }

  function cancelSelection(silent) {
    if (!state.selecting && !silent) return;
    state.selecting = false;
    state.selection.clear();
    $('#app').classList.remove('is-selecting');
    $('#selectionBar').hidden = true;
    if (!silent) renderMessages('keep');
  }

  function reactionBar(msg) {
    var bar = el('div', { class: 'reactions' });
    msg.reactions.forEach(function (item) {
      var chip = el('button', {
        class: 'reaction' + (item.mine ? ' reaction--mine' : ''),
        type: 'button',
        title: item.mine ? 'Remove your reaction' : 'React ' + item.emoji
      });
      chip.appendChild(el('span', { text: item.emoji }));
      if (item.count > 1) {
        chip.appendChild(el('span', { class: 'reaction__count', text: String(item.count) }));
      }
      chip.addEventListener('click', function (event) {
        event.stopPropagation();
        toggleReaction(msg, item.emoji);
      });
      bar.appendChild(chip);
    });
    return bar;
  }

  function toggleReaction(msg, emoji) {
    api('/api/messages/' + msg.id + '/reaction', { method: 'POST', body: { emoji: emoji } })
      .then(function (data) {
        var list = state.messages.get(state.activeId) || [];
        var target = list.find(function (m) { return m.id === msg.id; });
        if (target) target.reactions = data.reactions;
        renderMessages('keep');
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function toggleSelection(id) {
    if (state.selection.has(id)) state.selection.delete(id);
    else state.selection.add(id);
    var node = $('.msg[data-id="' + id + '"]');
    if (node) node.classList.toggle('is-selected', state.selection.has(id));
    updateSelectionCount();
  }

  function deleteSelection() {
    var ids = Array.from(state.selection);
    if (!ids.length) return;
    confirmDialog({
      title: 'Delete ' + ids.length + ' message' + (ids.length > 1 ? 's' : '') + '?',
      text: 'They will be removed from your view only. The other person keeps their copy.',
      ok: 'Delete'
    }).then(function (ok) {
      if (!ok) return;
      api('/api/messages/delete', { method: 'POST', body: { ids: ids } })
        .then(function () {
          var list = state.messages.get(state.activeId) || [];
          ids.forEach(function (id) {
            var index = list.findIndex(function (m) { return m.id === id; });
            if (index >= 0) list.splice(index, 1);
          });
          cancelSelection();
          renderMessages('keep');
          renderConversations();
          toast('Messages deleted for you.', 'success');
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  /* --------------------------------------------------------- message menu */

  function openMessageMenu(msg, anchor) {
    var menu = $('#msgMenu');
    menu.replaceChildren();

    function item(label, iconName, handler, danger) {
      var button = el('button', {
        class: 'menu__item' + (danger ? ' menu__item--danger' : ''),
        type: 'button',
        role: 'menuitem',
        html: icon(iconName)
      });
      button.appendChild(el('span', { text: label }));
      button.addEventListener('click', function () { menu.hidden = true; handler(); });
      menu.appendChild(button);
    }

    if (!msg.deleted) {
      var quick = el('div', { class: 'menu__reactions' });
      (state.config.reactions || ['👍', '❤️', '😂', '😮', '😢', '🙏']).forEach(function (emoji) {
        var bubble = el('button', { class: 'menu__emoji', type: 'button', text: emoji, title: 'React ' + emoji });
        bubble.addEventListener('click', function () {
          menu.hidden = true;
          toggleReaction(msg, emoji);
        });
        quick.appendChild(bubble);
      });
      menu.appendChild(quick);
      menu.appendChild(el('div', { class: 'menu__sep' }));
    }

    if (!msg.deleted) item('Reply', 'reply', function () { startReply(msg); });
    if (!msg.deleted && msg.mine && msg.type === 'text') {
      item('Edit', 'edit', function () { editMessage(msg); });
    }
    if (!msg.deleted && (msg.content || msg.attachment)) {
      item('Forward', 'forward', function () {
        if (window.BreadgramFeatures) window.BreadgramFeatures.openForward(msg);
      });
    }
    if (!msg.deleted) {
      item('Copy', 'copy', function () { copyMessage(msg); });
      item(msg.pinned ? 'Unpin' : 'Pin', 'pin', function () { setPinned(msg, !msg.pinned); });
      item(msg.starred ? 'Remove star' : 'Star', 'star', function () { setStarred(msg, !msg.starred); });
    }
    item('Select', 'check-circle', function () { startSelection(msg.id); });
    item('Delete for me', 'trash', function () { deleteMessage(msg, 'me'); }, true);
    if (msg.mine && !msg.deleted) {
      menu.appendChild(el('div', { class: 'menu__sep' }));
      item('Delete for everyone', 'trash', function () { deleteMessage(msg, 'all'); }, true);
    }

    menu.hidden = false;
    positionPopover(menu, anchor, 'right');
  }

  function editMessage(msg) {
    promptText('Edit message', msg.content).then(function (text) {
      if (!text || text === msg.content) return;
      api('/api/messages/' + encodeURIComponent(msg.id), { method: 'PATCH', body: { content: text } })
        .then(function (data) {
          var list = state.messages.get(state.activeId) || [];
          list.forEach(function (item) {
            if (item.id === msg.id) {
              item.content = data.message.content;
              item.edited_at = data.message.edited_at;
            }
          });
          renderMessages('keep');
          toast('Message updated.', 'success', 1800);
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  function setPinned(msg, pinned) {
    api('/api/messages/' + encodeURIComponent(msg.id) + '/pin', { method: 'POST', body: { pinned: pinned } })
      .then(function () {
        msg.pinned = pinned;
        var list = state.messages.get(state.activeId) || [];
        list.forEach(function (item) { if (item.id === msg.id) item.pinned = pinned; });
        renderMessages('keep');
        toast(pinned ? 'Message pinned.' : 'Message unpinned.', 'success', 1800);
        if (window.BreadgramFeatures) window.BreadgramFeatures.refreshPinned();
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function setStarred(msg, starred) {
    api('/api/messages/' + encodeURIComponent(msg.id) + '/star', { method: 'POST', body: { starred: starred } })
      .then(function () {
        msg.starred = starred;
        toast(starred ? 'Added to starred messages.' : 'Removed from starred.', 'success', 1800);
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function promptText(title, value) {
    return new Promise(function (resolve) {
      var modal = $('#promptModal');
      var input = $('#promptInput');
      var form = $('#promptForm');
      $('#promptTitle').textContent = title;
      input.value = value || '';
      var settled = false;

      function finish(result) {
        if (settled) return;
        settled = true;
        closeModal(modal);
        resolve(result);
      }

      form.onsubmit = function (event) {
        event.preventDefault();
        var text = input.value.trim();
        if (!text) return;
        finish(text);
      };
      $('#promptCancel').onclick = function () { finish(null); };
      openModal(modal);
      setTimeout(function () { input.focus(); input.select(); }, 60);
    });
  }

  function copyMessage(msg) {
    var text = msg.content || (msg.attachment ? msg.attachment.url : '');
    var absolute = /^https?:/.test(text) ? text : window.location.origin + text;
    var value = msg.content ? msg.content : absolute;
    var done = function () { toast('Copied to clipboard.', 'success', 2200); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(value).then(done).catch(fallback);
    } else fallback();

    function fallback() {
      var area = el('textarea', { value: value, style: 'position:fixed;opacity:0' });
      document.body.appendChild(area);
      area.select();
      try { document.execCommand('copy'); done(); } catch (e) { toast('Could not copy.', 'error'); }
      area.remove();
    }
  }

  function deleteMessage(msg, scope) {
    if (String(msg.id).indexOf('tmp_') === 0) return;
    confirmDialog({
      title: scope === 'all' ? 'Delete for everyone?' : 'Delete this message?',
      text: scope === 'all'
        ? 'This message will be removed for both of you.'
        : 'This message will be removed from your view only.',
      ok: 'Delete'
    }).then(function (ok) {
      if (!ok) return;
      api('/api/messages/' + encodeURIComponent(msg.id) + '?scope=' + scope, { method: 'DELETE' })
        .then(function () {
          var list = state.messages.get(state.activeId) || [];
          if (scope === 'all') {
            msg.deleted = true;
            msg.content = '';
            msg.attachment = null;
          } else {
            var index = list.indexOf(msg);
            if (index >= 0) list.splice(index, 1);
          }
          renderMessages('keep');
          renderConversations();
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  /* --------------------------------------------------------------- uploads */

  var uploadQueue = Promise.resolve();
  var activeUpload = null;

  function handleFiles(files) {
    Array.prototype.forEach.call(files, function (file) {
      uploadQueue = uploadQueue.then(function () { return uploadAndSend(file); });
    });
  }

  function uploadAndSend(file, meta) {
    var limitMb = state.config.max_upload_mb || 32;
    if (file.size > limitMb * 1024 * 1024) {
      toast('"' + file.name + '" is larger than ' + limitMb + ' MB.', 'error');
      return Promise.resolve();
    }
    if (!state.activeId) {
      toast('Open a conversation first.', 'error');
      return Promise.resolve();
    }

    var bar = $('#uploadBar');
    bar.hidden = false;
    $('#uploadName').textContent = file.name;
    $('#uploadSize').textContent = bytes(file.size);
    $('#uploadProgress').style.width = '0%';
    var thumb = $('#uploadThumb');
    thumb.replaceChildren();
    if (/^image\//.test(file.type)) {
      var preview = el('img', { alt: '' });
      preview.src = URL.createObjectURL(file);
      thumb.appendChild(preview);
    } else {
      thumb.innerHTML = icon('file');
    }

    return new Promise(function (resolve) {
      var xhr = new XMLHttpRequest();
      activeUpload = xhr;
      xhr.open('POST', '/api/upload');
      xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
      xhr.upload.onprogress = function (event) {
        if (event.lengthComputable) {
          $('#uploadProgress').style.width = Math.round((event.loaded / event.total) * 100) + '%';
        }
      };
      xhr.onload = function () {
        activeUpload = null;
        bar.hidden = true;
        var payload = null;
        try { payload = JSON.parse(xhr.responseText); } catch (e) {}
        if (xhr.status >= 200 && xhr.status < 300 && payload && payload.ok) {
          var attachment = payload.data.attachment;
          var caption = $('#messageInput').value.trim();
          if (caption) {
            $('#messageInput').value = '';
            autoGrow();
            updateSendButton();
            stopTypingSignal();
          }
          var merged = meta ? Object.assign({}, attachment, meta) : attachment;
          if (meta && meta.duration) merged.original_name = attachment.original_name || 'voice-message.webm';
          sendMessage({ type: attachment.kind, attachment: merged, content: caption });
        } else {
          toast((payload && payload.error && payload.error.message) || 'Upload failed.', 'error');
        }
        resolve();
      };
      xhr.onerror = function () {
        activeUpload = null;
        bar.hidden = true;
        toast('Upload failed — check your connection.', 'error');
        resolve();
      };
      xhr.onabort = function () {
        activeUpload = null;
        bar.hidden = true;
        resolve();
      };
      var form = new FormData();
      form.append('file', file);
      xhr.send(form);
    });
  }

  /* --------------------------------------------------------- voice recording */

  var recorder = null;
  var recChunks = [];
  var recStream = null;
  var recTimer = null;
  var recShouldSend = false;
  var recWave = [];
  var recAnalyser = null;
  var recCtx = null;
  var recSampleTimer = null;
  var recStart = 0;

  function paintRecWave() {
    var host = $('#recordingWave');
    if (!host) return;
    host.replaceChildren();
    var recent = recWave.slice(-42);
    recent.forEach(function (value) {
      var bar = el('span', { class: 'rec-bar' });
      bar.style.height = Math.max(3, Math.round(value * 0.32)) + 'px';
      host.appendChild(bar);
    });
  }

  function sampleWave() {
    if (recAnalyser) {
      var data = new Uint8Array(recAnalyser.frequencyBinCount);
      recAnalyser.getByteTimeDomainData(data);
      var sum = 0;
      for (var i = 0; i < data.length; i++) {
        var v = (data[i] - 128) / 128;
        sum += v * v;
      }
      var rms = Math.sqrt(sum / data.length);
      recWave.push(Math.min(100, Math.round(rms * 320)));
    } else {
      recWave.push(20 + Math.round(Math.random() * 40));
    }
    paintRecWave();
  }

  function startRecording() {
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      toast('Voice recording is not supported in this browser.', 'error');
      return;
    }
    if (recorder) return;
    if (!state.activeId) {
      toast('Open a conversation first.', 'error');
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      recStream = stream;
      recChunks = [];
      recWave = [];
      recStart = Date.now();
      var options = {};
      if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) options.mimeType = 'audio/webm;codecs=opus';
      else if (MediaRecorder.isTypeSupported('audio/webm')) options.mimeType = 'audio/webm';
      recorder = new MediaRecorder(stream, options);
      recorder.ondataavailable = function (event) { if (event.data && event.data.size) recChunks.push(event.data); };
      recorder.onstop = finishRecording;
      recorder.start();

      try {
        var Ctx = window.AudioContext || window.webkitAudioContext;
        if (Ctx) {
          recCtx = new Ctx();
          var source = recCtx.createMediaStreamSource(stream);
          recAnalyser = recCtx.createAnalyser();
          recAnalyser.fftSize = 512;
          source.connect(recAnalyser);
        }
      } catch (error) { recAnalyser = null; }
      recSampleTimer = setInterval(sampleWave, 110);

      $('#recordingBar').hidden = false;
      $('#recordingTime').textContent = '0:00';
      $('#sendBtn').classList.add('is-recording');
      paintRecWave();
      recTimer = setInterval(function () {
        var seconds = Math.floor((Date.now() - recStart) / 1000);
        $('#recordingTime').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
      }, 250);
    }).catch(function () {
      toast('Microphone access was blocked. Allow it in your browser settings.', 'error');
    });
  }

  function stopRecording(send) {
    recShouldSend = send;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    clearInterval(recTimer);
    clearInterval(recSampleTimer);
    recTimer = null;
    recSampleTimer = null;
    $('#recordingBar').hidden = true;
    $('#sendBtn').classList.remove('is-recording');
    if (recStream) {
      recStream.getTracks().forEach(function (track) { track.stop(); });
      recStream = null;
    }
    if (recCtx) {
      recCtx.close().catch(function () {});
      recCtx = null;
      recAnalyser = null;
    }
  }

  function finishRecording() {
    var blob = new Blob(recChunks, { type: (recorder && recorder.mimeType) || 'audio/webm' });
    var shouldSend = recShouldSend;
    var duration = Math.max(0, (Date.now() - recStart) / 1000);
    recorder = null;
    recChunks = [];
    if (!shouldSend) return;
    if (blob.size < 1200 || duration < 0.7) {
      toast('That recording was too short.', 'error');
      return;
    }
    var wave = recWave.slice();
    var step = Math.max(1, Math.floor(wave.length / 48));
    var compact = [];
    for (var i = 0; i < wave.length; i += step) compact.push(Math.round(wave[i]));
    pendingVoice = {
      file: new File([blob], 'voice-' + Date.now() + '.webm', { type: blob.type || 'audio/webm' }),
      duration: Math.round(duration * 10) / 10,
      waveform: compact.slice(0, 64)
    };
    showVoicePreview();
  }

  var pendingVoice = null;

  function showVoicePreview() {
    if (!pendingVoice) return;
    var bar = $('#voicePreview');
    var audio = $('#voicePreviewAudio');
    audio.src = URL.createObjectURL(pendingVoice.file);
    $('#voicePreviewTime').textContent = Math.floor(pendingVoice.duration / 60) + ':' +
      String(Math.floor(pendingVoice.duration % 60)).padStart(2, '0');
    var waveHost = $('#voicePreviewWave');
    waveHost.replaceChildren();
    pendingVoice.waveform.forEach(function (value) {
      var barNode = el('span', { class: 'rec-bar' });
      barNode.style.height = Math.max(3, Math.round(value * 0.30)) + 'px';
      waveHost.appendChild(barNode);
    });
    bar.hidden = false;
    $('#voicePreviewPlay').innerHTML = icon('play');
  }

  function discardVoicePreview() {
    var bar = $('#voicePreview');
    var audio = $('#voicePreviewAudio');
    audio.pause();
    audio.removeAttribute('src');
    bar.hidden = true;
    pendingVoice = null;
  }

  function sendVoicePreview() {
    if (!pendingVoice) return;
    if (!state.activeId) return;
    var file = pendingVoice.file;
    var meta = { duration: pendingVoice.duration, waveform: pendingVoice.waveform };
    discardVoicePreview();
    uploadQueue = uploadQueue.then(function () { return uploadAndSend(file, meta); });
  }

  var EMOJIS = ('😀 😃 😄 😁 😆 😅 😂 🙂 😉 😊 😇 🥰 😍 🤩 😘 😗 😚 😙 😋 😛 😜 🤪 😝 🤗 🤭 🤔 ' +
    '🤨 😐 😑 😶 🙄 😏 😣 😥 😮 🤐 😯 😪 😴 😌 😛 🤤 😒 😓 😔 😕 🙃 🤑 😲 🙁 😖 😞 😟 😤 ' +
    '😢 😭 😦 😨 😩 🤯 😬 😰 😱 🥵 🥶 😳 🤪 😵 🤢 🤮 🤧 😷 🤒 🤕 👍 👎 👌 ✌️ 🤞 🤟 🤘 👏 ' +
    '🙌 🙏 💪 👋 🤝 ❤️ 🧡 💛 💚 💙 💜 🖤 🤍 💔 💯 🔥 ✨ 🎉 🎊 🎁 ☕ 🍕 🌙 ☀️ ⭐ 🌈 🚀 ✅ ❌').split(/\s+/);

  function buildEmojiGrid() {
    var grid = $('#emojiGrid');
    grid.replaceChildren();
    EMOJIS.forEach(function (emoji) {
      var button = el('button', { type: 'button', text: emoji, 'aria-label': emoji });
      button.addEventListener('click', function () { insertAtCursor($('#messageInput'), emoji); });
      grid.appendChild(button);
    });
  }

  function insertAtCursor(input, text) {
    var start = input.selectionStart || 0;
    var end = input.selectionEnd || 0;
    var value = input.value;
    input.value = value.slice(0, start) + text + value.slice(end);
    input.selectionStart = input.selectionEnd = start + text.length;
    input.focus();
    onComposerInput();
  }

  /* ---------------------------------------------------------------- lightbox */

  function openLightbox(url, name, kind) {
    var stage = $('#lightboxStage');
    stage.replaceChildren();
    if (kind === 'video') {
      stage.appendChild(el('video', { src: url, controls: true, autoplay: true, playsinline: true }));
    } else {
      stage.appendChild(el('img', { src: url, alt: name || 'Image' }));
    }
    $('#lightboxName').textContent = name || '';
    var link = $('#lightboxDownload');
    link.href = url;
    link.setAttribute('download', name || '');
    $('#lightbox').hidden = false;
  }

  function closeLightbox() {
    $('#lightbox').hidden = true;
    $('#lightboxStage').replaceChildren();
  }

  /* -------------------------------------------------------------- info panel */

  function toggleInfoPanel(force) {
    var panel = $('#infoPanel');
    var open = typeof force === 'boolean' ? force : panel.hidden;
    panel.hidden = !open;
    $('#app').classList.toggle('has-info', open);
    if (open) refreshInfoPanel();
  }

  function updateInfoStatus() {
    var conv = state.activeConv;
    if (!conv || !conv.peer) return;
    var pill = $('#infoStatus');
    pill.textContent = lastSeenText(conv.peer);
    pill.classList.toggle('is-online', !!conv.peer.online);
  }

  function refreshInfoPanel() {
    var conv = state.activeConv;
    if (!conv) return;

    if (conv.type === 'group') {
      $('#contactInfo').hidden = true;
      $('#groupInfo').hidden = false;
      if (window.BreadgramFeatures) window.BreadgramFeatures.renderGroupInfo(conv);
      return;
    }

    $('#contactInfo').hidden = false;
    $('#groupInfo').hidden = true;
    $('#infoPanel .info-panel__head h3').textContent = 'Contact info';

    var peer = conv.peer || {};
    setAvatar($('#infoAvatar'), peer);
    $('#infoName').textContent = peer.display_name || 'Unknown';
    $('#infoUsername').textContent = '@' + (peer.username || '');
    updateInfoStatus();
    $('#infoBio').textContent = peer.bio || 'No bio yet.';
    $('#infoMuteBtn').querySelector('span').textContent = conv.muted ? 'Unmute notifications' : 'Mute notifications';
    $('#infoMuteBtn').querySelector('use').setAttribute('href', conv.muted ? '#i-bell-off' : '#i-bell');
    if (window.BreadgramFeatures) window.BreadgramFeatures.loadGallery(conv.id, '#infoGallery', '#infoGalleryEmpty');

    if (!peer.id) return;
    api('/api/users/' + encodeURIComponent(peer.id)).then(function (data) {
      if (state.activeId !== conv.id) return;
      Object.assign(peer, data.user);
      setAvatar($('#infoAvatar'), peer);
      $('#infoBio').textContent = data.user.bio || 'No bio yet.';
      updateInfoStatus();
    }).catch(function () {});
  }

  /* ---------------------------------------------------------------- settings */

  function fillSettings() {
    var user = state.user;
    setAvatar($('#settingsAvatar'), user);
    setAvatar($('#accountAvatar'), user);
    $('#setDisplayName').value = user.display_name || '';
    $('#setUsername').value = user.username || '';
    $('#setBio').value = user.bio || '';
    $('#bioCount').textContent = (user.bio || '').length + '/160';
    $('#setEmail').value = user.email || '';
    $('#accountName').textContent = user.display_name || '';
    $('#accountHandle').textContent = '@' + (user.username || '');
    $('#accountCreated').textContent = user.created_at
      ? new Date(user.created_at).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' })
      : '—';
    $('#prefDesktop').checked = state.desktop;
    $('#prefSound').checked = state.sound;
    paintThemeCards();
  }

  function paintThemeCards() {
    var theme = document.documentElement.dataset.theme;
    $$('.theme-card').forEach(function (card) {
      card.classList.toggle('is-active', card.dataset.themeChoice === theme);
    });
  }

  function applyTheme(theme, persist) {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('breadgram-theme', theme); } catch (e) {}
    paintThemeCards();
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', theme === 'dark' ? '#0d1512' : '#0e7c6b');
    if (persist) {
      api('/api/users/profile', { method: 'PATCH', body: { theme: theme } }).catch(function () {});
    }
  }

  function saveProfile(event) {
    event.preventDefault();
    var body = {
      display_name: $('#setDisplayName').value.trim(),
      username: $('#setUsername').value.trim(),
      bio: $('#setBio').value.trim()
    };
    clearFieldErrors($('#profileForm'));
    api('/api/users/profile', { method: 'PATCH', body: body })
      .then(function (data) {
        state.user = Object.assign({}, state.user, data.user);
        paintSelf();
        fillSettings();
        toast('Profile updated.', 'success');
      })
      .catch(function (error) {
        showFieldErrors($('#profileForm'), error.fields);
        toast(error.message, 'error');
      });
  }

  function clearFieldErrors(form) {
    $$('.field__error', form).forEach(function (node) { node.hidden = true; node.textContent = ''; });
    $$('[aria-invalid]', form).forEach(function (node) { node.removeAttribute('aria-invalid'); });
  }

  function showFieldErrors(form, fields) {
    if (!fields) return;
    Object.keys(fields).forEach(function (name) {
      var node = form.querySelector('[data-error-for="' + name + '"]');
      var input = form.querySelector('[name="' + name + '"]') || form.querySelector('#' + name);
      if (node) { node.textContent = fields[name]; node.hidden = false; }
      if (input) input.setAttribute('aria-invalid', 'true');
    });
  }

  function uploadAvatar(file) {
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) { toast('Profile pictures must be under 4 MB.', 'error'); return; }
    var form = new FormData();
    form.append('avatar', file);
    api('/api/users/profile/avatar', { method: 'POST', form: form })
      .then(function (data) {
        state.user = Object.assign({}, state.user, data.user);
        paintSelf();
        fillSettings();
        toast('Profile picture updated.', 'success');
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  /* -------------------------------------------------------------- new chat */

  var searchTimer = null;

  function searchUsers(query) {
    api('/api/users/search?q=' + encodeURIComponent(query))
      .then(function (data) {
        var results = $('#userResults');
        results.replaceChildren();
        $('#userResultsEmpty').hidden = data.users.length > 0;
        data.users.forEach(function (user) {
          var row = el('button', { class: 'conv', type: 'button' });
          var wrap = el('span', { class: 'avatar-wrap' });
          var img = el('img', { class: 'avatar', alt: '' });
          setAvatar(img, user);
          wrap.appendChild(img);
          if (user.online) wrap.appendChild(el('span', { class: 'dot dot--online' }));
          row.appendChild(wrap);
          var body = el('span', { class: 'conv__body' });
          body.appendChild(el('strong', { class: 'conv__name', text: user.display_name }));
          body.appendChild(el('span', { class: 'conv__preview', text: '@' + user.username + (user.online ? ' · online' : '') }));
          row.appendChild(body);
          row.addEventListener('click', function () { startConversation(user); });
          results.appendChild(row);
        });
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function startConversation(user) {
    api('/api/conversations', { method: 'POST', body: { user_id: user.id } })
      .then(function (data) {
        mergeConversation(data.conversation);
        state.users.set(user.id, data.conversation.peer || user);
        closeModal($('#newChatModal'));
        renderConversations();
        openConversation(data.conversation.id);
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  /* -------------------------------------------------------- notifications */

  function notify(msg, conv) {
    if (!state.desktop || !('Notification' in window) || Notification.permission !== 'granted') return;
    if (conv && conv.muted) return;
    if (!document.hidden) return;
    var peer = (conv && conv.peer) || {};
    var body = msg.type === 'text' ? (msg.content || '').slice(0, 140)
      : msg.type === 'image' ? 'Sent a photo'
      : msg.type === 'video' ? 'Sent a video'
      : msg.type === 'audio' ? 'Sent a voice message'
      : 'Sent a document';
    try {
      var notification = new Notification(peer.display_name || 'New message', {
        body: body,
        tag: msg.conversation_id,
        icon: avatarSrc(peer)
      });
      notification.onclick = function () {
        window.focus();
        openConversation(msg.conversation_id);
        notification.close();
      };
    } catch (e) { /* notifications are best-effort */ }
  }

  var audioContext = null;
  function playSound() {
    if (!state.sound) return;
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audioContext = audioContext || new Ctx();
      if (audioContext.state === 'suspended') audioContext.resume();
      var now = audioContext.currentTime;
      var osc = audioContext.createOscillator();
      var gain = audioContext.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(720, now);
      osc.frequency.exponentialRampToValueAtTime(880, now + 0.09);
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(0.05, now + 0.012);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.22);
      osc.connect(gain);
      gain.connect(audioContext.destination);
      osc.start(now);
      osc.stop(now + 0.24);
    } catch (e) { /* audio is best-effort */ }
  }

  /* ------------------------------------------------------------------- sync */

  function sync() {
    api('/api/conversations')
      .then(function (data) {
        var active = state.activeId ? findConversation(state.activeId) : null;
        state.conversations = data.conversations;
        state.conversations.forEach(function (conv) {
          if (conv.peer) state.users.set(conv.peer.id, conv.peer);
          if (active && conv.id === active.id && state.activeId) state.activeConv = conv;
        });
        sortConversations();
        renderConversations();
        updateUnreadTitle();
        updateHeader();
        if (state.activeId && !document.hidden) syncActive();
      })
      .catch(function () {});
  }

  function syncActive() {
    var id = state.activeId;
    if (!id) return;
    api('/api/messages?conversation_id=' + encodeURIComponent(id) + '&limit=50')
      .then(function (data) {
        if (state.activeId !== id) return;
        var list = state.messages.get(id) || [];
        var known = new Set(list.map(function (m) { return m.id; }));
        var added = 0;
        data.messages.forEach(function (msg) {
          if (!known.has(msg.id)) {
            var tempIndex = msg.client_id ? list.findIndex(function (m) { return m.client_id === msg.client_id; }) : -1;
            if (tempIndex >= 0) list[tempIndex] = msg;
            else { list.push(msg); added++; }
          }
        });
        if (added) { renderMessages('auto'); renderConversations(); }
      })
      .catch(function () {});
  }

  /* ------------------------------------------------------------------ setup */

  function paintSelf() {
    var user = state.user;
    setAvatar($('#selfAvatar'), user);
    setAvatar($('#footAvatar'), user);
    setAvatar($('#accountAvatar'), user);
    $('#footName').textContent = user.display_name || user.username;
    $('#footStatus').textContent = 'Available';
    $('#selfDot').className = 'dot dot--self dot--online';
  }

  function bindEvents() {
    $('#themeBtn').addEventListener('click', function () {
      var next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      applyTheme(next, true);
    });

    $('#settingsBtn').addEventListener('click', function () {
      fillSettings();
      openModal($('#settingsModal'));
      if (window.BreadgramFeatures && window.BreadgramFeatures.loadBlocked) {
        window.BreadgramFeatures.loadBlocked();
      }
    });

    function openSelfMenu(anchor) {
      var menu = $('#selfMenu');
      menu.replaceChildren();
      var items = [
        { label: 'Profile & settings', icon: 'user', run: function () { fillSettings(); openModal($('#settingsModal')); } },
        { label: 'Toggle theme', icon: 'moon', run: function () { applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark', true); } },
        { label: 'Sign out', icon: 'logout', danger: true, run: logout }
      ];
      items.forEach(function (item) {
        var button = el('button', { class: 'menu__item' + (item.danger ? ' menu__item--danger' : ''), type: 'button', html: icon(item.icon) });
        button.appendChild(el('span', { text: item.label }));
        button.addEventListener('click', function () { menu.hidden = true; item.run(); });
        menu.appendChild(button);
      });
      menu.hidden = false;
      positionPopover(menu, anchor, 'right');
    }

    $('#selfMenuBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      openSelfMenu(event.currentTarget);
    });
    $('#footUser').addEventListener('click', function (event) {
      event.stopPropagation();
      openSelfMenu(event.currentTarget);
    });

    $('#newChatBtn').addEventListener('click', function () {
      openModal($('#newChatModal'));
      $('#userSearchInput').value = '';
      searchUsers('');
      setTimeout(function () { $('#userSearchInput').focus(); }, 80);
    });

    var searchInput = $('#searchInput');
    searchInput.addEventListener('input', function () {
      state.query = searchInput.value.trim();
      $('#searchClear').hidden = !state.query;
      renderConversations();
    });
    $('#searchClear').addEventListener('click', function () {
      searchInput.value = '';
      state.query = '';
      $('#searchClear').hidden = true;
      renderConversations();
      searchInput.focus();
    });

    $('#filterTabs').addEventListener('click', function (event) {
      var button = event.target.closest('[data-filter]');
      if (!button) return;
      state.filter = button.dataset.filter;
      $$('.segmented__item').forEach(function (item) {
        var active = item === button;
        item.classList.toggle('is-active', active);
        item.setAttribute('aria-selected', active ? 'true' : 'false');
      });
      renderConversations();
    });

    $('#composer').addEventListener('submit', function (event) {
      event.preventDefault();
      submitComposer();
    });
    $('#messageInput').addEventListener('input', onComposerInput);
    $('#messageInput').addEventListener('keydown', function (event) {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        submitComposer();
      }
    });

    $('#attachBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      var menu = $('#attachMenu');
      var willOpen = menu.hidden;
      closeAllPopovers();
      if (!willOpen) return;
      menu.hidden = false;
      positionPopover(menu, event.currentTarget, 'left');
    });
    $('#attachMenu').addEventListener('click', function (event) {
      var item = event.target.closest('[data-attach]');
      if (!item) return;
      $('#attachMenu').hidden = true;
      var kind = item.dataset.attach;
      if (kind === 'voice') startRecording();
      else if (kind === 'photos') $('#photoInput').click();
      else $('#docInput').click();
    });

    $('#emojiBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      var pop = $('#emojiPop');
      var willOpen = pop.hidden;
      closeAllPopovers();
      if (!willOpen) return;
      pop.hidden = false;
      positionPopover(pop, event.currentTarget, 'left');
    });

    $('#photoInput').addEventListener('change', function (event) {
      handleFiles(event.target.files);
      event.target.value = '';
    });
    $('#docInput').addEventListener('change', function (event) {
      handleFiles(event.target.files);
      event.target.value = '';
    });

    $('#uploadCancel').addEventListener('click', function () {
      if (activeUpload) activeUpload.abort();
      $('#uploadBar').hidden = true;
    });

    $('#recordingCancel').addEventListener('click', function () { stopRecording(false); });
    $('#recordingSend').addEventListener('click', function () { stopRecording(true); });

    $('#replyCancel').addEventListener('click', hideReplyBar);

    $('#backBtn').addEventListener('click', function () {
      $('#app').classList.remove('is-chatting');
      toggleInfoPanel(false);
    });

    $('#peerBtn').addEventListener('click', function () { toggleInfoPanel(); });
    $('#peerInfoBtn').addEventListener('click', function () { toggleInfoPanel(); });
    $('#infoClose').addEventListener('click', function () { toggleInfoPanel(false); });

    $('#infoMuteBtn').addEventListener('click', function () {
      if (!state.activeConv) return;
      api('/api/conversations/' + encodeURIComponent(state.activeConv.id) + '/mute', { method: 'POST' })
        .then(function (data) {
          mergeConversation(data.conversation);
          renderConversations();
          refreshInfoPanel();
          toast(data.conversation.muted ? 'Notifications muted for this chat.' : 'Notifications unmuted.', 'success');
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });

    $('#infoClearBtn').addEventListener('click', function () {
      if (!state.activeId) return;
      var id = state.activeId;
      confirmDialog({
        title: 'Clear this chat?',
        text: 'Every message in this conversation will be hidden for you. The other person keeps their copy.',
        ok: 'Clear chat'
      }).then(function (ok) {
        if (!ok) return;
        var list = state.messages.get(id) || [];
        var ids = list.filter(function (m) { return String(m.id).indexOf('tmp_') !== 0; }).map(function (m) { return m.id; });
        if (!ids.length) { toast('Nothing to clear.', 'info'); return; }
        api('/api/messages/delete', { method: 'POST', body: { ids: ids } })
          .then(function () {
            state.messages.set(id, []);
            renderMessages('bottom');
            renderConversations();
            toast('Chat cleared for you.', 'success');
          })
          .catch(function (error) { toast(error.message, 'error'); });
      });
    });

    $('#selectionCancel').addEventListener('click', function () { cancelSelection(); });
    $('#selectionDelete').addEventListener('click', deleteSelection);

    $('#scrollBottom').addEventListener('click', function () {
      stickBottom = true;
      pinToBottom();
      updateScrollButton();
    });
    $('#messages').addEventListener('scroll', function () {
      stickBottom = isNearBottom();
      updateScrollButton();
      if ($('#messages').scrollTop < 60) loadOlderMessages();
    });
    // Images and previews change the height after they load; stay pinned if the
    // reader was already at the bottom.
    $('#messages').addEventListener('load', function (event) {
      if (event.target && event.target.tagName === 'IMG') pinToBottom();
    }, true);

    $('#lightboxClose').addEventListener('click', closeLightbox);
    $('#lightbox').addEventListener('click', function (event) {
      if (event.target === $('#lightbox')) closeLightbox();
    });

    document.addEventListener('click', function (event) {
      var closer = event.target.closest('[data-close-modal]');
      if (closer) { closeModal(closer.closest('.modal')); return; }
      if (!event.target.closest('#attachMenu, #attachBtn, #emojiPop, #emojiBtn, #msgMenu, #selfMenu, #selfMenuBtn, #footUser')) {
        closeAllPopovers();
      }
    });

    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape') return;
      if (!$('#lightbox').hidden) { closeLightbox(); return; }
      var openPopover = ['#attachMenu', '#emojiPop', '#msgMenu', '#selfMenu'].map(function (s) { return $(s); })
        .find(function (node) { return node && !node.hidden; });
      if (openPopover) { openPopover.hidden = true; return; }
      if (state.selecting) { cancelSelection(); return; }
      var modal = $$('.modal').find(function (node) { return !node.hidden; });
      if (modal) closeModal(modal);
    });

    window.addEventListener('focus', function () {
      if (state.activeId) markRead();
      syncActive();
    });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && state.activeId) markRead();
    });

    /* Settings tabs */
    $$('.settings__tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        $$('.settings__tab').forEach(function (item) { item.classList.toggle('is-active', item === tab); });
        $$('.settings__panel').forEach(function (panel) {
          panel.classList.toggle('is-active', panel.dataset.panel === tab.dataset.tab);
        });
      });
    });

    $('#profileForm').addEventListener('submit', saveProfile);
    $('#setBio').addEventListener('input', function () {
      $('#bioCount').textContent = $('#setBio').value.length + '/160';
    });

    $('#changeAvatarBtn').addEventListener('click', function () { $('#avatarUpload').click(); });
    $('#avatarUpload').addEventListener('change', function (event) {
      uploadAvatar(event.target.files[0]);
      event.target.value = '';
    });

    $('#emailForm').addEventListener('submit', function (event) {
      event.preventDefault();
      clearFieldErrors($('#emailForm'));
      api('/api/users/profile', { method: 'PATCH', body: { email: $('#setEmail').value.trim() } })
        .then(function (data) {
          state.user = Object.assign({}, state.user, data.user);
          fillSettings();
          toast('Email updated.', 'success');
        })
        .catch(function (error) {
          showFieldErrors($('#emailForm'), error.fields);
          toast(error.message, 'error');
        });
    });

    $('#passwordForm').addEventListener('submit', function (event) {
      event.preventDefault();
      clearFieldErrors($('#passwordForm'));
      api('/api/users/password', {
        method: 'POST',
        body: { current_password: $('#currentPassword').value, new_password: $('#newPassword').value }
      })
        .then(function () {
          $('#currentPassword').value = '';
          $('#newPassword').value = '';
          toast('Password updated.', 'success');
        })
        .catch(function (error) {
          showFieldErrors($('#passwordForm'), error.fields);
          toast(error.message, 'error');
        });
    });

    $('#logoutBtn').addEventListener('click', logout);

    $$('.theme-card').forEach(function (card) {
      card.addEventListener('click', function () { applyTheme(card.dataset.themeChoice, true); });
    });

    $('#prefDesktop').addEventListener('change', function (event) {
      state.desktop = event.target.checked;
      if (state.desktop && 'Notification' in window && Notification.permission === 'default') {
        Notification.requestPermission();
      }
      saveNotifications();
    });
    $('#prefSound').addEventListener('change', function (event) {
      state.sound = event.target.checked;
      if (state.sound) playSound();
      saveNotifications();
    });

    $('#userSearchInput').addEventListener('input', function (event) {
      clearTimeout(searchTimer);
      var query = event.target.value.trim();
      searchTimer = setTimeout(function () { searchUsers(query); }, 220);
    });

    $('#voiceCallBtn').addEventListener('click', function () {
      if (state.activeConv && state.activeConv.type === 'group') {
        if (window.BreadgramFeatures) window.BreadgramFeatures.startGroupCall('audio');
        return;
      }
      if (window.BreadgramCalls) window.BreadgramCalls.start('audio');
    });
    $('#videoCallBtn').addEventListener('click', function () {
      if (state.activeConv && state.activeConv.type === 'group') {
        if (window.BreadgramFeatures) window.BreadgramFeatures.startGroupCall('video');
        return;
      }
      if (window.BreadgramCalls) window.BreadgramCalls.start('video');
    });
  }

  function saveNotifications() {
    api('/api/users/profile', {
      method: 'PATCH',
      body: { notifications: { desktop: state.desktop, sound: state.sound } }
    }).catch(function () {});
  }

  function logout() {
    api('/api/auth/logout', { method: 'POST' })
      .catch(function () {})
      .then(function () { window.location.href = '/login'; });
  }

  /* ------------------------------------------------------------------- init */

  function init() {
    paintSelf();
    if (state.user.notifications) {
      state.desktop = state.user.notifications.desktop !== false;
      state.sound = state.user.notifications.sound !== false;
    }
    if (state.user.theme) {
      var saved = null;
      try { saved = localStorage.getItem('breadgram-theme'); } catch (e) {}
      if (!saved) document.documentElement.dataset.theme = state.user.theme;
    }
    buildEmojiGrid();
    bindEvents();
    watchPinnedContent();
    autoGrow();
    updateSendButton();
    renderConversations();
    setConnection(false);

    api('/api/conversations').then(function (data) {
      state.conversations = data.conversations || [];
      state.conversations.forEach(function (conv) {
        if (conv.peer) state.users.set(conv.peer.id, conv.peer);
      });
      sortConversations();
      renderConversations();
      updateUnreadTitle();
      if (!state.activeId && state.conversations.length && window.innerWidth > 820) {
        openConversation(state.conversations[0].id);
      }
    }).catch(function (error) {
      if (error.status !== 401) toast(error.message, 'error');
    });

    connectSocket();

    setInterval(function () {
      if (!state.connected) sync();
    }, 12000);
    setInterval(function () {
      if (state.connected) sync();
    }, 60000);
  }

  window.Breadgram = {
    state: state,
    getSocket: function () { return state.socket; },
    $: $,
    $$: $$,
    el: el,
    api: api,
    icon: icon,
    toast: toast,
    confirmDialog: confirmDialog,
    promptText: promptText,
    openModal: openModal,
    closeModal: closeModal,
    avatarSrc: avatarSrc,
    setAvatar: setAvatar,
    initials: initials,
    colorFor: colorFor,
    formatTime: formatTime,
    shortStamp: shortStamp,
    bytes: bytes,
    typingLabel: typingLabel,
    convAvatar: convAvatar,
    findConversation: findConversation,
    mergeConversation: mergeConversation,
    sortConversations: sortConversations,
    renderConversations: renderConversations,
    renderMessages: renderMessages,
    updateHeader: updateHeader,
    updateUnreadTitle: updateUnreadTitle,
    openConversation: openConversation,
    startConversation: startConversation,
    openLightbox: openLightbox,
    syncContacts: function () {},
    setActiveConversation: function () {
      state.activeConv = findConversation(state.activeId);
      updateHeader();
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

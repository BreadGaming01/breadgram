/* ==========================================================================
   Breadgram — social features: status, groups, calls list, profiles,
   privacy, notifications, media galleries and message search.
   Depends on the objects exposed by app.js as window.Breadgram.
   ========================================================================== */

(function () {
  'use strict';

  var B = window.Breadgram;
  var S = B.state;
  var $ = B.$;
  var $$ = B.$$;
  var el = B.el;
  var api = B.api;
  var icon = B.icon;
  var toast = B.toast;

  var STATUS_COLORS = ['#0e7c6b', '#1f4e79', '#6b2d5c', '#7a3b1f', '#2f5233', '#1f2933', '#8a5a1f', '#3d3a8a'];
  var STATUS_REACTIONS = ['❤️', '😂', '😮', '😢', '🙏', '👍'];
  var STATUS_MS = 5200;

  var view = 'chats';
  var statuses = { mine: [], rings: [] };
  var gallery = { kind: 'images', data: null, conversationId: null };
  var viewer = null;
  var groupDraft = { members: new Set(), avatar: null };
  var addMembersDraft = { groupId: null, members: new Set() };
  var profileUser = null;
  var notifications = [];
  var forwardMessage = null;

  /* ------------------------------------------------------------------ utils */

  function fmtDuration(seconds) {
    var total = Math.max(0, Math.round(seconds));
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function timeAgo(value) {
    if (!value) return '';
    var then = new Date(value).getTime();
    if (!then) return '';
    var diff = Math.max(0, Date.now() - then);
    var mins = Math.floor(diff / 60000);
    if (mins < 1) return 'just now';
    if (mins < 60) return mins + 'm ago';
    var hours = Math.floor(mins / 60);
    if (hours < 24) return hours + 'h ago';
    return B.shortStamp(value);
  }

  function userAvatar(user) {
    var node = el('img', { class: 'avatar', alt: '' });
    B.setAvatar(node, user || {});
    return node;
  }

  function startConversationWith(user) {
    return api('/api/conversations', { method: 'POST', body: { user_id: user.id } })
      .then(function (data) {
        B.mergeConversation(data.conversation);
        B.sortConversations();
        B.renderConversations();
        B.openConversation(data.conversation.id);
        return data.conversation;
      });
  }

  function closeModalById(id) {
    var node = $('#' + id);
    if (node) B.closeModal(node);
  }

  /* ------------------------------------------------------------------ views */

  function switchView(next) {
    view = next;
    $$('#viewTabs .view-tab').forEach(function (button) {
      var active = button.dataset.view === next;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    $('#convList').hidden = next !== 'chats';
    $('#filterTabs').hidden = next !== 'chats';
    $('#statusView').hidden = next !== 'status';
    $('#callsView').hidden = next !== 'calls';
    var searchBox = $('#searchInput').closest('.search');
    if (searchBox) searchBox.hidden = next !== 'chats';
    if (next === 'status') loadStatuses();
    if (next === 'calls') loadCalls();
  }

  /* ----------------------------------------------------------------- status */

  function loadStatuses() {
    return api('/api/statuses').then(function (data) {
      statuses = data;
      renderStatuses();
    }).catch(function (error) {
      if (error.status !== 401) toast(error.message, 'error');
    });
  }

  function renderStatuses() {
    B.setAvatar($('#statusMineAvatar'), S.user);
    var mine = statuses.mine || [];
    $('#statusMineHint').textContent = mine.length
      ? mine.length + ' update' + (mine.length === 1 ? '' : 's') + ' · ' + timeAgo(mine[0].created_at)
      : 'Tap to add a status update';

    var rings = $('#statusRings');
    rings.replaceChildren();
    (statuses.rings || []).forEach(function (ring) {
      var button = el('button', { class: 'status-ring' + (ring.unviewed ? ' status-ring--new' : ''), type: 'button' });
      var wrap = el('span', { class: 'status-ring__avatar' });
      wrap.appendChild(userAvatar(ring.user));
      button.appendChild(wrap);
      var body = el('span', { class: 'status-ring__body' });
      body.appendChild(el('strong', { text: ring.user.display_name }));
      body.appendChild(el('small', {
        text: ring.statuses.length + ' update' + (ring.statuses.length === 1 ? '' : 's') + ' · ' + timeAgo(ring.updated_at)
      }));
      button.appendChild(body);
      button.addEventListener('click', function () {
        openStatusViewer(ring.statuses, ring.user, 0, false);
      });
      rings.appendChild(button);
    });
    $('#statusEmpty').hidden = (statuses.rings || []).length > 0;
  }

  function openStatusComposer() {
    $('#statusText').value = '';
    $('#statusCaption').value = '';
    $('#statusFile').value = '';
    $('#statusCaptionField').hidden = true;
    $('#statusPrivacy').value = 'contacts';
    $('#statusSelectedField').hidden = true;
    $('#statusPreviewText').textContent = 'Your status preview';
    buildSwatches();
    B.openModal($('#statusComposer'));
    setTimeout(function () { $('#statusText').focus(); }, 80);
  }

  function buildSwatches() {
    var host = $('#statusSwatches');
    host.replaceChildren();
    STATUS_COLORS.forEach(function (color, index) {
      var swatch = el('button', {
        class: 'swatch' + (index === 0 ? ' is-active' : ''),
        type: 'button',
        style: 'background:' + color,
        'aria-label': 'Background colour'
      });
      swatch.addEventListener('click', function () {
        $$('.swatch', host).forEach(function (item) { item.classList.remove('is-active'); });
        swatch.classList.add('is-active');
      });
      host.appendChild(swatch);
    });
  }

  function selectedColor() {
    var active = $('.swatch.is-active');
    return active ? active.style.background : STATUS_COLORS[0];
  }

  function buildSelectedPeople(host, set) {
    api('/api/contacts').then(function (data) {
      host.replaceChildren();
      (data.contacts || []).forEach(function (contact) {
        var chip = el('button', {
          class: 'chip' + (set.has(contact.id) ? ' is-on' : ''),
          type: 'button',
          dataset: { userId: contact.id }
        });
        chip.appendChild(userAvatar(contact));
        chip.appendChild(el('span', { text: contact.display_name }));
        chip.addEventListener('click', function () {
          if (set.has(contact.id)) set.delete(contact.id);
          else set.add(contact.id);
          chip.classList.toggle('is-on', set.has(contact.id));
        });
        host.appendChild(chip);
      });
      if (!(data.contacts || []).length) {
        host.appendChild(el('p', { class: 'muted small', text: 'Add contacts first to limit your audience.' }));
      }
    }).catch(function () {});
  }

  function updateStatusPreview() {
    var text = $('#statusText').value.trim();
    var preview = $('#statusPreviewText');
    var stage = $('#statusPreview');
    if (!preview || !stage) return;
    preview.textContent = text || 'Your status preview';
    stage.style.background = selectedColor();
  }

  function submitStatus(event) {
    event.preventDefault();
    var text = $('#statusText').value.trim();
    var file = $('#statusFile').files[0];
    var caption = $('#statusCaption').value.trim();
    var privacy = $('#statusPrivacy').value;
    var selected = [];
    $$('#statusSelectedList .chip.is-on').forEach(function (chip) {
      if (chip.dataset.userId) selected.push(chip.dataset.userId);
    });

    if (!file && !text) {
      toast('Add some text or a photo first.', 'error');
      return;
    }

    var promise;
    if (file) {
      var form = new FormData();
      form.append('file', file);
      form.append('caption', caption || text);
      form.append('privacy', privacy);
      selected.forEach(function (id) { form.append('selected', id); });
      promise = api('/api/statuses', { method: 'POST', form: form });
    } else {
      promise = api('/api/statuses', {
        method: 'POST',
        body: { text: text, background: selectedColor(), color: '#ffffff', privacy: privacy, selected: selected }
      });
    }

    var submitBtn = $('#statusForm button[type="submit"]');
    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = 'Posting…'; }
    promise.then(function () {
      closeModalById('statusComposer');
      toast('Status posted — visible for 24 hours.', 'success');
      loadStatuses();
    }).catch(function (error) { toast(error.message, 'error'); })
      .finally(function () {
        if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = 'Post status'; }
      });
  }

  function openStatusViewer(items, owner, index, mine) {
    if (!items || !items.length) return;
    viewer = { items: items, index: index || 0, owner: owner, mine: !!mine, timer: null, paused: false };
    $('#statusViewer').hidden = false;
    document.body.classList.add('is-status-open');
    $('#statusReplyForm').hidden = !!mine;
    $('#statusViews').hidden = !mine;
    renderStatusItem();
  }

  function statusOwnerName() {
    if (!viewer) return '';
    if (viewer.mine) return 'Your status';
    return (viewer.owner && viewer.owner.display_name) || 'Status';
  }

  function renderStatusItem() {
    if (!viewer) return;
    var item = viewer.items[viewer.index];
    if (!item) { closeStatusViewer(); return; }

    B.setAvatar($('#statusOwnerAvatar'), viewer.owner || {});
    $('#statusOwnerName').textContent = statusOwnerName();
    $('#statusTime').textContent = timeAgo(item.created_at);

    var progress = $('#statusProgress');
    progress.replaceChildren();
    viewer.items.forEach(function (entry, index) {
      var bar = el('span', { class: 'status-progress__track' });
      var fill = el('span', { class: 'status-progress__fill' });
      if (index < viewer.index) fill.style.width = '100%';
      bar.appendChild(fill);
      progress.appendChild(bar);
      entry._fill = fill;
    });

    var body = $('#statusBody');
    body.replaceChildren();
    body.className = 'status-viewer__body status-viewer__body--' + item.type;
    if (item.type === 'text') {
      body.style.background = item.background || '#0e7c6b';
      body.appendChild(el('p', { class: 'status-text', text: item.text || '' }));
    } else if (item.media) {
      body.style.background = '#000';
      if (item.type === 'image') {
        body.appendChild(el('img', { class: 'status-media', src: item.media.url, alt: '' }));
      } else {
        body.appendChild(el('video', { class: 'status-media', src: item.media.url, controls: true, autoplay: true, playsinline: true }));
      }
      if (item.text) body.appendChild(el('p', { class: 'status-caption', text: item.text }));
    }

    $('#statusCaption').textContent = item.caption || '';
    renderStatusReactions(item);

    var video = $('#statusBody video');
    if (video) {
      video.addEventListener('play', function () { if (viewer) viewer.paused = false; });
      video.addEventListener('pause', function () { if (viewer) viewer.paused = true; });
      video.addEventListener('ended', function () { nextStatus(1); });
    }

    if (!viewer.mine) {
      api('/api/statuses/' + encodeURIComponent(item.id) + '/view', { method: 'POST', body: {} })
        .then(function (data) {
          item.viewed = true;
          item.view_count = data.view_count;
        })
        .catch(function () {});
    }
    startStatusTimer();
  }

  function renderStatusReactions(item) {
    var host = $('#statusReactions');
    if (!host) return;
    host.replaceChildren();
    var reactions = item.reactions || { counts: {}, mine: '', total: 0 };

    if (viewer.mine) {
      var total = reactions.total || 0;
      var summary = Object.keys(reactions.counts || {}).map(function (emoji) {
        return emoji + ' ' + reactions.counts[emoji];
      }).join('  ');
      $('#statusViews').textContent = (item.view_count || 0) + ' view' + (item.view_count === 1 ? '' : 's') +
        (total ? ' · ' + total + ' reaction' + (total === 1 ? '' : 's') : '');
      if (summary) host.appendChild(el('span', { class: 'status-reactions__summary', text: summary }));
      return;
    }

    $('#statusViews').textContent = '';
    STATUS_REACTIONS.forEach(function (emoji) {
      var button = el('button', {
        class: 'status-reaction' + (reactions.mine === emoji ? ' is-on' : ''),
        type: 'button',
        title: 'React ' + emoji
      }, emoji);
      button.addEventListener('click', function () { reactToStatus(item, emoji); });
      host.appendChild(button);
    });
  }

  function reactToStatus(item, emoji) {
    api('/api/statuses/' + encodeURIComponent(item.id) + '/reactions', { method: 'POST', body: { emoji: emoji } })
      .then(function (data) {
        item.reactions = {
          counts: data.reactions || {},
          mine: data.reacted ? emoji : '',
          total: Object.keys(data.reactions || {}).reduce(function (sum, key) { return sum + data.reactions[key]; }, 0)
        };
        renderStatusReactions(item);
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function startStatusTimer() {
    stopStatusTimer();
    if (!viewer) return;
    var elapsed = 0;
    viewer.timer = setInterval(function () {
      if (!viewer || viewer.paused) return;
      elapsed += 100;
      var pct = Math.min(100, (elapsed / STATUS_MS) * 100);
      var item = viewer.items[viewer.index];
      if (item && item._fill) item._fill.style.width = pct + '%';
      if (elapsed >= STATUS_MS) nextStatus(1);
    }, 100);
  }

  function stopStatusTimer() {
    if (viewer && viewer.timer) clearInterval(viewer.timer);
    if (viewer) viewer.timer = null;
  }

  function nextStatus(step) {
    if (!viewer) return;
    var target = viewer.index + step;
    if (target < 0) return;
    if (target >= viewer.items.length) { closeStatusViewer(); return; }
    viewer.index = target;
    renderStatusItem();
  }

  function closeStatusViewer() {
    stopStatusTimer();
    viewer = null;
    $('#statusViewer').hidden = true;
    document.body.classList.remove('is-status-open');
    $$('#statusBody video').forEach(function (video) { video.pause(); });
    loadStatuses();
  }

  function deleteCurrentStatus() {
    if (!viewer || !viewer.mine) return;
    var item = viewer.items[viewer.index];
    B.confirmDialog({ title: 'Delete this status?', text: 'It will disappear for everyone.', ok: 'Delete' })
      .then(function (ok) {
        if (!ok) return;
        api('/api/statuses/' + encodeURIComponent(item.id), { method: 'DELETE' })
          .then(function () {
            viewer.items.splice(viewer.index, 1);
            if (!viewer.items.length) { closeStatusViewer(); toast('Status deleted.', 'success'); return; }
            viewer.index = Math.min(viewer.index, viewer.items.length - 1);
            renderStatusItem();
            loadStatuses();
          })
          .catch(function (error) { toast(error.message, 'error'); });
      });
  }

  function replyToStatus(event) {
    event.preventDefault();
    if (!viewer) return;
    var input = $('#statusReplyInput');
    var text = input.value.trim();
    if (!text) return;
    var item = viewer.items[viewer.index];
    api('/api/statuses/' + encodeURIComponent(item.id) + '/reply', { method: 'POST', body: { text: text } })
      .then(function () {
        input.value = '';
        toast('Reply sent.', 'success');
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  /* ------------------------------------------------------------------ calls */

  function loadCalls() {
    return api('/api/calls').then(function (data) {
      var list = $('#callList');
      list.replaceChildren();
      var calls = data.calls || [];
      $('#callsEmpty').hidden = calls.length > 0;
      calls.forEach(function (call) {
        var person = call.with || {};
        var isMissed = call.direction.indexOf('missed') >= 0;
        var row = el('button', { class: 'call-row' + (isMissed ? ' call-row--missed' : ''), type: 'button' });
        row.appendChild(userAvatar(person));
        var body = el('span', { class: 'call-row__body' });
        var top = el('span', { class: 'call-row__top' });
        top.appendChild(el('strong', { text: person.display_name || 'Unknown' }));
        top.appendChild(el('time', { text: B.shortStamp(call.started_at) }));
        body.appendChild(top);
        var meta = el('span', { class: 'call-row__meta' });
        meta.insertAdjacentHTML('beforeend', icon(isMissed ? 'phone-off' : 'phone'));
        var label = call.direction === 'missed' ? 'Missed' :
          call.direction === 'outgoing_missed' ? 'No answer' :
            call.direction === 'outgoing' ? 'Outgoing' : 'Incoming';
        if (call.is_group) label = 'Group call';
        meta.appendChild(el('span', {
          text: label + (call.duration ? ' · ' + fmtDuration(call.duration) : '')
        }));
        body.appendChild(meta);
        row.appendChild(body);
        row.addEventListener('click', function () {
          if (person.id && !call.is_group) openProfile(person.id);
        });
        list.appendChild(row);
      });
    }).catch(function (error) { if (error.status !== 401) toast(error.message, 'error'); });
  }

  /* ----------------------------------------------------------------- groups */

  function openGroupModal() {
    groupDraft = { members: new Set(), avatar: null };
    $('#groupName').value = '';
    $('#groupDescription').value = '';
    $('#groupAvatarInput').value = '';
    var preview = $('#groupAvatarPreview');
    preview.removeAttribute('src');
    preview.classList.add('avatar--empty');
    $('#groupSelected').replaceChildren();
    updateGroupCount();
    B.openModal($('#groupModal'));
    renderGroupCandidates('');
    setTimeout(function () { $('#groupName').focus(); }, 80);
  }

  function updateGroupCount() {
    $('#groupSelectedCount').textContent = groupDraft.members.size + ' selected';
    var host = $('#groupSelected');
    host.replaceChildren();
    groupDraft.members.forEach(function (id) {
      var user = S.users.get(id) || { display_name: 'Member', id: id };
      var chip = el('span', { class: 'chip is-on' });
      chip.appendChild(userAvatar(user));
      chip.appendChild(el('span', { text: user.display_name }));
      var remove = el('button', { class: 'chip__remove', type: 'button', 'aria-label': 'Remove', html: icon('close') });
      remove.addEventListener('click', function () {
        groupDraft.members.delete(id);
        updateGroupCount();
        renderGroupCandidates($('#groupMemberSearch').value);
      });
      chip.appendChild(remove);
      host.appendChild(chip);
    });
  }

  function renderGroupCandidates(query) {
    var host = $('#groupMemberResults');
    api('/api/users/search?q=' + encodeURIComponent(query || '')).then(function (data) {
      host.replaceChildren();
      (data.users || []).forEach(function (user) {
        S.users.set(user.id, Object.assign({}, S.users.get(user.id) || {}, user));
        var row = el('label', { class: 'user-result' });
        var check = el('input', { type: 'checkbox' });
        check.checked = groupDraft.members.has(user.id);
        check.addEventListener('change', function () {
          if (check.checked) groupDraft.members.add(user.id);
          else groupDraft.members.delete(user.id);
          updateGroupCount();
        });
        row.appendChild(userAvatar(user));
        var body = el('span', { class: 'user-result__body' });
        body.appendChild(el('strong', { text: user.display_name }));
        body.appendChild(el('small', { text: '@' + user.username }));
        row.appendChild(body);
        row.appendChild(check);
        host.appendChild(row);
      });
      if (!(data.users || []).length) {
        host.appendChild(el('p', { class: 'muted small', text: 'No people found.' }));
      }
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function submitGroup(event) {
    event.preventDefault();
    var name = $('#groupName').value.trim();
    if (!name) { toast('Give the group a name.', 'error'); return; }
    api('/api/groups', {
      method: 'POST',
      body: {
        name: name,
        description: $('#groupDescription').value.trim(),
        member_ids: Array.from(groupDraft.members)
      }
    }).then(function (data) {
      var group = data.group;
      var finish = function (finalGroup) {
        var info = finalGroup || group;
        closeModalById('groupModal');
        B.mergeConversation({
          id: info.conversation_id,
          type: 'group',
          title: info.name,
          avatar_url: info.avatar_url,
          group: info,
          unread: 0,
          updated_at: new Date().toISOString(),
          created_at: info.created_at,
          muted: false,
          pinned: false,
          archived: false
        });
        B.sortConversations();
        B.renderConversations();
        B.openConversation(info.conversation_id);
        toast('Group created.', 'success');
      };
      if (groupDraft.avatar) {
        var form = new FormData();
        form.append('avatar', groupDraft.avatar);
        api('/api/groups/' + encodeURIComponent(group.id) + '/avatar', { method: 'POST', form: form })
          .then(function (updated) { finish(updated.group); })
          .catch(function () { finish(); });
      } else {
        finish();
      }
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function activeGroup() {
    var conv = S.activeConv;
    if (!conv || conv.type !== 'group') return null;
    return conv.group || null;
  }

  function renderGroupInfo(conv) {
    var group = conv.group;
    if (!group) return;
    $('#contactInfo').hidden = true;
    var host = $('#groupInfo');
    host.hidden = false;
    host.replaceChildren();
    $('#infoPanel .info-panel__head h3').textContent = 'Group info';

    var hero = el('div', { class: 'info-hero' });
    var avatarBtn = el('button', { class: 'avatar-btn avatar-btn--xl', type: 'button' });
    var avatar = userAvatar({ id: conv.id, display_name: group.name, avatar_url: group.avatar_url });
    avatar.classList.add('avatar--xl');
    avatarBtn.appendChild(avatar);
    if (group.avatar_url) {
      avatarBtn.addEventListener('click', function () { B.openLightbox(group.avatar_url, group.name, 'image'); });
    }
    hero.appendChild(avatarBtn);
    hero.appendChild(el('h2', { text: group.name }));
    hero.appendChild(el('p', { class: 'muted small', text: group.description || 'No description yet.' }));
    hero.appendChild(el('p', {
      class: 'muted small',
      text: group.member_count + ' members · created ' + B.shortStamp(group.created_at)
    }));
    host.appendChild(hero);

    var members = el('section', { class: 'info-block' });
    var head = el('div', { class: 'info-block__head' });
    head.appendChild(el('h4', { text: 'Members (' + group.member_count + ')' }));
    if (group.is_admin) {
      var addBtn = el('button', { class: 'link-btn', type: 'button', text: 'Add members' });
      addBtn.addEventListener('click', function () { openAddMembers(group); });
      head.appendChild(addBtn);
    }
    members.appendChild(head);

    var list = el('ul', { class: 'member-list' });
    (group.members || []).forEach(function (member) {
      var row = el('li', { class: 'member' });
      var avatarBtn = el('button', { class: 'avatar-btn avatar-btn--sm', type: 'button' });
      var img = userAvatar(member);
      img.classList.add('avatar--sm');
      avatarBtn.appendChild(img);
      avatarBtn.addEventListener('click', function () { openProfile(member.id); });
      row.appendChild(avatarBtn);
      var body = el('span', { class: 'member__body' });
      var name = el('strong', { text: member.display_name });
      var role = member.role || (group.admins.indexOf(member.id) >= 0 ? 'admin' : 'member');
      if (role !== 'member') {
        name.appendChild(el('span', { class: 'tag', text: role }));
      }
      if (member.muted_until) {
        name.appendChild(el('span', { class: 'tag tag--muted', text: 'muted' }));
      }
      body.appendChild(name);
      body.appendChild(el('small', { text: member.online ? 'online' : '@' + member.username }));
      row.appendChild(body);

      if (group.is_admin && member.id !== S.user.id) {
        var menuBtn = el('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Member actions', html: icon('more') });
        menuBtn.addEventListener('click', function (event) {
          event.stopPropagation();
          openMemberMenu(group, member, menuBtn);
        });
        row.appendChild(menuBtn);
      }
      list.appendChild(row);
    });
    members.appendChild(list);
    host.appendChild(members);

    var gallerySection = el('section', { class: 'info-block' });
    gallerySection.appendChild(el('h4', { text: 'Shared media' }));
    var tabs = el('div', { class: 'gallery-tabs' });
    var labels = { images: 'Photos', videos: 'Videos', audio: 'Audio', documents: 'Docs', links: 'Links' };
    ['images', 'videos', 'audio', 'documents', 'links'].forEach(function (kind) {
      var tab = el('button', {
        class: 'gallery-tab' + (gallery.kind === kind ? ' is-active' : ''),
        type: 'button',
        text: labels[kind]
      });
      tab.dataset.kind = kind;
      tab.addEventListener('click', function () {
        gallery.kind = kind;
        $$('.gallery-tab', tabs).forEach(function (item) { item.classList.toggle('is-active', item === tab); });
        paintGallery($('#groupGallery'), gallery.data);
      });
      tabs.appendChild(tab);
    });
    gallerySection.appendChild(tabs);
    gallerySection.appendChild(el('div', { class: 'media-grid', id: 'groupGallery' }));
    gallerySection.appendChild(el('p', { class: 'muted small', id: 'groupGalleryEmpty', text: 'Nothing shared yet.' }));
    host.appendChild(gallerySection);

    var actions = el('section', { class: 'info-block info-block--actions' });
    var muteRow = el('button', { class: 'row-action', type: 'button' });
    muteRow.innerHTML = icon(conv.muted ? 'bell-off' : 'bell');
    muteRow.appendChild(el('span', { text: conv.muted ? 'Unmute notifications' : 'Mute notifications' }));
    muteRow.addEventListener('click', function () {
      setFlag(conv.id, 'muted', !conv.muted).then(function () { renderGroupInfo(S.activeConv); });
    });
    actions.appendChild(muteRow);

    if (group.is_admin) {
      var inviteRow = el('button', { class: 'row-action', type: 'button' });
      inviteRow.innerHTML = icon('link');
      inviteRow.appendChild(el('span', { text: 'Copy invite link' }));
      inviteRow.addEventListener('click', function () { copyInvite(group); });
      actions.appendChild(inviteRow);

      var resetRow = el('button', { class: 'row-action', type: 'button' });
      resetRow.innerHTML = icon('refresh');
      resetRow.appendChild(el('span', { text: 'Reset invite link' }));
      resetRow.addEventListener('click', function () {
        B.confirmDialog({
          title: 'Reset invite link?',
          text: 'The previous link stops working immediately.',
          ok: 'Reset'
        }).then(function (ok) {
          if (!ok) return;
          api('/api/groups/' + encodeURIComponent(group.id) + '/invite', { method: 'POST', body: { expires_in_hours: 0 } })
            .then(function () { copyInvite(group); toast('New invite link created.', 'success'); })
            .catch(function (error) { toast(error.message, 'error'); });
        });
      });
      actions.appendChild(resetRow);

      var editRow = el('button', { class: 'row-action', type: 'button' });
      editRow.innerHTML = icon('edit');
      editRow.appendChild(el('span', { text: 'Edit group' }));
      editRow.addEventListener('click', function () { openGroupEdit(group); });
      actions.appendChild(editRow);
    }

    if (group.is_admin) {
      host.appendChild(buildGroupSettings(group));
      host.appendChild(buildJoinRequests(group));
      host.appendChild(buildGroupActivity(group));
    }

    var leaveRow = el('button', { class: 'row-action row-action--danger', type: 'button' });
    leaveRow.innerHTML = icon('logout');
    leaveRow.appendChild(el('span', { text: group.is_creator ? 'Delete group' : 'Leave group' }));
    leaveRow.addEventListener('click', function () { leaveOrDeleteGroup(group); });
    actions.appendChild(leaveRow);
    host.appendChild(actions);

    loadGallery(conv.id, '#groupGallery', '#groupGalleryEmpty');
  }

  function buildGroupSettings(group) {
    var section = el('section', { class: 'info-block' });
    section.appendChild(el('h4', { text: 'Permissions' }));

    var perms = group.permissions || {};
    var labels = {
      send_messages: 'Send messages',
      send_attachments: 'Send files',
      send_media: 'Send photos & video',
      create_polls: 'Create polls',
      start_calls: 'Start calls',
      mention_everyone: 'Mention everyone',
      add_members: 'Add members',
      edit_info: 'Edit group info',
      pin_messages: 'Pin messages'
    };
    var choices = {
      send_messages: ['everyone', 'admins'],
      send_attachments: ['everyone', 'admins'],
      send_media: ['everyone', 'admins'],
      create_polls: ['everyone', 'admins'],
      start_calls: ['everyone', 'admins'],
      mention_everyone: ['everyone', 'admins'],
      add_members: ['everyone', 'admins'],
      edit_info: ['admins', 'owner'],
      pin_messages: ['everyone', 'moderators', 'admins']
    };
    var draft = {};
    Object.keys(labels).forEach(function (key) {
      draft[key] = perms[key] || 'admins';
      var row = el('label', { class: 'setting-row' });
      row.appendChild(el('span', { text: labels[key] }));
      var select = el('select', { class: 'select select--sm' });
      choices[key].forEach(function (value) {
        var option = el('option', { value: value, text: value });
        if (draft[key] === value) option.selected = true;
        select.appendChild(option);
      });
      select.addEventListener('change', function () { draft[key] = select.value; });
      row.appendChild(select);
      section.appendChild(row);
    });

    var slowRow = el('label', { class: 'setting-row' });
    slowRow.appendChild(el('span', { text: 'Slow mode' }));
    var slow = el('select', { class: 'select select--sm' });
    [[0, 'Off'], [5, '5s'], [10, '10s'], [30, '30s'], [60, '1 min'], [300, '5 min']].forEach(function (pair) {
      var option = el('option', { value: String(pair[0]), text: pair[1] });
      if ((group.slow_mode || 0) === pair[0]) option.selected = true;
      slow.appendChild(option);
    });
    slowRow.appendChild(slow);
    section.appendChild(slowRow);

    var flags = {
      read_only: 'Read-only group',
      announcement_mode: 'Announcement mode',
      require_approval: 'Approve join requests'
    };
    var toggles = {};
    Object.keys(flags).forEach(function (key) {
      toggles[key] = !!group[key];
      var row = el('label', { class: 'setting-row' });
      row.appendChild(el('span', { text: flags[key] }));
      var input = el('input', { type: 'checkbox', class: 'switch' });
      input.checked = toggles[key];
      input.addEventListener('change', function () { toggles[key] = input.checked; });
      row.appendChild(input);
      section.appendChild(row);
    });

    var save = el('button', { class: 'btn btn--primary btn--sm', type: 'button', text: 'Save permissions' });
    save.addEventListener('click', function () {
      api('/api/groups/' + encodeURIComponent(group.id), {
        method: 'PATCH',
        body: {
          permissions: draft,
          slow_mode: Number(slow.value),
          read_only: toggles.read_only,
          announcement_mode: toggles.announcement_mode,
          require_approval: toggles.require_approval
        }
      }).then(function (data) {
        S.activeConv.group = data.group;
        renderGroupInfo(S.activeConv);
        toast('Group settings saved.', 'success');
      }).catch(function (error) { toast(error.message, 'error'); });
    });
    section.appendChild(save);
    return section;
  }

  function buildJoinRequests(group) {
    var requests = group.join_requests || [];
    var section = el('section', { class: 'info-block' });
    var head = el('div', { class: 'info-block__head' });
    head.appendChild(el('h4', { text: 'Join requests (' + requests.length + ')' }));
    section.appendChild(head);
    if (!requests.length) {
      section.appendChild(el('p', { class: 'muted small', text: 'Nobody is waiting to join.' }));
      return section;
    }
    requests.forEach(function (request) {
      var row = el('div', { class: 'member' });
      row.appendChild(userAvatar(request.user));
      var body = el('span', { class: 'member__body' });
      body.appendChild(el('strong', { text: request.user.display_name }));
      body.appendChild(el('small', { text: '@' + request.user.username }));
      row.appendChild(body);
      var actions = el('span', { class: 'member__actions' });
      var approve = el('button', { class: 'btn btn--primary btn--xs', type: 'button', text: 'Approve' });
      var deny = el('button', { class: 'btn btn--ghost btn--xs', type: 'button', text: 'Decline' });
      approve.addEventListener('click', function () { decideRequest(group, request.id, 'approve'); });
      deny.addEventListener('click', function () { decideRequest(group, request.id, 'deny'); });
      actions.appendChild(approve);
      actions.appendChild(deny);
      row.appendChild(actions);
      section.appendChild(row);
    });
    return section;
  }

  function decideRequest(group, requestId, action) {
    api('/api/groups/' + encodeURIComponent(group.id) + '/requests/' + encodeURIComponent(requestId), {
      method: 'POST', body: { action: action }
    }).then(function () {
      toast(action === 'approve' ? 'Member added.' : 'Request declined.', 'success');
      refreshActiveGroup();
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function buildGroupActivity(group) {
    var section = el('section', { class: 'info-block' });
    var head = el('div', { class: 'info-block__head' });
    head.appendChild(el('h4', { text: 'Recent activity' }));
    var toggle = el('button', { class: 'link-btn', type: 'button', text: 'Show' });
    head.appendChild(toggle);
    section.appendChild(head);
    var list = el('ul', { class: 'activity-list', hidden: true });
    section.appendChild(list);
    toggle.addEventListener('click', function () {
      if (!list.hidden) {
        list.hidden = true;
        toggle.textContent = 'Show';
        return;
      }
      api('/api/groups/' + encodeURIComponent(group.id) + '/activity').then(function (data) {
        list.replaceChildren();
        (data.activity || []).slice(0, 20).forEach(function (row) {
          var item = el('li', { class: 'activity' });
          item.appendChild(el('strong', { text: row.actor.display_name }));
          item.appendChild(el('span', { text: ' ' + row.action.replace(/_/g, ' ') + (row.detail ? ' · ' + row.detail : '') }));
          item.appendChild(el('small', { text: B.shortStamp(row.created_at) }));
          list.appendChild(item);
        });
        if (!data.activity || !data.activity.length) {
          list.appendChild(el('li', { class: 'muted small', text: 'Nothing recorded yet.' }));
        }
        list.hidden = false;
        toggle.textContent = 'Hide';
      }).catch(function (error) { toast(error.message, 'error'); });
    });
    return section;
  }

  function openMemberMenu(group, member, anchor) {
    var menu = $('#chatMenuPop');
    menu.replaceChildren();

    function item(label, iconName, handler, danger) {
      var button = el('button', { class: 'menu__item' + (danger ? ' menu__item--danger' : ''), type: 'button', html: icon(iconName) });
      button.appendChild(el('span', { text: label }));
      button.addEventListener('click', function () { menu.hidden = true; handler(); });
      menu.appendChild(button);
    }

    var isAdmin = group.admins.indexOf(member.id) >= 0;
    var myRole = group.viewer_role || (group.is_creator ? 'owner' : 'member');
    item('View profile', 'user', function () { openProfile(member.id); });

    function setRole(role, label) {
      api('/api/groups/' + encodeURIComponent(group.id) + '/admins', {
        method: 'POST', body: { user_id: member.id, role: role }
      }).then(function (data) {
        S.activeConv.group = data.group;
        renderGroupInfo(S.activeConv);
        toast(label, 'success');
      }).catch(function (error) { toast(error.message, 'error'); });
    }

    if (member.id !== group.creator_id) {
      if (myRole === 'owner') {
        item(isAdmin ? 'Dismiss as admin' : 'Make admin', 'shield', function () {
          setRole(isAdmin ? 'member' : 'admin', isAdmin ? 'Admin removed.' : 'Promoted to admin.');
        });
      }
      if (myRole === 'owner' || myRole === 'admin') {
        item(member.role === 'moderator' ? 'Remove moderator' : 'Make moderator', 'shield', function () {
          setRole(member.role === 'moderator' ? 'member' : 'moderator',
            member.role === 'moderator' ? 'Moderator removed.' : 'Promoted to moderator.');
        });
      }
      item(member.muted_until ? 'Unmute member' : 'Mute for 1 hour', 'bell-off', function () {
        api('/api/groups/' + encodeURIComponent(group.id) + '/members/' + encodeURIComponent(member.id) + '/mute', {
          method: 'POST', body: { minutes: member.muted_until ? 0 : 60 }
        }).then(function (data) {
          S.activeConv.group = data.group;
          renderGroupInfo(S.activeConv);
          toast(member.muted_until ? 'Member unmuted.' : 'Member muted for 1 hour.', 'success');
        }).catch(function (error) { toast(error.message, 'error'); });
      });
      item('Remove from group', 'user-minus', function () {
        B.confirmDialog({
          title: 'Remove ' + member.display_name + '?',
          text: 'They will lose access to this group.',
          ok: 'Remove'
        }).then(function (ok) {
          if (!ok) return;
          api('/api/groups/' + encodeURIComponent(group.id) + '/members/' + encodeURIComponent(member.id), { method: 'DELETE' })
            .then(function () {
              toast('Member removed.', 'success');
              refreshActiveGroup();
            })
            .catch(function (error) { toast(error.message, 'error'); });
        });
      }, true);
    }
    menu.hidden = false;
    var rect = anchor.getBoundingClientRect();
    menu.style.position = 'fixed';
    menu.style.top = Math.round(rect.bottom + 4) + 'px';
    menu.style.left = Math.max(8, Math.round(rect.right - 190)) + 'px';
  }

  function refreshActiveGroup() {
    var conv = S.activeConv;
    if (!conv || conv.type !== 'group') return;
    api('/api/groups/' + encodeURIComponent(conv.group.id)).then(function (data) {
      var group = data.group;
      var updated = Object.assign({}, conv, { group: group, title: group.name, avatar_url: group.avatar_url });
      S.conversations = S.conversations.map(function (item) { return item.id === conv.id ? updated : item; });
      S.activeConv = updated;
      B.renderConversations();
      B.updateHeader();
      renderGroupInfo(updated);
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function setFlag(conversationId, flag, value) {
    var body = {};
    body[flag] = value;
    return api('/api/conversations/' + encodeURIComponent(conversationId) + '/flags', { method: 'POST', body: body })
      .then(function (data) {
        B.mergeConversation(data.conversation);
        B.renderConversations();
        return data.conversation;
      });
  }

  function copyInvite(group) {
    api('/api/groups/' + encodeURIComponent(group.id) + '/invite', { method: 'POST', body: {} })
      .then(function (data) {
        var link = window.location.origin + '/join/' + data.token;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(link).then(function () {
            toast('Invite link copied.', 'success');
          }).catch(function () { toast(link, 'info', 6000); });
        } else {
          toast(link, 'info', 6000);
        }
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function openGroupEdit(group) {
    $('#groupEditName').value = group.name;
    $('#groupEditDescription').value = group.description || '';
    B.setAvatar($('#groupEditAvatarPreview'), { id: group.id, display_name: group.name, avatar_url: group.avatar_url });
    B.openModal($('#groupEditModal'));
    $('#groupEditForm').dataset.groupId = group.id;
  }

  function saveGroupEdit(event) {
    event.preventDefault();
    var groupId = $('#groupEditForm').dataset.groupId;
    var name = $('#groupEditName').value.trim();
    if (!name) return;
    api('/api/groups/' + encodeURIComponent(groupId), {
      method: 'PATCH',
      body: { name: name, description: $('#groupEditDescription').value.trim() }
    }).then(function () {
      var file = $('#groupEditAvatarInput').files[0];
      var done = function () {
        closeModalById('groupEditModal');
        toast('Group updated.', 'success');
        refreshActiveGroup();
      };
      if (file) {
        var form = new FormData();
        form.append('avatar', file);
        api('/api/groups/' + encodeURIComponent(groupId) + '/avatar', { method: 'POST', form: form })
          .then(done).catch(function (error) { toast(error.message, 'error'); done(); });
      } else done();
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function openAddMembers(group) {
    addMembersDraft = { groupId: group.id, members: new Set() };
    $('#addMemberSearch').value = '';
    $('#addMemberSelected').replaceChildren();
    renderAddCandidates('');
    B.openModal($('#addMembersModal'));
  }

  function renderAddCandidates(query) {
    var group = activeGroup();
    if (!group) return;
    var host = $('#addMemberResults');
    api('/api/users/search?q=' + encodeURIComponent(query || '')).then(function (data) {
      host.replaceChildren();
      var existing = (group.members || []).map(function (member) { return member.id; });
      (data.users || []).forEach(function (user) {
        if (existing.indexOf(user.id) >= 0) return;
        var row = el('label', { class: 'user-result' });
        var check = el('input', { type: 'checkbox' });
        row.appendChild(userAvatar(user));
        var body = el('span', { class: 'user-result__body' });
        body.appendChild(el('strong', { text: user.display_name }));
        body.appendChild(el('small', { text: '@' + user.username }));
        row.appendChild(body);
        row.appendChild(check);
        check.addEventListener('change', function () {
          if (check.checked) addMembersDraft.members.add(user.id);
          else addMembersDraft.members.delete(user.id);
          var chips = $('#addMemberSelected');
          chips.replaceChildren();
          addMembersDraft.members.forEach(function (id) {
            var person = S.users.get(id) || user;
            chips.appendChild(el('span', { class: 'chip is-on', text: person.display_name }));
          });
        });
        host.appendChild(row);
      });
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function confirmAddMembers() {
    if (!addMembersDraft.members.size) { toast('Pick at least one person.', 'error'); return; }
    api('/api/groups/' + encodeURIComponent(addMembersDraft.groupId) + '/members', {
      method: 'POST',
      body: { user_ids: Array.from(addMembersDraft.members) }
    }).then(function () {
      closeModalById('addMembersModal');
      toast('Members added.', 'success');
      refreshActiveGroup();
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function leaveOrDeleteGroup(group) {
    var creator = group.is_creator;
    B.confirmDialog({
      title: creator ? 'Delete this group?' : 'Leave this group?',
      text: creator ? 'Everyone loses access and the group disappears.' : 'You will stop receiving messages from it.',
      ok: creator ? 'Delete group' : 'Leave'
    }).then(function (ok) {
      if (!ok) return;
      var path = '/api/groups/' + encodeURIComponent(group.id) + (creator ? '' : '/leave');
      var options = creator ? { method: 'DELETE' } : { method: 'POST', body: {} };
      api(path, options)
        .then(function () {
          S.conversations = S.conversations.filter(function (c) { return c.id !== group.conversation_id; });
          S.activeId = null;
          S.activeConv = null;
          $('#chatView').hidden = true;
          $('#chatEmpty').hidden = false;
          $('#app').classList.remove('is-chatting');
          $('#infoPanel').hidden = true;
          B.renderConversations();
          toast(creator ? 'Group deleted.' : 'You left the group.', 'success');
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  function startGroupCall(kind) {
    var conv = S.activeConv;
    if (!conv || conv.type !== 'group') return;
    if (!window.BreadgramCalls || !window.BreadgramCalls.startGroup) {
      toast('Calling is unavailable in this browser.', 'error');
      return;
    }
    window.BreadgramCalls.startGroup(conv, kind);
  }
  /* ---------------------------------------------------------------- profile */

  function openProfile(userId) {
    api('/api/users/' + encodeURIComponent(userId)).then(function (data) {
      profileUser = data;
      var user = data.user;
      B.setAvatar($('#profileAvatar'), user);
      $('#profileName').textContent = user.display_name;
      $('#profileUsername').textContent = '@' + user.username;
      $('#profileStatus').textContent = user.online ? 'online' : (user.last_seen ? 'last seen ' + timeAgo(user.last_seen) : 'offline');
      $('#profileBio').textContent = user.bio || 'No bio yet.';

      var messageBtn = $('#profileMessageBtn');
      var contactBtn = $('#profileContactBtn');
      var blockBtn = $('#profileBlockBtn');
      messageBtn.hidden = user.id === S.user.id;
      contactBtn.hidden = user.id === S.user.id;
      blockBtn.hidden = user.id === S.user.id;
      contactBtn.textContent = data.contact ? 'Remove contact' : 'Add contact';
      blockBtn.textContent = data.blocked ? 'Unblock' : 'Block';
      blockBtn.classList.toggle('btn--danger', !data.blocked);

      messageBtn.onclick = function () {
        closeModalById('profileModal');
        startConversationWith(user);
      };
      contactBtn.onclick = function () {
        var path = data.contact ? '/api/contacts/' + encodeURIComponent(user.id) : '/api/contacts';
        var options = data.contact ? { method: 'DELETE' } : { method: 'POST', body: { user_id: user.id } };
        api(path, options).then(function () {
          toast(data.contact ? 'Contact removed.' : 'Contact added.', 'success');
          loadContacts();
          closeModalById('profileModal');
        }).catch(function (error) { toast(error.message, 'error'); });
      };
      blockBtn.onclick = function () {
        B.confirmDialog({
          title: data.blocked ? 'Unblock ' + user.display_name + '?' : 'Block ' + user.display_name + '?',
          text: data.blocked ? 'They will be able to message you again.' : 'They will not be able to message or call you.',
          ok: data.blocked ? 'Unblock' : 'Block'
        }).then(function (ok) {
          if (!ok) return;
          api('/api/contacts/block', { method: 'POST', body: { user_id: user.id, blocked: !data.blocked } })
            .then(function () {
              toast(data.blocked ? 'Unblocked.' : 'Blocked.', 'success');
              closeModalById('profileModal');
              loadBlocked();
            })
            .catch(function (error) { toast(error.message, 'error'); });
        });
      };
      $('#profileAvatarBtn').onclick = function () {
        if (user.avatar_url) B.openLightbox(user.avatar_url, user.display_name, 'image');
      };

      var groupsSection = $('#profileGroupsSection');
      var groupsHost = $('#profileGroups');
      groupsHost.replaceChildren();
      if ((data.shared_groups || []).length) {
        groupsSection.hidden = false;
        data.shared_groups.forEach(function (group) {
          var chip = el('button', { class: 'chip', type: 'button' });
          chip.appendChild(userAvatar({ id: group.id, display_name: group.name, avatar_url: group.avatar_url }));
          chip.appendChild(el('span', { text: group.name }));
          chip.addEventListener('click', function () {
            closeModalById('profileModal');
            switchView('chats');
            B.openConversation(group.conversation_id);
          });
          groupsHost.appendChild(chip);
        });
      } else groupsSection.hidden = true;

      var mediaSection = $('#profileMediaSection');
      var mediaHost = $('#profileMedia');
      mediaHost.replaceChildren();
      (data.shared_media || []).slice(0, 6).forEach(function (msg) {
        if (!msg.attachment) return;
        var cell = el('button', { class: 'media-cell', type: 'button' });
        cell.appendChild(el('img', { src: msg.attachment.url, alt: '', loading: 'lazy' }));
        cell.addEventListener('click', function () {
          B.openLightbox(msg.attachment.url, msg.attachment.original_name, 'image');
        });
        mediaHost.appendChild(cell);
      });
      mediaSection.hidden = !mediaHost.children.length;

      B.openModal($('#profileModal'));
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  /* ---------------------------------------------------------- notifications */

  function loadNotifications() {
    return api('/api/notifications').then(function (data) {
      notifications = data.notifications || [];
      paintNotifications(data.unread || 0);
    }).catch(function () {});
  }

  function paintNotifications(unread) {
    var badge = $('#notifBadge');
    badge.hidden = !unread;
    badge.textContent = unread > 9 ? '9+' : String(unread);

    var host = $('#notifList');
    host.replaceChildren();
    $('#notifEmpty').hidden = notifications.length > 0;
    notifications.forEach(function (item) {
      var row = el('button', { class: 'notif' + (item.read ? '' : ' notif--unread'), type: 'button' });
      var iconName = item.kind === 'status_reply' ? 'reply' : item.kind === 'missed_call' ? 'phone-off' : 'bell';
      row.appendChild(el('span', { class: 'notif__icon', html: icon(iconName) }));
      var body = el('span', { class: 'notif__body' });
      body.appendChild(el('strong', { text: item.title }));
      if (item.body) body.appendChild(el('span', { class: 'notif__text', text: item.body }));
      body.appendChild(el('time', { text: timeAgo(item.created_at) }));
      row.appendChild(body);
      row.addEventListener('click', function () {
        if (item.data && item.data.conversation_id) {
          $('#notifPop').hidden = true;
          switchView('chats');
          B.openConversation(item.data.conversation_id);
        }
      });
      host.appendChild(row);
    });
  }

  function onNotification(payload) {
    if (!payload) return;
    notifications.unshift(payload);
    var unread = notifications.filter(function (item) { return !item.read; }).length;
    paintNotifications(unread);
    if (payload.kind !== 'message') toast(payload.title, 'info');
    if (S.desktop && 'Notification' in window && Notification.permission === 'granted' && document.hidden) {
      try { new Notification(payload.title, { body: payload.body || '' }); } catch (error) { /* ignore */ }
    }
  }

  function markNotificationsRead() {
    api('/api/notifications/read', { method: 'POST', body: {} }).then(function () {
      notifications.forEach(function (item) { item.read = true; });
      paintNotifications(0);
    }).catch(function () {});
  }

  /* --------------------------------------------------------------- privacy */

  var PRIVACY_DEFAULTS = { account: 'public', status: 'contacts' };

  function loadPrivacy() {
    var privacy = (S.user && S.user.privacy) || {};
    $$('[data-privacy]').forEach(function (select) {
      var field = select.dataset.privacy;
      select.value = privacy[field] || PRIVACY_DEFAULTS[field] || 'everyone';
    });
    var receipts = $('#prefReadReceipts');
    if (receipts) receipts.checked = privacy.read_receipts !== false;
    loadBlocked();
    loadFollowRequests();
    loadCloseFriends();
  }

  function loadFollowRequests() {
    var host = $('#followRequests');
    if (!host) return;
    api('/api/follow/requests').then(function (data) {
      host.replaceChildren();
      var rows = data.requests || [];
      if (!rows.length) {
        host.appendChild(el('p', { class: 'muted small', text: 'No pending requests.' }));
        return;
      }
      rows.forEach(function (row) {
        var person = row.user || {};
        var item = el('div', { class: 'people-row' });
        item.appendChild(userAvatar(person));
        var body = el('div', { class: 'people-row__body' });
        body.appendChild(el('strong', { text: person.display_name || 'Someone' }));
        body.appendChild(el('small', { class: 'muted', text: '@' + (person.username || '') }));
        item.appendChild(body);
        var accept = el('button', { class: 'btn btn--primary btn--sm', type: 'button', text: 'Accept' });
        var decline = el('button', { class: 'btn btn--ghost btn--sm', type: 'button', text: 'Decline' });
        accept.addEventListener('click', function () { respondFollowRequest(row.id, 'accept', item); });
        decline.addEventListener('click', function () { respondFollowRequest(row.id, 'reject', item); });
        item.appendChild(accept);
        item.appendChild(decline);
        host.appendChild(item);
      });
    }).catch(function () {});
  }

  function respondFollowRequest(id, action, node) {
    api('/api/follow/requests/' + encodeURIComponent(id) + '/' + action, { method: 'POST', body: {} })
      .then(function () {
        if (node) node.remove();
        toast(action === 'accept' ? 'Request accepted.' : 'Request declined.', 'success', 1800);
        if (action === 'accept' && $('#followRequests') && !$('#followRequests').children.length) {
          $('#followRequests').appendChild(el('p', { class: 'muted small', text: 'No pending requests.' }));
        }
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function loadCloseFriends() {
    var host = $('#closeFriends');
    if (!host) return;
    api('/api/follow/close-friends').then(function (data) {
      var chosen = new Set((data.users || []).map(function (u) { return u.id; }));
      api('/api/contacts').then(function (contactData) {
        host.replaceChildren();
        var people = (contactData.contacts || []).slice();
        (data.users || []).forEach(function (person) {
          if (!people.some(function (p) { return p.id === person.id; })) people.push(person);
        });
        if (!people.length) {
          host.appendChild(el('p', { class: 'muted small', text: 'Add contacts to build a close friends list.' }));
          return;
        }
        people.forEach(function (person) {
          var chip = el('button', {
            class: 'chip' + (chosen.has(person.id) ? ' is-on' : ''),
            type: 'button'
          });
          chip.appendChild(userAvatar(person));
          chip.appendChild(el('span', { text: person.display_name }));
          chip.addEventListener('click', function () {
            if (chosen.has(person.id)) chosen.delete(person.id); else chosen.add(person.id);
            chip.classList.toggle('is-on', chosen.has(person.id));
            api('/api/follow/close-friends', { method: 'POST', body: { user_ids: Array.from(chosen) } })
              .catch(function (error) { toast(error.message, 'error'); });
          });
          host.appendChild(chip);
        });
      }).catch(function () {});
    }).catch(function () {});
  }

  function savePrivacy(event) {
    var select = event.target.closest('[data-privacy]');
    if (!select) return;
    var body = {};
    body[select.dataset.privacy] = select.value;
    api('/api/users/privacy', { method: 'PATCH', body: body })
      .then(function (data) {
        S.user.privacy = data.privacy;
        toast('Privacy updated.', 'success', 1600);
      })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function saveReceipts(event) {
    api('/api/users/privacy', { method: 'PATCH', body: { read_receipts: event.target.checked } })
      .then(function (data) { S.user.privacy = data.privacy; })
      .catch(function (error) { toast(error.message, 'error'); });
  }

  function loadBlocked() {
    api('/api/contacts').then(function (data) {
      var host = $('#blockedList');
      host.replaceChildren();
      var blocked = data.blocked || [];
      $('#blockedEmpty').hidden = blocked.length > 0;
      blocked.forEach(function (user) {
        var row = el('div', { class: 'blocked-row' });
        row.appendChild(userAvatar(user));
        var body = el('span', { class: 'blocked-row__body' });
        body.appendChild(el('strong', { text: user.display_name }));
        body.appendChild(el('small', { text: '@' + user.username }));
        row.appendChild(body);
        var unblock = el('button', { class: 'link-btn', type: 'button', text: 'Unblock' });
        unblock.addEventListener('click', function () {
          api('/api/contacts/block', { method: 'POST', body: { user_id: user.id, blocked: false } })
            .then(function () { toast('Unblocked.', 'success'); loadBlocked(); })
            .catch(function (error) { toast(error.message, 'error'); });
        });
        row.appendChild(unblock);
        host.appendChild(row);
      });
    }).catch(function () {});
  }

  function loadContacts() {
    return api('/api/contacts').then(function (data) {
      (data.contacts || []).forEach(function (user) { S.users.set(user.id, user); });
      return data;
    }).catch(function () { return { contacts: [] }; });
  }

  /* ---------------------------------------------------------------- gallery */

  function loadGallery(conversationId, gridId, emptyId) {
    gallery.conversationId = conversationId;
    api('/api/conversations/' + encodeURIComponent(conversationId) + '/media').then(function (data) {
      gallery.data = data.media;
      paintGallery($(gridId || '#infoGallery'), data.media);
      var empty = $(emptyId || '#infoGalleryEmpty');
      if (empty) empty.hidden = (data.media[gallery.kind] || []).length > 0;
    }).catch(function () {});
  }

  function paintGallery(host, media) {
    if (!host || !media) return;
    host.replaceChildren();
    var items = media[gallery.kind] || [];
    items.forEach(function (msg) {
      var att = msg.attachment;
      if (gallery.kind === 'links') {
        var text = msg.content || '';
        var match = text.match(/(?:https?:\/\/|www\.)[^\s<>"']+/i);
        if (!match) return;
        var href = match[0].startsWith('http') ? match[0] : 'https://' + match[0];
        host.appendChild(el('a', {
          class: 'link-row', href: href, target: '_blank', rel: 'noopener noreferrer', text: match[0]
        }));
        return;
      }
      if (!att) return;
      if (gallery.kind === 'documents') {
        var card = el('a', {
          class: 'media-doc', href: att.url, download: att.original_name || '',
          target: '_blank', rel: 'noopener noreferrer'
        });
        card.appendChild(el('span', { class: 'media-doc__name', text: att.original_name || 'Document' }));
        card.appendChild(el('span', { class: 'media-doc__meta', text: B.bytes(att.size) }));
        host.appendChild(card);
        return;
      }
      if (gallery.kind === 'audio') {
        var audioRow = el('div', { class: 'media-audio' });
        audioRow.appendChild(el('audio', { src: att.url, controls: true, preload: 'none' }));
        audioRow.appendChild(el('small', { text: att.duration ? fmtDuration(att.duration) : B.bytes(att.size) }));
        host.appendChild(audioRow);
        return;
      }
      var cell = el('button', { class: 'media-cell', type: 'button' });
      cell.appendChild(el('img', { src: att.url, alt: att.original_name || '', loading: 'lazy' }));
      if (gallery.kind === 'videos') {
        cell.appendChild(el('span', { class: 'media-cell__play', html: icon('play') }));
        cell.addEventListener('click', function () { B.openLightbox(att.url, att.original_name, 'video'); });
      } else {
        cell.addEventListener('click', function () { B.openLightbox(att.url, att.original_name, 'image'); });
      }
      host.appendChild(cell);
    });
    var empty = $('#infoGalleryEmpty');
    if (empty) empty.hidden = items.length > 0;
  }

  /* ---------------------------------------------------------------- forward */

  function openForward(msg) {
    forwardMessage = msg;
    var host = $('#forwardList');
    host.replaceChildren();
    S.conversations.forEach(function (conv) {
      var row = el('label', { class: 'user-result' });
      var check = el('input', { type: 'checkbox', value: conv.id });
      row.appendChild(userAvatar(B.convAvatar(conv)));
      var body = el('span', { class: 'user-result__body' });
      body.appendChild(el('strong', { text: conv.title || 'Chat' }));
      body.appendChild(el('small', { text: conv.type === 'group' ? 'Group' : 'Direct chat' }));
      row.appendChild(body);
      row.appendChild(check);
      host.appendChild(row);
    });
    B.openModal($('#forwardModal'));
  }

  function confirmForward() {
    if (!forwardMessage) return;
    var ids = $$('#forwardList input:checked').map(function (input) { return input.value; });
    if (!ids.length) { toast('Pick at least one chat.', 'error'); return; }
    api('/api/messages/' + encodeURIComponent(forwardMessage.id) + '/forward', {
      method: 'POST',
      body: { conversation_ids: ids }
    }).then(function (data) {
      closeModalById('forwardModal');
      toast('Forwarded to ' + data.forwarded_to.length + ' chat' + (data.forwarded_to.length === 1 ? '' : 's') + '.', 'success');
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  /* -------------------------------------------------------------- chat menu */

  function openChatMenu(conv, x, y) {
    var menu = $('#chatMenuPop');
    menu.replaceChildren();

    function item(label, iconName, handler, danger) {
      var button = el('button', { class: 'menu__item' + (danger ? ' menu__item--danger' : ''), type: 'button', html: icon(iconName) });
      button.appendChild(el('span', { text: label }));
      button.addEventListener('click', function () { menu.hidden = true; handler(); });
      menu.appendChild(button);
    }

    item(conv.muted ? 'Unmute' : 'Mute', conv.muted ? 'bell-off' : 'bell', function () {
      setFlag(conv.id, 'muted', !conv.muted);
    });
    item(conv.pinned ? 'Unpin chat' : 'Pin chat', 'pin', function () {
      setFlag(conv.id, 'pinned', !conv.pinned);
    });
    item(conv.archived ? 'Unarchive' : 'Archive', 'archive', function () {
      setFlag(conv.id, 'archived', !conv.archived).then(function () {
        toast(conv.archived ? 'Unarchived.' : 'Archived.', 'success', 1600);
      });
    });
    item('Disappearing messages', 'clock', function () { cycleDisappearing(conv); });
    if (conv.type === 'group') {
      item('Group info', 'info', function () {
        B.openConversation(conv.id);
        $('#infoPanel').hidden = false;
        renderGroupInfo(conv);
      });
    }
    item('Search messages', 'search', function () { openChatSearch(); });
    menu.appendChild(el('div', { class: 'menu__sep' }));
    item('Clear chat', 'trash', function () { clearChat(conv); }, true);
    if (conv.type === 'direct') {
      item('Delete chat', 'trash', function () { deleteChat(conv); }, true);
    }

    menu.hidden = false;
    menu.style.position = 'fixed';
    menu.style.top = Math.min(window.innerHeight - 320, Math.max(8, y)) + 'px';
    menu.style.left = Math.min(window.innerWidth - 210, Math.max(8, x)) + 'px';
  }

  function cycleDisappearing(conv) {
    var order = [0, 86400, 604800, 2592000];
    var labels = { 0: 'Off', 86400: '24 hours', 604800: '7 days', 2592000: '30 days' };
    var current = conv.disappearing || 0;
    var next = order[(order.indexOf(current) + 1) % order.length];
    api('/api/conversations/' + encodeURIComponent(conv.id) + '/disappearing', {
      method: 'POST', body: { seconds: next }
    }).then(function () {
      conv.disappearing = next;
      toast('Disappearing messages: ' + labels[next], 'success');
    }).catch(function (error) { toast(error.message, 'error'); });
  }

  function clearChat(conv) {
    B.confirmDialog({
      title: 'Clear this chat?',
      text: 'Messages will be removed from your view only.',
      ok: 'Clear'
    }).then(function (ok) {
      if (!ok) return;
      api('/api/conversations/' + encodeURIComponent(conv.id), { method: 'DELETE' })
        .then(function () {
          S.messages.set(conv.id, []);
          conv.last_message = null;
          B.renderConversations();
          if (S.activeId === conv.id) B.renderMessages('bottom');
          toast('Chat cleared.', 'success');
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  function deleteChat(conv) {
    B.confirmDialog({
      title: 'Delete this chat?',
      text: 'The conversation and its messages are removed for both of you.',
      ok: 'Delete'
    }).then(function (ok) {
      if (!ok) return;
      api('/api/conversations/' + encodeURIComponent(conv.id) + '?scope=all', { method: 'DELETE' })
        .then(function () {
          S.conversations = S.conversations.filter(function (item) { return item.id !== conv.id; });
          if (S.activeId === conv.id) {
            S.activeId = null;
            S.activeConv = null;
            $('#chatView').hidden = true;
            $('#chatEmpty').hidden = false;
            $('#app').classList.remove('is-chatting');
          }
          B.renderConversations();
          toast('Chat deleted.', 'success');
        })
        .catch(function (error) { toast(error.message, 'error'); });
    });
  }

  /* ----------------------------------------------------------- chat search */

  function openChatSearch() {
    if (!S.activeId) { toast('Open a conversation first.', 'error'); return; }
    $('#chatSearch').hidden = false;
    $('#chatSearchResults').replaceChildren();
    $('#chatSearchInput').value = '';
    $('#chatSearchInput').focus();
  }

  function closeChatSearch() {
    $('#chatSearch').hidden = true;
  }

  var searchTimer = null;
  function runChatSearch(value) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () {
      var query = value.trim();
      var host = $('#chatSearchResults');
      if (!query) { host.replaceChildren(); return; }
      api('/api/messages/search?conversation_id=' + encodeURIComponent(S.activeId) + '&q=' + encodeURIComponent(query))
        .then(function (data) {
          host.replaceChildren();
          if (!data.results.length) {
            host.appendChild(el('p', { class: 'muted small', text: 'No messages match.' }));
            return;
          }
          data.results.forEach(function (msg) {
            var row = el('button', { class: 'search-hit', type: 'button' });
            row.appendChild(el('span', { class: 'search-hit__who', text: msg.sender.display_name }));
            row.appendChild(el('span', {
              class: 'search-hit__text',
              text: msg.content || (msg.attachment ? msg.attachment.original_name : '')
            }));
            row.appendChild(el('time', { text: B.shortStamp(msg.created_at) }));
            row.addEventListener('click', function () { jumpToMessage(msg.id); });
            host.appendChild(row);
          });
        })
        .catch(function (error) { toast(error.message, 'error'); });
    }, 220);
  }

  function jumpToMessage(messageId) {
    closeChatSearch();
    var node = document.querySelector('[data-id="' + messageId + '"]');
    if (node) {
      node.scrollIntoView({ behavior: 'smooth', block: 'center' });
      node.classList.add('is-highlight');
      setTimeout(function () { node.classList.remove('is-highlight'); }, 2200);
      return;
    }
    api('/api/messages?conversation_id=' + encodeURIComponent(S.activeId) + '&limit=200')
      .then(function (data) {
        S.messages.set(S.activeId, data.messages || []);
        B.renderMessages('keep');
        var fresh = document.querySelector('[data-id="' + messageId + '"]');
        if (fresh) {
          fresh.scrollIntoView({ behavior: 'smooth', block: 'center' });
          fresh.classList.add('is-highlight');
          setTimeout(function () { fresh.classList.remove('is-highlight'); }, 2200);
        } else {
          toast('That message is further back in the history.', 'info');
        }
      })
      .catch(function () {});
  }

  /* ------------------------------------------------------------------ boot */

  function bind() {
    $('#viewTabs').addEventListener('click', function (event) {
      var button = event.target.closest('[data-view]');
      if (button) switchView(button.dataset.view);
    });

    $('#statusMine').addEventListener('click', function (event) {
      if (event.target.closest('#statusAddBtn')) { openStatusComposer(); return; }
      if ((statuses.mine || []).length) openStatusViewer(statuses.mine, S.user, 0, true);
      else openStatusComposer();
    });
    $('#statusAddBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      openStatusComposer();
    });
    $('#statusForm').addEventListener('submit', submitStatus);
    $('#statusText').addEventListener('input', updateStatusPreview);
    $('#statusFile').addEventListener('change', function () {
      $('#statusCaptionField').hidden = !$('#statusFile').files[0];
    });
    $('#statusPrivacy').addEventListener('change', function () {
      var value = $('#statusPrivacy').value;
      $('#statusSelectedField').hidden = !(value === 'selected' || value === 'except');
      if (!$('#statusSelectedField').hidden) buildSelectedPeople($('#statusSelectedList'), new Set());
    });
    $('#statusClose').addEventListener('click', closeStatusViewer);
    $('#statusNext').addEventListener('click', function (event) { event.stopPropagation(); nextStatus(1); });
    $('#statusPrev').addEventListener('click', function (event) { event.stopPropagation(); nextStatus(-1); });
    $('#statusReplyForm').addEventListener('submit', replyToStatus);
    $('#statusViewer').addEventListener('pointerdown', function (event) {
      if (viewer && !event.target.closest('.status-viewer__foot, .status-viewer__nav')) viewer.paused = true;
    });
    $('#statusViewer').addEventListener('pointerup', function () { if (viewer) viewer.paused = false; });
    $('#statusViewer').addEventListener('dblclick', deleteCurrentStatus);

    $('#clearCalls').addEventListener('click', function () {
      B.confirmDialog({ title: 'Clear call history?', text: 'This only affects your view.', ok: 'Clear' })
        .then(function (ok) {
          if (!ok) return;
          api('/api/calls/clear', { method: 'POST', body: {} }).then(function () { loadCalls(); });
        });
    });

    $('#groupForm').addEventListener('submit', submitGroup);
    $('#groupMemberSearch').addEventListener('input', function (event) {
      renderGroupCandidates(event.target.value);
    });
    $('#groupAvatarInput').addEventListener('change', function (event) {
      var file = event.target.files[0];
      if (!file) return;
      groupDraft.avatar = file;
      var preview = $('#groupAvatarPreview');
      preview.src = URL.createObjectURL(file);
      preview.classList.remove('avatar--empty');
    });
    $('#groupEditAvatarInput').addEventListener('change', function (event) {
      var file = event.target.files[0];
      if (file) $('#groupEditAvatarPreview').src = URL.createObjectURL(file);
    });
    $('#groupEditForm').addEventListener('submit', saveGroupEdit);
    $('#addMemberSearch').addEventListener('input', function (event) { renderAddCandidates(event.target.value); });
    $('#addMembersConfirm').addEventListener('click', confirmAddMembers);

    $('#notifBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      var pop = $('#notifPop');
      pop.hidden = !pop.hidden;
      if (!pop.hidden) loadNotifications();
    });
    $('#notifReadAll').addEventListener('click', markNotificationsRead);

    $$('[data-privacy]').forEach(function (select) { select.addEventListener('change', savePrivacy); });
    var receipts = $('#prefReadReceipts');
    if (receipts) receipts.addEventListener('change', saveReceipts);

    $('#galleryTabs').addEventListener('click', function (event) {
      var tab = event.target.closest('[data-kind]');
      if (!tab || !gallery.conversationId) return;
      gallery.kind = tab.dataset.kind;
      $$('#galleryTabs .gallery-tab').forEach(function (item) { item.classList.toggle('is-active', item === tab); });
      paintGallery($('#infoGallery'), gallery.data);
    });

    $('#forwardConfirm').addEventListener('click', confirmForward);

    $('#chatMenuBtn').addEventListener('click', function (event) {
      event.stopPropagation();
      if (!S.activeConv) return;
      var rect = event.currentTarget.getBoundingClientRect();
      openChatMenu(S.activeConv, rect.right - 210, rect.bottom + 6);
    });
    $('#chatSearchBtn').addEventListener('click', openChatSearch);
    $('#chatSearchClose').addEventListener('click', closeChatSearch);
    $('#chatSearchInput').addEventListener('input', function (event) { runChatSearch(event.target.value); });
    $('#pinnedClose').addEventListener('click', function () { $('#pinnedBar').hidden = true; });

    document.addEventListener('click', function (event) {
      var pop = $('#notifPop');
      if (!pop.hidden && !event.target.closest('#notifPop') && !event.target.closest('#notifBtn')) pop.hidden = true;
      var menu = $('#chatMenuPop');
      if (menu && !menu.hidden && !event.target.closest('#chatMenuPop')) menu.hidden = true;
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        if (!$('#statusViewer').hidden) closeStatusViewer();
        if (!$('#chatSearch').hidden) closeChatSearch();
      }
      if (event.key === '/' && !event.target.matches('input, textarea') && S.activeId) {
        event.preventDefault();
        openChatSearch();
      }
    });

    $('#newChatBtn').addEventListener('click', function () {
      setTimeout(addGroupShortcut, 40);
    });
  }

  function addGroupShortcut() {
    var modal = $('#newChatModal');
    if (!modal || modal.hidden) return;
    if ($('#groupShortcut')) return;
    var body = modal.querySelector('.modal__card');
    var shortcut = el('button', { class: 'row-action row-action--accent', type: 'button', id: 'groupShortcut' });
    shortcut.innerHTML = icon('users');
    shortcut.appendChild(el('span', { text: 'New group' }));
    shortcut.addEventListener('click', function () {
      closeModalById('newChatModal');
      openGroupModal();
    });
    var results = $('#userResults');
    if (results && results.parentNode) results.parentNode.insertBefore(shortcut, results);
  }

  /* ------------------------------------------------------- socket callbacks */

  function onConversationNew(payload) {
    if (!payload || !payload.conversation) return;
    var conv = payload.conversation;
    if (conv.type === 'group') {
      toast('Added to ' + (conv.title || 'a group'), 'info');
    }
  }

  function onGroupUpdate(payload) {
    if (!payload || !payload.group) return;
    if (S.activeConv && S.activeConv.id === payload.group.conversation_id) {
      S.activeConv.group = payload.group;
      S.activeConv.title = payload.group.name;
      S.activeConv.avatar_url = payload.group.avatar_url;
      B.updateHeader();
      if (!$('#infoPanel').hidden) renderGroupInfo(S.activeConv);
    }
  }

  function onStatusSignal() {
    if (view === 'status') loadStatuses();
  }

  function onStatusViewed(payload) {
    if (!viewer || !viewer.mine || !payload) return;
    if (payload.status_id) loadStatuses();
  }

  function refreshPinned() { /* pinned banner is rendered by app.js */ }

  function init() {
    bind();
    loadStatuses();
    loadCalls();
    loadNotifications();
    loadPrivacy();
    loadContacts();
    loadGalleryOnOpen();
  }

  function loadGalleryOnOpen() {
    var observer = new MutationObserver(function () {
      if (!$('#infoPanel').hidden && S.activeConv && S.activeConv.type !== 'group') {
        loadGallery(S.activeConv.id, '#infoGallery', '#infoGalleryEmpty');
      }
    });
    var panel = $('#infoPanel');
    if (panel) observer.observe(panel, { attributes: true, attributeFilter: ['hidden'] });
  }

  window.BreadgramFeatures = {
    switchView: switchView,
    openProfile: openProfile,
    openForward: openForward,
    openChatMenu: openChatMenu,
    openGroupModal: openGroupModal,
    startGroupCall: startGroupCall,
    renderGroupInfo: renderGroupInfo,
    loadGallery: loadGallery,
    refreshPinned: refreshPinned,
    onNotification: onNotification,
    onConversationNew: onConversationNew,
    onGroupUpdate: onGroupUpdate,
    onStatusSignal: onStatusSignal,
    onStatusViewed: onStatusViewed,
    loadStatuses: loadStatuses,
    loadCalls: loadCalls,
    loadBlocked: loadBlocked
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

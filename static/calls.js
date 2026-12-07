/* ==========================================================================
   Breadgram — WebRTC voice & video calling
   The Flask server is used only for signalling (SDP + ICE relay).
   Media travels directly between browsers (or through your TURN server).
   ========================================================================== */

(function () {
  'use strict';

  var deps = null;
  var els = {};
  var session = null;
  var peerConnection = null;
  var localStream = null;
  var remoteStream = null;
  var pendingCandidates = [];
  var durationTimer = null;
  var ringTimer = null;
  var audioCtx = null;
  var muted = false;
  var cameraOff = false;
  var facingMode = 'user';

  function $(sel) { return document.querySelector(sel); }

  function cacheElements() {
    els.overlay = $('#callOverlay');
    els.remote = $('#remoteVideo');
    els.local = $('#localVideo');
    els.stage = $('#callStage');
    els.peerAvatar = $('#callPeerAvatar');
    els.peerName = $('#callPeerName');
    els.status = $('#callStatus');
    els.timer = $('#callTimer');
    els.mute = $('#callMute');
    els.camera = $('#callCamera');
    els.switch = $('#callSwitch');
    els.fullscreen = $('#callFullscreen');
    els.hangup = $('#callHangup');
    els.incoming = $('#incomingCall');
    els.incomingAvatar = $('#incomingAvatar');
    els.incomingKind = $('#incomingKind');
    els.incomingName = $('#incomingName');
    els.accept = $('#acceptCall');
    els.reject = $('#rejectCall');
  }

  function setIcon(button, name) {
    var use = button.querySelector('use');
    if (use) use.setAttribute('href', '#i-' + name);
  }

  function fmtDuration(seconds) {
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    var h = Math.floor(m / 60);
    if (h > 0) return h + ':' + String(m % 60).padStart(2, '0') + ':' + String(s).padStart(2, '0');
    return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  }

  function activeSeconds() {
    if (!session || !session.startedAt) return 0;
    return Math.floor((Date.now() - session.startedAt) / 1000);
  }

  /* ------------------------------------------------------------------- media */

  function getMedia(kind) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return Promise.reject(new Error('unsupported'));
    }
    var constraints = kind === 'video'
      ? { audio: true, video: { facingMode: facingMode, width: { ideal: 1280 }, height: { ideal: 720 } } }
      : { audio: true, video: false };
    return navigator.mediaDevices.getUserMedia(constraints);
  }

  function mediaErrorMessage(error) {
    var name = error && error.name;
    if (name === 'NotAllowedError' || name === 'SecurityError') {
      return 'Camera or microphone access was blocked. Calls need permission, and the page must be served over HTTPS (or localhost).';
    }
    if (name === 'NotFoundError') return 'No microphone or camera was found on this device.';
    if (name === 'NotReadableError') return 'The microphone or camera is already in use by another application.';
    if (name === 'unsupported') return 'This browser does not support calling.';
    return 'Could not start the call: ' + (error && error.message ? error.message : 'unknown error');
  }

  /* -------------------------------------------------------------- signalling */

  function createPeerConnection() {
    var config = (deps.config && deps.config.ice_servers) || [{ urls: 'stun:stun.l.google.com:19302' }];
    var pc = new RTCPeerConnection({ iceServers: config });
    pendingCandidates = [];

    pc.onicecandidate = function (event) {
      if (event.candidate && session) {
        deps.socket.emit('call:signal', {
          call_id: session.id,
          payload: { type: 'candidate', candidate: event.candidate }
        });
      }
    };

    pc.ontrack = function (event) {
      remoteStream = event.streams[0];
      els.remote.srcObject = remoteStream;
      if (session && session.kind === 'video') {
        els.overlay.classList.add('is-active', 'is-video');
      }
      markConnected();
    };

    pc.onconnectionstatechange = function () {
      if (!pc) return;
      if (pc.connectionState === 'connected') markConnected();
      if (pc.connectionState === 'failed') {
        deps.toast('The call connection failed. A TURN server may be required on this network.', 'error');
        hangup(true);
      }
    };

    if (localStream) {
      localStream.getTracks().forEach(function (track) {
        pc.addTrack(track, localStream);
      });
    }
    peerConnection = pc;
    return pc;
  }

  function flushCandidates() {
    if (!peerConnection) return;
    pendingCandidates.forEach(function (candidate) {
      peerConnection.addIceCandidate(candidate).catch(function () {});
    });
    pendingCandidates = [];
  }

  function onSignal(payload) {
    if (!session || payload.call_id !== session.id || !payload.payload) return;
    var data = payload.payload;

    if (data.type === 'offer') {
      var pc = peerConnection || createPeerConnection();
      pc.setRemoteDescription(new RTCSessionDescription(data.sdp))
        .then(function () { flushCandidates(); return pc.createAnswer(); })
        .then(function (answer) { return pc.setLocalDescription(answer); })
        .then(function () {
          deps.socket.emit('call:signal', {
            call_id: session.id,
            payload: { type: 'answer', sdp: pc.localDescription }
          });
        })
        .catch(function () { deps.toast('Could not negotiate the call.', 'error'); hangup(true); });
    } else if (data.type === 'answer') {
      if (!peerConnection) return;
      peerConnection.setRemoteDescription(new RTCSessionDescription(data.sdp))
        .then(flushCandidates)
        .catch(function () { deps.toast('Could not complete the call setup.', 'error'); hangup(true); });
    } else if (data.type === 'candidate') {
      if (peerConnection && peerConnection.remoteDescription) {
        peerConnection.addIceCandidate(data.candidate).catch(function () {});
      } else {
        pendingCandidates.push(data.candidate);
      }
    }
  }

  function sendOffer() {
    var pc = peerConnection || createPeerConnection();
    pc.createOffer()
      .then(function (offer) { return pc.setLocalDescription(offer); })
      .then(function () {
        deps.socket.emit('call:signal', {
          call_id: session.id,
          payload: { type: 'offer', sdp: pc.localDescription }
        });
      })
      .catch(function () { deps.toast('Could not start the call.', 'error'); hangup(true); });
  }

  /* -------------------------------------------------------------------- UI */

  function showOutgoingUi() {
    els.overlay.hidden = false;
    els.overlay.classList.remove('is-active', 'is-video');
    els.local.hidden = session.kind !== 'video';
    els.camera.hidden = session.kind !== 'video';
    els.switch.hidden = session.kind !== 'video';
    els.timer.hidden = true;
    els.status.textContent = session.kind === 'video' ? 'Starting video call…' : 'Calling…';
    els.peerAvatar.src = deps.avatarSrc(session.peer);
    els.peerName.textContent = session.peer.display_name;
    if (localStream && session.kind === 'video') {
      els.local.srcObject = localStream;
      els.local.hidden = false;
    }
    if (deps.onCallState) deps.onCallState(true);
  }

  function showIncomingUi(from, kind) {
    els.incoming.hidden = false;
    els.incomingAvatar.src = deps.avatarSrc(from);
    els.incomingName.textContent = from.display_name;
    els.incomingKind.textContent = kind === 'video' ? 'Incoming video call' : 'Incoming voice call';
    startRingtone();
  }

  function hideIncomingUi() {
    els.incoming.hidden = true;
    stopRingtone();
  }

  function markConnected() {
    if (!session || session.connected) return;
    session.connected = true;
    session.startedAt = Date.now();
    els.overlay.classList.add('is-active');
    if (session.kind === 'video') els.overlay.classList.add('is-video');
    els.status.textContent = 'Connected';
    els.timer.hidden = false;
    els.timer.textContent = '00:00';
    clearInterval(durationTimer);
    durationTimer = setInterval(function () {
      els.timer.textContent = fmtDuration(activeSeconds());
    }, 500);
  }

  function cleanup() {
    clearInterval(durationTimer);
    durationTimer = null;
    clearTimeout(ringTimer);
    ringTimer = null;
    stopRingtone();
    if (peerConnection) {
      try { peerConnection.close(); } catch (e) {}
      peerConnection = null;
    }
    if (localStream) {
      localStream.getTracks().forEach(function (track) { track.stop(); });
      localStream = null;
    }
    if (els.remote) els.remote.srcObject = null;
    if (els.local) { els.local.srcObject = null; els.local.hidden = true; }
    els.overlay.hidden = true;
    els.overlay.classList.remove('is-active', 'is-video');
    els.incoming.hidden = true;
    els.timer.hidden = true;
    els.timer.textContent = '00:00';
    muted = false;
    cameraOff = false;
    setIcon(els.mute, 'mic');
    els.mute.classList.remove('is-off');
    setIcon(els.camera, 'video');
    els.camera.classList.remove('is-off');
    setIcon(els.fullscreen, 'maximize');
    session = null;
    remoteStream = null;
    pendingCandidates = [];
    if (document.fullscreenElement) document.exitFullscreen().catch(function () {});
    if (deps.onCallState) deps.onCallState(false);
  }

  function hangup(silent) {
    if (!session) { cleanup(); return; }
    var duration = activeSeconds();
    if (session.id) deps.socket.emit('call:end', { call_id: session.id, duration: duration });
    cleanup();
    if (!silent) deps.toast('Call ended.', 'info', 2600);
  }

  function rejectIncoming() {
    if (!session) return;
    deps.socket.emit('call:reject', { call_id: session.id });
    cleanup();
  }

  /* ------------------------------------------------------------- ringtones */

  function beep(frequency, duration) {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audioCtx = audioCtx || new Ctx();
      if (audioCtx.state === 'suspended') audioCtx.resume();
      var now = audioCtx.currentTime;
      var osc = audioCtx.createOscillator();
      var gain = audioCtx.createGain();
      osc.type = 'sine';
      osc.frequency.value = frequency;
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(0.09, now + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + duration);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start(now);
      osc.stop(now + duration + 0.02);
    } catch (e) { /* audio is optional */ }
  }

  function startRingtone() {
    stopRingtone();
    var ring = function () {
      beep(660, 0.22);
      setTimeout(function () { beep(880, 0.28); }, 280);
    };
    ring();
    ringTimer = setInterval(ring, 2400);
  }

  function stopRingtone() {
    clearInterval(ringTimer);
    ringTimer = null;
  }

  /* ------------------------------------------------------------------ start */

  function start(kind) {
    if (session) {
      deps.toast('You are already in a call.', 'info');
      return;
    }
    var peer = deps.getPeer();
    var conversationId = deps.getConversationId();
    if (!peer || !conversationId) {
      deps.toast('Open a conversation first.', 'error');
      return;
    }
    if (!peer.online) {
      deps.toast(peer.display_name + ' is offline right now.', 'error');
      return;
    }

    session = { id: null, peer: peer, kind: kind, direction: 'out', connected: false, startedAt: 0 };
    getMedia(kind)
      .then(function (stream) {
        localStream = stream;
        showOutgoingUi();
        deps.socket.emit('call:invite', {
          to: peer.id,
          conversation_id: conversationId,
          kind: kind
        });
      })
      .catch(function (error) {
        cleanup();
        deps.toast(mediaErrorMessage(error), 'error', 7000);
      });
  }

  function accept() {
    if (!session) return;
    hideIncomingUi();
    els.status.textContent = 'Connecting…';
    getMedia(session.kind)
      .then(function (stream) {
        localStream = stream;
        els.overlay.hidden = false;
        els.overlay.classList.remove('is-active', 'is-video');
        els.local.hidden = session.kind !== 'video';
        els.camera.hidden = session.kind !== 'video';
        els.switch.hidden = session.kind !== 'video';
        els.peerAvatar.src = deps.avatarSrc(session.peer);
        els.peerName.textContent = session.peer.display_name;
        els.status.textContent = 'Connecting…';
        if (session.kind === 'video') {
          els.local.srcObject = localStream;
          els.local.hidden = false;
        }
        if (deps.onCallState) deps.onCallState(true);
        deps.socket.emit('call:accept', { call_id: session.id });
      })
      .catch(function (error) {
        deps.toast(mediaErrorMessage(error), 'error', 7000);
        if (session && session.id) deps.socket.emit('call:reject', { call_id: session.id });
        cleanup();
      });
  }

  /* --------------------------------------------------------------- controls */

  function toggleMute() {
    if (!localStream) return;
    muted = !muted;
    localStream.getAudioTracks().forEach(function (track) { track.enabled = !muted; });
    els.mute.classList.toggle('is-off', muted);
    setIcon(els.mute, muted ? 'mic-off' : 'mic');
    els.mute.setAttribute('aria-label', muted ? 'Unmute microphone' : 'Mute microphone');
  }

  function toggleCamera() {
    if (!localStream) return;
    var tracks = localStream.getVideoTracks();
    if (!tracks.length) return;
    cameraOff = !cameraOff;
    tracks.forEach(function (track) { track.enabled = !cameraOff; });
    els.camera.classList.toggle('is-off', cameraOff);
    setIcon(els.camera, cameraOff ? 'video-off' : 'video');
    els.local.classList.toggle('is-hidden', cameraOff);
  }

  function switchCamera() {
    if (!localStream || session.kind !== 'video') return;
    var next = facingMode === 'user' ? 'environment' : 'user';
    navigator.mediaDevices.getUserMedia({ video: { facingMode: next }, audio: false })
      .then(function (stream) {
        var track = stream.getVideoTracks()[0];
        var sender = peerConnection && peerConnection.getSenders().find(function (s) { return s.track && s.track.kind === 'video'; });
        if (sender) sender.replaceTrack(track);
        localStream.getVideoTracks().forEach(function (t) { t.stop(); localStream.removeTrack(t); });
        localStream.addTrack(track);
        els.local.srcObject = localStream;
        facingMode = next;
      })
      .catch(function () { deps.toast('Could not switch camera on this device.', 'error'); });
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(function () {});
      setIcon(els.fullscreen, 'maximize');
    } else if (els.overlay.requestFullscreen) {
      els.overlay.requestFullscreen().then(function () {
        setIcon(els.fullscreen, 'minimize');
      }).catch(function () {});
    }
  }

  /* ---------------------------------------------------------------- events */

  function bindUi() {
    els.hangup.addEventListener('click', function () { hangup(); });
    els.accept.addEventListener('click', accept);
    els.reject.addEventListener('click', rejectIncoming);
    els.mute.addEventListener('click', toggleMute);
    els.camera.addEventListener('click', toggleCamera);
    els.switch.addEventListener('click', switchCamera);
    els.fullscreen.addEventListener('click', toggleFullscreen);
    document.addEventListener('fullscreenchange', function () {
      setIcon(els.fullscreen, document.fullscreenElement ? 'minimize' : 'maximize');
    });
  }

  function bindSocket() {
    var socket = deps.socket;

    socket.on('call:ringing', function (payload) {
      if (!session || session.direction !== 'out') return;
      session.id = payload.call_id;
      els.status.textContent = session.kind === 'video' ? 'Ringing…' : 'Calling…';
      beep(520, 0.16);
      // The server rings for CALL_RING_SECONDS; stop waiting at the same point
      // so the callee is not left with a stale incoming call.
      clearTimeout(ringTimer);
      ringTimer = setTimeout(function () {
        if (!session || session.connected || session.direction !== 'out') return;
        hangup(true);
        deps.toast('No answer.', 'info', 2600);
      }, 46000);
    });

    socket.on('call:incoming', function (payload) {
      if (session) {
        socket.emit('call:reject', { call_id: payload.call_id });
        return;
      }
      session = {
        id: payload.call_id,
        peer: payload.from_user,
        kind: payload.kind,
        direction: 'in',
        connected: false,
        startedAt: 0,
        conversationId: payload.conversation_id
      };
      showIncomingUi(payload.from_user, payload.kind);
    });

    socket.on('call:accepted', function (payload) {
      if (!session || payload.call_id !== session.id) return;
      clearTimeout(ringTimer);
      ringTimer = null;
      els.status.textContent = 'Connecting…';
      createPeerConnection();
      sendOffer();
    });

    socket.on('call:rejected', function (payload) {
      if (!session || payload.call_id !== session.id) return;
      var name = session.peer.display_name;
      cleanup();
      deps.toast(name + ' declined the call.', 'info');
    });

    socket.on('call:ended', function (payload) {
      if (!session || payload.call_id !== session.id) return;
      var wasConnected = session.connected;
      cleanup();
      deps.toast(wasConnected ? 'Call ended.' : 'Call cancelled.', 'info', 2600);
    });

    socket.on('call:busy', function () {
      if (!session) return;
      cleanup();
      deps.toast('They are on another call right now.', 'info');
    });

    socket.on('call:unavailable', function () {
      if (!session) return;
      cleanup();
      deps.toast('They are not online right now.', 'info');
    });

    socket.on('call:failed', function () {
      if (!session) return;
      cleanup();
      deps.toast('The call could not be placed.', 'error');
    });

    socket.on('call:signal', onSignal);
  }

  /* ------------------------------------------------------------ group calls */

  var groupCall = null;
  var groupInvite = null;

  function gcallEl(id) { return document.getElementById(id); }

  function ensureGroupInvite() {
    if (gcallEl('gcallInvite')) return;
    var card = document.createElement('div');
    card.className = 'gcall-invite';
    card.id = 'gcallInvite';
    card.hidden = true;
    card.innerHTML =
      '<img class="avatar" id="gcallInviteAvatar" alt="">' +
      '<div class="gcall-invite__body"><strong id="gcallInviteTitle">Group call</strong>' +
      '<span id="gcallInviteText"></span></div>' +
      '<button class="btn btn--primary btn--sm" id="gcallInviteJoin" type="button">Join</button>' +
      '<button class="icon-btn" id="gcallInviteClose" type="button" aria-label="Dismiss">' +
      '<svg class="icon" aria-hidden="true"><use href="#i-close"></use></svg></button>';
    document.body.appendChild(card);
    gcallEl('gcallInviteJoin').addEventListener('click', function () {
      var pending = groupInvite;
      card.hidden = true;
      groupInvite = null;
      if (pending) joinGroupCall(pending.call_id, pending);
    });
    gcallEl('gcallInviteClose').addEventListener('click', function () {
      card.hidden = true;
      groupInvite = null;
    });
  }

  function showGroupInvite(payload) {
    if (groupCall) {
      deps.toast('A group call is already happening.', 'info');
      return;
    }
    ensureGroupInvite();
    groupInvite = payload;
    var card = gcallEl('gcallInvite');
    var avatar = gcallEl('gcallInviteAvatar');
    avatar.src = deps.avatarSrc(payload.from_user || {});
    gcallEl('gcallInviteTitle').textContent = (payload.group && payload.group.name) || 'Group call';
    gcallEl('gcallInviteText').textContent =
      (payload.from_user ? payload.from_user.display_name : 'Someone') +
      ' started a ' + (payload.kind === 'video' ? 'video' : 'voice') + ' call';
    card.hidden = false;
  }

  function groupTile(userId, user) {
    var tile = document.createElement('div');
    tile.className = 'gcall-tile';
    tile.dataset.user = userId;
    var video = document.createElement('video');
    video.autoplay = true;
    video.playsInline = true;
    tile.appendChild(video);
    var img = document.createElement('img');
    img.className = 'gcall-tile__avatar';
    img.src = deps.avatarSrc(user || {});
    img.alt = '';
    tile.appendChild(img);
    var label = document.createElement('div');
    label.className = 'gcall-tile__label';
    var name = document.createElement('span');
    name.textContent = (user && user.display_name) || 'Member';
    label.appendChild(name);
    label.insertAdjacentHTML('beforeend', '<svg class="icon"><use href="#i-mic"></use></svg>');
    tile.appendChild(label);
    return tile;
  }

  function paintGroupGrid() {
    var grid = gcallEl('gcallGrid');
    if (!grid || !groupCall) return;
    var count = groupCall.participants.size + 1;
    grid.dataset.count = String(Math.min(count, 6));
    gcallEl('gcallCount').textContent = count + (count === 1 ? ' participant' : ' participants');
  }

  function addGroupTile(userId, user) {
    var grid = gcallEl('gcallGrid');
    if (!grid || grid.querySelector('[data-user="' + userId + '"]')) return null;
    var tile = groupTile(userId, user);
    if (userId === deps.userId()) {
      tile.classList.add('gcall-tile--self');
      var video = tile.querySelector('video');
      video.muted = true;
      video.classList.add('is-mirrored');
    }
    grid.appendChild(tile);
    paintGroupGrid();
    return tile;
  }

  function removeGroupTile(userId) {
    var grid = gcallEl('gcallGrid');
    if (!grid) return;
    var tile = grid.querySelector('[data-user="' + userId + '"]');
    if (tile) tile.remove();
    paintGroupGrid();
  }

  function createGroupPeer(userId) {
    var pc = new RTCPeerConnection({ iceServers: deps.config.ice_servers || [] });
    var entry = groupCall.peers.get(userId);
    if (entry) {
      entry.pc = pc;
      if (entry.stream) attachGroupStream(userId, entry.stream);
    }
    (groupCall.localStream ? groupCall.localStream.getTracks() : []).forEach(function (track) {
      pc.addTrack(track, groupCall.localStream);
    });
    pc.onicecandidate = function (event) {
      if (event.candidate) {
        deps.socket.emit('groupcall:signal', {
          call_id: groupCall.id,
          to: userId,
          payload: { candidate: event.candidate }
        });
      }
    };
    pc.ontrack = function (event) {
      var stream = event.streams[0];
      var current = groupCall && groupCall.peers.get(userId);
      if (current) current.stream = stream;
      attachGroupStream(userId, stream);
    };
    pc.onconnectionstatechange = function () {
      if (pc.connectionState === 'failed' && groupCall) {
        deps.toast('A participant lost connection.', 'error');
      }
    };
    return pc;
  }

  function attachGroupStream(userId, stream) {
    var tile = gcallEl('gcallGrid') && gcallEl('gcallGrid').querySelector('[data-user="' + userId + '"]');
    if (!tile) return;
    var video = tile.querySelector('video');
    if (video && video.srcObject !== stream) {
      video.srcObject = stream;
      video.play().catch(function () {});
      tile.classList.add('has-video');
    }
  }

  function groupMedia(kind) {
    return navigator.mediaDevices.getUserMedia({
      audio: true,
      video: kind === 'video'
    });
  }

  function beginGroupSession(payload, stream, callId) {
    groupCall = {
      id: callId,
      conversationId: payload.conversation_id,
      kind: payload.kind || 'audio',
      localStream: stream,
      participants: new Map(),
      peers: new Map(),
      muted: false,
      cameraOff: false,
      connectedAt: Date.now(),
      timer: null
    };
    var overlay = gcallEl('groupCall');
    overlay.hidden = false;
    overlay.classList.remove('is-minimized');
    gcallEl('gcallGrid').replaceChildren();
    gcallEl('gcallTitle').textContent = payload.group_name || 'Group call';
    gcallEl('gcallStatus').textContent = payload.kind === 'video' ? 'Video group call' : 'Voice group call';

    addGroupTile(deps.userId(), deps.me() || {});
    attachGroupStream(deps.userId(), stream);

    if (groupCall.timer) clearInterval(groupCall.timer);
    groupCall.timer = setInterval(function () {
      var seconds = Math.floor((Date.now() - groupCall.connectedAt) / 1000);
      gcallEl('gcallTimer').textContent = fmtDuration(seconds);
    }, 1000);

    beep(false);
  }

  function startGroupCall(conv, kind) {
    if (!navigator.mediaDevices) {
      deps.toast('Calls need a secure connection (HTTPS or localhost).', 'error');
      return;
    }
    if (groupCall || session) {
      deps.toast('You are already in a call.', 'info');
      return;
    }
    if (!conv || conv.type !== 'group') return;

    deps.toast('Starting group call…', 'info', 2000);
    groupMedia(kind).then(function (stream) {
      ensureGroupInvite();
      deps.socket.emit('groupcall:start', {
        conversation_id: conv.id,
        kind: kind
      });
      var pending = {
        conversation_id: conv.id,
        kind: kind,
        group_name: conv.title
      };
      var onStarted = function (state) {
        deps.socket.off('groupcall:started', onStarted);
        if (!state || !state.call_id) return;
        beginGroupSession(pending, stream, state.call_id);
      };
      deps.socket.on('groupcall:started', onStarted);
      setTimeout(function () {
        deps.socket.off('groupcall:started', onStarted);
        if (!groupCall) {
          stream.getTracks().forEach(function (track) { track.stop(); });
        }
      }, 12000);
    }).catch(function () {
      deps.toast('Microphone or camera permission was blocked.', 'error');
    });
  }

  function joinGroupCall(callId, info) {
    if (!navigator.mediaDevices) {
      deps.toast('Calls need a secure connection (HTTPS or localhost).', 'error');
      return;
    }
    if (groupCall) return;
    var kind = (info && info.kind) || 'audio';
    groupMedia(kind).then(function (stream) {
      deps.socket.emit('groupcall:join', { call_id: callId });

      var onJoined = function (payload) {
        deps.socket.off('groupcall:joined', onJoined);
        var call = payload.call;
        var self = call.participants.find(function (p) { return p.user.id === deps.userId(); });
        beginGroupSession({
          conversation_id: call.conversation_id,
          kind: call.kind,
          group_name: (info && info.group && info.group.name) || (info && info.group_name) || 'Group call'
        }, stream, callId);

        (payload.peers || []).forEach(function (peer) {
          groupCall.participants.set(peer.id, { user: peer, muted: false, camera: false });
          addGroupTile(peer.id, peer);
        });
        (call.participants || []).forEach(function (participant) {
          if (participant.user.id === deps.userId()) return;
          groupCall.participants.set(participant.user.id, participant);
          addGroupTile(participant.user.id, participant.user);
        });
        paintGroupGrid();

        (payload.peers || []).forEach(function (peer) {
          var pc = createGroupPeer(peer.id);
          pc.createOffer().then(function (offer) {
            return pc.setLocalDescription(offer);
          }).then(function () {
            deps.socket.emit('groupcall:signal', {
              call_id: callId,
              to: peer.id,
              payload: { sdp: pc.localDescription }
            });
          }).catch(function () {});
        });
      };
      deps.socket.on('groupcall:joined', onJoined);

      deps.socket.emit('groupcall:media', {
        call_id: callId,
        muted: false,
        camera: kind === 'video'
      });
    }).catch(function () {
      deps.toast('Could not access your microphone or camera.', 'error');
    });
  }

  function leaveGroupCall(silent) {
    if (!groupCall) return;
    var callId = groupCall.id;
    if (groupCall.timer) clearInterval(groupCall.timer);
    groupCall.peers.forEach(function (entry) {
      if (entry.pc) entry.pc.close();
    });
    if (groupCall.localStream) {
      groupCall.localStream.getTracks().forEach(function (track) { track.stop(); });
    }
    deps.socket.emit('groupcall:leave', { call_id: callId });
    groupCall = null;
    var overlay = gcallEl('groupCall');
    if (overlay) { overlay.hidden = true; overlay.classList.remove('is-minimized'); }
    var grid = gcallEl('gcallGrid');
    if (grid) grid.replaceChildren();
    if (!silent) deps.toast('You left the call.', 'info', 2200);
  }

  function toggleGroupMute() {
    if (!groupCall) return;
    groupCall.muted = !groupCall.muted;
    groupCall.localStream.getAudioTracks().forEach(function (track) { track.enabled = !groupCall.muted; });
    setIcon(gcallEl('gcallMute'), groupCall.muted ? 'mic-off' : 'mic');
    gcallEl('gcallMute').classList.toggle('is-off', groupCall.muted);
    deps.socket.emit('groupcall:media', { call_id: groupCall.id, muted: groupCall.muted });
  }

  function toggleGroupCamera() {
    if (!groupCall) return;
    var tracks = groupCall.localStream.getVideoTracks();
    if (!tracks.length) {
      deps.toast('This is a voice-only call.', 'info');
      return;
    }
    groupCall.cameraOff = !groupCall.cameraOff;
    tracks.forEach(function (track) { track.enabled = !groupCall.cameraOff; });
    setIcon(gcallEl('gcallCamera'), groupCall.cameraOff ? 'video-off' : 'video');
    gcallEl('gcallCamera').classList.toggle('is-off', groupCall.cameraOff);
    deps.socket.emit('groupcall:media', { call_id: groupCall.id, camera: !groupCall.cameraOff });
  }

  function bindGroupUi() {
    var mute = gcallEl('gcallMute');
    var camera = gcallEl('gcallCamera');
    var leave = gcallEl('gcallLeave');
    var minimize = gcallEl('gcallMinimize');
    if (mute) mute.addEventListener('click', toggleGroupMute);
    if (camera) camera.addEventListener('click', toggleGroupCamera);
    if (leave) leave.addEventListener('click', function () { leaveGroupCall(); });
    if (minimize) {
      minimize.addEventListener('click', function () {
        var overlay = gcallEl('groupCall');
        overlay.classList.toggle('is-minimized');
      });
    }
  }

  function bindGroupSocket() {
    var socket = deps.socket;
    socket.on('groupcall:incoming', function (payload) {
      if (socket.id === undefined) return;
      showGroupInvite(payload);
    });

    socket.on('groupcall:peer-joined', function (payload) {
      if (!groupCall || payload.call_id !== groupCall.id) return;
      groupCall.participants.set(payload.participant.user.id, payload.participant);
      addGroupTile(payload.participant.user.id, payload.participant.user);
    });

    socket.on('groupcall:peer-left', function (payload) {
      if (!groupCall || payload.call_id !== groupCall.id) return;
      var entry = groupCall.peers.get(payload.user_id);
      if (entry && entry.pc) entry.pc.close();
      groupCall.peers.delete(payload.user_id);
      groupCall.participants.delete(payload.user_id);
      removeGroupTile(payload.user_id);
    });

    socket.on('groupcall:state', function (state) {
      if (!groupCall || state.call_id !== groupCall.id) return;
      (state.participants || []).forEach(function (participant) {
        var tile = gcallEl('gcallGrid').querySelector('[data-user="' + participant.user.id + '"]');
        if (!tile) return;
        tile.classList.toggle('is-muted', !!participant.muted);
        tile.classList.toggle('is-camera-off', !participant.camera && state.kind === 'video');
        var use = tile.querySelector('.gcall-tile__label use');
        if (use) use.setAttribute('href', participant.muted ? '#i-mic-off' : '#i-mic');
      });
      gcallEl('gcallStatus').textContent =
        (state.kind === 'video' ? 'Video' : 'Voice') + ' group call · hosted by ' +
        ((state.participants[0] && state.participants[0].user.display_name) || 'a member');
    });

    socket.on('groupcall:ended', function (payload) {
      if (!groupCall || payload.call_id !== groupCall.id) return;
      leaveGroupCall(true);
      deps.toast('The group call ended.', 'info');
    });

    socket.on('groupcall:error', function (payload) {
      var reason = payload && payload.reason;
      deps.toast(reason === 'busy' ? 'You are already in a call.' : 'Could not join that call.', 'error');
    });

    socket.on('groupcall:signal', function (payload) {
      if (!groupCall || payload.call_id !== groupCall.id) return;
      var from = payload.from;
      var data = payload.payload || {};
      var entry = groupCall.peers.get(from) || { user: null, pc: null };
      groupCall.peers.set(from, entry);

      if (data.sdp) {
        if (data.sdp.type === 'offer') {
          var pc = entry.pc || createGroupPeer(from);
          pc.setRemoteDescription(new RTCSessionDescription(data.sdp)).then(function () {
            return pc.createAnswer();
          }).then(function (answer) {
            return pc.setLocalDescription(answer);
          }).then(function () {
            deps.socket.emit('groupcall:signal', {
              call_id: groupCall.id,
              to: from,
              payload: { sdp: pc.localDescription }
            });
          }).catch(function () {});
        } else if (entry.pc) {
          entry.pc.setRemoteDescription(new RTCSessionDescription(data.sdp)).catch(function () {});
        }
      } else if (data.candidate && entry.pc) {
        entry.pc.addIceCandidate(new RTCIceCandidate(data.candidate)).catch(function () {});
      }
    });
  }

  function groupCallActive() {
    return !!groupCall;
  }

  window.BreadgramCalls = {
    init: function (options) {
      deps = options;
      cacheElements();
      bindUi();
      bindSocket();
      bindGroupUi();
      bindGroupSocket();
    },
    start: start,
    startGroup: startGroupCall,
    isGroupActive: groupCallActive,
    onPresence: function () { /* reserved for future presence-aware call UI */ },
    isBusy: function () { return !!session; }
  };
})();

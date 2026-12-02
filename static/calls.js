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

  window.BreadgramCalls = {
    init: function (options) {
      deps = options;
      cacheElements();
      bindUi();
      bindSocket();
    },
    start: start,
    onPresence: function () { /* reserved for future presence-aware call UI */ },
    isBusy: function () { return !!session; }
  };
})();

/* Breadgram social surfaces: blogs, universe feed, creators, admin console. */
(function () {
  'use strict';

  var ctx = window.BreadgramSocial || {};
  var socket = null;

  function $(selector, root) { return (root || document).querySelector(selector); }
  function $$(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

  function toast(message) {
    var node = $('#toast');
    if (!node) { return; }
    node.textContent = message;
    node.hidden = false;
    requestAnimationFrame(function () { node.classList.add('is-visible'); });
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () {
      node.classList.remove('is-visible');
      setTimeout(function () { node.hidden = true; }, 220);
    }, 2600);
  }

  async function api(path, options) {
    var opts = Object.assign({ credentials: 'same-origin', headers: {} }, options || {});
    if (opts.body && !(opts.body instanceof FormData)) {
      opts.headers['Content-Type'] = 'application/json';
      if (typeof opts.body !== 'string') { opts.body = JSON.stringify(opts.body); }
    }
    var response = await fetch(path, opts);
    var payload = null;
    try { payload = await response.json(); } catch (error) { payload = null; }
    if (!response.ok || (payload && payload.ok === false)) {
      var message = (payload && (payload.error || payload.message)) || 'Something went wrong.';
      throw new Error(message);
    }
    return payload ? payload.data : null;
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function safePreviewHtml(raw) {
    var template = document.createElement('template');
    template.innerHTML = raw || '';
    $$('script,style,iframe,object,embed,form,input,button,link,meta', template.content).forEach(function (node) {
      node.remove();
    });
    $$('*', template.content).forEach(function (node) {
      Array.prototype.slice.call(node.attributes).forEach(function (attr) {
        var name = attr.name.toLowerCase();
        if (name.indexOf('on') === 0) { node.removeAttribute(attr.name); }
        if ((name === 'href' || name === 'src') && /^\s*(javascript|data):/i.test(attr.value)) {
          node.removeAttribute(attr.name);
        }
      });
    });
    return template.innerHTML;
  }

  function timeAgo(iso) {
    if (!iso) { return ''; }
    var then = new Date(iso).getTime();
    if (!then) { return ''; }
    var seconds = Math.max(1, Math.floor((Date.now() - then) / 1000));
    if (seconds < 60) { return 'just now'; }
    if (seconds < 3600) { return Math.floor(seconds / 60) + 'm ago'; }
    if (seconds < 86400) { return Math.floor(seconds / 3600) + 'h ago'; }
    if (seconds < 604800) { return Math.floor(seconds / 86400) + 'd ago'; }
    return new Date(iso).toLocaleDateString();
  }

  /* --- dialogs ---------------------------------------------------------- */

  function openDialog(options) {
    return new Promise(function (resolve) {
      var overlay = document.createElement('div');
      overlay.className = 'modal is-open';
      overlay.innerHTML =
        '<div class="modal__card" role="dialog" aria-modal="true">' +
        '<header class="modal__head"><h2>' + escapeHtml(options.title || '') + '</h2>' +
        '<button class="icon-btn" type="button" data-close aria-label="Close">&times;</button></header>' +
        '<div class="modal__body">' + (options.html || '') + '</div>' +
        '<footer class="modal__foot">' +
        '<button class="btn btn--ghost" type="button" data-cancel>' + escapeHtml(options.cancelText || 'Cancel') + '</button>' +
        '<button class="btn ' + (options.danger ? 'btn--danger' : 'btn--primary') + '" type="button" data-confirm>' +
        escapeHtml(options.confirmText || 'Confirm') + '</button></footer></div>';
      document.body.appendChild(overlay);
      function close(value) { overlay.remove(); resolve(value); }
      overlay.addEventListener('click', function (event) {
        if (event.target === overlay || event.target.closest('[data-close],[data-cancel]')) { close(null); }
        if (event.target.closest('[data-confirm]')) {
          var field = overlay.querySelector('[data-dialog-input]');
          close(field ? field.value.trim() : true);
        }
      });
      var input = overlay.querySelector('input,textarea,select');
      if (input) { input.focus(); }
    });
  }

  /* --- theme ------------------------------------------------------------ */

  function initTheme() {
    var button = $('#themeToggle');
    if (!button) { return; }
    button.addEventListener('click', function () {
      var next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', next);
      try { localStorage.setItem('breadgram-theme', next); } catch (error) { /* ignore */ }
    });
  }

  /* --- carousels -------------------------------------------------------- */

  function initCarousels() {
    $$('[data-carousel]').forEach(function (carousel) {
      var track = $('.s-carousel__track', carousel);
      if (!track) { return; }
      var step = function () { return Math.max(240, track.clientWidth * 0.8); };
      var prev = $('[data-carousel-prev]', carousel);
      var next = $('[data-carousel-next]', carousel);
      if (prev) { prev.addEventListener('click', function () { track.scrollBy({ left: -step(), behavior: 'smooth' }); }); }
      if (next) { next.addEventListener('click', function () { track.scrollBy({ left: step(), behavior: 'smooth' }); }); }
      track.addEventListener('wheel', function (event) {
        if (Math.abs(event.deltaY) > Math.abs(event.deltaX) && track.scrollWidth > track.clientWidth) {
          track.scrollLeft += event.deltaY;
          event.preventDefault();
        }
      }, { passive: false });
    });
  }

  /* --- generic actions -------------------------------------------------- */

  async function toggleFollow(button) {
    try {
      var data = await api('/api/follow/' + encodeURIComponent(button.dataset.follow), { method: 'POST' });
      var requested = !!data.requested;
      button.dataset.following = data.following ? '1' : '0';
      button.dataset.requested = requested ? '1' : '0';
      button.textContent = data.following ? 'Following' : requested ? 'Requested' : 'Follow';
      button.classList.toggle('btn--primary', !data.following && !requested);
      button.classList.toggle('btn--ghost', data.following || requested);
      toast(data.following ? 'Following' : requested ? 'Follow request sent' : 'Unfollowed');
    } catch (error) { toast(error.message); }
  }

  async function toggleBookmark(button) {
    try {
      var data = await api('/api/bookmarks', {
        method: 'POST',
        body: { target_type: button.dataset.targetType, target_id: button.dataset.targetId }
      });
      button.classList.toggle('is-active', data.bookmarked);
      if (button.classList.contains('btn')) {
        button.textContent = data.bookmarked ? 'Saved' : 'Save';
        button.classList.toggle('btn--primary', data.bookmarked);
        button.classList.toggle('btn--ghost', !data.bookmarked);
      }
      toast(data.bookmarked ? 'Saved to your bookmarks' : 'Removed from bookmarks');
    } catch (error) { toast(error.message); }
  }

  function shareUrl(url) {
    if (navigator.share) {
      navigator.share({ url: url }).catch(function () { /* dismissed */ });
      return;
    }
    if (navigator.clipboard) {
      navigator.clipboard.writeText(url).then(function () { toast('Link copied'); });
      return;
    }
    window.prompt('Copy this link', url);
  }

  async function reportContent(type, id) {
    var reason = await openDialog({
      title: 'Report content',
      html: '<label class="s-form"><span>What is wrong?</span><select data-dialog-input>' +
        '<option value="spam">Spam</option><option value="harassment">Harassment</option>' +
        '<option value="hate">Hate speech</option><option value="violence">Violence</option>' +
        '<option value="misinformation">Misinformation</option><option value="other">Other</option></select></label>',
      confirmText: 'Send report'
    });
    if (!reason) { return; }
    try {
      await api('/api/reports', { method: 'POST', body: { target_type: type, target_id: id, reason: reason } });
      toast('Report sent to the moderators');
    } catch (error) { toast(error.message); }
  }

  /* --- comments --------------------------------------------------------- */

  function commentNode(comment) {
    var wrap = document.createElement('div');
    wrap.className = 's-comment';
    wrap.dataset.commentId = comment.id;
    var replies = (comment.replies || []).map(commentNode).map(function (node) { return node.outerHTML; }).join('');
    wrap.innerHTML =
      '<img class="s-avatar s-avatar--sm" src="' + escapeHtml((comment.author && comment.author.avatar_url) || '/static/favicon.svg') + '" alt="">' +
      '<div class="s-comment__body">' +
      '<div class="s-comment__head"><strong>' + escapeHtml(comment.author ? comment.author.display_name : 'Someone') + '</strong>' +
      '<span>' + escapeHtml(timeAgo(comment.created_at)) + (comment.edited_at ? ' · edited' : '') + '</span></div>' +
      '<div class="s-comment__text">' + escapeHtml(comment.body) + '</div>' +
      '<div class="s-comment__actions">' +
      '<button type="button" data-like-comment="' + escapeHtml(comment.id) + '">Like' + (comment.likes ? ' · ' + comment.likes : '') + '</button>' +
      '<button type="button" data-reply-comment="' + escapeHtml(comment.id) + '">Reply</button>' +
      (comment.mine ? '<button type="button" data-delete-comment="' + escapeHtml(comment.id) + '">Delete</button>' : '') +
      '<button type="button" data-report data-target-type="' + (ctx.targetType === 'post' ? 'post_comment' : 'blog_comment') + '" data-target-id="' + escapeHtml(comment.id) + '">Report</button>' +
      '</div><div class="s-comment__replies">' + replies + '</div></div>';
    return wrap;
  }

  function threadComments(rows) {
    var map = {};
    rows.forEach(function (row) { map[row.id] = Object.assign({ replies: [] }, row); });
    var roots = [];
    rows.forEach(function (row) {
      if (row.parent_id && map[row.parent_id]) { map[row.parent_id].replies.push(map[row.id]); }
      else { roots.push(map[row.id]); }
    });
    return roots;
  }

  async function loadComments(type, id, list) {
    try {
      var path = type === 'post' ? '/api/posts/' + id + '/comments' : '/api/blogs/' + id + '/comments';
      var data = await api(path);
      var rows = threadComments(data.comments || []);
      list.innerHTML = '';
      if (!rows.length) {
        list.innerHTML = '<p class="muted small">No comments yet. Start the conversation.</p>';
        return;
      }
      rows.forEach(function (row) { list.appendChild(commentNode(row)); });
    } catch (error) {
      list.innerHTML = '<p class="muted small">' + escapeHtml(error.message) + '</p>';
    }
  }

  function initComments() {
    $$('[data-comments-for]').forEach(function (section) {
      var type = section.dataset.commentsFor;
      var id = section.dataset.targetId;
      var list = $('[data-comment-list]', section);
      if (!list) { return; }
      if (!section.hidden) { loadComments(type, id, list); }
      if (socket) { socket.emit('social:watch', { target_type: type, target_id: id }); }

      var form = $('[data-comment-form]', section);
      if (form) {
        form.addEventListener('submit', async function (event) {
          event.preventDefault();
          var textarea = $('textarea', form);
          var body = textarea.value.trim();
          if (!body) { return; }
          try {
            var path = type === 'post' ? '/api/posts/' + id + '/comments' : '/api/blogs/' + id + '/comments';
            await api(path, { method: 'POST', body: { body: body, parent_id: form.dataset.parentId || null } });
            textarea.value = '';
            form.dataset.parentId = '';
            await loadComments(type, id, list);
            var counter = $('[data-comment-count]');
            if (counter && counter.textContent) {
              counter.textContent = (parseInt(counter.textContent.replace(/\D/g, ''), 10) || 0) + 1;
            }
          } catch (error) { toast(error.message); }
        });
      }
    });

    document.addEventListener('click', async function (event) {
      var like = event.target.closest('[data-like-comment]');
      if (like) {
        var prefix = like.closest('[data-comments-for]').dataset.commentsFor === 'post' ? '/api/post-comments/' : '/api/blog-comments/';
        try {
          var data = await api(prefix + like.dataset.likeComment + '/like', { method: 'POST' });
          like.textContent = 'Like' + (data.likes ? ' · ' + data.likes : '');
        } catch (error) { toast(error.message); }
        return;
      }
      var reply = event.target.closest('[data-reply-comment]');
      if (reply) {
        var section = reply.closest('[data-comments-for]');
        var form = $('[data-comment-form]', section);
        if (form) {
          form.dataset.parentId = reply.dataset.replyComment;
          $('textarea', form).focus();
          toast('Replying to a comment');
        }
        return;
      }
      var del = event.target.closest('[data-delete-comment]');
      if (del) {
        var block = del.closest('[data-comments-for]');
        var isPost = block.dataset.commentsFor === 'post';
        var base = isPost ? '/api/post-comments/' : '/api/blog-comments/';
        try {
          await api(base + del.dataset.deleteComment, { method: 'DELETE' });
          await loadComments(block.dataset.commentsFor, block.dataset.targetId, $('[data-comment-list]', block));
          toast('Comment deleted');
        } catch (error) { toast(error.message); }
      }
    });
  }

  /* --- blog page -------------------------------------------------------- */

  function initBlogPage() {
    var like = $('[data-like-blog]');
    if (like) {
      like.addEventListener('click', async function () {
        try {
          var data = await api('/api/blogs/' + like.dataset.likeBlog + '/like', { method: 'POST' });
          like.dataset.liked = data.liked ? '1' : '0';
          like.classList.toggle('btn--primary', data.liked);
          like.classList.toggle('btn--ghost', !data.liked);
          like.innerHTML = (data.liked ? 'Liked' : 'Like') + ' · <span data-like-count>' + data.likes + '</span>';
        } catch (error) { toast(error.message); }
      });
    }
    $$('[data-delete-blog]').forEach(function (button) {
      button.addEventListener('click', async function () {
        var confirmed = await openDialog({
          title: 'Delete article?',
          html: '<p>This removes the article and its comments for everyone.</p>',
          confirmText: 'Delete',
          danger: true
        });
        if (!confirmed) { return; }
        try {
          await api('/api/blogs/' + button.dataset.deleteBlog, { method: 'DELETE' });
          window.location.href = '/blogs';
        } catch (error) { toast(error.message); }
      });
    });
  }

  /* --- editor ----------------------------------------------------------- */

  function initEditor() {
    var root = $('[data-editor]');
    if (!root) { return; }
    var kind = root.dataset.editor;
    var content = $('[data-editor-content]', root);
    var source = $('[data-editor-source]', root);
    var preview = $('[data-editor-preview]', root);
    var coverUrl = ctx.coverUrl || '';
    var media = [];

    $$('[data-cmd]', root).forEach(function (button) {
      button.addEventListener('mousedown', function (event) { event.preventDefault(); });
      button.addEventListener('click', function () {
        document.execCommand(button.dataset.cmd, false, null);
        content.focus();
      });
    });
    $$('[data-block]', root).forEach(function (button) {
      button.addEventListener('mousedown', function (event) { event.preventDefault(); });
      button.addEventListener('click', function () {
        document.execCommand('formatBlock', false, button.dataset.block);
        content.focus();
      });
    });
    $$('[data-insert]', root).forEach(function (button) {
      button.addEventListener('click', async function () {
        if (button.dataset.insert === 'link') {
          var url = window.prompt('Link URL', 'https://');
          if (!url || !/^https?:\/\//i.test(url)) { return; }
          document.execCommand('createLink', false, url);
        } else if (button.dataset.insert === 'image') {
          var image = window.prompt('Image URL (upload one first if needed)', 'https://');
          if (!image || !/^https?:\/\//i.test(image)) { return; }
          document.execCommand('insertImage', false, image);
        } else if (button.dataset.insert === 'hr') {
          document.execCommand('insertHorizontalRule');
        }
      });
    });

    var toggleSource = $('[data-toggle-source]', root);
    if (toggleSource) {
      toggleSource.addEventListener('click', function () {
        if (source.hidden) {
          source.value = content.innerHTML;
          source.hidden = false;
          content.hidden = true;
          source.focus();
        } else {
          content.innerHTML = source.value;
          source.hidden = true;
          content.hidden = false;
        }
      });
    }
    var togglePreview = $('[data-toggle-preview]', root);
    if (togglePreview) {
      togglePreview.addEventListener('click', function () {
        var html = source.hidden ? content.innerHTML : source.value;
        if (preview.hidden) {
          preview.innerHTML = safePreviewHtml(html);
          preview.hidden = false;
          content.hidden = true;
          source.hidden = true;
        } else {
          preview.hidden = true;
          content.hidden = source.hidden ? false : true;
          if (!source.hidden) { source.hidden = false; }
        }
      });
    }

    var coverInput = $('[data-cover-input]', root);
    if (coverInput) {
      coverInput.addEventListener('change', async function () {
        var file = coverInput.files && coverInput.files[0];
        if (!file) { return; }
        var form = new FormData();
        form.append('file', file);
        try {
          var data = await api('/api/upload', { method: 'POST', body: form });
          coverUrl = data.attachment.url;
          var box = $('[data-cover-preview]', root);
          if (box) { box.style.backgroundImage = 'url("' + coverUrl + '")'; box.innerHTML = ''; }
          toast('Cover uploaded');
        } catch (error) { toast(error.message); }
      });
    }

    var mediaInput = $('[data-media-input]', root);
    if (mediaInput) {
      mediaInput.addEventListener('change', async function () {
        var files = Array.prototype.slice.call(mediaInput.files || []);
        for (var index = 0; index < files.length; index += 1) {
          var form = new FormData();
          form.append('file', files[index]);
          try {
            var data = await api('/api/upload', { method: 'POST', body: form });
            media.push({ url: data.attachment.url, kind: data.attachment.kind });
          } catch (error) { toast(error.message); }
        }
        renderMedia();
        mediaInput.value = '';
      });
    }

    function renderMedia() {
      var list = $('[data-media-list]', root);
      if (!list) { return; }
      list.innerHTML = '';
      media.forEach(function (item, index) {
        var thumb = document.createElement('div');
        thumb.className = 's-thumb';
        thumb.innerHTML = (item.kind === 'video'
          ? '<video src="' + escapeHtml(item.url) + '"></video>'
          : '<img src="' + escapeHtml(item.url) + '" alt="">') +
          '<button type="button" data-remove="' + index + '">&times;</button>';
        list.appendChild(thumb);
      });
      $$('[data-remove]', list).forEach(function (button) {
        button.addEventListener('click', function () {
          media.splice(Number(button.dataset.remove), 1);
          renderMedia();
        });
      });
    }

    function collect() {
      var body = source.hidden ? content.innerHTML : source.value;
      var payload = {
        title: ($('[name="title"]', root) || {}).value || '',
        body_html: body,
        content_html: body,
        status: 'draft'
      };
      var subtitle = $('[name="subtitle"]', root);
      if (subtitle) { payload.subtitle = subtitle.value; }
      var category = $('[name="category"]', root);
      if (category) { payload.category = category.value; }
      var tags = $('[name="tags"]', root);
      if (tags) { payload.tags = tags.value; }
      if (kind === 'blog') {
        payload.cover_url = coverUrl;
        payload.content_html = body;
      } else {
        payload.body_html = body;
        payload.media = media;
      }
      return payload;
    }

    var composer = ctx.kind || 'post';

    async function savePoll() {
      var question = (($('[name="question"]', root) || {}).value || '').trim();
      var raw = (($('[name="options"]', root) || {}).value || '');
      var options = raw.split('\n').map(function (line) { return line.trim(); }).filter(Boolean);
      if (!question) { toast('Ask a question first'); return; }
      if (options.length < 2) { toast('Add at least two options'); return; }
      try {
        await api('/api/polls', {
          method: 'POST',
          body: {
            question: question,
            options: options,
            multiple: !!($('[name="multiple"]', root) || {}).checked,
            expires_in_hours: Number(($('[name="expires_in_hours"]', root) || {}).value || 0)
          }
        });
        toast('Poll created');
        window.location.href = '/universe';
      } catch (error) { toast(error.message); }
    }

    async function saveEvent() {
      var title = (($('[name="title"]', root) || {}).value || '').trim();
      var startsAt = (($('[name="starts_at"]', root) || {}).value || '');
      if (!title) { toast('Give the event a title'); return; }
      if (!startsAt) { toast('Pick a start time'); return; }
      try {
        await api('/api/events', {
          method: 'POST',
          body: {
            title: title,
            starts_at: startsAt,
            location: (($('[name="location"]', root) || {}).value || ''),
            description: (($('[name="description"]', root) || {}).value || ''),
            link: (($('[name="link"]', root) || {}).value || '')
          }
        });
        toast('Event created');
        window.location.href = '/universe';
      } catch (error) { toast(error.message); }
    }

    $$('[data-save]', root).forEach(function (button) {
      button.addEventListener('click', async function () {
        if (composer === 'poll') { await savePoll(); return; }
        if (composer === 'event') { await saveEvent(); return; }
        var payload = collect();
        payload.status = button.dataset.save;
        if (!payload.title.trim()) {
          toast('Give it a title first');
          return;
        }
        var url = kind === 'blog'
          ? (ctx.blogId ? '/api/blogs/' + ctx.blogId : '/api/blogs')
          : '/api/posts';
        try {
          var data = await api(url, { method: ctx.blogId ? 'PATCH' : 'POST', body: payload });
          toast(payload.status === 'published' ? 'Published' : 'Draft saved');
          var id = data.blog ? data.blog.id : (data.post ? data.post.id : null);
          if (payload.status === 'published' && id) {
            window.location.href = kind === 'blog' ? '/blogs/' + id : '/universe';
          } else if (id && kind === 'blog') {
            ctx.blogId = id;
            window.history.replaceState({}, '', '/blogs/' + id + '/edit');
          }
        } catch (error) { toast(error.message); }
      });
    });
  }

  /* --- universe --------------------------------------------------------- */

  function renderPost(post) {
    var article = document.createElement('article');
    article.className = 's-post';
    article.dataset.postId = post.id;
    var media = (post.media || []).map(function (item) {
      return item.kind === 'video'
        ? '<video src="' + escapeHtml(item.url) + '" controls preload="metadata"></video>'
        : '<img src="' + escapeHtml(item.url) + '" alt="">';
    }).join('');
    article.innerHTML =
      '<header class="s-post__head"><a class="s-author" href="/u/' + encodeURIComponent(post.author.username) + '">' +
      '<img class="s-avatar" src="' + escapeHtml(post.author.avatar_url || '/static/favicon.svg') + '" alt="">' +
      '<span><strong>' + escapeHtml(post.author.display_name) + '</strong><small>@' + escapeHtml(post.author.username) +
      ' · ' + escapeHtml(timeAgo(post.published_at)) + '</small></span></a>' +
      '<div class="s-post__badges">' + (post.official ? '<span class="s-chip s-chip--official">Official</span>' : '') +
      (post.pinned ? '<span class="s-chip s-chip--pinned">Pinned</span>' : '') + '</div></header>' +
      '<h2 class="s-post__title">' + escapeHtml(post.title) + '</h2>' +
      '<div class="s-prose">' + safePreviewHtml(post.body_html) + '</div>' +
      (media ? '<div class="s-media s-media--' + (post.media.length > 4 ? 4 : post.media.length) + '">' + media + '</div>' : '') +
      (post.tags && post.tags.length ? '<div class="s-tags">' + post.tags.map(function (tag) { return '<span class="s-chip">#' + escapeHtml(tag) + '</span>'; }).join('') + '</div>' : '') +
      '<footer class="s-post__foot">' +
      '<button class="s-action' + (post.liked ? ' is-active' : '') + '" type="button" data-like-post="' + post.id + '">❤ <span data-like-count>' + post.likes + '</span></button>' +
      '<button class="s-action" type="button" data-toggle-comments="' + post.id + '">💬 <span data-comment-count>' + post.comments + '</span></button>' +
      '<button class="s-action" type="button" data-bookmark data-target-type="post" data-target-id="' + post.id + '">Save</button>' +
      '<button class="s-action s-action--muted" type="button" data-report data-target-type="post" data-target-id="' + post.id + '">Report</button>' +
      '</footer>';
    return article;
  }

  function initUniverse() {
    var feed = $('[data-feed]');
    var filters = $('[data-feed-filters]');
    if (feed && filters) {
      $$('.s-filter', filters).forEach(function (button) {
        button.addEventListener('click', async function () {
          $$('.s-filter', filters).forEach(function (other) { other.classList.remove('is-active'); });
          button.classList.add('is-active');
          try {
            var data = await api('/api/posts?filter=' + encodeURIComponent(button.dataset.filter));
            feed.innerHTML = '';
            if (!data.posts.length) {
              feed.innerHTML = '<div class="s-empty"><h3>Nothing here yet</h3><p>Try another filter.</p></div>';
              return;
            }
            data.posts.forEach(function (post) { feed.appendChild(renderPost(post)); });
          } catch (error) { toast(error.message); }
        });
      });
    }

    document.addEventListener('click', async function (event) {
      var like = event.target.closest('[data-like-post]');
      if (like) {
        try {
          var data = await api('/api/posts/' + like.dataset.likePost + '/like', { method: 'POST' });
          like.classList.toggle('is-active', data.liked);
          var counter = $('[data-like-count]', like);
          if (counter) { counter.textContent = data.likes; }
        } catch (error) { toast(error.message); }
        return;
      }
      var toggle = event.target.closest('[data-toggle-comments]');
      if (toggle) {
        var article = toggle.closest('.s-post');
        var panel = $('.s-comments', article);
        if (!panel) { return; }
        panel.hidden = !panel.hidden;
        if (!panel.hidden) { loadComments('post', toggle.dataset.toggleComments, $('[data-comment-list]', panel)); }
        return;
      }
      var reaction = event.target.closest('[data-reaction-post]');
      if (reaction) {
        try {
          var result = await api('/api/posts/' + reaction.dataset.reactionPost + '/react', {
            method: 'POST', body: { emoji: reaction.dataset.emoji }
          });
          var count = $('[data-react-count]', reaction);
          if (count) { count.textContent = result.reactions[reaction.dataset.emoji] || 0; }
        } catch (error) { toast(error.message); }
        return;
      }
      var vote = event.target.closest('[data-vote]');
      if (vote) {
        var poll = vote.closest('[data-poll-id]');
        try {
          var voted = await api('/api/polls/' + poll.dataset.pollId + '/vote', {
            method: 'POST', body: { option_ids: [vote.dataset.vote] }
          });
          $$('[data-vote]', poll).forEach(function (option) {
            option.classList.toggle('is-chosen', voted.poll.my_votes.indexOf(option.dataset.vote) !== -1);
          });
          toast('Vote counted');
          setTimeout(function () { window.location.reload(); }, 400);
        } catch (error) { toast(error.message); }
        return;
      }
      var interest = event.target.closest('[data-event-interest]');
      if (interest) {
        try {
          var going = await api('/api/events/' + interest.dataset.eventInterest + '/interest', { method: 'POST' });
          interest.dataset.going = going.going ? '1' : '0';
          interest.textContent = going.going ? 'Going' : 'Interested';
        } catch (error) { toast(error.message); }
      }
    });
  }

  /* --- admin ------------------------------------------------------------ */

  async function loadAdminOverview() {
    try {
      var data = await api('/api/admin/overview');
      Object.keys(data.stats).forEach(function (key) {
        var node = document.querySelector('[data-stat="' + key + '"]');
        if (node) { node.textContent = data.stats[key]; }
      });
    } catch (error) { toast(error.message); }
  }

  async function loadReports(status) {
    var list = $('[data-report-list]');
    if (!list) { return; }
    list.innerHTML = '<p class="muted small">Loading…</p>';
    try {
      var data = await api('/api/admin/reports?status=' + encodeURIComponent(status || 'open'));
      list.innerHTML = '';
      if (!data.reports.length) {
        list.innerHTML = '<p class="muted small">No reports in this view.</p>';
        return;
      }
      data.reports.forEach(function (report) {
        var row = document.createElement('div');
        row.className = 's-row';
        row.innerHTML =
          '<div><strong>' + escapeHtml(report.target_type.replace('_', ' ')) + '</strong> ' +
          '<span class="muted small">' + escapeHtml(report.target_label || report.target_id) + '</span>' +
          '<div class="s-meta"><span class="s-chip">' + escapeHtml(report.reason) + '</span>' +
          '<span>' + escapeHtml(timeAgo(report.created_at)) + '</span>' +
          '<span>by @' + escapeHtml(report.reporter ? report.reporter.username : 'unknown') + '</span>' +
          '<span class="s-chip s-chip--' + escapeHtml(report.status) + '">' + escapeHtml(report.status) + '</span></div></div>' +
          '<div class="s-row__actions">' +
          (report.status === 'open'
            ? '<button class="btn btn--ghost btn--sm" type="button" data-report-action="dismiss" data-report-id="' + report.id + '">Dismiss</button>' +
              '<button class="btn btn--ghost btn--sm" type="button" data-report-action="warn" data-report-id="' + report.id + '">Warn</button>' +
              '<button class="btn btn--danger btn--sm" type="button" data-report-action="remove" data-report-id="' + report.id + '">Remove</button>'
            : '<span class="muted small">' + escapeHtml(report.action || '') + '</span>') +
          '</div>';
        list.appendChild(row);
      });
    } catch (error) { list.innerHTML = '<p class="muted small">' + escapeHtml(error.message) + '</p>'; }
  }

  async function loadUsers(query) {
    var list = $('[data-user-list]');
    if (!list) { return; }
    try {
      var data = await api('/api/admin/users?q=' + encodeURIComponent(query || ''));
      list.innerHTML = '';
      data.users.forEach(function (user) {
        var row = document.createElement('div');
        row.className = 's-row';
        row.innerHTML =
          '<div><strong>' + escapeHtml(user.display_name) + '</strong> <span class="muted small">@' + escapeHtml(user.username) + '</span>' +
          '<div class="s-meta"><span class="s-chip">' + escapeHtml(user.role) + '</span>' +
          (user.suspended ? '<span class="s-chip s-chip--draft">suspended</span>' : '') +
          '<span>' + escapeHtml(user.email || '') + '</span></div></div>' +
          '<div class="s-row__actions">' +
          (user.role === 'owner'
            ? '<span class="muted small">Platform owner</span>'
            : '<select data-role-select="' + user.id + '">' +
              ['user', 'moderator', 'admin'].map(function (role) {
                return '<option value="' + role + '"' + (user.role === role ? ' selected' : '') + '>' + role + '</option>';
              }).join('') + '</select>' +
              (user.suspended
                ? '<button class="btn btn--ghost btn--sm" type="button" data-user-action="restore" data-user-id="' + user.id + '">Restore</button>'
                : '<button class="btn btn--danger btn--sm" type="button" data-user-action="suspend" data-user-id="' + user.id + '">Suspend</button>')) +
          '</div>';
        list.appendChild(row);
      });
      if (!data.users.length) { list.innerHTML = '<p class="muted small">No users matched.</p>'; }
    } catch (error) { list.innerHTML = '<p class="muted small">' + escapeHtml(error.message) + '</p>'; }
  }

  async function loadAnnouncements() {
    var list = $('[data-announcement-list]');
    if (!list) { return; }
    try {
      var data = await api('/api/admin/announcements');
      list.innerHTML = '';
      if (!data.announcements.length) {
        list.innerHTML = '<p class="muted small">No announcements yet.</p>';
        return;
      }
      data.announcements.forEach(function (item) {
        var row = document.createElement('div');
        row.className = 's-row';
        row.innerHTML =
          '<div><strong>' + escapeHtml(item.title) + '</strong>' +
          '<div class="s-meta"><span class="s-chip">' + escapeHtml(item.level) + '</span>' +
          (item.pinned ? '<span class="s-chip s-chip--pinned">pinned</span>' : '') +
          '<span>' + escapeHtml(timeAgo(item.created_at)) + '</span></div></div>' +
          '<div class="s-row__actions">' +
          '<button class="btn btn--ghost btn--sm" type="button" data-announcement-pin="' + item.id + '" data-pinned="' + (item.pinned ? '1' : '0') + '">' +
          (item.pinned ? 'Unpin' : 'Pin') + '</button>' +
          '<button class="btn btn--ghost btn--sm" type="button" data-announcement-delete="' + item.id + '">Delete</button>' +
          '</div>';
        list.appendChild(row);
      });
    } catch (error) { list.innerHTML = '<p class="muted small">' + escapeHtml(error.message) + '</p>'; }
  }

  async function loadLogs() {
    var list = $('[data-log-list]');
    if (!list) { return; }
    try {
      var data = await api('/api/admin/logs');
      list.innerHTML = '';
      if (!data.logs.length) { list.innerHTML = '<p class="muted small">No activity recorded yet.</p>'; return; }
      data.logs.forEach(function (row) {
        var item = document.createElement('div');
        item.className = 's-log';
        item.innerHTML = '<span><strong>' + escapeHtml(row.action) + '</strong> · ' + escapeHtml(row.target || '') +
          (row.detail ? ' <span class="muted">(' + escapeHtml(row.detail) + ')</span>' : '') + '</span>' +
          '<span class="muted small">' + escapeHtml(row.actor) + ' · ' + escapeHtml(timeAgo(row.created_at)) + '</span>';
        list.appendChild(item);
      });
    } catch (error) { list.innerHTML = '<p class="muted small">' + escapeHtml(error.message) + '</p>'; }
  }

  function initAdmin() {
    if (ctx.page !== 'admin') { return; }
    loadAdminOverview();
    loadReports('open');

    $$('[data-admin-tabs] .s-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        $$('[data-admin-tabs] .s-tab').forEach(function (other) { other.classList.remove('is-active'); });
        tab.classList.add('is-active');
        $$('[data-panel]').forEach(function (panel) { panel.hidden = panel.dataset.panel !== tab.dataset.tab; });
        if (tab.dataset.tab === 'users') { loadUsers(''); }
        if (tab.dataset.tab === 'announcements') { loadAnnouncements(); }
        if (tab.dataset.tab === 'logs') { loadLogs(); }
      });
    });

    $$('[data-report-status]').forEach(function (button) {
      button.addEventListener('click', function () {
        $$('[data-report-status]').forEach(function (other) { other.classList.remove('is-active'); });
        button.classList.add('is-active');
        loadReports(button.dataset.reportStatus);
      });
    });

    document.addEventListener('click', async function (event) {
      var action = event.target.closest('[data-report-action]');
      if (action) {
        try {
          await api('/api/admin/reports/' + action.dataset.reportId, {
            method: 'POST', body: { action: action.dataset.reportAction }
          });
          toast('Report ' + action.dataset.reportAction + 'd');
          loadReports(document.querySelector('[data-report-status].is-active').dataset.reportStatus);
          loadAdminOverview();
        } catch (error) { toast(error.message); }
        return;
      }
      var userAction = event.target.closest('[data-user-action]');
      if (userAction) {
        var body = { action: userAction.dataset.userAction };
        if (body.action === 'suspend') {
          var reason = await openDialog({
            title: 'Suspend account',
            html: '<label class="s-form"><span>Reason (shown to the user)</span><input data-dialog-input type="text" maxlength="200"></label>',
            confirmText: 'Suspend',
            danger: true
          });
          if (reason === null) { return; }
          body.reason = reason;
        }
        try {
          await api('/api/admin/users/' + userAction.dataset.userId, { method: 'POST', body: body });
          toast('Account updated');
          loadUsers(($('[data-user-search] input') || {}).value || '');
        } catch (error) { toast(error.message); }
        return;
      }
      var pin = event.target.closest('[data-announcement-pin]');
      if (pin) {
        try {
          await api('/api/admin/announcements/' + pin.dataset.announcementPin, {
            method: 'PATCH', body: { pinned: pin.dataset.pinned !== '1' }
          });
          loadAnnouncements();
        } catch (error) { toast(error.message); }
        return;
      }
      var remove = event.target.closest('[data-announcement-delete]');
      if (remove) {
        try {
          await api('/api/admin/announcements/' + remove.dataset.announcementDelete, { method: 'DELETE' });
          loadAnnouncements();
          toast('Announcement deleted');
        } catch (error) { toast(error.message); }
      }
    });

    document.addEventListener('change', async function (event) {
      var select = event.target.closest('[data-role-select]');
      if (!select) { return; }
      try {
        await api('/api/admin/users/' + select.dataset.roleSelect, {
          method: 'POST', body: { action: 'role', role: select.value }
        });
        toast('Role updated');
      } catch (error) { toast(error.message); }
    });

    var userSearch = $('[data-user-search]');
    if (userSearch) {
      userSearch.addEventListener('submit', function (event) {
        event.preventDefault();
        loadUsers($('input', userSearch).value);
      });
    }

    var announcementForm = $('[data-announcement-form]');
    if (announcementForm) {
      announcementForm.addEventListener('submit', async function (event) {
        event.preventDefault();
        var form = new FormData(announcementForm);
        try {
          await api('/api/admin/announcements', {
            method: 'POST',
            body: {
              title: form.get('title'),
              body_html: form.get('body_html'),
              level: form.get('level'),
              pinned: form.get('pinned') === 'on'
            }
          });
          announcementForm.reset();
          toast('Announcement published');
          loadAnnouncements();
        } catch (error) { toast(error.message); }
      });
    }
  }

  /* --- boot ------------------------------------------------------------- */

  document.addEventListener('click', function (event) {
    var follow = event.target.closest('[data-follow]');
    if (follow) { toggleFollow(follow); return; }
    var bookmark = event.target.closest('[data-bookmark]');
    if (bookmark) { toggleBookmark(bookmark); return; }
    var share = event.target.closest('[data-share-url]');
    if (share) { shareUrl(share.dataset.shareUrl); return; }
    var report = event.target.closest('[data-report]');
    if (report) { reportContent(report.dataset.targetType, report.dataset.targetId); return; }
    var del = event.target.closest('[data-delete-blog]');
    if (del && !ctx.page) { /* handled in initBlogPage */ }
  });

  function initSocket() {
    if (typeof io !== 'function') { return; }
    try {
      socket = io({ transports: ['websocket', 'polling'] });
      socket.on('social:comment', function (payload) {
        if (ctx.page === 'blog' && payload.target_type === 'blog' && payload.target_id === ctx.targetId) {
          var list = $('[data-comment-list]');
          if (list) { loadComments('blog', ctx.targetId, list); }
        }
      });
    } catch (error) { socket = null; }
  }

  initTheme();
  initCarousels();
  initSocket();
  initBlogPage();
  initEditor();
  initComments();
  initUniverse();
  initAdmin();
})();

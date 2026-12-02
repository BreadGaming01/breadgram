/* Breadgram — authentication screen behaviour */
(function () {
  'use strict';

  var form = document.getElementById('authForm');
  var alertBox = document.getElementById('formAlert');
  var submitBtn = document.getElementById('submitBtn');
  var mode = form ? form.dataset.mode : 'login';

  /* Theme ---------------------------------------------------------------- */
  var root = document.documentElement;
  var themeBtn = document.getElementById('themeToggle');
  function paintThemeIcon() {
    var use = themeBtn && themeBtn.querySelector('use');
    if (!use) return;
    use.setAttribute('href', root.dataset.theme === 'dark' ? '#i-sun' : '#i-moon');
  }
  if (themeBtn) {
    themeBtn.addEventListener('click', function () {
      var next = root.dataset.theme === 'dark' ? 'light' : 'dark';
      root.dataset.theme = next;
      try { localStorage.setItem('breadgram-theme', next); } catch (e) {}
      paintThemeIcon();
    });
    paintThemeIcon();
  }

  /* Password visibility -------------------------------------------------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-toggle-password]'), function (btn) {
    btn.addEventListener('click', function () {
      var input = document.getElementById(btn.dataset.togglePassword);
      if (!input) return;
      var show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      btn.classList.toggle('is-revealed', show);
    });
  });

  /* Avatar preview ------------------------------------------------------- */
  var avatarInput = document.getElementById('avatarInput');
  var avatarPreview = document.getElementById('avatarPreview');
  var avatarFallback = document.getElementById('avatarFallback');
  if (avatarInput) {
    avatarInput.addEventListener('change', function () {
      var file = avatarInput.files && avatarInput.files[0];
      if (!file) return;
      if (file.size > 4 * 1024 * 1024) {
        showAlert('That picture is larger than 4 MB. Please choose a smaller one.');
        avatarInput.value = '';
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        avatarPreview.src = reader.result;
        avatarPreview.hidden = false;
        avatarFallback.hidden = true;
      };
      reader.readAsDataURL(file);
    });
  }

  /* Alerts --------------------------------------------------------------- */
  function showAlert(message) {
    alertBox.textContent = message;
    alertBox.className = 'alert alert--error';
    alertBox.hidden = false;
  }
  function hideAlert() {
    alertBox.hidden = true;
    alertBox.textContent = '';
  }

  function clearErrors() {
    hideAlert();
    Array.prototype.forEach.call(document.querySelectorAll('.field__error'), function (node) {
      node.hidden = true;
      node.textContent = '';
    });
    Array.prototype.forEach.call(document.querySelectorAll('[aria-invalid]'), function (node) {
      node.removeAttribute('aria-invalid');
    });
  }

  function showFieldErrors(fields) {
    var first = null;
    Object.keys(fields || {}).forEach(function (name) {
      var node = document.querySelector('[data-error-for="' + name + '"]');
      var input = document.getElementById(name === 'confirm_password' ? 'confirm_password' : name);
      if (node) {
        node.textContent = fields[name];
        node.hidden = false;
      }
      if (input) {
        input.setAttribute('aria-invalid', 'true');
        if (!first) first = input;
      }
    });
    if (first) first.focus();
  }

  /* Submit --------------------------------------------------------------- */
  if (form) {
    form.addEventListener('input', function (event) {
      var field = event.target.closest('.field');
      if (field) {
        var err = field.querySelector('.field__error');
        if (err) { err.hidden = true; err.textContent = ''; }
        event.target.removeAttribute('aria-invalid');
      }
    });

    form.addEventListener('submit', async function (event) {
      event.preventDefault();
      clearErrors();

      var data = new FormData(form);
      if (mode === 'login') {
        data.delete('remember');
        if (document.getElementById('remember').checked) data.set('remember', '1');
      }

      var label = submitBtn.querySelector('.btn__label');
      var spinner = submitBtn.querySelector('.spinner');
      submitBtn.disabled = true;
      spinner.hidden = false;
      label.textContent = mode === 'register' ? 'Creating account…' : 'Signing in…';

      try {
        var response = await fetch(mode === 'register' ? '/api/auth/register' : '/api/auth/login', {
          method: 'POST',
          body: data,
          credentials: 'same-origin',
          headers: { Accept: 'application/json' }
        });
        var payload = null;
        try { payload = await response.json(); } catch (e) {}

        if (!response.ok || !payload || payload.ok === false) {
          var error = (payload && payload.error) || {};
          if (error.fields) showFieldErrors(error.fields);
          showAlert(error.message || 'We could not complete that request. Please try again.');
          return;
        }
        window.location.href = '/chat';
      } catch (err) {
        showAlert('Network problem — check your connection and try again.');
      } finally {
        submitBtn.disabled = false;
        spinner.hidden = true;
        label.textContent = mode === 'register' ? 'Create account' : 'Sign in';
      }
    });
  }
})();

/* Приход Благовещения — плавающий чат-помощник.
 *
 * Plain JavaScript, no framework, no polling: the bot answers inside the same
 * request that sends the question (chat/views.py), so the page only ever does
 * two things — load the thread once when the panel is first opened, and POST
 * a message.
 *
 * Message text is inserted as text nodes, never as HTML: a reply is model
 * output and must not be able to inject markup. Bare URLs and site paths are
 * turned into links by building the <a> elements by hand.
 */
(function () {
  'use strict';

  var root = document.getElementById('pchat');
  if (!root) return;

  function $(id) { return document.getElementById(id); }

  var fab       = $('pchat-fab');
  var panel     = $('pchat-panel');
  var closeBtn  = $('pchat-close');
  var thread    = $('pchat-thread');
  var form      = $('pchat-form');
  var input     = $('pchat-input');
  var sendBtn   = $('pchat-send');
  var chips     = $('pchat-chips');
  var errorBox  = $('pchat-error');
  var fileBtn   = $('pchat-attach');
  var fileIn    = $('pchat-file');
  var attached  = $('pchat-attachment');
  var thumb     = $('pchat-thumb');
  var fileName  = $('pchat-filename');
  var removeBtn = $('pchat-remove');

  var HISTORY_URL = root.getAttribute('data-history-url');
  var SEND_URL    = root.getAttribute('data-send-url');
  var CSRF        = root.getAttribute('data-csrf');
  var ERROR_TEXT  = root.getAttribute('data-text-error');
  // The page language. The endpoints sit outside the /en/ URL prefix, so
  // this is how the server knows which language to answer and link in.
  var LANG        = root.getAttribute('data-lang') || '';
  var TOO_BIG     = root.getAttribute('data-text-photo-too-big') || '';
  var BAD_TYPE    = root.getAttribute('data-text-photo-type') || '';
  var SENDING     = root.getAttribute('data-text-photo-sending') || '';

  var MAX_PHOTO_BYTES = 5 * 1024 * 1024;
  var PHOTO_TYPES = ['image/jpeg', 'image/png', 'image/gif', 'image/webp'];
  var pendingPhoto = null;

  var loaded = false;   // history fetched?
  var busy = false;     // a reply is being composed

  // ── Rendering ───────────────────────────────────────────────────────────
  // A full URL, or a site path that starts with "/" at the start of the text
  // or after a space or an opening bracket (no lookbehind: older Safari).
  var LINK_RE = /(^|[\s(«"])(https?:\/\/[^\s<>«»"]+|\/[A-Za-z0-9_\-\/?=&%.#]+)/g;
  var TRAILING = '.,;:!?)»"';

  function appendLinked(el, text) {
    var last = 0, m;
    LINK_RE.lastIndex = 0;
    while ((m = LINK_RE.exec(text)) !== null) {
      var start = m.index + m[1].length;
      if (start > last) el.appendChild(document.createTextNode(text.slice(last, start)));
      var url = m[2], trail = '';
      while (url && TRAILING.indexOf(url.charAt(url.length - 1)) !== -1) {
        trail = url.charAt(url.length - 1) + trail;
        url = url.slice(0, -1);
      }
      if (url.length > 1) {
        var a = document.createElement('a');
        a.href = url;
        a.textContent = url;
        if (url.charAt(0) !== '/') { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
        el.appendChild(a);
      } else {
        el.appendChild(document.createTextNode(url));
      }
      if (trail) el.appendChild(document.createTextNode(trail));
      last = start + m[2].length;
    }
    if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
  }

  function addMessage(msg) {
    var row = document.createElement('div');
    row.className = 'pchat-row ' + (msg.from_bot ? 'is-bot' : 'is-visitor');
    var wrap = document.createElement('div');
    var bubble = document.createElement('div');
    bubble.className = 'pchat-bubble';
    appendLinked(bubble, msg.body || '');
    wrap.appendChild(bubble);
    if (msg.time) {
      var t = document.createElement('span');
      t.className = 'pchat-time';
      t.textContent = msg.time;
      wrap.appendChild(t);
    }
    row.appendChild(wrap);
    thread.appendChild(row);
    scrollDown();
    return row;
  }

  function addTyping() {
    var row = document.createElement('div');
    row.className = 'pchat-row is-bot';
    var bubble = document.createElement('div');
    bubble.className = 'pchat-bubble';
    var dots = document.createElement('div');
    dots.className = 'pchat-typing';
    dots.setAttribute('aria-hidden', 'true');
    for (var i = 0; i < 3; i++) dots.appendChild(document.createElement('span'));
    bubble.appendChild(dots);
    row.appendChild(bubble);
    thread.appendChild(row);
    scrollDown();
    return row;
  }

  function removeNode(node) { if (node && node.parentNode) node.parentNode.removeChild(node); }
  function scrollDown() { thread.scrollTop = thread.scrollHeight; }

  function showError(text) {
    errorBox.textContent = text || ERROR_TEXT;
    errorBox.hidden = false;
  }
  function clearError() { errorBox.hidden = true; errorBox.textContent = ''; }
  function hideChips() { if (chips) chips.hidden = true; }

  // ── Loading the thread ──────────────────────────────────────────────────
  function loadHistory() {
    if (loaded) return;
    loaded = true;
    fetch(HISTORY_URL + (LANG ? '?lang=' + encodeURIComponent(LANG) : ''),
          { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || data.enabled === false) { root.hidden = true; return; }
        if (data.messages && data.messages.length) {
          data.messages.forEach(addMessage);
          hideChips();
        }
      })
      .catch(function () { /* an empty thread is a fine starting point */ });
  }

  // ── Sending ─────────────────────────────────────────────────────────────
  function send(text) {
    if (busy) return;
    text = (text || '').trim();
    var photo = pendingPhoto;
    if (!text && !photo) return;

    clearError();
    hideChips();
    busy = true;
    sendBtn.disabled = true;
    input.value = '';
    input.style.height = '';
    var asked = addMessage({ body: text || SENDING || '…', from_bot: false, time: '' });
    if (photo) clearPhoto();
    var typing = addTyping();

    var body = new FormData();
    body.append('body', text);
    if (LANG) body.append('lang', LANG);
    if (photo) body.append('photo', photo);

    fetch(SEND_URL, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRFToken': CSRF, 'X-Requested-With': 'XMLHttpRequest' },
      body: body
    })
      .then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok, data: d }; },
                             function () { return { ok: false, data: null }; });
      })
      .then(function (res) {
        removeNode(typing);
        if (!res.ok || !res.data || res.data.error) {
          showError((res.data && res.data.error) || ERROR_TEXT);
          return;
        }
        // Stamp the question with the server's clock, so both bubbles carry
        // a time rather than only the answer.
        if (res.data.message && res.data.message.time) {
          var stamp = document.createElement('span');
          stamp.className = 'pchat-time';
          stamp.textContent = res.data.message.time;
          asked.firstChild.appendChild(stamp);
        }
        addMessage(res.data.reply);
      })
      .catch(function () {
        removeNode(typing);
        showError(ERROR_TEXT);
      })
      .then(function () {
        busy = false;
        sendBtn.disabled = false;
        input.focus();
      });
  }

  // ── Opening and closing ─────────────────────────────────────────────────
  function open() {
    panel.hidden = false;
    root.classList.add('is-open');
    fab.setAttribute('aria-expanded', 'true');
    loadHistory();
    input.focus();
    scrollDown();
  }
  function close() {
    panel.hidden = true;
    root.classList.remove('is-open');
    fab.setAttribute('aria-expanded', 'false');
    fab.focus();
  }

  fab.addEventListener('click', function () { if (panel.hidden) open(); else close(); });
  closeBtn.addEventListener('click', close);

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !panel.hidden) close();
  });

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    send(input.value);
  });

  // Enter sends, Shift+Enter makes a new line — the usual chat convention.
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send(input.value);
    }
  });

  // Grow the box with the text, up to the max-height set in the stylesheet.
  input.addEventListener('input', function () {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 120) + 'px';
  });

  if (chips) {
    chips.addEventListener('click', function (e) {
      var btn = e.target.closest ? e.target.closest('.pchat-chip') : null;
      if (btn) send(btn.textContent);
    });
  }

  // ── The photo attachment ────────────────────────────────────────────────
  function clearPhoto() {
    pendingPhoto = null;
    if (fileIn) fileIn.value = '';
    if (attached) attached.hidden = true;
    if (thumb && thumb.getAttribute('src')) {
      try { URL.revokeObjectURL(thumb.src); } catch (err) { /* nothing to free */ }
      thumb.removeAttribute('src');
    }
  }

  if (fileBtn && fileIn) {
    fileBtn.addEventListener('click', function () { fileIn.click(); });
    fileIn.addEventListener('change', function () {
      var file = fileIn.files && fileIn.files[0];
      if (!file) { clearPhoto(); return; }
      if (PHOTO_TYPES.indexOf(file.type) === -1) { showError(BAD_TYPE); clearPhoto(); return; }
      if (file.size > MAX_PHOTO_BYTES) { showError(TOO_BIG); clearPhoto(); return; }
      clearError();
      pendingPhoto = file;
      if (thumb) thumb.src = URL.createObjectURL(file);
      if (fileName) fileName.textContent = file.name;
      if (attached) attached.hidden = false;
      input.focus();
    });
  }
  if (removeBtn) removeBtn.addEventListener('click', clearPhoto);
})();

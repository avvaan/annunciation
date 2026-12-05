/* Content pages (gallery, videos): two small progressive enhancements.
 * Both pages work without this file — a poster is a link to the video's own
 * page, a photograph is a link to its large file — so a phone on a weak
 * connection that never loads it loses nothing it needs.
 */
(function () {
  'use strict';

  /* ── Click-to-play (ported from St Nina's videos.js) ─────────────────────
   * Nothing is requested from YouTube, Vimeo or Bunny until the visitor
   * presses play: the page ships a single still image instead of a player
   * iframe. */
  document.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('.vid-poster-btn') : null;
    if (!btn) return;

    var src = btn.getAttribute('data-embed');
    var frame = btn.parentNode;
    if (!src || !frame) return;
    e.preventDefault();

    var iframe = document.createElement('iframe');
    iframe.src = src + (src.indexOf('?') > -1 ? '&' : '?') + 'autoplay=1';
    iframe.setAttribute('allow', 'autoplay; encrypted-media; picture-in-picture; fullscreen');
    iframe.setAttribute('allowfullscreen', 'allowfullscreen');
    iframe.setAttribute('title', btn.getAttribute('data-title') || '');
    /* YouTube needs to see which site embeds it, or it shows Error 153. */
    iframe.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin');
    frame.replaceChild(iframe, btn);
    iframe.focus();
  });

  /* A YouTube still at maxresdefault does not exist for every video; fall back
     to hqdefault, which always does, rather than showing a broken image. */
  document.addEventListener('error', function (e) {
    var img = e.target;
    if (!img || img.tagName !== 'IMG') return;
    var fallback = img.getAttribute('data-fallback');
    if (!fallback) return;
    img.removeAttribute('data-fallback');
    img.src = fallback;
  }, true);

  /* ── Lightbox for an album's photographs ─────────────────────────────── */
  var box = document.getElementById('lightbox');
  if (!box || typeof box.showModal !== 'function') return;

  var links = Array.prototype.slice.call(document.querySelectorAll('[data-lightbox]'));
  if (!links.length) return;

  var img = box.querySelector('.lightbox__stage img');
  var caption = box.querySelector('.lightbox__caption');
  var count = box.querySelector('.lightbox__count');
  var current = 0;
  var opener = null;

  function show(i) {
    current = (i + links.length) % links.length;
    var link = links[current];
    img.src = link.getAttribute('href');
    img.alt = link.getAttribute('data-caption') || '';
    caption.textContent = link.getAttribute('data-caption') || '';
    count.textContent = (current + 1) + ' / ' + links.length;
  }

  links.forEach(function (link, i) {
    link.addEventListener('click', function (e) {
      e.preventDefault();
      opener = link;
      show(i);
      box.showModal();
    });
  });

  box.querySelector('.lightbox__prev').addEventListener('click', function () { show(current - 1); });
  box.querySelector('.lightbox__next').addEventListener('click', function () { show(current + 1); });
  box.querySelector('.lightbox__close').addEventListener('click', function () { box.close(); });
  box.addEventListener('close', function () {
    img.removeAttribute('src');
    if (opener) opener.focus();
  });
  box.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowLeft') { show(current - 1); }
    if (e.key === 'ArrowRight') { show(current + 1); }
  });

  /* A swipe on a phone turns the page, as people expect it to. */
  var startX = null;
  box.addEventListener('touchstart', function (e) { startX = e.touches[0].clientX; }, { passive: true });
  box.addEventListener('touchend', function (e) {
    if (startX === null) return;
    var dx = e.changedTouches[0].clientX - startX;
    startX = null;
    if (Math.abs(dx) > 50) show(current + (dx < 0 ? 1 : -1));
  });
})();

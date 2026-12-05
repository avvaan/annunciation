/* The product page in the admin: the photo gallery (upload several, drag to
   reorder, rotate, delete), a live profit readout under the cost price, and
   the "ИИ" buttons that fill a field for review. Nothing here saves the
   form; the gallery's own changes are saved at once by its endpoints.
   Ported from St Nina's static/shop/admin_gallery.js and the inline scripts
   of its product_change_form.html. */
(function () {
  'use strict';

  function ready(fn) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }

  function post(url, csrf, body, json) {
    var headers = { 'X-CSRFToken': csrf, 'X-Requested-With': 'XMLHttpRequest' };
    if (json) headers['Content-Type'] = 'application/json';
    return fetch(url, { method: 'POST', headers: headers, credentials: 'same-origin', body: body })
      .then(function (r) { return r.json(); });
  }

  // ── Gallery ──────────────────────────────────────────────────────────────
  function initGallery(csrf) {
    var root = document.getElementById('shop-gallery');
    if (!root) return;
    var grid = document.getElementById('shop-gallery-grid');
    var uploadBtn = document.getElementById('shop-upload-btn');
    var uploadIn = document.getElementById('shop-upload-input');
    var status = document.getElementById('shop-upload-status');
    var d = root.dataset;

    function refreshMainBadge() {
      grid.querySelectorAll('.shop-main-badge').forEach(function (b) { b.remove(); });
      var first = grid.querySelector('.shop-gallery-card');
      if (!first) return;
      var badge = document.createElement('span');
      badge.className = 'shop-main-badge';
      badge.textContent = 'Главное';
      first.prepend(badge);
    }

    function saveOrder() {
      var ids = Array.prototype.map.call(grid.querySelectorAll('.shop-gallery-card'),
        function (card) { return card.dataset.imageId; });
      post(d.reorderUrl, csrf, JSON.stringify({ order: ids }), true).catch(function () {});
    }

    uploadBtn.addEventListener('click', function (e) { e.preventDefault(); uploadIn.click(); });
    uploadIn.addEventListener('change', function () {
      var files = uploadIn.files;
      if (!files || !files.length) return;
      uploadBtn.disabled = true;
      status.textContent = 'Загружаю: ' + files.length + '…';
      var fd = new FormData();
      for (var i = 0; i < files.length; i++) fd.append('images', files[i]);
      post(d.uploadUrl, csrf, fd, false).then(function (r) {
        if (r.created > 0) {
          status.textContent = 'Загружено: ' + r.created + (r.errors && r.errors.length ? ' (не подошли: ' + r.errors.join('; ') + ')' : '') + '. Обновляю…';
          setTimeout(function () { window.location.reload(); }, 900);
        } else {
          status.textContent = (r.errors && r.errors[0]) || r.error || 'Ничего не загружено.';
          uploadBtn.disabled = false;
        }
      }).catch(function (err) {
        status.textContent = 'Ошибка: ' + err.message;
        uploadBtn.disabled = false;
      });
    });

    grid.addEventListener('click', function (e) {
      var del = e.target.closest('.shop-delete-btn');
      var rot = e.target.closest('.shop-rotate-btn');
      if (!del && !rot) return;
      e.preventDefault();
      var card = e.target.closest('.shop-gallery-card');
      var id = card.dataset.imageId;
      if (del) {
        if (!window.confirm('Удалить это фото?')) return;
        card.style.opacity = '0.4';
        post(d.deleteUrlTemplate.replace('/0/', '/' + id + '/'), csrf, null, false).then(function (r) {
          if (r.ok) { card.remove(); refreshMainBadge(); saveOrder(); }
          else { card.style.opacity = '1'; window.alert('Не удалось удалить: ' + (r.error || '')); }
        }).catch(function (err) { card.style.opacity = '1'; window.alert('Не удалось удалить: ' + err.message); });
      } else {
        rot.disabled = true;
        post(d.rotateUrlTemplate.replace('/0/', '/' + id + '/'), csrf,
             JSON.stringify({ direction: 'right' }), true).then(function (r) {
          var img = card.querySelector('img');
          if (r.ok && img) img.src = r.src;
          else if (!r.ok) window.alert('Не удалось повернуть: ' + (r.error || ''));
        }).catch(function (err) { window.alert('Не удалось повернуть: ' + err.message); })
          .then(function () { rot.disabled = false; });
      }
    });

    var dragged = null;
    grid.querySelectorAll('.shop-gallery-card').forEach(function (c) { c.setAttribute('draggable', 'true'); });
    grid.addEventListener('dragstart', function (e) {
      var card = e.target.closest('.shop-gallery-card');
      if (!card) return;
      dragged = card;
      card.classList.add('shop-dragging');
      e.dataTransfer.effectAllowed = 'move';
    });
    grid.addEventListener('dragend', function () {
      if (!dragged) return;
      dragged.classList.remove('shop-dragging');
      dragged = null;
      refreshMainBadge();
      saveOrder();
    });
    grid.addEventListener('dragover', function (e) {
      e.preventDefault();
      var over = e.target.closest('.shop-gallery-card');
      if (!over || !dragged || over === dragged) return;
      var rect = over.getBoundingClientRect();
      var after = (e.clientX - rect.left) > rect.width / 2;
      over.parentNode.insertBefore(dragged, after ? over.nextSibling : over);
    });
  }

  // ── Profit readout ───────────────────────────────────────────────────────
  function initProfit() {
    var price = document.querySelector('input[name="price"]');
    var cost = document.querySelector('input[name="cost_price"]');
    if (!price || !cost) return;
    var out = document.createElement('div');
    out.className = 'shop-profit';
    cost.parentNode.insertBefore(out, cost.nextSibling);
    function update() {
      var p = parseFloat(price.value) || 0;
      var c = parseFloat(cost.value) || 0;
      var profit = p - c;
      out.classList.toggle('shop-profit--loss', profit < 0);
      out.textContent = 'Прибыль: $' + profit.toFixed(2) +
        (p ? ' (' + (profit / p * 100).toFixed(0) + '% от цены)' : '');
    }
    price.addEventListener('input', update);
    cost.addEventListener('input', update);
    update();
  }

  // ── AI buttons ───────────────────────────────────────────────────────────
  function initAI(root, csrf) {
    var d = root.dataset;
    if (!d.ai) return;

    function fire(el) {
      ['input', 'change', 'keyup'].forEach(function (type) {
        el.dispatchEvent(new Event(type, { bubbles: true }));
      });
    }

    function button(label, title, before) {
      var bar = document.createElement('div');
      bar.className = 'shop-ai-bar';
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'button shop-ai-btn';
      btn.textContent = label;
      btn.title = title;
      var status = document.createElement('span');
      status.className = 'shop-ai-status';
      status.setAttribute('role', 'status');
      bar.appendChild(btn);
      bar.appendChild(status);
      before.parentNode.insertBefore(bar, before.nextSibling);
      return { btn: btn, status: status };
    }

    function run(ui, url, fields, onSuccess) {
      var label = ui.btn.textContent;
      ui.btn.disabled = true;
      ui.btn.textContent = '…';
      ui.status.textContent = 'ИИ пишет…';
      var fd = new FormData();
      Object.keys(fields).forEach(function (k) { fd.append(k, fields[k]); });
      post(url, csrf, fd, false).then(function (r) {
        if (r.ok) { onSuccess(r); ui.status.textContent = 'Готово — проверьте и сохраните.'; }
        else { ui.status.textContent = 'Не получилось: ' + (r.error || 'неизвестная ошибка'); }
      }).catch(function (err) {
        ui.status.textContent = 'Не получилось: ' + err.message;
      }).then(function () { ui.btn.disabled = false; ui.btn.textContent = label; });
    }

    ['ru', 'en'].forEach(function (lang) {
      var suffix = lang === 'ru' ? ' (рус.)' : ' (англ.)';
      var name = document.querySelector('input[name="name_' + lang + '"]');
      if (name) {
        var t = button('ИИ: название' + suffix, 'Улучшить название с помощью ИИ', name);
        t.btn.addEventListener('click', function () {
          run(t, d.aiTitleUrl, { language: lang, current_title: name.value }, function (r) {
            name.value = r.title; fire(name);
          });
        });
      }
      var desc = document.querySelector('textarea[name="description_' + lang + '"]');
      if (desc) {
        var s = button('ИИ: описание' + suffix, 'Переписать описание с помощью ИИ', desc);
        s.btn.addEventListener('click', function () {
          run(s, d.aiDescriptionUrl, { language: lang, current_description: desc.value }, function (r) {
            desc.value = r.description; fire(desc);
          });
        });
      }
      var seoTitle = document.querySelector('[name="seo_title_' + lang + '"]');
      if (seoTitle) {
        var o = button('ИИ: SEO' + suffix, 'Заполнить SEO-поля с помощью ИИ', seoTitle);
        o.btn.addEventListener('click', function () {
          run(o, d.aiSeoUrl, { language: lang }, function (r) {
            ['seo_title', 'seo_description', 'seo_keywords'].forEach(function (field) {
              var el = document.querySelector('[name="' + field + '_' + lang + '"]');
              if (el) { el.value = r[field]; fire(el); }
            });
          });
        });
      }
    });

    var slug = document.querySelector('input[name="slug"]');
    if (slug) {
      var g = button('ИИ: адрес', 'Предложить адрес страницы (латиницей) с помощью ИИ', slug);
      g.btn.addEventListener('click', function () {
        var nameRu = document.querySelector('input[name="name_ru"]');
        run(g, d.aiSlugUrl, { current_title: nameRu ? nameRu.value : '' }, function (r) {
          slug.value = r.slug; fire(slug);
        });
      });
    }
  }

  ready(function () {
    var root = document.getElementById('shop-product-admin');
    var csrf = root ? root.dataset.csrf : '';
    initGallery(csrf);
    initProfit();
    if (root) initAI(root, csrf);
  });
})();

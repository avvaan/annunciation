/* Страницы записок о поминовении: черновик формы и пожертвование онлайн.
 *
 * Перенесено с донора (templates/main/commemorations.html). Два модуля:
 *
 * 1. window.commemorationDraft — то, что человек набрал, хранится в
 *    sessionStorage и возвращается после перезагрузки. У донора Safari
 *    падал и перезагружал страницу («This webpage was reloaded because a
 *    problem occurred»), когда автозаполнял сохранённую карту в поле Square,
 *    и уносил все набранные имена. sessionStorage, а не localStorage: он
 *    переживает перезагрузку, но умирает вместе с вкладкой — это важно для
 *    имён усопших, набранных на чужом компьютере. Только видимые поля —
 *    никогда не токен CSRF и не пара защиты от ботов (website,
 *    form_timestamp). Восстанавливается только в пустые поля (форма,
 *    вернувшаяся с ошибками, уже несёт значения с сервера). Стирается,
 *    когда записка принята (страница с data-commemoration-received) или
 *    оплачена.
 *
 * 2. Пожертвование через Square Web Payments SDK и Apple Pay. Карта
 *    превращается в одноразовый токен, токен с именами уходит JSON-ом на
 *    /donate/pay/ (контракт донора, см. commemorations/offerings.py).
 *    Apple Pay показывается, только если Square сказал, что он здесь
 *    работает; иначе кнопка скрыта и всё как было.
 */
window.commemorationDraft = (function () {
  'use strict';
  var KEY = 'annunciation:commemoration-draft';
  var GROUPS = {
    names: ['#id_requester_name', '#id_email', '#id_phone', '#id_living_names',
            '#id_departed_names', '#id_notes', '#offering-custom-amount']
  };
  // Ключи, которые не поля: выбранная сумма и вид записки.
  var EXTRA = { names: ['amount', 'kind'] };

  function read() {
    try { return JSON.parse(window.sessionStorage.getItem(KEY) || '{}') || {}; }
    catch (err) { return {}; }
  }
  function write(state) {
    try { window.sessionStorage.setItem(KEY, JSON.stringify(state)); }
    catch (err) { /* приватный режим или полное хранилище — форма работает и так */ }
  }
  function get(key) { return read()[key]; }
  function set(key, value) {
    var state = read();
    state[key] = value;
    write(state);
  }
  function clear(group) {
    var state = read();
    GROUPS[group].concat(EXTRA[group]).forEach(function (key) { delete state[key]; });
    write(state);
  }

  // Страница после принятой записки: имена у канцелярии.
  if (document.querySelector('[data-commemoration-received]')) clear('names');

  var form = document.querySelector('form[data-draft="names"]');
  if (form) {
    var saved = read();
    GROUPS.names.forEach(function (selector) {
      var field = document.querySelector(selector);
      if (!field) return;
      if (!field.value && saved[selector]) field.value = saved[selector];
      var save = function () { set(selector, field.value); };
      field.addEventListener('input', save);
      field.addEventListener('change', save);
      saved[selector] = field.value;
    });
    // Вид записки: радиокнопки всегда что-то отмечают, поэтому «пустого
    // поля» у них нет — возвращаем выбор, только если форма не пришла с
    // сервера с ошибками.
    var kinds = form.querySelectorAll('input[name="kind"]');
    if (form.getAttribute('data-bound') !== '1' && saved.kind) {
      Array.prototype.forEach.call(kinds, function (radio) {
        if (radio.value === saved.kind) radio.checked = true;
      });
    }
    Array.prototype.forEach.call(kinds, function (radio) {
      radio.addEventListener('change', function () { if (radio.checked) set('kind', radio.value); });
      if (radio.checked) saved.kind = radio.value;
    });
    write(saved);
  }
  return { get: get, set: set, clear: clear };
})();

(function () {
  'use strict';
  var block = document.querySelector('[data-offering]');
  var configEl = document.getElementById('offering-config');
  if (!block || !configEl) return;

  var config = JSON.parse(configEl.textContent);
  var msg = config.messages || {};
  var draft = window.commemorationDraft || null;
  var noteId = config.noteId || '';
  var FIXED = config.fixedPurposes || [];
  var MIN_AMOUNT = config.minAmount || 1;

  var chips = Array.prototype.slice.call(block.querySelectorAll('.offering__chip'));
  var customWrap = block.querySelector('.offering__custom');
  var customInput = block.querySelector('#offering-custom-amount');
  var wallet = block.querySelector('.offering__wallet');
  var appleButton = block.querySelector('.offering__apple-pay');
  var cardContainer = block.querySelector('.offering__card');
  var button = block.querySelector('[data-offering-pay]');
  var statusEl = block.querySelector('.offering__status');
  var namesForm = document.getElementById('note-form');

  var selected = null;
  var card = null;
  var paymentRequest = null;
  var applePay = null;

  function fmt(amount) {
    return amount.toLocaleString(config.language || 'ru', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }
  function interpolate(text, values) {
    return (text || '').replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }
  function status(kind, message) {
    statusEl.className = 'offering__status is-' + kind;
    statusEl.textContent = message;
  }
  function clearStatus() {
    statusEl.className = 'offering__status';
    statusEl.textContent = '';
  }
  function disable(disabled) {
    Array.prototype.forEach.call(block.querySelectorAll('button'), function (el) { el.disabled = disabled; });
  }
  function fieldValue(selector) {
    var field = document.querySelector(selector);
    return field ? field.value : '';
  }
  function nameLines(value) {
    return (value || '').split(/[\n,;]+/).map(function (item) { return item.trim(); }).filter(Boolean);
  }
  function currentKind() {
    if (!namesForm) return '';
    var checked = namesForm.querySelector('input[name="kind"]:checked');
    return checked ? checked.value : 'liturgy';
  }
  function csrfToken() {
    var input = document.querySelector('[name=csrfmiddlewaretoken]');
    if (input && input.value) return input.value;
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  function purpose() { return selected ? selected.getAttribute('data-purpose') : 'commemoration'; }
  function isOther() { return !!selected && selected.getAttribute('data-amount') === 'other'; }
  function amount() {
    if (!selected) return 0;
    if (isOther()) {
      var custom = parseFloat(customInput && customInput.value);
      return isNaN(custom) || custom < 0 ? 0 : custom;
    }
    return parseFloat(selected.getAttribute('data-amount')) || 0;
  }
  function walletTotal() {
    return { amount: Math.max(amount(), 1).toFixed(2), label: config.walletLabel || '' };
  }
  function updateButton() {
    button.textContent = interpolate(msg.button, { amount: fmt(amount()) });
    // Лист Apple Pay показывает эту сумму, поэтому она следует за выбором.
    if (paymentRequest && amount() >= 1) {
      try { paymentRequest.update({ total: walletTotal() }); } catch (err) { /* оставим прежнюю */ }
    }
  }
  function select(chip, fromClick) {
    selected = chip;
    chips.forEach(function (item) {
      var on = item === chip;
      item.classList.toggle('is-selected', on);
      item.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    if (customWrap) customWrap.hidden = !isOther();
    if (isOther() && fromClick && customInput) customInput.focus();
    if (draft && fromClick) draft.set('amount', chip.getAttribute('data-amount') + '|' + chip.getAttribute('data-offering-id'));
    clearStatus();
    updateButton();
  }
  function visibleChips() {
    return chips.filter(function (chip) { return !chip.hidden; });
  }
  // Суммы зависят от вида записки: у сорокоуста может быть своя цена.
  function applyKind() {
    var kind = currentKind();
    if (kind) {
      chips.forEach(function (chip) {
        chip.hidden = (chip.getAttribute('data-kinds') || '').split(' ').indexOf(kind) === -1;
      });
    }
    if (!selected || selected.hidden) {
      var first = visibleChips()[0];
      if (first) select(first, false);
    }
  }

  chips.forEach(function (chip) {
    chip.addEventListener('click', function () { select(chip, true); });
  });
  if (customInput) {
    customInput.addEventListener('input', function () { clearStatus(); updateButton(); });
    // Enter в поле суммы не должен отправлять форму записки без оплаты.
    customInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') event.preventDefault();
    });
  }
  if (namesForm) {
    namesForm.addEventListener('change', function (event) {
      if (event.target && event.target.name === 'kind') applyKind();
    });
  }
  applyKind();
  if (draft && draft.get('amount')) {
    chips.forEach(function (chip) {
      var key = chip.getAttribute('data-amount') + '|' + chip.getAttribute('data-offering-id');
      if (key === draft.get('amount') && !chip.hidden) select(chip, false);
    });
  }
  updateButton();

  // Те же проверки, что на сервере (check_offering), — чтобы ошибка была
  // видна до того, как карта уйдёт в Square.
  function validate() {
    var value = amount();
    var fixed = FIXED.indexOf(purpose()) !== -1;
    if (value <= 0 || (!fixed && value < MIN_AMOUNT)) return msg.minAmount;
    if (noteId) return '';
    var living = nameLines(fieldValue('#id_living_names'));
    var departed = nameLines(fieldValue('#id_departed_names'));
    if (!living.length && !departed.length) return msg.noNames;
    var limit = parseInt(selected.getAttribute('data-max-names'), 10);
    if (limit && (living.length > limit || departed.length > limit)) {
      return interpolate(msg.tooManyNames, { limit: limit });
    }
    if (!fieldValue('#id_email').trim() && !fieldValue('#id_phone').trim()) return msg.noContact;
    return '';
  }

  if (!window.Square) {
    status('error', msg.cardFailed);
    disable(true);
    return;
  }
  var payments;
  try {
    payments = window.Square.payments(config.appId, config.locationId);
  } catch (err) {
    status('error', msg.cardFailed);
    disable(true);
    return;
  }

  (async function initCard() {
    try {
      card = await payments.card();
      await card.attach('#' + cardContainer.id);
    } catch (err) {
      status('error', msg.cardFailed);
      disable(true);
    }
  })();

  // Apple Pay — только там, где Square сказал, что он работает: Safari с
  // картой в Wallet, на домене, зарегистрированном в Square. Где угодно ещё
  // это бросает исключение, и кнопка остаётся скрытой.
  (async function initApplePay() {
    if (!wallet || !appleButton) return;
    try {
      paymentRequest = payments.paymentRequest({
        countryCode: 'US',
        currencyCode: 'USD',
        total: walletTotal(),
      });
      applePay = await payments.applePay(paymentRequest);
      wallet.hidden = false;
    } catch (err) {
      paymentRequest = null;
      applePay = null;
    }
  })();

  function startPayment() {
    var problem = validate();
    if (problem) {
      status('error', problem);
      return 0;
    }
    clearStatus();
    disable(true);
    button.textContent = msg.processing;
    return amount();
  }
  function stopPayment(message) {
    if (message) status('error', message);
    disable(false);
    updateButton();
  }
  function renderThanks(paid) {
    block.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'offering__thanks';
    var title = document.createElement('h3');
    title.textContent = msg.thanksTitle;
    var body = document.createElement('p');
    body.textContent = msg.thanksBody;
    var sum = document.createElement('p');
    sum.className = 'offering__thanks-amount';
    sum.textContent = '$' + fmt(paid);
    box.appendChild(title);
    box.appendChild(body);
    box.appendChild(sum);
    block.appendChild(box);
  }

  // Один путь от токена Square до сервера, чем бы токен ни был получен.
  // tokenize вызывается до первого await, поэтому лист Apple Pay
  // открывается внутри того же нажатия.
  async function pay(tokenize, paid, tokenError) {
    var chosen = purpose();
    try {
      var result = await tokenize();
      if (result.status === 'Cancel') { stopPayment(''); return; }
      if (result.status !== 'OK') {
        var detail = result.errors && result.errors[0] && result.errors[0].message;
        stopPayment(detail || tokenError);
        return;
      }
      var living = fieldValue('#id_living_names');
      var departed = fieldValue('#id_departed_names');
      var payload = {
        source_id: result.token,
        amount: paid,
        frequency: 'one-time',
        purpose: chosen,
        commemoration_submission_id: noteId,
        offering_id: selected.getAttribute('data-offering-id') || '',
        kind: currentKind(),
        requester_name: fieldValue('#id_requester_name'),
        requester_email: fieldValue('#id_email'),
        requester_phone: fieldValue('#id_phone'),
        living_names: living,
        departed_names: departed,
        notes: fieldValue('#id_notes'),
      };
      if (chosen === 'sorocoust_40') {
        payload.sorocoust_living_names = living;
        payload.sorocoust_departed_names = departed;
      }
      var response = await fetch(config.payUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
        body: JSON.stringify(payload),
      });
      var data = await response.json().catch(function () { return {}; });
      if (response.ok && data.success) {
        if (draft) draft.clear('names');
        if (!noteId && config.acceptedUrl) {
          // Записку создала оплата; страница подтверждения найдёт её по сессии.
          window.location.assign(config.acceptedUrl);
          return;
        }
        renderThanks(paid);
      } else {
        stopPayment((data && data.error) || msg.declined);
      }
    } catch (err) {
      stopPayment(msg.generic);
    }
  }

  button.addEventListener('click', function () {
    if (!card) return;
    var paid = startPayment();
    if (!paid) return;
    pay(function () { return card.tokenize(); }, paid, msg.cardCheck);
  });

  if (appleButton) {
    appleButton.addEventListener('click', function () {
      if (!applePay) return;
      var paid = startPayment();
      if (!paid) return;
      pay(function () { return applePay.tokenize(); }, paid, msg.applePayFailed);
    });
  }
})();

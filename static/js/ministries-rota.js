/* Трапеза после Литургии: перетаскивание имён на воскресенья и поиск имени.
 *
 * Без скрипта всё работает формами: «Добавить…» под каждой неделей и крестик
 * у имени. Скрипт добавляет два удобства:
 *  - имя из колонки «Кого поставить» можно перетащить на неделю
 *    (POST на data-assign-url, как и форма, затем страница перезагружается);
 *  - поле «Найти имя» показывает, в какие воскресенья человек дежурит.
 */
(function () {
  "use strict";

  function csrfToken() {
    var field = document.querySelector("input[name=csrfmiddlewaretoken]");
    if (field) return field.value;
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function setupDragAndDrop(root) {
    var url = root.getAttribute("data-assign-url");
    if (!url) return;
    var chips = root.querySelectorAll(".mrota-chip[draggable=true][data-participant]");
    var zones = root.querySelectorAll("[data-drop-zone]");
    if (!chips.length || !zones.length) return;

    chips.forEach(function (chip) {
      chip.addEventListener("dragstart", function (event) {
        event.dataTransfer.setData("text/plain", chip.getAttribute("data-participant"));
        event.dataTransfer.effectAllowed = "copy";
        chip.classList.add("is-dragging");
      });
      chip.addEventListener("dragend", function () {
        chip.classList.remove("is-dragging");
      });
    });

    zones.forEach(function (zone) {
      zone.addEventListener("dragover", function (event) {
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        zone.classList.add("is-drop-target");
      });
      zone.addEventListener("dragleave", function (event) {
        if (!zone.contains(event.relatedTarget)) zone.classList.remove("is-drop-target");
      });
      zone.addEventListener("drop", function (event) {
        event.preventDefault();
        zone.classList.remove("is-drop-target");
        var participant = event.dataTransfer.getData("text/plain");
        var day = zone.getAttribute("data-week");
        if (!participant || !day) return;
        var body = new URLSearchParams();
        body.append("date", day);
        body.append("participant", participant);
        zone.setAttribute("aria-busy", "true");
        fetch(url, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "X-CSRFToken": csrfToken(),
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded"
          },
          body: body.toString()
        }).then(function (response) {
          return response.json().catch(function () { return { ok: response.ok }; });
        }).then(function (data) {
          if (data && data.ok === false && data.error) window.alert(data.error);
          window.location.hash = "week-" + day;
          window.location.reload();
        }).catch(function () {
          zone.removeAttribute("aria-busy");
          window.alert(root.getAttribute("data-error") || "Не удалось сохранить. Обновите страницу и попробуйте ещё раз.");
        });
      });
    });
  }

  function setupFinder(root) {
    var box = root.querySelector("[data-rota-find]");
    if (!box) return;
    var input = box.querySelector("input[type=search]");
    var status = box.querySelector("[data-none]");
    var weeks = Array.prototype.slice.call(root.querySelectorAll(".mrota-week"));
    if (!input || !weeks.length) return;
    box.hidden = false;

    function weekTitle(week) {
      var head = week.querySelector("h3");
      return head ? head.textContent.trim() : week.getAttribute("data-week");
    }

    input.addEventListener("input", function () {
      var needle = input.value.trim().toLowerCase();
      var found = [];
      weeks.forEach(function (week) {
        week.classList.remove("is-found");
        week.hidden = false;
        if (!needle) return;
        var people = week.querySelector("[data-people]");
        var text = (people ? people.textContent : "").toLowerCase();
        if (text.indexOf(needle) !== -1) {
          week.classList.add("is-found");
          found.push(weekTitle(week));
        } else {
          week.hidden = true;
        }
      });
      if (!status) return;
      if (!needle) {
        status.textContent = "";
      } else if (found.length) {
        status.textContent = status.getAttribute("data-found") + " " + found.join("; ");
      } else {
        status.textContent = status.getAttribute("data-none");
        weeks.forEach(function (week) { week.hidden = false; });
      }
    });
  }

  document.querySelectorAll("[data-coffee-calendar]").forEach(function (root) {
    setupDragAndDrop(root);
    setupFinder(root);
  });
})();

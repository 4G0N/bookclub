// Ranking UI: buttons (keyboard/touch) plus drag and drop (mouse).
// The ranked list's hidden inputs are what gets submitted, in DOM order.
(function () {
  'use strict';
  var dataEl = document.getElementById('ballot-data');
  if (!dataEl) return;
  var data = JSON.parse(dataEl.textContent);
  var ranked = document.getElementById('ranked');
  var unranked = document.getElementById('unranked');
  var live = document.getElementById('live');
  var byId = {};
  data.noms.forEach(function (n) { byId[n.id] = n; });
  var newIds = {};
  (data.newIds || []).forEach(function (id) { newIds[id] = true; });

  function announce(msg) {
    // Clear first so repeating the same message is still announced.
    live.textContent = '';
    window.setTimeout(function () { live.textContent = msg; }, 50);
  }

  function button(label, action, extra) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'small';
    b.dataset.action = action;
    b.innerHTML = '';
    b.appendChild(document.createTextNode(label));
    var hidden = document.createElement('span');
    hidden.className = 'visually-hidden';
    hidden.textContent = ' ' + extra;
    b.appendChild(hidden);
    return b;
  }

  function buildItem(id) {
    var n = byId[id];
    var li = document.createElement('li');
    li.dataset.id = id;
    li.draggable = true;
    var text = document.createElement('div');
    text.className = 'item-text';
    var pos = document.createElement('span');
    pos.className = 'pos';
    text.appendChild(pos);
    var title = document.createElement('strong');
    title.textContent = n.title;
    text.appendChild(title);
    if (n.author) text.appendChild(document.createTextNode(' by ' + n.author));
    if (newIds[id]) {
      var badge = document.createElement('span');
      badge.className = 'badge';
      badge.textContent = 'New';
      text.appendChild(document.createTextNode(' '));
      text.appendChild(badge);
    }
    li.appendChild(text);
    var gr = document.createElement('div');
    gr.className = 'item-gr';
    renderGoodreads(gr, n);
    li.appendChild(gr);
    var controls = document.createElement('div');
    controls.className = 'item-controls';
    li.appendChild(controls);
    return li;
  }

  // Goodreads link, or (for the nominator/admins) a way to add one.
  function goodreadsLink(n) {
    var a = document.createElement('a');
    a.href = n.goodreadsUrl;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.textContent = 'Goodreads';
    var hidden = document.createElement('span');
    hidden.className = 'visually-hidden';
    hidden.textContent = ' page for ' + n.title + ' (opens in new tab)';
    a.appendChild(hidden);
    return a;
  }

  function renderGoodreads(box, n) {
    box.innerHTML = '';
    if (n.goodreadsUrl) {
      box.appendChild(goodreadsLink(n));
    } else if (n.canEdit) {
      var open = button('Add Goodreads link', 'gr-open', 'for ' + n.title);
      open.classList.add('link-button');
      open.addEventListener('click', function () { renderEditor(box, n); });
      box.appendChild(open);
    }
  }

  var editorCount = 0;
  function renderEditor(box, n) {
    editorCount += 1;
    var inputId = 'gr-input-' + editorCount;
    var errId = 'gr-err-' + editorCount;
    box.innerHTML = '';
    var label = document.createElement('label');
    label.htmlFor = inputId;
    label.textContent = 'Goodreads link for ' + n.title;
    var input = document.createElement('input');
    input.type = 'url';
    input.id = inputId;
    input.placeholder = 'https://www.goodreads.com/book/show/...';
    input.maxLength = 500;
    var err = document.createElement('p');
    err.id = errId;
    err.className = 'field-error';
    err.hidden = true;
    var save = button('Save link', 'gr-save', 'for ' + n.title);
    var cancel = button('Cancel', 'gr-cancel', 'adding a link for ' + n.title);
    var row = document.createElement('div');
    row.className = 'row';
    row.appendChild(input);
    row.appendChild(save);
    row.appendChild(cancel);
    box.appendChild(label);
    box.appendChild(err);
    box.appendChild(row);
    input.focus();

    function showError(msg) {
      err.textContent = msg;
      err.hidden = false;
      err.setAttribute('role', 'alert');
      input.setAttribute('aria-invalid', 'true');
      input.setAttribute('aria-describedby', errId);
      input.focus();
    }

    function submit() {
      var body = new FormData();
      body.append('csrf_token', data.csrf);
      body.append('goodreads_url', input.value);
      save.disabled = true;
      fetch(data.goodreadsEndpoint.replace('999999999', n.id), {
        method: 'POST', body: body, credentials: 'same-origin',
        headers: { 'X-Requested-With': 'fetch' }
      }).then(function (r) {
        return r.json().catch(function () { return { ok: false, error: 'Something went wrong (HTTP ' + r.status + ').' }; });
      }).then(function (res) {
        save.disabled = false;
        if (!res.ok) { showError(res.error || 'That link could not be saved.'); return; }
        n.goodreadsUrl = res.url;
        document.querySelectorAll('li[data-id="' + n.id + '"] .item-gr').forEach(function (b) {
          renderGoodreads(b, n);
        });
        announce('Goodreads link saved for ' + n.title + '.');
        var link = box.querySelector('a');
        if (link) link.focus();
      }).catch(function () {
        save.disabled = false;
        showError('Could not reach the site. Check your connection and try again.');
      });
    }

    save.addEventListener('click', submit);
    cancel.addEventListener('click', function () {
      renderGoodreads(box, n);
      var b = box.querySelector('button');
      if (b) b.focus();
    });
    // Enter in this field saves the link instead of submitting the ballot.
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); submit(); }
      if (e.key === 'Escape') { e.preventDefault(); cancel.click(); }
    });
  }

  function title(li) { return byId[li.dataset.id].title; }

  // Rebuild controls and hidden inputs to match each item's current list.
  function refresh() {
    var rItems = ranked.querySelectorAll('li');
    var total = rItems.length;
    rItems.forEach(function (li, i) {
      var t = title(li);
      li.querySelector('.pos').textContent = (i + 1) + '. ';
      var c = li.querySelector('.item-controls');
      c.innerHTML = '';
      var up = button('Up', 'up', t);
      var down = button('Down', 'down', t);
      up.disabled = (i === 0);
      down.disabled = (i === total - 1);
      c.appendChild(up);
      c.appendChild(down);
      c.appendChild(button('Unrank', 'unrank', t));
      var input = li.querySelector('input[name="ranked"]');
      if (!input) {
        input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'ranked';
        li.appendChild(input);
      }
      input.value = li.dataset.id;
    });
    unranked.querySelectorAll('li').forEach(function (li) {
      li.querySelector('.pos').textContent = '';
      var c = li.querySelector('.item-controls');
      c.innerHTML = '';
      c.appendChild(button('Rank', 'rank', title(li) + ' (adds it at the bottom of your ranking)'));
      var input = li.querySelector('input[name="ranked"]');
      if (input) input.remove();
    });
    document.getElementById('ranked-empty').hidden = total > 0;
    document.getElementById('unranked-empty').hidden = unranked.children.length > 0;
  }

  function flash(li) {
    li.classList.remove('moved');
    void li.offsetWidth;
    li.classList.add('moved');
  }

  function focusAction(li, preferred, fallback) {
    var b = li.querySelector('button[data-action="' + preferred + '"]');
    if (!b || b.disabled) b = li.querySelector('button[data-action="' + fallback + '"]');
    if (!b || b.disabled) b = li.querySelector('button:not([disabled])');
    if (b) b.focus();
  }

  function position(li) {
    return Array.prototype.indexOf.call(ranked.children, li) + 1;
  }

  // Replace the server-rendered lists with interactive items.
  function populate(rankedIds) {
    ranked.innerHTML = '';
    unranked.innerHTML = '';
    var seen = {};
    rankedIds.forEach(function (id) {
      if (byId[id] && !seen[id]) { seen[id] = true; ranked.appendChild(buildItem(id)); }
    });
    data.noms.forEach(function (n) {
      if (!seen[n.id]) unranked.appendChild(buildItem(n.id));
    });
    refresh();
  }

  var initial = Array.prototype.map.call(ranked.querySelectorAll('li'), function (li) {
    return parseInt(li.dataset.id, 10);
  });
  populate(initial);

  document.getElementById('ballot-form').addEventListener('click', function (e) {
    var b = e.target.closest('button[data-action]');
    // Goodreads buttons have their own handlers (and may already be gone from the page).
    if (!b || b.dataset.action.indexOf('gr-') === 0) return;
    var li = b.closest('li');
    if (!li) return;
    var t = title(li);
    var action = b.dataset.action;
    if (action === 'up' && li.previousElementSibling) {
      ranked.insertBefore(li, li.previousElementSibling);
      refresh();
      announce(t + ' moved up to position ' + position(li) + ' of ' + ranked.children.length + '.');
      focusAction(li, 'up', 'down');
    } else if (action === 'down' && li.nextElementSibling) {
      ranked.insertBefore(li.nextElementSibling, li);
      refresh();
      announce(t + ' moved down to position ' + position(li) + ' of ' + ranked.children.length + '.');
      focusAction(li, 'down', 'up');
    } else if (action === 'rank') {
      var next = li.nextElementSibling || li.previousElementSibling;
      ranked.appendChild(li);
      refresh();
      announce(t + ' ranked at position ' + position(li) + ' of ' + ranked.children.length + '.');
      if (next) focusAction(next, 'rank', 'rank'); else focusAction(li, 'up', 'unrank');
    } else if (action === 'unrank') {
      var nextR = li.nextElementSibling || li.previousElementSibling;
      unranked.appendChild(li);
      refresh();
      announce(t + ' moved to unranked.');
      if (nextR) focusAction(nextR, 'unrank', 'up'); else focusAction(li, 'rank', 'rank');
    } else {
      return;
    }
    flash(li);
  });

  // Copy my last ballot.
  var copyBtn = document.getElementById('copy-last');
  if (copyBtn) {
    copyBtn.hidden = false;
    var none = document.getElementById('copy-none');
    if (none) none.hidden = false;
    copyBtn.addEventListener('click', function () {
      if (!data.copy) return;
      populate(data.copy);
      var nNew = unranked.querySelectorAll('.badge').length;
      announce('Copied your last ballot: ' + ranked.children.length + ' books ranked' +
        (nNew ? ', ' + nNew + ' new books are unranked' : '') + '. Not saved yet: press Save ballot.');
    });
  }

  // Drag and drop (mouse). Buttons remain the accessible alternative.
  var dragging = null;
  [ranked, unranked].forEach(function (list) {
    list.addEventListener('dragstart', function (e) {
      dragging = e.target.closest('li');
      if (!dragging) return;
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', dragging.dataset.id);
      dragging.classList.add('dragging');
    });
    list.addEventListener('dragend', function () {
      if (dragging) dragging.classList.remove('dragging');
      dragging = null;
      refresh();
    });
    list.addEventListener('dragover', function (e) {
      if (!dragging) return;
      e.preventDefault();
      var after = null;
      var items = list.querySelectorAll('li:not(.dragging)');
      for (var i = 0; i < items.length; i++) {
        var box = items[i].getBoundingClientRect();
        if (e.clientY < box.top + box.height / 2) { after = items[i]; break; }
      }
      if (after) list.insertBefore(dragging, after); else list.appendChild(dragging);
    });
    list.addEventListener('drop', function (e) {
      if (!dragging) return;
      e.preventDefault();
      var li = dragging;
      refresh();
      if (li.parentNode === ranked) {
        announce(title(li) + ' moved to position ' + position(li) + ' of ' + ranked.children.length + '.');
      } else {
        announce(title(li) + ' moved to unranked.');
      }
    });
  });
})();

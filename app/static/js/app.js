// zakvaska front-end. No build step and no framework (see CLAUDE.md).

// --- Service worker, so the app is installable on a phone ---------------
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js").catch(function (err) {
      console.warn("zakvaska: service worker registration failed", err);
    });
  });
}

// --- One tap, one submission ----------------------------------------------
// A form that is on its way is not sent again. "Log the feeding" with a photo
// can take a few seconds to answer, the page looks as if nothing happened,
// and a second tap used to write the feeding down twice. So: once a POST form
// has been submitted, a further submit of it is dropped and its buttons go
// grey until the answer replaces the page.
//
// On the document, in the bubble phase, so it sees what the form's own
// handlers decided: a submission that was cancelled (a confirm() answered
// "no", or HTMX taking the form to send itself and stay on the page) is left
// alone, buttons and all. A page that answers with an error is a new page
// with a new, live button. The buttons are greyed a moment later rather than
// at once, because a button disabled during the submit event is left out of
// what is sent, and some forms say which button was pressed.
//
// The server does not depend on any of this: the Fed-it form carries a key
// that makes a repeat harmless (see `log_feeding` in routes/jars.py).
(function () {
  var SENDING = "data-sending";

  function buttons(form) {
    return Array.prototype.filter.call(form.elements, function (element) {
      return element.type === "submit";
    });
  }

  function release(form) {
    form.removeAttribute(SENDING);
    buttons(form).forEach(function (button) {
      if (button.hasAttribute("data-sending-off")) {
        button.disabled = false;
        button.removeAttribute("data-sending-off");
      }
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || form.tagName !== "FORM") return;
    if ((form.getAttribute("method") || "").toLowerCase() !== "post") return;
    // Opens somewhere else, so this page and its form carry on.
    if (form.target && form.target !== "_self") return;
    if (event.defaultPrevented) return;
    if (form.hasAttribute(SENDING)) {
      event.preventDefault();
      return;
    }
    form.setAttribute(SENDING, "");
    // A form that says how long its answer may take (data-answer-within,
    // seconds) is not left greyed for ever if none comes: the buttons come
    // back and the page says so. The tag forms carry it.
    var within = parseFloat(form.getAttribute("data-answer-within") || "");
    if (within > 0) {
      setTimeout(function () {
        if (!form.hasAttribute(SENDING) || !document.body.contains(form)) return;
        release(form);
        var late = form.parentNode.querySelector(".form-late");
        if (!late) {
          late = document.createElement("p");
          late.className = "form-late";
          late.setAttribute("role", "alert");
          form.parentNode.appendChild(late);
        }
        late.textContent = "Zakvaska did not answer, so nothing may have changed. Reload the page and try again.";
      }, within * 1000);
    }
    setTimeout(function () {
      if (!form.hasAttribute(SENDING)) return;
      buttons(form).forEach(function (button) {
        if (button.disabled) return;
        button.disabled = true;
        button.setAttribute("data-sending-off", "");
      });
    }, 0);
  });

  // Back to a page kept whole in memory: its form was left mid-send.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) return;
    document.querySelectorAll("form[" + SENDING + "]").forEach(release);
  });
})();

// --- Is it a good moment to refresh? -------------------------------------
// The regions that show a relative time refresh themselves on a timer (see
// templates_env.live). A refresh replaces markup, so it must not land while
// someone is part way through filling something in — the time you were
// picking for a feed, the minutes in the snooze box — and it must never
// stop landing, because a countdown frozen by a cursor left in a field is
// the very bug all of this exists to fix.
//
// So: quiet for a few seconds after a keystroke, and quiet while the cursor
// sits in a field of a window you are actually looking at. Neither can
// wedge. `document.activeElement` keeps naming the last field even after it
// is blurred and even once the window is in the background, which is why
// `hasFocus` is asked as well: nobody is typing into a window that does not
// have the keyboard, and coming back to a stale clock is worse than coming
// back to a box that went back to its default.
(function () {
  //: How long after the last keystroke a refresh keeps its hands off.
  var QUIET_MS = 8000;
  var typedAt = 0;

  function isField(element) {
    if (!element) return false;
    var tag = element.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
    return element.isContentEditable === true;
  }

  // Captured on the document, so they go on working through every swap.
  ["input", "keydown"].forEach(function (name) {
    document.addEventListener(name, function () {
      typedAt = Date.now();
    }, true);
  });

  window.zakvaskaIdle = function () {
    if (Date.now() - typedAt < QUIET_MS) return false;
    if (!document.hasFocus()) return true;
    return !isField(document.activeElement);
  };
})();

// --- Feeding alerts ------------------------------------------------------
// The server decides when an alert fires; this only mirrors that into a
// desktop notification while a tab happens to be open. Closing the tab must
// never lose an alert, which is why nothing here creates or clears one.
(function () {
  var POLL_MS = 60000;
  var SEEN_KEY = "zakvaska.notified";
  var button = document.querySelector("[data-notify-enable]");
  var status = document.querySelector("[data-notify-status]");

  // Inside the desktop app the shell raises native notifications itself,
  // window open or not, so the page stays out of it rather than doubling up.
  // It says so in its browser name (desktop/src-tauri/src/main.rs). The class
  // is what hides the "enable notifications" button, so that it stays hidden
  // when the banner is redrawn by a live refresh.
  var desktop = /ZakvaskaDesktop/.test(navigator.userAgent);
  if (desktop) document.documentElement.classList.add("is-desktop");
  var supported = "Notification" in window && !desktop;

  function seen() {
    // Remembered per browser so a page refresh does not re-notify.
    try {
      return new Set(JSON.parse(localStorage.getItem(SEEN_KEY) || "[]"));
    } catch (err) {
      return new Set();
    }
  }

  function remember(ids) {
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify(Array.from(ids).slice(-50)));
    } catch (err) {
      /* private mode: notifications simply repeat, which is harmless */
    }
  }

  function say(text) {
    if (status) status.textContent = text;
  }

  function refreshButton() {
    if (!button) return;
    if (desktop) {
      button.hidden = true;
      say("");
      return;
    }
    if (!supported) {
      say("This browser cannot show notifications.");
      return;
    }
    if (Notification.permission === "granted") {
      button.hidden = true;
      say("");
    } else if (Notification.permission === "denied") {
      button.hidden = true;
      say("Notifications are blocked in your browser settings.");
    } else {
      // Permission is only ever requested from this click, never on load.
      button.hidden = false;
      say("");
    }
  }

  if (button) {
    button.addEventListener("click", function () {
      Notification.requestPermission().then(function () {
        refreshButton();
        poll();
      });
    });
  }

  function notify(alert) {
    var bake = alert.kind === "stage_due";
    var title = alert.kind === "timer_due"
      ? "Time's up: " + alert.subject
      : bake
      ? "zakvaska: " + alert.subject
      : "zakvaska: feed " + alert.subject;
    var body = bake
      ? alert.subject + " is due " + alert.overdue_by + "."
      : alert.subject + " is " + alert.overdue_by + ".";
    var note = new Notification(title, {
      body: body,
      tag: "zakvaska-alert-" + alert.id,
      icon: "/static/icons/icon-192.png",
    });
    note.onclick = function () {
      window.focus();
      window.location.href = alert.url;
    };
  }

  function poll() {
    fetch("/api/alerts", { headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (data) {
        if (!data) return;
        if (!supported || Notification.permission !== "granted") return;

        var already = seen();
        data.alerts.forEach(function (alert) {
          if (already.has(alert.id)) return;
          notify(alert);
          already.add(alert.id);
        });
        remember(already);
      })
      .catch(function () {
        /* offline is fine: the banner is already rendered server-side */
      });
  }

  refreshButton();
  poll();
  setInterval(poll, POLL_MS);
})();

// --- Repeating form rows -------------------------------------------------
// Ingredient and stage rows. The form works without this: the server drops
// blank rows and ignores missing ones, so a browser with no JS just gets the
// rows it was served. This only saves a round trip to add another.
(function () {
  function blankCopy(row) {
    var copy = row.cloneNode(true);
    copy.querySelectorAll("input").forEach(function (input) {
      input.value = "";
    });
    copy.querySelectorAll("select").forEach(function (select) {
      select.selectedIndex = 0;
    });
    return copy;
  }

  document.querySelectorAll("[data-repeat]").forEach(function (group) {
    var rows = group.querySelector("[data-repeat-rows]");
    var add = group.querySelector("[data-repeat-add]");
    if (!rows || !add) return;

    add.addEventListener("click", function () {
      var last = rows.querySelector("[data-repeat-row]:last-of-type");
      if (!last) return;
      var copy = blankCopy(last);
      rows.appendChild(copy);
      var first = copy.querySelector("input, select");
      if (first) first.focus();
    });
  });
})();


// Loaf-size hot buttons: a bread maker is sold by the pound its pan takes,
// so fill in the flour that gets you there. Two forms ask for it — the bake
// form records the machine setting as text, the planner times the program
// from a number in pounds — so the row names the fields it fills and this
// only moves the values across. See partials/loaf_presets.html.
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-loaf]");
  if (!button) return;

  const row = button.closest("[data-loaf-row]");
  const form = button.closest("form");
  if (!row || !form) return;

  const fill = (fieldName, value) => {
    if (!fieldName || value === undefined) return;
    const field = form.querySelector(`[name="${fieldName}"]`);
    if (!field) return;
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
  };

  // The flour box reads in whichever unit is on display, so the button
  // carries that text; the grams are the fallback.
  fill(
    row.dataset.flourField,
    button.dataset.flourText ||
      String(Math.round(parseFloat(button.dataset.flour)))
  );
  fill(row.dataset.sizeField, button.dataset.size);
  fill(row.dataset.poundsField, button.dataset.pounds);

  row.querySelectorAll("[data-loaf]").forEach((other) => {
    other.classList.toggle("is-chosen", other === button);
  });

  // Say what happened, now that the fields hold the new numbers. The
  // planner listens for this and redraws the plan; the bake form has
  // nothing listening, and nothing goes wrong there.
  document.body.dispatchEvent(
    new CustomEvent("loaf-chosen", { bubbles: true })
  );
});


// --- Lid colour on the jar form -----------------------------------------
// The swatches and the colour picker are two controls for one field, and the
// "another colour" radio is what tells the server to read the picker. The
// form is correct without this: it only saves you ticking that radio by hand
// after choosing a colour.
document.addEventListener("input", (event) => {
  const picker = event.target.closest(".cap-picker");
  if (!picker) return;

  const row = picker.closest(".cap-row");
  const radio = row && row.querySelector('.is-any input[type="radio"]');
  if (radio) radio.checked = true;

  // Show the chosen colour on its chip, so the row reads as one control.
  const chip = row && row.querySelector(".is-any .cap-chip");
  if (chip) {
    chip.style.setProperty("--cap", picker.value);
    chip.style.backgroundImage = "none";
  }
});

// --- Finding a recipe ------------------------------------------------------
// The list is all on the page already, so this hides cards rather than asking
// the server for fewer. The bar arrives hidden and is shown from here: with no
// JavaScript there is no dead search box, just the whole list.
(function () {
  var bar = document.querySelector("[data-recipe-find]");
  var list = document.querySelector("[data-recipe-list]");
  if (!bar || !list) return;

  var box = bar.querySelector("[data-recipe-q]");
  var none = document.querySelector("[data-recipe-none]");
  var chips = bar.querySelectorAll("[data-family]");
  var family = "";

  function apply() {
    var words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    list.querySelectorAll(".recipe-card").forEach(function (card) {
      var text = card.getAttribute("data-find") || "";
      var match =
        (!family || card.getAttribute("data-family") === family) &&
        words.every(function (word) { return text.indexOf(word) !== -1; });
      card.hidden = !match;
      if (match) shown += 1;
    });
    // A shelf with nothing left on it goes too, heading and all. Picking a
    // family also puts away "Baked by you", which is every family at once.
    list.querySelectorAll("[data-shelf]").forEach(function (shelf) {
      var left = shelf.querySelectorAll(".recipe-card:not([hidden])").length;
      var mixed = shelf.getAttribute("data-shelf") === "baked" && family;
      shelf.hidden = left === 0 || !!mixed;
      var row = shelf.querySelector("[data-shelf-row]");
      if (row) row.scrollLeft = 0;
    });
    if (none) none.hidden = shown !== 0;
  }

  // The arrows move a shelf along by most of what is showing, so the last
  // card you could see becomes the first.
  list.addEventListener("click", function (event) {
    var arrow = event.target.closest("[data-shelf-step]");
    if (!arrow) return;
    var row = arrow.closest("[data-shelf]").querySelector("[data-shelf-row]");
    var by = Number(arrow.getAttribute("data-shelf-step")) * row.clientWidth * 0.85;
    row.scrollBy({ left: by, behavior: "smooth" });
  });

  chips.forEach(function (chip) {
    chip.addEventListener("click", function () {
      family = chip.getAttribute("data-family");
      chips.forEach(function (other) {
        var on = other === chip;
        other.classList.toggle("is-current", on);
        other.setAttribute("aria-pressed", on ? "true" : "false");
      });
      apply();
    });
  });
  box.addEventListener("input", apply);
  bar.hidden = false;
})();

// --- Counter mode ----------------------------------------------------------
// A running bake, reduced to the step in hand (partials/bake_now.html). It is
// a class on <html>, so it survives the live region swapping itself and is
// there before the first paint after a reload. It is remembered for this tab
// and this bake only: tapping Done posts and comes back to the same address,
// and you should come back to the counter, not to the whole page.
//
// While it is on, the screen is asked to stay awake — the reason for the mode
// is a phone you are not touching. Browsers drop that lock whenever the tab
// is hidden, so it is asked for again on the way back.
(function () {
  var KEY = "zakvaska.counter";
  var root = document.documentElement;
  var lock = null;

  function awake() {
    if (!("wakeLock" in navigator) || document.visibilityState !== "visible") return;
    navigator.wakeLock.request("screen").then(function (got) {
      lock = got;
    }).catch(function () { /* low battery, or not allowed: carry on */ });
  }

  function set(on) {
    root.classList.toggle("counter-mode", on);
    try {
      if (on) sessionStorage.setItem(KEY, location.pathname);
      else sessionStorage.removeItem(KEY);
    } catch (e) { /* private mode: it just will not survive the reload */ }
    if (on) awake();
    else if (lock) { lock.release(); lock = null; }
  }

  function remembered() {
    try { return sessionStorage.getItem(KEY) === location.pathname; }
    catch (e) { return false; }
  }

  // Delegated: the buttons live in a region that is replaced as it refreshes.
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-counter-on]")) set(true);
    else if (event.target.closest("[data-counter-off]")) set(false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && root.classList.contains("counter-mode")) set(false);
  });
  document.addEventListener("visibilitychange", function () {
    if (root.classList.contains("counter-mode")) awake();
  });

  // The counter is inside the region that refreshes, so each refresh puts a
  // new one in its place, scrolled to the top. If you had scrolled down to a
  // drawing, that is where you should still be.
  var scrolled = 0;
  document.addEventListener("htmx:beforeSwap", function () {
    var counter = document.querySelector(".counter");
    scrolled = counter ? counter.scrollTop : 0;
  });

  function reveal() {
    document.querySelectorAll("[data-counter-on]").forEach(function (button) {
      button.hidden = false;
    });
    var counter = document.querySelector(".counter");
    if (counter && scrolled) counter.scrollTop = scrolled;
    // Nothing to show on this page: do not leave a blank screen behind.
    if (root.classList.contains("counter-mode") && !document.querySelector(".counter")) {
      set(false);
    }
  }
  document.addEventListener("DOMContentLoaded", reveal);
  document.body && document.body.addEventListener("htmx:afterSwap", reveal);
  document.addEventListener("htmx:afterSwap", reveal);

  if (remembered()) set(true);
})();

// --- Looking closer at a chart ---------------------------------------------
// Every chart card ([data-chart]) gets a button that opens it to fill the
// window, and Escape or the same button closes it. The charts sit in regions
// that replace themselves as the clock moves, so the button is put back after
// each swap and a chart that was open is opened again — keyed by the card's
// name, which is unique on a page.
(function () {
  var ICON =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"' +
    ' stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M9.5 2.5h4v4M13.5 2.5 9 7M6.5 13.5h-4v-4M2.5 13.5 7 9"/></svg>';
  var CLOSE =
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"' +
    ' stroke-linecap="round" aria-hidden="true"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>';
  var open = null;

  // An icon and nothing else to look at. The word is still there for a
  // screen reader, and as the tooltip for anyone who wonders what the
  // arrows do.
  function label(button, zoomed) {
    var word = zoomed ? "Close" : "Enlarge";
    button.innerHTML = (zoomed ? CLOSE : ICON) + '<span class="sr-only">' + word + "</span>";
    button.title = word;
    button.setAttribute("aria-pressed", zoomed ? "true" : "false");
  }

  function show(key) {
    open = key;
    document.querySelectorAll("[data-chart]").forEach(function (card) {
      var on = key !== null && card.getAttribute("data-chart") === key;
      card.classList.toggle("is-zoomed", on);
      var button = card.querySelector(".chart-zoom");
      if (button) label(button, on);
    });
    var found = key !== null && document.querySelector('[data-chart="' + key + '"]');
    if (!found) open = null;
    else centreOnNow(found);
    document.documentElement.classList.toggle("has-zoom", open !== null);
  }

  // Where an opened chart is wider than the screen and pans, start it on
  // the `now` line rather than at last night.
  function centreOnNow(card) {
    if (card.scrollWidth <= card.clientWidth) return;
    var drawn = Array.prototype.filter.call(
      card.querySelectorAll("svg.fit"),
      function (svg) { return svg.getClientRects().length > 0; }
    )[0];
    var line = drawn && drawn.querySelector(".ribbon-now line");
    if (!line) return;
    var box = line.getBoundingClientRect();
    card.scrollLeft += box.left - card.clientWidth / 2;
  }

  function dress() {
    document.querySelectorAll("[data-chart]").forEach(function (card) {
      if (card.querySelector(".chart-zoom")) return;
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chart-zoom";
      label(button, false);
      var head = card.querySelector(".chart-head");
      if (head) head.appendChild(button);
      else { button.classList.add("chart-zoom--float"); card.appendChild(button); }
    });
    if (open !== null) show(open);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest(".chart-zoom");
    if (!button) return;
    var key = button.closest("[data-chart]").getAttribute("data-chart");
    show(open === key ? null : key);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && open !== null) show(null);
  });
  document.addEventListener("DOMContentLoaded", dress);
  document.addEventListener("htmx:afterSwap", dress);
  dress();
})();

// --- The gallery -------------------------------------------------------------
// partials/photo_gallery.html. Three small things, none of them needed for it
// to work: a tile opens its photo in a <dialog> instead of a new tab; the
// plus tile sends the file as soon as one is chosen (or dropped on it); and
// left and right step through the photos while one is open.
(function () {
  function views() {
    return Array.prototype.slice.call(document.querySelectorAll("dialog.photo-view"));
  }

  function show(dialog) {
    if (!dialog || typeof dialog.showModal !== "function") return false;
    var all = views();
    var at = all.indexOf(dialog);
    dialog.querySelector(".photo-prev").hidden = at <= 0;
    dialog.querySelector(".photo-next").hidden = at === all.length - 1;
    dialog.showModal();
    return true;
  }

  function step(dialog, by) {
    var all = views();
    var next = all[all.indexOf(dialog) + by];
    if (!next) return;
    dialog.close();
    show(next);
  }

  // Under a large picture, a small one does not open: it takes the frame.
  // The frame then opens whichever photo it is showing.
  function frame(pick) {
    var cover = document.querySelector(".showcase-photo");
    if (!cover) return false;
    cover.href = pick.href;
    cover.setAttribute("data-photo-open", pick.getAttribute("data-photo-open"));
    cover.querySelector("img").src = pick.href;
    var caption = cover.querySelector(".photo-caption");
    if (caption) {
      caption.textContent = pick.getAttribute("data-caption") || "";
      caption.hidden = !caption.textContent;
    }
    pick.closest(".photo-grid").querySelectorAll(".photo-tile").forEach(function (tile) {
      tile.classList.toggle("is-shown", tile.contains(pick));
    });
    // "Compare with…" sets the framed photo beside another: keep it in step.
    var left = document.querySelector("[data-compare-a]");
    if (left) left.value = pick.getAttribute("data-photo-open").replace("photo-", "");
    return true;
  }

  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-photo-open]");
    if (opener) {
      // A modifier means "in a new tab", which the plain link already does.
      if (event.metaKey || event.ctrlKey || event.shiftKey) return;
      if (opener.hasAttribute("data-photo-pick") && frame(opener)) {
        event.preventDefault();
        return;
      }
      if (show(document.getElementById(opener.getAttribute("data-photo-open")))) {
        event.preventDefault();
      }
      return;
    }
    var dialog = event.target.closest("dialog.photo-view");
    if (!dialog) return;
    var stepper = event.target.closest("[data-photo-step]");
    if (stepper) step(dialog, parseInt(stepper.getAttribute("data-photo-step"), 10));
    // The dialog element itself is only hit on its backdrop.
    else if (event.target === dialog || event.target.closest("[data-photo-close]")) dialog.close();
  });

  document.addEventListener("keydown", function (event) {
    var open = document.querySelector("dialog.photo-view[open]");
    if (!open || event.target.matches("input, textarea")) return;
    if (event.key === "ArrowLeft") step(open, -1);
    else if (event.key === "ArrowRight") step(open, 1);
  });

  // Choosing a file is the whole act of adding one.
  function send(form) {
    form.closest(".photo-add").classList.add("is-sending");
    form.submit();
  }
  document.addEventListener("change", function (event) {
    var form = event.target.closest("[data-photo-add]");
    if (form && event.target.type === "file" && event.target.files.length) send(form);
  });

  // Dropping one on the square does the same.
  ["dragenter", "dragover"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      var tile = event.target.closest && event.target.closest(".photo-add");
      if (!tile) return;
      event.preventDefault();
      tile.classList.add("is-over");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      var tile = event.target.closest && event.target.closest(".photo-add");
      if (!tile) return;
      tile.classList.remove("is-over");
      if (name !== "drop") return;
      event.preventDefault();
      var input = tile.querySelector('input[type="file"]');
      if (event.dataTransfer && event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        send(tile.querySelector("form"));
      }
    });
  });
})();

// --- Update check ----------------------------------------------------------
// The Settings page's "is there a newer version?" Asked of GitHub by the
// browser, and only on a press of the button (or the desktop app's tray
// menu, which opens the page with ?check-updates=1). The server never calls
// out: a notebook on a Pi with no route to the internet loses nothing.
(function () {
  var box = document.querySelector("[data-update-check]");
  if (!box) return;
  var button = box.querySelector("[data-update-button]");
  var link = box.querySelector("[data-update-link]");
  var status = box.querySelector("[data-update-status]");
  var current = box.getAttribute("data-current");

  function parts(version) {
    return String(version).replace(/^v/, "").split(/[.+-]/).map(function (n) {
      return parseInt(n, 10) || 0;
    });
  }

  function newer(theirs, ours) {
    var a = parts(theirs), b = parts(ours);
    for (var i = 0; i < 3; i++) {
      if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0);
    }
    return false;
  }

  function check() {
    status.textContent = "Checking…";
    button.disabled = true;
    fetch(box.getAttribute("data-api"), {
      headers: { Accept: "application/vnd.github+json" },
    })
      .then(function (response) {
        if (response.status === 404) return { none: true };
        if (!response.ok) throw new Error("status " + response.status);
        return response.json();
      })
      .then(function (release) {
        button.disabled = false;
        if (release.none || !release.tag_name) {
          status.textContent = "No releases have been published yet.";
          return;
        }
        if (newer(release.tag_name, current)) {
          status.textContent =
            "Version " + release.tag_name.replace(/^v/, "") + " is out.";
          if (release.html_url) link.href = release.html_url;
          link.hidden = false;
        } else {
          status.textContent = "That is the newest there is.";
        }
      })
      .catch(function () {
        button.disabled = false;
        status.textContent =
          "Could not reach GitHub just now. Nothing is wrong with the notebook.";
      });
  }

  button.hidden = false;
  button.addEventListener("click", check);
  if (/[?&]check-updates=1/.test(window.location.search)) check();
})();

// --- A jar's tag on the reader opens that jar -------------------------------
// The counter node reads the tag on a jar's base. Tapped while nothing is
// being fed, it is a jar being asked after, so the page on screen goes to
// it; put on the scale with it, the jar starts its feed, and the page goes
// there instead. The feeding station's own pages do not: there a tag marks the jar to
// feed, or is being given to something. Asked once a second, of memory
// only, and only while the page is showing; with no counter node at all,
// twice a minute.
(function () {
  if (document.getElementById("station") || !window.fetch) return;
  var seen = null;
  var seenFeed = null;
  // Why the jar on the counter has not started its feed, said on whatever
  // page is open: never nothing.
  var bar = null;
  function say(note) {
    if (!note) { if (bar) bar.hidden = true; return; }
    if (!bar) {
      bar = document.createElement("a");
      bar.className = "scale-note";
      bar.href = "/station";
      bar.setAttribute("role", "status");
      document.body.appendChild(bar);
    }
    bar.textContent = note;
    bar.hidden = false;
  }
  function ask() {
    if (document.visibilityState !== "visible") { setTimeout(ask, 1000); return; }
    fetch("/api/station/tap", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (tap) {
        if (!tap) { setTimeout(ask, 5000); return; }
        // A jar on the scale with its tag started its own feed: go to it.
        var started = seenFeed !== null && tap.feed !== seenFeed;
        seenFeed = tap.feed;
        if (started) { window.location.assign("/station/feed"); return; }
        say(tap.note);
        var moved = seen !== null && tap.seq !== seen;
        seen = tap.seq;
        var to = "/jars/" + tap.jar_id;
        if (moved && tap.jar_id && window.location.pathname !== to) { window.location.assign(to); return; }
        setTimeout(ask, tap.quiet ? 30000 : 1000);
      })
      .catch(function () { setTimeout(ask, 5000); });
  }
  ask();
})();

// --- Copy buttons -----------------------------------------------------------
// A button with data-copy="<id>" copies that element's text: the snippets on
// Settings → AI assistant. The page is served from 127.0.0.1, which counts
// as secure, so the clipboard is there; if it is not, the text is selected
// for the baker to copy by hand.
document.addEventListener("click", function (event) {
  var button = event.target.closest("[data-copy]");
  if (!button) return;
  var source = document.getElementById(button.getAttribute("data-copy"));
  if (!source) return;
  var text = source.textContent;
  var said = button.textContent;
  function done(word) {
    button.textContent = word;
    setTimeout(function () { button.textContent = said; }, 1500);
  }
  function selectIt() {
    var range = document.createRange();
    range.selectNodeContents(source);
    var picked = window.getSelection();
    picked.removeAllRanges();
    picked.addRange(range);
    done("Selected: copy it");
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(function () { done("Copied"); }, selectIt);
  } else {
    selectIt();
  }
});

// The assistant panel (partials/assistant/). The Ask button opens a drawer
// from the right; its conversation is fetched the first time it opens.
// Escape closes the drawer before it leaves counter mode, so it is caught
// first. The conversation keeps itself scrolled to its newest line.
(function () {
  var root = document.documentElement;

  function drawer() { return document.getElementById("assistant-drawer"); }

  function bottom() {
    var log = document.getElementById("assistant-log");
    if (log) log.scrollTop = log.scrollHeight;
  }

  function open(on) {
    var found = drawer();
    if (!found) return;
    found.hidden = !on;
    root.classList.toggle("assistant-open", on);
    document.querySelectorAll("[data-assistant-open]").forEach(function (button) {
      button.setAttribute("aria-expanded", on ? "true" : "false");
    });
    if (on) {
      document.body.dispatchEvent(new CustomEvent("assistant-open"));
      bottom();
      var box = document.getElementById("assistant-text");
      if (box) box.focus();
    }
  }

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-assistant-open]")) open(true);
    else if (event.target.closest("[data-assistant-close]")) open(false);
  });
  window.addEventListener("keydown", function (event) {
    var found = drawer();
    if (event.key === "Escape" && found && !found.hidden) {
      open(false);
      event.stopImmediatePropagation();
    }
    // Enter sends, Shift+Enter is a new line.
    if (event.key === "Enter" && !event.shiftKey && event.target.id === "assistant-text") {
      event.preventDefault();
      var form = event.target.form;
      if (form && event.target.value.trim()) form.requestSubmit();
    }
  }, true);
  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.target.closest && event.target.closest(".assistant-drawer")) {
      bottom();
      var box = document.getElementById("assistant-text");
      if (box && document.activeElement === document.body) box.focus();
    }
  });
})();

// --- A jar's card on the shelf ---------------------------------------------
// Pointing at a jar, or reaching it by keyboard, opens its card under it
// (partials/jar_glance.html). Not by touch: there a tap is the way to the
// jar's page. On the document, because the shelf replaces itself; when it
// does so under the pointer the new card opens where the old one was.
(function () {
  var shown = null;

  function hide() {
    if (shown && shown.isConnected && shown.matches(":popover-open")) shown.hidePopover();
    shown = null;
  }

  function show(jar) {
    var card = document.getElementById(jar.getAttribute("aria-describedby"));
    if (!card || !card.showPopover) return;
    if (card === shown) return;
    hide();
    card.showPopover();
    shown = card;
    var at = jar.getBoundingClientRect();
    var wide = document.documentElement.clientWidth;
    var middle = at.left + at.width / 2;
    var left = Math.max(8, Math.min(middle - card.offsetWidth / 2, wide - card.offsetWidth - 8));
    var above = at.bottom + 14 + card.offsetHeight > window.innerHeight && at.top > card.offsetHeight + 14;
    card.classList.toggle("is-above", above);
    card.style.left = left + "px";
    card.style.top = (above ? at.top - card.offsetHeight - 14 : at.bottom + 14) + "px";
    card.style.setProperty("--at", middle - left + "px");
  }

  function jarOf(event) {
    var on = event.target;
    return on && on.closest ? on.closest(".shelf-jar[aria-describedby]") : null;
  }

  document.addEventListener("pointerover", function (event) {
    if (event.pointerType === "touch") return;
    var jar = jarOf(event);
    if (jar) show(jar);
    else hide();
  });
  document.documentElement.addEventListener("pointerleave", hide);
  document.addEventListener("focusin", function (event) {
    var jar = jarOf(event);
    if (jar && jar.matches(":focus-visible")) show(jar);
    else hide();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") hide();
  });
  window.addEventListener("scroll", hide, { passive: true, capture: true });
  // Settled, not swapped: settling puts an element's own attributes back,
  // and with them would go the place the card was just given.
  document.addEventListener("htmx:afterSettle", function () {
    if (shown && shown.isConnected) return;
    var was = shown;
    shown = null;
    var jar = was && document.querySelector('.shelf-jar[aria-describedby="' + was.id + '"]');
    if (jar) show(jar);
  });
})();

// --- Timers on the kitchen clock --------------------------------------------
// The server says when a timer ends and rings it through the alerts; this
// counts down between refreshes, and when one runs out on an open page it
// chimes and asks for the clock and the banner again at once.
(function () {
  var rung = {};

  function two(n) { return (n < 10 ? "0" : "") + n; }

  function left(seconds) {
    var h = Math.floor(seconds / 3600);
    var m = Math.floor((seconds % 3600) / 60);
    return (h ? h + ":" + two(m) : m) + ":" + two(seconds % 60);
  }

  function chime() {
    var Sound = window.AudioContext || window.webkitAudioContext;
    if (!Sound) return;
    try {
      var sound = new Sound();
      [0, 0.35, 0.7].forEach(function (after) {
        var tone = sound.createOscillator();
        var loud = sound.createGain();
        var at = sound.currentTime + after;
        tone.frequency.value = 880;
        loud.gain.setValueAtTime(0.0001, at);
        loud.gain.exponentialRampToValueAtTime(0.3, at + 0.02);
        loud.gain.exponentialRampToValueAtTime(0.0001, at + 0.3);
        tone.connect(loud).connect(sound.destination);
        tone.start(at);
        tone.stop(at + 0.32);
      });
      setTimeout(function () { sound.close(); }, 2000);
    } catch (err) {
      /* no sound to be had: the banner still says it */
    }
  }

  function again() {
    if (!window.htmx) return;
    if (document.getElementById("dash-now")) {
      window.htmx.ajax("GET", "/", { target: "#dash-now", select: "#dash-now", swap: "outerHTML" });
    }
    var banner = document.querySelector('[hx-get="/partials/alerts"]');
    if (banner) window.htmx.ajax("GET", "/partials/alerts", { target: banner, swap: "innerHTML" });
  }

  function tick() {
    document.querySelectorAll("[data-countdown]").forEach(function (el) {
      var ends = Number(el.getAttribute("data-countdown"));
      var seconds = Math.ceil(ends - Date.now() / 1000);
      el.textContent = seconds > 0 ? left(seconds) : "time's up";
      if (seconds > 0) return;
      // Two timers may end in the same second; one chime is enough.
      if (rung[ends]) return;
      rung[ends] = true;
      chime();
      // The scheduler wakes on the same second: give it one to write it down.
      setTimeout(again, 1500);
    });
  }

  tick();
  setInterval(tick, 500);
  document.addEventListener("htmx:afterSettle", tick);
})();

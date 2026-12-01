// The feeding station's page script. No build step, no library.
//
// It draws what the server says and sends button presses back; it decides
// nothing. The picture arrives as server-sent events from /station/stream
// (see app/routes/station.py): {scale: {...}, session: {...} | null}.
//
// Three pages use it, told apart by data-mode on #station:
//   feed   the full-screen flow
//   watch  the jar picker: only the little scale pill
//   weigh  a jar's settings: the live weight and the "save as empty" button
(function () {
  "use strict";
  var root = document.getElementById("station");
  if (!root) return;
  var mode = root.dataset.mode;
  var $ = function (id) { return document.getElementById(id); };
  var RING = 2 * Math.PI * 52;
  var lastChime = null;
  var lastButtons = "";
  var audio = null;

  // --- the chime -------------------------------------------------------
  // Two soft sine notes. A browser only lets a page make sound after it has
  // been touched, so the context is made on the first tap of anything.
  function wakeAudio() {
    if (audio) { if (audio.state === "suspended") audio.resume(); return; }
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (Ctx) audio = new Ctx();
  }
  document.addEventListener("pointerdown", wakeAudio, { passive: true });

  function chime() {
    if (root.dataset.chime !== "1" || !audio || audio.state !== "running") return;
    [[660, 0], [880, 0.16]].forEach(function (note) {
      var osc = audio.createOscillator(), gain = audio.createGain();
      var at = audio.currentTime + note[1];
      osc.type = "sine";
      osc.frequency.value = note[0];
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.18, at + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.5);
      osc.connect(gain).connect(audio.destination);
      osc.start(at);
      osc.stop(at + 0.55);
    });
  }

  // --- small helpers -----------------------------------------------------
  function text(id, value) {
    var el = $(id);
    if (el && el.textContent !== (value || "")) el.textContent = value || "";
  }
  function show(el, on) { if (el) el.hidden = !on; }
  // "150 g" -> ["150", "g"]; "1 lb 2 oz" stays whole.
  function split(weight) {
    var m = /^(-?[\d.,]+)\s*(\S+)$/.exec(weight || "");
    return m ? [m[1], m[2]] : [weight || "", ""];
  }
  function post(url, fields) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams(fields).toString(),
    }).then(function (r) { return r.ok ? r.json() : null; });
  }

  // --- the scale alone: picker and jar settings ------------------------------
  function drawScale(scale) {
    var live = scale.link === "live";
    document.querySelectorAll("[data-scale-pill]").forEach(function (el) {
      el.textContent = live ? "scale reads " + scale.text : scale.title.toLowerCase();
      el.dataset.link = scale.link;
    });
    document.querySelectorAll("[data-scale-text]").forEach(function (el) {
      el.textContent = live ? scale.text : scale.title;
      el.dataset.settled = live && scale.settled ? "1" : "0";
    });
    if (mode !== "weigh") return;
    var min = parseFloat(root.dataset.minG || "20");
    var ready = live && scale.settled && scale.g >= min;
    document.querySelectorAll("[data-weigh-button]").forEach(function (button) {
      if (!button.form || !button.form.hasAttribute("data-sending")) button.disabled = !ready;
    });
    var help = document.querySelector("[data-scale-help]");
    if (help && !live) help.textContent = scale.help;
  }

  // --- the tag reader: which jar is on the counter ----------------------------
  var payloadTags = [];
  function drawTag(tag) {
    document.querySelectorAll(".st-jar-card[data-jar]").forEach(function (card) {
      if (tag && String(tag.jar_id) === card.dataset.jar) card.dataset.here = "1";
      else delete card.dataset.here;
    });
    document.querySelectorAll("[data-newtag]").forEach(function (el) {
      el.hidden = !(tag && !tag.kind);
    });
    // The ingredients page: a tag to give, and which row already has it.
    document.querySelectorAll("[data-give-tag]").forEach(function (button) {
      if (!button.form || !button.form.hasAttribute("data-sending")) button.disabled = !tag;
    });
    document.querySelectorAll("[data-tag-status]").forEach(function (el) {
      if (!tag) el.textContent = "";
      else if (tag.kind === "jar") el.textContent = "On the reader: " + tag.jar + "'s tag.";
      else if (tag.kind === "ingredient") el.textContent = "On the reader: the " + tag.ingredient + " tag.";
      else el.textContent = "On the reader: a tag that marks nothing yet.";
    });
    document.querySelectorAll("tr[data-ingredient]").forEach(function (row) {
      var here = (payloadTags || []).some(function (t) { return String(t.ingredient_id) === row.dataset.ingredient; });
      if (here) row.dataset.here = "1"; else delete row.dataset.here;
    });
    document.querySelectorAll("[data-tag-text]").forEach(function (el) {
      var mine = tag && String(tag.jar_id) === el.dataset.jar;
      var button = document.querySelector("[data-tag-button]");
      if (!tag) el.textContent = "Hold the jar's tag to the reader.";
      else if (mine) el.textContent = "This jar's tag is on the reader.";
      else if (tag.jar) el.textContent = "The tag on the reader is " + tag.jar + "'s. Giving it to " + el.dataset.jarName + " takes it from " + tag.jar + ".";
      else if (tag.ingredient) el.textContent = "The tag on the reader is the " + tag.ingredient + " tag. Giving it to " + el.dataset.jarName + " takes it off " + tag.ingredient + ".";
      else el.textContent = "A new tag is on the reader: " + tag.uid;
      if (button && (!button.form || !button.form.hasAttribute("data-sending"))) button.disabled = !tag || mine;
    });
  }

  // --- the flow ------------------------------------------------------------
  function drawButtons(session) {
    var buttons = session.buttons.slice();
    if (session.step === "saved") buttons = [{ id: "leave", label: "Back to " + session.jar }];
    var key = JSON.stringify(buttons);
    if (key === lastButtons) return;  // leave a button alone while a thumb is on it
    lastButtons = key;
    var box = $("st-buttons");
    box.textContent = "";
    buttons.forEach(function (button, i) {
      var el = document.createElement("button");
      el.type = "button";
      el.className = "btn st-button" + (i > 0 ? " btn-secondary" : "");
      el.textContent = button.label;
      el.addEventListener("click", function () {
        if (button.id === "leave") { $("st-leave").submit(); return; }
        el.disabled = true;
        post("/station/press", { action: button.id }).then(function (payload) {
          if (payload) draw(payload); else el.disabled = false;
        });
      });
      box.appendChild(el);
    });
  }

  function drawSummary(summary) {
    var rows = $("st-rows");
    rows.textContent = "";
    summary.rows.forEach(function (row) {
      var tr = document.createElement("tr");
      [row.what, row.planned, row.actual, row.check || ""].forEach(function (cell, i) {
        var td = document.createElement(i ? "td" : "th");
        td.textContent = cell;
        if (i === 3) td.dataset.verified = row.verified || "";
        tr.appendChild(td);
      });
      rows.appendChild(tr);
    });
    text("st-ratio", summary.actual_ratio);
    text("st-parts", summary.actual_parts ? "(" + summary.actual_parts + ")" : "");
    text("st-ratio-plan", summary.planned_ratio);
    text("st-total", summary.total);
    text("st-unverified", summary.unverified_note);
    show($("st-unverified"), !!summary.unverified_note);
    text("st-clean", summary.clean_jar ? " · the clean jar weighs " + summary.clean_jar : "");
  }

  function drawSession(session, scale) {
    var step = session.step;
    var done = step === "summary" || step === "saved";
    root.dataset.step = step;
    root.dataset.paused = session.paused ? "1" : "0";
    text("st-jar", session.jar);
    text("st-number", String(session.number));
    text("st-of", String(session.of));
    text("st-name", session.name);
    text("st-lead", session.lead);
    text("st-note", session.note);
    root.dataset.blocked = session.blocked ? "1" : "0";
    var check = $("st-check");
    show(check, !!session.check);
    if (session.check) {
      text("st-check", session.check.prompt);
      check.dataset.state = session.check.state;
    }

    document.querySelectorAll("[data-art]").forEach(function (el) {
      el.hidden = el.dataset.art !== (step === "saved" ? "summary" : step);
    });
    document.querySelectorAll("[data-tips]").forEach(function (el) {
      el.hidden = el.dataset.tips !== step || !el.children.length;
    });
    var seen = true;
    document.querySelectorAll("[data-dot]").forEach(function (dot) {
      if (dot.dataset.dot === (step === "saved" ? "summary" : step)) {
        dot.dataset.state = step === "saved" ? "done" : "here";
        seen = false;
      } else {
        dot.dataset.state = seen ? "done" : "todo";
      }
    });

    var meter = $("st-meter");
    show(meter, !done && step !== "mix");
    var big = split(session.big);
    text("st-big", big[0]);
    text("st-unit", big[1]);
    text("st-big-label", session.big_label);
    text("st-sub", session.sub);
    var gauge = session.gauge;
    meter.dataset.zone = session.blocked ? "over" : session.paused ? "paused" : gauge ? gauge.zone : "idle";
    meter.dataset.settled = session.settled ? "1" : "0";
    var fraction = gauge ? Math.min(Math.max(gauge.fraction, 0), 1) : 0;
    var ring = $("st-ring");
    ring.style.strokeDasharray = RING + " " + RING;
    ring.style.strokeDashoffset = String(RING * (1 - fraction));

    show($("st-summary"), done);
    if (session.summary) drawSummary(session.summary);
    drawButtons(session);
    text("st-cancel", step === "saved" ? "Close" : "Cancel");

    // Asleep or waking only matters while a weight is being waited for.
    var waiting = !done && step !== "mix" && scale.link !== "live";
    show($("st-link"), waiting);
    if (waiting) {
      text("st-link-title", scale.title);
      text("st-link-help", scale.help);
      $("st-link").dataset.link = scale.link;
    }

    if (lastChime !== null && session.chime > lastChime) chime();
    lastChime = session.chime;
  }

  function draw(payload) {
    drawScale(payload.scale);
    payloadTags = payload.tags || [];
    drawTag(payload.tag || null);
    if (mode !== "feed") return;
    if (!payload.session) { window.location.replace("/station"); return; }
    drawSession(payload.session, payload.scale);
  }

  // --- wiring ----------------------------------------------------------------
  var initial = $("station-initial");
  if (initial) { try { draw(JSON.parse(initial.textContent)); } catch (e) { /* the stream will */ } }

  var toggle = $("st-chime");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var on = root.dataset.chime !== "1";
      root.dataset.chime = on ? "1" : "0";
      toggle.setAttribute("aria-pressed", on ? "true" : "false");
      wakeAudio();
      if (on) chime();
      post("/station/chime", { on: on ? "1" : "0" });
    });
  }

  if (window.EventSource) {
    // The server ends each stream after a minute and the browser reconnects
    // by itself, so nothing here handles that.
    var source = new EventSource("/station/stream");
    source.onmessage = function (event) { draw(JSON.parse(event.data)); };
  }

  // Keep the screen on while a feed is on it, where the browser allows.
  if (mode === "feed" && navigator.wakeLock) {
    var lock = function () { navigator.wakeLock.request("screen").catch(function () {}); };
    lock();
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") lock();
    });
  }
})();

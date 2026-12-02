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
  var lastKnocks = null;
  var lastCalls = null;
  var dingedAt = -1e9;
  var alarmTimer = null;
  var leaving = false;
  var lastButtons = "";
  var audio = null;

  // --- sound ---------------------------------------------------------------
  // A browser only lets a page make sound once it has been touched. Coming
  // from the jar picker often counts, so it is tried straight away; where it
  // does not, the page says a tap is needed and the first one of anything
  // does it.
  function sounds() { return root.dataset.chime === "1" || root.dataset.tone === "1"; }
  function showLocked() {
    show($("st-locked"), mode === "feed" && sounds() && (!audio || audio.state !== "running"));
  }
  function wakeAudio() {
    if (!audio) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audio = new Ctx();
      audio.addEventListener("statechange", showLocked);
    }
    if (audio.state === "suspended") audio.resume().then(showLocked, showLocked);
    showLocked();
  }
  document.addEventListener("pointerdown", wakeAudio, { passive: true });
  if (mode === "feed") wakeAudio();

  // Soft sine notes: [frequency, seconds from now].
  function notes(list, length) {
    if (!audio || audio.state !== "running") return;
    list.forEach(function (note) {
      var osc = audio.createOscillator(), gain = audio.createGain();
      var at = audio.currentTime + note[1];
      osc.type = "sine";
      osc.frequency.value = note[0];
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.18, at + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + length);
      osc.connect(gain).connect(audio.destination);
      osc.start(at);
      osc.stop(at + length + 0.05);
    });
  }
  // A target hit: two notes, rising. Not on top of the tone's own three.
  function chime() {
    if (root.dataset.chime !== "1" || performance.now() - dingedAt < 2500) return;
    notes([[660, 0], [880, 0.16]], 0.5);
  }
  // Stopped: the wrong jar, or the wrong ingredient. Two low notes, falling,
  // again every few seconds for as long as it is.
  function alarm(on) {
    if (!on) { clearInterval(alarmTimer); alarmTimer = null; return; }
    if (alarmTimer !== null) return;
    var sound = function () { if (sounds()) notes([[392, 0], [262, 0.22], [392, 0.6], [262, 0.82]], 0.3); };
    sound();
    alarmTimer = setInterval(sound, 4000);
  }
  // Come and mix: three notes, a little after whatever marked the target.
  // The server says when, and says it again for a jar left sitting.
  function call() { if (sounds()) notes([[784, 0.7], [784, 0.86], [1047, 1.02]], 0.4); }
  // The scale was pressed for a button: two quick ticks, so a baker who is
  // not looking at the screen knows it was taken.
  function tick() { if (sounds()) notes([[990, 0], [990, 0.11]], 0.09); }

  // --- the tone ------------------------------------------------------------
  // What a parking sensor does, for a pour. Beeps that climb an octave and
  // crowd together as the weight nears its target, three bells on it
  // (ding, ding, ding), and a low, slow beep past it. It is the ring on the page, for the ears: it
  // sings the gauge the server sent and judges nothing itself. It stops a
  // few seconds after the weight last moved, so a pause is quiet.
  var QUIET_MS = 3500;
  var voice = { osc: null, gain: null, timer: null, gauge: null, key: "", movedAt: 0, on: false };
  function level(value, at, smooth) {
    voice.gain.gain.cancelScheduledValues(at);
    voice.gain.gain.setTargetAtTime(value, at, smooth);
  }
  function hush() {
    if (voice.gain && audio) level(0, audio.currentTime, 0.02);
  }
  function pulse() {
    voice.timer = null;
    var gauge = voice.gauge;
    var ready = root.dataset.tone === "1" && audio && audio.state === "running";
    if (!gauge || !ready || performance.now() - voice.movedAt > QUIET_MS) { hush(); return; }
    if (!voice.osc) {
      voice.osc = audio.createOscillator();
      voice.gain = audio.createGain();
      voice.osc.type = "sine";
      voice.gain.gain.value = 0;
      voice.osc.connect(voice.gain).connect(audio.destination);
      voice.osc.start();
    }
    var at = audio.currentTime, pitch, beep, gap;
    if (gauge.zone === "on") {
      hush();
      if (!voice.on) {                             // once, as it arrives
        voice.on = true;
        dingedAt = performance.now();
        notes([[1319, 0], [1319, 0.24], [1319, 0.48]], 0.42);
      }
      return;
    }
    voice.on = false;
    if (gauge.zone === "over") {
      pitch = 233; beep = 0.16; gap = 420;
    } else {
      var f = Math.min(Math.max(gauge.fraction, 0), 1);
      pitch = 440 * Math.pow(2, f * 0.92);         // just short of the held note
      beep = 0.055;
      gap = 620 * Math.pow(0.16, f);               // 620 ms apart, down to 100
    }
    voice.osc.frequency.setValueAtTime(pitch, at);
    level(0.14, at, 0.006);
    voice.gain.gain.setTargetAtTime(0, at + beep, 0.012);
    voice.timer = setTimeout(pulse, gap);
  }
  function sing(session) {
    var gauge = session.gauge;
    if (session.paused || session.blocked || !gauge || !(gauge.fraction > 0)) gauge = null;
    var key = gauge ? gauge.zone + ":" + gauge.fraction : "";
    if (key !== voice.key) { voice.key = key; voice.movedAt = performance.now(); }
    voice.gauge = gauge;
    if (!gauge) { clearTimeout(voice.timer); voice.timer = null; voice.on = false; hush(); }
    else if (voice.timer === null) pulse();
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
    // Whatever stands for an ingredient on this page (a row of the supplies
    // list, a product's tag card) lights while its tag is on the reader, and
    // a row that has just lit is brought into view: the list is long.
    document.querySelectorAll("[data-ingredient]").forEach(function (row) {
      var here = (payloadTags || []).some(function (t) { return String(t.ingredient_id) === row.dataset.ingredient; });
      var was = row.dataset.here === "1";
      if (here) row.dataset.here = "1"; else delete row.dataset.here;
      if (here && !was && row.scrollIntoView) row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    // A product's page: the reader, drawn waiting or reading, and whose tag
    // it is reading (templates/supplies/_reader_art.html).
    document.querySelectorAll("[data-reader-art]").forEach(function (art) {
      var tags = payloadTags || [];
      var mine = tags.some(function (t) { return String(t.ingredient_id) === art.dataset.ingredientId; });
      var state, title, words;
      if (mine) {
        state = "mine"; title = "Reading this product's tag";
        words = "This is the fob it already has.";
      } else if (!tag) {
        state = "ready"; title = "Ready to read";
        words = "Hold a fob flat against the counter's reader.";
      } else if (!tag.kind) {
        state = "new"; title = "Reading a new tag";
        words = "It marks nothing yet. Give it to this product below.";
      } else {
        state = "other"; title = "Reading another tag";
        words = "This one is " + (tag.kind === "jar" ? tag.jar : tag.ingredient) +
          "'s. Giving it here asks first, then moves it.";
      }
      art.dataset.state = state;
      var t = art.querySelector("[data-reader-title]"), w = art.querySelector("[data-reader-words]");
      if (t) t.textContent = title;
      if (w) w.textContent = words;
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
    // Saved is the end: straight to the jar, whoever pressed Save, the
    // screen or the scale. The form's answer is the jar's own page.
    if (step === "saved") {
      if (!leaving) { leaving = true; sing({}); alarm(false); $("st-leave").submit(); }
      return;
    }
    var done = step === "summary";
    var stirring = step === "mix" || step === "stir";
    root.dataset.step = step;
    root.dataset.paused = session.paused ? "1" : "0";
    text("st-jar", session.jar);
    text("st-number", String(session.number));
    text("st-of", String(session.of));
    text("st-name", session.name);
    text("st-lead", session.lead);
    text("st-note", session.note);
    root.dataset.blocked = session.blocked ? "1" : "0";
    alarm(!!session.blocked);
    var check = $("st-check");
    show(check, !!session.check);
    if (session.check) {
      text("st-check", session.check.prompt);
      check.dataset.state = session.check.state;
    }

    document.querySelectorAll("[data-art]").forEach(function (el) {
      el.hidden = el.dataset.art !== step;
    });
    document.querySelectorAll("[data-tips]").forEach(function (el) {
      el.hidden = el.dataset.tips !== step || !el.children.length;
    });
    var seen = true;
    document.querySelectorAll("[data-dot]").forEach(function (dot) {
      if (dot.dataset.dot === step) {
        dot.dataset.state = "here";
        seen = false;
      } else {
        dot.dataset.state = seen ? "done" : "todo";
      }
    });

    var meter = $("st-meter");
    show(meter, !done && !stirring);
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
    text("st-knock", session.knock);

    // Asleep or waking only matters while a weight is being waited for.
    var waiting = !done && !stirring && scale.link !== "live";
    show($("st-link"), waiting);
    if (waiting) {
      text("st-link-title", scale.title);
      text("st-link-help", scale.help);
      $("st-link").dataset.link = scale.link;
    }

    if (lastChime !== null && session.chime > lastChime) chime();
    lastChime = session.chime;
    if (lastKnocks !== null && session.knocks > lastKnocks) tick();
    lastKnocks = session.knocks;
    if (lastCalls !== null && session.calls > lastCalls) call();
    lastCalls = session.calls;
    sing(session);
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

  // The two sounds, each with its own button: data-sound is "chime" or "tone".
  document.querySelectorAll("[data-sound]").forEach(function (toggle) {
    var which = toggle.dataset.sound;
    toggle.addEventListener("click", function () {
      var on = root.dataset[which] !== "1";
      root.dataset[which] = on ? "1" : "0";
      toggle.setAttribute("aria-pressed", on ? "true" : "false");
      wakeAudio();
      // Say what was switched on: the chime, or the tone's run up to its note.
      if (on && which === "chime") chime();
      if (on && which === "tone") notes([[440, 0], [554, 0.09], [698, 0.18], [880, 0.27]], 0.12);
      post("/station/" + which, { on: on ? "1" : "0" });
    });
  });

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

// The feeding station's page script. No build step, no library.
//
// It draws what the server says and sends button presses back; it decides
// nothing. The picture arrives as server-sent events from /station/stream
// (see app/routes/station.py): {scale: {...}, session: {...} | null}.
//
// Four kinds of page use it, told apart by data-mode on #station:
//   feed   the full-screen flow
//   watch  the jar picker: only the little scale pill
//   weigh  a jar's settings: the live weight and the "save as empty" button
//   tag    a jar's edit page: only the tag on the reader
(function () {
  "use strict";
  var root = document.getElementById("station");
  if (!root) return;
  var mode = root.dataset.mode;
  var $ = function (id) { return document.getElementById(id); };
  var RING = 2 * Math.PI * 52;
  var lastKnocks = null;
  var lastTaps = null;
  var lastCalls = null;
  var lastQuestion = null;  // "this jar or a clean one?", said once
  var lastBanners = null;
  var openingSaid = false;
  var lastDones = null;
  var alarmTimer = null;
  var leaving = false;
  var lastButtons = "";
  var lastSession = null;
  var audio = null;
  var unlocked = false;
  var speechReady = false;
  var IOS = /iP(hone|ad|od)/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

  // --- unlocking sound -------------------------------------------------------
  // A browser may let a page make a sound, or speak, only once that page
  // itself has been touched. The tap on the jar was on the page before, and
  // Safari (so the desktop app's window, and every iPhone) does not count
  // it, while Chrome remembers that this site has been used. So the page
  // does not ask: it tries. An AudioContext that runs and a silent utterance
  // that starts mean nothing is wanted of anyone. Only what is really held
  // back puts up the bar along the foot, which asks for one tap, over
  // nothing: the feed goes on meanwhile, without that sound. Any tap on
  // the page tries again, in case the browser stopped it since.
  function wanted() {
    return root.dataset.chime === "1" || root.dataset.tone === "1" || root.dataset.voice === "1";
  }
  function wakeAudio() {
    if (!audio) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      // Safari 17 and later: play as media, which the ringer switch does
      // not silence. Older iPhones are told about the switch instead.
      try { if (navigator.audioSession) navigator.audioSession.type = "playback"; } catch (e) { /* older */ }
      audio = new Ctx();
      audio.addEventListener("statechange", drawGate);
    }
    if (audio.state !== "running") audio.resume().catch(function () {});
  }
  function wakeSpeech() {
    if (speechReady || !window.speechSynthesis || root.dataset.voice !== "1") return;
    // An utterance that starts is what lets the later ones through; one the
    // browser holds back never starts, and is taken away again.
    var hush = new SpeechSynthesisUtterance(" ");
    hush.volume = 0;
    hush.onstart = function () { speechReady = true; drawGate(); sayOpening(); };
    window.speechSynthesis.speak(hush);
    setTimeout(function () {
      if (!speechReady) window.speechSynthesis.cancel();
      drawGate();
    }, 1500);
  }
  function unlock() {
    unlocked = true;
    wakeAudio();
    wakeSpeech();
    drawGate();
  }
  // What is on and still held back: sound (the tones and the chime) and
  // the voice are let through separately.
  function heldBack() {
    var sound = (root.dataset.chime === "1" || root.dataset.tone === "1") &&
      !!(window.AudioContext || window.webkitAudioContext) && (!audio || audio.state !== "running");
    var voice = root.dataset.voice === "1" && !!window.speechSynthesis && !speechReady;
    return { sound: sound, voice: voice, any: sound || voice };
  }
  function drawGate() {
    var gate = $("st-gate");
    if (!gate) return;
    var held = heldBack();
    show(gate, mode === "feed" && wanted() && held.any && !unlocked);
    var what = [];
    if (held.voice) what.push("voice");
    if (held.sound) what.push("sound");
    text("st-gate-what", what.join(" and ") || "sound");
  }
  if (mode === "feed") {
    ["pointerdown", "touchend", "click"].forEach(function (kind) {
      document.addEventListener(kind, function () { unlock(); }, { passive: true, capture: true });
    });
    // Try first, so the bar only comes up where it is needed.
    if (wanted()) { wakeAudio(); wakeSpeech(); setTimeout(drawGate, 1600); }
  }

  // --- sounds ----------------------------------------------------------------
  // Notes: [frequency, seconds from now], each `length` long. A context the
  // browser has suspended since the tap is started again first.
  function notes(list, length, how, again) {
    if (!audio) return;
    if (audio.state !== "running") {
      if (unlocked && !again) audio.resume().then(function () { notes(list, length, how, true); }, function () {});
      return;
    }
    how = how || {};
    var peak = how.gain || 0.18;
    list.forEach(function (note) {
      var osc = audio.createOscillator(), gain = audio.createGain();
      var at = audio.currentTime + note[1];
      osc.type = how.type || "sine";
      osc.frequency.value = note[0];
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(peak, at + 0.015);
      if (how.hold) gain.gain.setValueAtTime(peak, at + length - 0.08);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + length);
      osc.connect(gain).connect(audio.destination);
      osc.start(at);
      osc.stop(at + length + 0.05);
    });
  }
  function toneOn() { return root.dataset.tone === "1"; }
  function sounds() { return toneOn() || root.dataset.chime === "1"; }
  // Each thing that happens has its own sound, so it can be told without
  // looking. A new step's card: two notes, rising.
  function cue() { if (toneOn()) notes([[523, 0], [784, 0.13]], 0.28); }
  // On target: one solid note, held.
  function confirmTone() { notes([[880, 0], [1320, 0]], 0.6, { type: "triangle", gain: 0.14, hold: true }); }
  // Past it: a low buzz.
  function buzz() { if (toneOn()) notes([[110, 0], [116, 0]], 0.38, { type: "sawtooth", gain: 0.07, hold: true }); }
  // The chime, for whoever has it on without the tone: two soft notes.
  function chime() { if (root.dataset.chime === "1") notes([[660, 0], [880, 0.16]], 0.5); }
  // Switching the tone on: its run up, at once, so it is known to work.
  function chirp() { notes([[440, 0], [554, 0.08], [698, 0.16], [880, 0.24]], 0.12); }
  // Stopped: the wrong jar, or the wrong ingredient. Two low notes, falling,
  // again every few seconds for as long as it is.
  function alarm(on) {
    if (!on) { clearInterval(alarmTimer); alarmTimer = null; return; }
    if (alarmTimer !== null) return;
    var sound = function () { if (sounds()) notes([[392, 0], [262, 0.22], [392, 0.6], [262, 0.82]], 0.3); };
    sound();
    alarmTimer = setInterval(sound, 4000);
  }
  // Come and mix: three notes, a little after its card has gone. The server
  // says when, and says it again for a jar left sitting.
  function call() { if (sounds()) notes([[784, 0.3], [784, 0.46], [1047, 0.62]], 0.4); }
  // The scale was pressed for a button: two quick ticks, so a baker who is
  // not looking at the screen knows it was taken.
  function tick() { if (sounds()) notes([[990, 0], [990, 0.11]], 0.09); }
  // The first of the two presses: one tick, at once, so the second is
  // given with confidence instead of after a wait to see.
  function tap() { if (sounds()) notes([[990, 0]], 0.06, { gain: 0.08 }); }

  // --- the voice -------------------------------------------------------------
  // Says the step out loud as its card comes up: "Next, whole rye: 40
  // grams." The words are the server's (`banner.say`); the voice is picked
  // here, since only the browser knows which it has. A system's default
  // can be an old, tinny one, so the kindest voice it offers in the page's
  // language is taken instead: a premium or enhanced one where it has been
  // downloaded, else one of the natural everyday voices by name, never a
  // novelty or a compact one. Slow and a little quiet, to be company at
  // the counter rather than orders.
  var SOFT_VOICES = ["Samantha", "Ava", "Allison", "Susan", "Zoe", "Nicky", "Joelle", "Karen",
    "Moira", "Tessa", "Fiona", "Serena", "Kate", "Daniel", "Tom", "Google US English",
    "Google UK English Female", "Microsoft Aria", "Microsoft Jenny", "Microsoft Zira"];
  var NOVELTY = /compact|eloquence|novelty|albert|bad news|bahh|bells|boing|bubbles|cellos|deranged|fred|good news|hysterical|jester|junior|kathy|organ|ralph|rocko|shelley|superstar|trinoids|whisper|wobble|zarvox|grandma|grandpa|eddy|flo|reed|sandy/i;
  var voice = null, voicesSeen = false;
  function pickVoice() {
    var synth = window.speechSynthesis;
    var lang = (document.documentElement.lang || "en").slice(0, 2).toLowerCase();
    var all = synth.getVoices().filter(function (v) {
      return v.lang && v.lang.slice(0, 2).toLowerCase() === lang;
    });
    if (!all.length) return null;
    voicesSeen = true;
    function score(v) {
      var n = v.name, s = 0;
      if (/premium/i.test(n)) s += 40; else if (/enhanced/i.test(n)) s += 30;
      else if (/natural|neural/i.test(n)) s += 25;
      var i = SOFT_VOICES.findIndex(function (p) { return n.indexOf(p) === 0; });
      if (i >= 0) s += 20 - i * 0.5;
      if (NOVELTY.test(n)) s -= 50;
      if (v.localService) s += 1;
      return s;
    }
    all.sort(function (a, b) { return score(b) - score(a); });
    return all[0];
  }
  if (window.speechSynthesis) {
    window.speechSynthesis.addEventListener("voiceschanged", function () { voice = pickVoice(); });
  }
  function say(words) {
    if (root.dataset.voice !== "1" || !window.speechSynthesis || !words) return;
    var synth = window.speechSynthesis;
    synth.cancel();
    if (!voicesSeen) voice = pickVoice();
    var line = new SpeechSynthesisUtterance(words);
    line.lang = document.documentElement.lang || "en";
    if (voice) line.voice = voice;
    line.rate = 0.88;
    line.pitch = 1.0;
    line.volume = 0.85;
    synth.speak(line);
  }

  // --- the weight, while it goes in ------------------------------------------
  // What a parking sensor does, for a pour. Soft beeps from the first gram,
  // climbing in pitch and coming closer together as the weight rises; from
  // `near` (about nine tenths: the server says when) quick ticks that
  // hurry to the target; then silence on it, which says stop, and the
  // confirm once it has held. Past it, a buzz. A pause is quiet.
  var QUIET_MS = 3500;
  var near = { timer: null, gauge: null, key: "", movedAt: 0, over: false, overAt: 0 };
  function ticking() {
    near.timer = null;
    var gauge = near.gauge;
    if (!toneOn() || !gauge || gauge.zone !== "under" || !(gauge.fraction > 0) ||
        performance.now() - near.movedAt > QUIET_MS) return;
    var gap;
    if (gauge.near) {
      var f = Math.min(Math.max((gauge.fraction - 0.9) / 0.1, 0), 1);
      notes([[1175, 0]], 0.05, { type: "triangle", gain: 0.16 });
      gap = 360 * Math.pow(0.2, f);                    // 360 ms apart, down to 72
    } else {
      var g = Math.min(Math.max(gauge.fraction / 0.9, 0), 1);
      notes([[440 * Math.pow(2, g * 0.85), 0]], 0.07, { gain: 0.14 });   // A4 up most of an octave
      gap = 720 - 340 * g;                             // 720 ms apart, down to 380
    }
    near.timer = setTimeout(ticking, gap);
  }
  function sing(session) {
    var gauge = session.phase === "measure" && !session.paused && !session.blocked ? session.gauge : null;
    var key = gauge ? gauge.zone + ":" + gauge.fraction : "";
    var now = performance.now();
    if (key !== near.key) { near.key = key; near.movedAt = now; }
    near.gauge = gauge;
    if (gauge && gauge.zone === "over") {
      if (!near.over || (now - near.overAt > 1500 && now - near.movedAt < QUIET_MS)) {
        near.overAt = now;
        buzz();
      }
      near.over = true;
    } else {
      near.over = false;
    }
    if (gauge && gauge.zone === "under" && near.timer === null) ticking();
    if (!gauge && near.timer !== null) { clearTimeout(near.timer); near.timer = null; }
  }

  // Phone on silent: iOS mutes a page's sound with the ringer switch. Said
  // once on a phone, the first time the tone is on.
  function silentHint() {
    var el = $("st-silent");
    if (!el || !IOS || !toneOn()) return;
    try {
      if (localStorage.getItem("zakvaska-silent-hint")) return;
      localStorage.setItem("zakvaska-silent-hint", "1");
    } catch (e) { /* private mode: say it every time */ }
    el.hidden = false;
    setTimeout(function () { el.hidden = true; }, 10000);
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
  var readerDown = false;
  var DOWN = "The reader is not answering, so no tag will read. Unplug the counter node for five seconds and plug it back in.";
  // No picture has come from Zakvaska for a while (the stream sends one at
  // least every two seconds): what this page shows is old, and a button
  // that waits on it would wait for ever.
  var lostTouch = false;
  var LOST = "This page has lost touch with Zakvaska, so it cannot see the reader. Check the app is running and reload the page.";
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
      if (!button.form || !button.form.hasAttribute("data-sending")) button.disabled = lostTouch || !tag;
    });
    document.querySelectorAll("[data-tag-status]").forEach(function (el) {
      if (lostTouch) el.textContent = LOST;
      else if (!tag) el.textContent = readerDown ? DOWN : "";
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
      } else if (!tag && readerDown) {
        state = "ready"; title = "The reader is not answering";
        words = "Unplug the counter node for five seconds and plug it back in.";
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
      el.dataset.trouble = lostTouch || (!tag && readerDown) ? "1" : "0";
      if (lostTouch) el.textContent = LOST;
      else if (!tag) el.textContent = readerDown ? DOWN : "Hold the jar's tag to the reader.";
      else if (mine) el.textContent = "This jar's tag is on the reader.";
      else if (tag.jar) el.textContent = "The tag on the reader is " + tag.jar + "'s. Giving it to " + el.dataset.jarName + " takes it from " + tag.jar + ".";
      else if (tag.ingredient) el.textContent = "The tag on the reader is the " + tag.ingredient + " tag. Giving it to " + el.dataset.jarName + " takes it off " + tag.ingredient + ".";
      else el.textContent = "A new tag is on the reader: " + tag.uid;
      if (button && (!button.form || !button.form.hasAttribute("data-sending"))) button.disabled = lostTouch || !tag || mine;
    });
    document.querySelectorAll("[data-reader-down]").forEach(function (el) { el.hidden = !readerDown; });
    document.querySelectorAll("[data-reader-note]").forEach(function (el) {
      el.hidden = !(lostTouch || readerDown);
      el.textContent = lostTouch ? LOST : readerDown ? DOWN + " Until then, pick the jar by hand." : "";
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

  // A name sized to fit: as big as the space allows, by its longest word
  // (names wrap between words, never inside one).
  function fit(el, name) {
    if (!el) return;
    var words = (name || "").split(/\s+/);
    var longest = Math.max.apply(null, words.map(function (w) { return w.length; }).concat([4]));
    el.style.setProperty("--chars", String(Math.max(longest, Math.ceil((name || "").length / 2), 5)));
  }
  // The ingredient's colour, and the colour of words on it.
  function paint(el, look) {
    if (!el || !look || !look.colour) return;
    el.style.setProperty("--ing", look.colour);
    el.style.setProperty("--ing-ink", look.ink || "#fff");
  }
  function next() {
    post("/station/press", { action: "next" }).then(function (payload) { if (payload) draw(payload); });
  }

  function drawSession(session, scale) {
    var step = session.step;
    // Saved is the end: straight to the jar, whoever pressed Save, the
    // screen or the scale. The form's answer is the jar's own page.
    if (step === "saved") {
      if (!leaving) { leaving = true; sing({}); alarm(false); $("st-leave").submit(); }
      return;
    }
    lastSession = session;
    var done = step === "summary";
    var stirring = step === "mix" || step === "stir";
    var phase = session.phase || "measure";
    root.dataset.step = step;
    root.dataset.phase = phase;
    root.dataset.paused = session.paused ? "1" : "0";
    text("st-jar", session.jar);
    text("st-number", String(session.number));
    text("st-of", String(session.of));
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

    // The band: the ingredient in hand, in its colour, the whole step long.
    var look = session.look || { name: session.name };
    paint(root, look);
    var banner = session.banner || {};
    text("st-band-name", look.name);
    fit($("st-band-name"), look.name);
    text("st-band-part", banner.part || "");
    text("st-band-amount", banner.amount || "");
    show($("st-band"), !done);

    // Up next: the card, until the server moves on or it is tapped.
    var card = $("st-banner");
    show(card, phase === "banner" && !session.blocked);
    text("st-bn-number", String(session.number));
    text("st-bn-of", String(session.of));
    text("st-bn-name", banner.name);
    fit($("st-bn-name"), banner.name);
    text("st-bn-amount", banner.amount || "");
    text("st-bn-lead", banner.amount ? (banner.part || "") : banner.lead);
    text("st-bn-opening", banner.opening || "");
    show($("st-bn-opening"), !!banner.opening);
    document.querySelectorAll("[data-bn-art]").forEach(function (el) {
      el.hidden = el.dataset.bnArt !== banner.art;
    });

    // The tick: what was just weighed, for about a second.
    var tickCard = $("st-done");
    var finished = session.finished;
    show(tickCard, phase === "done" && !!finished && !session.blocked);
    if (finished) {
      tickCard.dataset.zone = finished.zone;
      paint(tickCard, finished);
      text("st-dn-name", finished.name);
      text("st-dn-amount", finished.amount);
      text("st-dn-words", finished.words);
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
    // "+23 g to go", large, says what the quiet line under it would.
    text("st-togo", session.togo);
    show($("st-togo"), !!session.togo);
    text("st-sub", session.togo ? "" : session.sub);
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

    // What the server counted since the last picture, sounded and said.
    // The opening (a feed its jar's tag started) is said once, as soon as
    // the browser lets the page speak.
    if (lastBanners !== null && session.banners > lastBanners && phase === "banner") {
      cue();
      say(banner.say);
      if (banner.opening) openingSaid = true;
    } else {
      sayOpening();
    }
    lastBanners = session.banners;
    if (lastDones !== null && session.dones > lastDones && finished) {
      if (finished.zone === "on") { if (toneOn()) confirmTone(); else chime(); }
      else buzz();
    }
    lastDones = session.dones;
    if (lastKnocks !== null && session.knocks > lastKnocks) tick();
    else if (lastTaps !== null && session.taps > lastTaps) tap();
    lastKnocks = session.knocks;
    lastTaps = session.taps;
    if (lastCalls !== null && session.calls > lastCalls) call();
    lastCalls = session.calls;
    if (session.question && session.question !== lastQuestion) { cue(); say(session.question); }
    lastQuestion = session.question || null;
    sing(session);
  }

  function sayOpening() {
    var session = lastSession;
    var banner = session && session.banner;
    if (openingSaid || !banner || !banner.opening || session.phase !== "banner") return;
    if (root.dataset.voice === "1" && !speechReady) return;  // the gate's tap will say it
    openingSaid = true;
    cue();
    say(banner.say);
  }

  function draw(payload) {
    drawScale(payload.scale);
    payloadTags = payload.tags || [];
    readerDown = !!payload.reader_down;
    drawTag(payload.tag || null);
    document.querySelectorAll("[data-waiting]").forEach(function (el) {
      el.hidden = !payload.waiting;
      if (payload.waiting) el.textContent = payload.waiting.text;
    });
    // On the picker, a feed started by a jar's tag is gone to at once.
    if (mode === "watch" && payload.session) { window.location.replace("/station/feed"); return; }
    if (mode !== "feed") return;
    if (!payload.session) { window.location.replace("/station"); return; }
    drawSession(payload.session, payload.scale);
  }

  // --- wiring ----------------------------------------------------------------
  var initial = $("station-initial");
  if (initial) { try { draw(JSON.parse(initial.textContent)); } catch (e) { /* the stream will */ } }

  // The three sounds, each with its own button: data-sound is "chime",
  // "tone" or "voice". The voice follows the tone until it is switched
  // itself (data-voice-set).
  function pressed(which, on) {
    root.dataset[which] = on ? "1" : "0";
    var button = document.querySelector('[data-sound="' + which + '"]');
    if (button) button.setAttribute("aria-pressed", on ? "true" : "false");
  }
  document.querySelectorAll("[data-sound]").forEach(function (toggle) {
    var which = toggle.dataset.sound;
    toggle.addEventListener("click", function () {
      var on = root.dataset[which] !== "1";
      pressed(which, on);
      unlock();
      if (which === "voice") root.dataset.voiceSet = "1";
      if (which === "tone" && root.dataset.voiceSet !== "1") pressed("voice", on);
      // Say what was switched on, at once, so it is known to work.
      if (on && which === "chime") chime();
      if (on && which === "tone") { chirp(); silentHint(); }
      if (on && which === "voice") say("Voice on.");
      post("/station/" + which, { on: on ? "1" : "0" });
    });
  });

  if (mode === "feed") {
    // The gate: the tap that starts the feed, and its sound. It says the
    // card that is up, inside the tap, which is what an iPhone needs.
    var gate = $("st-gate");
    gate.addEventListener("click", function () {
      unlock();
      if (lastSession && lastSession.phase === "banner") {
        cue();
        say((lastSession.banner || {}).say);
      }
    });
    $("st-banner").addEventListener("click", next);
    $("st-done").addEventListener("click", next);
    drawGate();
    silentHint();
  }

  if (window.EventSource) {
    // The server ends each stream after a minute and the browser reconnects
    // by itself, so nothing here handles that.
    var source = new EventSource("/station/stream");
    var heardAt = Date.now(), lastTag = null;
    source.onmessage = function (event) {
      heardAt = Date.now();
      lostTouch = false;
      var payload = JSON.parse(event.data);
      lastTag = payload.tag || null;
      draw(payload);
    };
    // Eight seconds with nothing (four keep-alives missed, a reconnect
    // tried a dozen times): say so, and stop offering the tag that was
    // last seen as if it were still there.
    setInterval(function () {
      var lost = Date.now() - heardAt > 8000;
      if (lost === lostTouch) return;
      lostTouch = lost;
      payloadTags = lost ? [] : payloadTags;
      drawTag(lost ? null : lastTag);
    }, 1000);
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

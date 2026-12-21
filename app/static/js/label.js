// Marking the rise: a click on the jar's picture puts the line there and
// writes the level (0 the floor, 1 the top of the box) into the form.
// Keys: Enter saves, R takes the reader's line, X can't tell, S skips,
// N leaves the photo out as not the box as normal.
(function () {
  "use strict";
  var crop = document.getElementById("label-crop");
  if (!crop) return;
  var mine = document.getElementById("label-mine");
  var level = document.getElementById("label-level");
  var save = document.getElementById("label-save");
  var rule = document.getElementById("label-rule");
  var form = document.getElementById("label-form");
  var first = document.getElementById("label-first");

  function put(value) {
    value = Math.min(Math.max(value, 0), 1);
    level.value = value.toFixed(4);
    mine.hidden = false;
    mine.style.bottom = value * 100 + "%";
    if (first) first.hidden = true;
  }
  // Save with no line yet does nothing but say what to do: a switched-off
  // button gave no sign of why it would not press.
  form.addEventListener("submit", function (event) {
    if (event.submitter === save && !level.value) {
      event.preventDefault();
      if (first) first.hidden = false;
      crop.classList.add("label-ask");
      setTimeout(function () { crop.classList.remove("label-ask"); }, 1200);
    }
  });
  crop.addEventListener("pointerdown", function (event) {
    var r = crop.getBoundingClientRect();
    put(1 - (event.clientY - r.top) / r.height);
    event.preventDefault();
  });
  if (rule) {
    rule.addEventListener("click", function () { put(parseFloat(rule.dataset.level)); });
  }
  document.addEventListener("keydown", function (event) {
    if (event.target.closest && event.target.closest("input, textarea, select")) return;
    var key = event.key.toLowerCase();
    if (key === "enter") { event.preventDefault(); form.requestSubmit(save); }
    else if (key === "r" && rule) { event.preventDefault(); rule.click(); }
    else if (key === "x") { event.preventDefault(); document.getElementById("label-cant").click(); }
    else if (key === "s") { event.preventDefault(); document.getElementById("label-skip").click(); }
    else if (key === "n") { event.preventDefault(); document.getElementById("label-out").click(); }
  });
})();

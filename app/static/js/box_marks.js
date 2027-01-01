// The levels on the box's photograph: drag a jar's line to where the starter's
// top really is, then Save. A sample tube's line is dragged the same way: its
// scale is its two bands, it can stand past either (data-min, data-max), and
// it is saved to its own address. Arrow keys move it too, Enter saves, Escape puts it
// back. Nothing is sent until Save. While a line is held the page does not
// refresh under it.
(function () {
  "use strict";
  var held = null; // { line, was, dragging }

  function form() { return document.getElementById("bx-fix"); }
  function place(line, level) {
    var d = line.dataset, y = +d.top + (1 - level) * d.high;
    line.dataset.level = level;
    line.setAttribute("aria-valuenow", Math.round(level * 100));
    line.setAttribute("transform", "translate(0 " + y.toFixed(2) + ")");
  }
  function ask() {
    var f = form(), line = held.line, view = f.parentNode.getBoundingClientRect();
    var at = line.querySelector(".bx-mark-line").getBoundingClientRect();
    f.action = line.dataset.tube ? "/box/tube/level" : "/box/level";
    f.elements.jar_id.value = line.dataset.jar || "";
    f.elements.tube_id.value = line.dataset.tube || "";
    f.elements.level.value = (+line.dataset.level).toFixed(4);
    f.hidden = false;
    var x = at.left - view.left + at.width / 2 - f.offsetWidth / 2;
    f.style.left = Math.min(Math.max(x, 4), view.width - f.offsetWidth - 4) + "px";
    f.style.top = Math.min(at.top - view.top + 16, view.height - f.offsetHeight - 4) + "px";
  }
  function hold(line) {
    if (held && held.line === line) return;
    if (held) back();
    held = { line: line, was: +line.dataset.level, dragging: false };
    line.classList.add("is-held");
  }
  function back() {
    place(held.line, held.was);
    held.line.classList.remove("is-held");
    form().hidden = true;
    held = null;
  }
  function clamp(v, line) {
    var d = line.dataset, low = d.min === undefined ? 0 : +d.min, high = d.max === undefined ? 1 : +d.max;
    return Math.min(Math.max(v, low), high);
  }

  document.addEventListener("pointerdown", function (event) {
    var line = event.target.closest && event.target.closest(".bx-mark-level");
    if (!line || event.button) return;
    hold(line);
    held.dragging = true;
    form().hidden = true;
    line.setPointerCapture(event.pointerId);
    event.preventDefault();
    line.focus({ preventScroll: true });
  });
  document.addEventListener("pointermove", function (event) {
    if (!held || !held.dragging) return;
    var svg = held.line.ownerSVGElement, d = held.line.dataset;
    var at = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    place(held.line, clamp(1 - (at.y - d.top) / d.high, held.line));
  });
  function drop() {
    if (!held || !held.dragging) return;
    held.dragging = false;
    ask();
  }
  document.addEventListener("pointerup", drop);
  document.addEventListener("pointercancel", drop);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && held) { back(); return; }
    var line = event.target.closest && event.target.closest(".bx-mark-level");
    if (!line) return;
    var step = event.key === "ArrowUp" ? 0.01 : event.key === "ArrowDown" ? -0.01 : 0;
    if (step) { event.preventDefault(); hold(line); place(line, clamp(+line.dataset.level + step, line)); ask(); }
    else if (event.key === "Enter" && held) { event.preventDefault(); form().requestSubmit(); }
  });
  document.addEventListener("click", function (event) {
    if (held && event.target.closest && event.target.closest("#bx-fix-back")) back();
  });
  ["htmx:beforeRequest", "htmx:beforeSwap"].forEach(function (name) {
    document.addEventListener(name, function (event) { if (held) event.preventDefault(); });
  });
})();

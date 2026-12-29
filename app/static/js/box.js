// The box's page: dragging a jar's box onto the photograph. No library.
//
// A drag on the picture draws a rectangle; letting go writes it into the
// form as four fractions of the picture (x, y, w, h), for the jar whose
// radio button is on. Nothing is saved until "Save this box" is pressed.
(function () {
  "use strict";
  var frame = document.getElementById("box-frame");
  if (!frame) return;
  var draft = document.getElementById("box-draft");
  var form = document.getElementById("box-roi-form");
  var clear = document.getElementById("box-roi-clear");
  var save = document.getElementById("box-roi-save");
  var start = null;

  function radio() {
    return document.querySelector('input[name="pick"]:checked');
  }
  function picked() {
    return radio() ? radio().value : "";
  }
  // A sample tube is picked from the same list and saved to its own address.
  function isTube() {
    return !!(radio() && radio().dataset.tube);
  }
  function at(event) {
    var r = frame.getBoundingClientRect();
    return {
      x: Math.min(Math.max((event.clientX - r.left) / r.width, 0), 1),
      y: Math.min(Math.max((event.clientY - r.top) / r.height, 0), 1),
    };
  }
  function draw(a, b) {
    var x = Math.min(a.x, b.x), y = Math.min(a.y, b.y);
    var w = Math.abs(a.x - b.x), h = Math.abs(a.y - b.y);
    draft.hidden = false;
    draft.style.left = x * 100 + "%";
    draft.style.top = y * 100 + "%";
    draft.style.width = w * 100 + "%";
    draft.style.height = h * 100 + "%";
    return { x: x, y: y, w: w, h: h };
  }
  function highlight() {
    var jar = picked(), tube = isTube();
    form.action = tube ? "/box/tube" : "/box/roi";
    clear.action = tube ? "/box/tube/clear" : "/box/roi/clear";
    form.elements.jar_id.value = tube ? "" : jar;
    clear.elements.jar_id.value = tube ? "" : jar;
    form.elements.tube_id.value = tube ? jar : "";
    clear.elements.tube_id.value = tube ? jar : "";
    form.elements.jar_id.disabled = clear.elements.jar_id.disabled = tube;
    form.elements.tube_id.disabled = clear.elements.tube_id.disabled = !tube;
    frame.querySelectorAll(".box-roi[data-jar]").forEach(function (el) {
      el.dataset.picked = el.dataset.jar === jar && !!el.dataset.tube === tube ? "1" : "0";
    });
  }

  frame.addEventListener("pointerdown", function (event) {
    if (!picked()) return;
    start = at(event);
    frame.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  frame.addEventListener("pointermove", function (event) {
    if (start) draw(start, at(event));
  });
  frame.addEventListener("pointerup", function (event) {
    if (!start) return;
    var box = draw(start, at(event));
    start = null;
    var fits = isTube() ? box.w >= 0.01 && box.h >= 0.1 : box.w >= 0.02 && box.h >= 0.05;
    save.disabled = !fits;
    if (!fits) { draft.hidden = true; return; }
    ["x", "y", "w", "h"].forEach(function (k) { form.elements[k].value = box[k].toFixed(4); });
  });
  document.querySelectorAll('input[name="pick"]').forEach(function (radio) {
    radio.addEventListener("change", function () { draft.hidden = true; save.disabled = true; highlight(); });
  });
  highlight();
})();

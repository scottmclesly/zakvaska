// The aiming page: ask what the newest photograph shows once a second, and
// swap the picture in when there is a newer one. The page decides nothing.
(function () {
  "use strict";
  var root = document.getElementById("aim");
  if (!root) return;
  var photo = document.getElementById("aim-photo"), shown = 0, wasOn = root.dataset.on === "1";
  function text(id, value) { document.getElementById(id).textContent = value; }
  function clock(s) { return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2); }
  function draw(state) {
    if (state.seq && state.seq !== shown) {
      shown = state.seq;
      photo.src = "/box/aim/photo.jpg?s=" + state.seq;
      document.getElementById("aim-frame").hidden = false;
      document.getElementById("aim-none").hidden = true;
    }
    text("aim-sharp", state.sharp === null ? "\u2014" : state.sharp);
    text("aim-best", state.best ? state.best : "\u2014");
    var age = state.age_s === null ? "" : "photograph " + state.age_s + " s old";
    text("aim-status", state.on ? "Aiming, " + clock(state.left_s) + " left. " + age
      : (age ? "Not aiming: " + age + "." : "Not aiming."));
    document.getElementById("aim-stop").hidden = !state.on;
    var trouble = document.getElementById("aim-trouble");
    trouble.hidden = !state.trouble;
    trouble.textContent = state.trouble || "";
    var list = document.getElementById("aim-tubes");
    list.textContent = "";
    state.tubes.forEach(function (tube) {
      var li = document.createElement("li"), name = document.createElement("strong");
      name.textContent = tube.name;
      li.appendChild(name);
      li.appendChild(document.createTextNode(": " + tube.words));
      list.appendChild(li);
    });
    if (wasOn && !state.on) window.location.reload();  // it ran out: the buttons change
    wasOn = state.on;
  }
  function ask() {
    fetch("/box/aim/state", { cache: "no-store" })
      .then(function (r) { return r.json(); }).then(draw).catch(function () {});
  }
  ask();
  window.setInterval(ask, 1000);
})();

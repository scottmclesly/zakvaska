// Connecting the counter node from the browser, when Zakvaska itself cannot
// see the USB cable (it runs in a container, or on another machine).
//
// Chrome and Edge can open a serial port (Web Serial). This speaks the same
// three commands the app speaks over USB (docs/node-protocol.md, section 1):
// hello, scan, provision. One JSON object per line each way; a reply is the
// line whose "re" names the command.
//
// What the server does: makes the token (POST /settings/node/web/begin) and
// is told how it went (POST /settings/node/web/done), so the node is written
// down. What it never sees: the Wi-Fi password, which goes from this page to
// the board and nowhere else.
//
// No firmware is written from here. A board that does not answer needs
// Zakvaska itself on the other end of the cable.
//
// The block this drives is in templates/partials/node_form.html and is only
// there when the server found no board. It is redrawn now and then, so
// nothing here holds on to an element: every click is caught at the document.
(function () {
  "use strict";
  if (!("serial" in navigator)) return;

  var ESPRESSIF = 0x303a;
  var port = null;
  var reader = null;
  var pending = "";
  var hello = null;
  var busy = false;

  function block() { return document.getElementById("node-web"); }
  function part(name) {
    var root = block();
    return root ? root.querySelector('[data-node-web="' + name + '"]') : null;
  }
  function say(words) {
    var line = part("status");
    if (line) line.textContent = words;
  }

  // The block is hidden until a browser that can use it says so. It can
  // arrive later than this script (the card is fetched after the page).
  function reveal() {
    var root = block();
    if (root && root.hidden) root.hidden = false;
  }
  reveal();
  document.addEventListener("htmx:afterSwap", reveal);
  document.addEventListener("htmx:oobAfterSwap", reveal);

  // --- the port --------------------------------------------------------------

  async function open() {
    port = await navigator.serial.requestPort({ filters: [{ usbVendorId: ESPRESSIF }] });
    await port.open({ baudRate: 115200 });
    // Raised, these restart the chip.
    try {
      await port.setSignals({ dataTerminalReady: false, requestToSend: false });
    } catch (e) { /* not every port has them */ }
    reader = port.readable.getReader();
    pending = "";
  }

  async function close() {
    try { if (reader) { await reader.cancel(); reader.releaseLock(); } } catch (e) { /* gone */ }
    try { if (port) await port.close(); } catch (e) { /* gone */ }
    port = reader = null;
  }

  async function write(line) {
    var writer = port.writable.getWriter();
    try {
      await writer.write(new TextEncoder().encode(line + "\n"));
    } finally {
      writer.releaseLock();
    }
  }

  // Send a command and wait for the line that answers it. Everything else
  // the board prints meanwhile is an event, and is stepped over.
  async function ask(command, seconds) {
    await write(JSON.stringify(command));
    var decoder = new TextDecoder();
    var until = Date.now() + seconds * 1000;
    for (;;) {
      var at;
      while ((at = pending.indexOf("\n")) >= 0) {
        var line = pending.slice(0, at).trim();
        pending = pending.slice(at + 1);
        if (line.charAt(0) !== "{") continue;
        try {
          var reply = JSON.parse(line);
          if (reply && reply.re === command.cmd) return reply;
        } catch (e) { /* half a line, or chatter */ }
      }
      var left = until - Date.now();
      if (left <= 0) return null;
      var timer;
      var late = new Promise(function (resolve) {
        timer = setTimeout(function () { resolve(null); }, left);
      });
      var got = await Promise.race([reader.read(), late]);
      clearTimeout(timer);
      if (got === null) {
        // Timed out with a read still waiting: start a clean one next time.
        await reader.cancel();
        reader.releaseLock();
        reader = port.readable.getReader();
        return null;
      }
      if (got.done) return null;
      pending += decoder.decode(got.value, { stream: true });
      if (pending.length > 65536) pending = "";
    }
  }

  async function post(url, body) {
    var response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    var answer = {};
    try { answer = await response.json(); } catch (e) { /* no body */ }
    if (!response.ok) throw new Error(answer.detail || "Zakvaska said no.");
    return answer;
  }

  // --- the steps ---------------------------------------------------------------

  async function start() {
    await close();
    hello = null;
    try {
      await open();
    } catch (e) {
      say(e && e.name === "NotFoundError" ? "" : "The board's USB port could not be opened. Something else may be using it.");
      port = reader = null;
      return;
    }
    say("Asking the board who it is…");
    hello = (await ask({ cmd: "hello" }, 1.5)) || (await ask({ cmd: "hello" }, 1.5));
    if (!hello || hello.ok !== true) {
      say("No answer from the board. A new board has to be plugged into the computer Zakvaska runs on.");
      return close();
    }
    if (hello.node !== "counter-node") {
      say("The board plugged in says it is " + hello.node + ", not a counter node.");
      return close();
    }
    say("The board is looking for Wi-Fi networks…");
    var scan = await ask({ cmd: "scan" }, 12);
    if (!scan || scan.ok !== true || !scan.networks || !scan.networks.length) {
      say("The board cannot see any Wi-Fi network from where it is.");
      return close();
    }
    var form = part("form");
    var select = form.querySelector("select[name=ssid]");
    select.textContent = "";
    scan.networks.forEach(function (network) {
      if (typeof network.ssid !== "string" || !network.ssid) return;
      var option = document.createElement("option");
      option.value = network.ssid;
      option.textContent = network.ssid + (network.secure === false ? " (open)" : "");
      select.appendChild(option);
    });
    form.hidden = false;
    say("Choose the network and give its password.");
  }

  async function join(form) {
    if (!port || !hello) return say("Press Connect from this browser first.");
    var ssid = form.querySelector("[name=ssid]").value;
    var box = form.querySelector("[name=psk]");
    var psk = box.value;
    if (psk && (psk.length < 8 || psk.length > 63)) {
      return say("A Wi-Fi password is 8 to 63 characters.");
    }
    var begun;
    try {
      begun = await post("/settings/node/web/begin", {
        node: hello.node, mac: hello.mac, fw: hello.fw, chip: hello.chip,
        server_url: form.querySelector("[name=server_url]").value,
      });
    } catch (e) {
      return say(e.message);
    }
    say("Joining " + ssid + "…");
    var reply = await ask({
      cmd: "provision", ssid: ssid, psk: psk,
      server_url: begun.server_url, server_id: begun.server_id, token: begun.token,
    }, 30);
    box.value = "";
    var ok = !!reply && reply.ok === true;
    try {
      await post("/settings/node/web/done", { mac: hello.mac, ok: ok, ip: reply && reply.ip });
    } catch (e) { /* the node's first post pairs it as well */ }
    if (ok) {
      form.hidden = true;
      say("The board is on " + ssid + (reply.ip ? " at " + reply.ip : "") + ". It should say so above in a moment.");
      return close();
    }
    var why = reply ? reply.error : null;
    if (why === "auth") say("That password was not right for " + ssid + ". Type it again.");
    else if (why === "not_found") say("The board cannot find " + ssid + ". Choose another network, or move it closer.");
    else if (why === "timeout") say(ssid + " did not let the board on in time. Move it closer to the router and try again.");
    else if (!reply) say("No answer from the board. Nothing was changed on it.");
    else say("The board would not take those details. Nothing was changed on it.");
  }

  async function once(work) {
    if (busy) return;
    busy = true;
    try {
      await work();
    } catch (e) {
      say("Something went wrong talking to the board. Try again.");
      await close();
    } finally {
      busy = false;
    }
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest('[data-node-web="start"]');
    if (button) once(start);
  });
  document.addEventListener("submit", function (event) {
    var form = event.target.closest('[data-node-web="form"]');
    if (!form) return;
    event.preventDefault();
    once(function () { return join(form); });
  });
})();

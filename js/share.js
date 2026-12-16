/* Share buttons for pages that are not app.js: the homepage's follow strip and
   every generated page's footer. Any element with data-share is one:
     data-url    what to share; defaults to this page's canonical address
     data-title  defaults to the page title
     data-label  the button's own text, restored after "LINK COPIED"
   Phones get the native share sheet. Elsewhere the link is copied, because a
   desktop browser has nothing better to offer. The Facebook link beside each
   button is plain HTML and needs none of this. */
(function () {
  "use strict";

  /* Event pages: Save and Add to calendar. Saves are the homepage's own
     (rjdd:faves / rjdd:favedays, see toggleFav() in app.js). */
  function read(key, empty) {
    try { return JSON.parse(localStorage.getItem(key)) || empty; } catch (_) { return empty; }
  }
  function paint(btn) {
    var on = read("rjdd:faves", []).indexOf(btn.getAttribute("data-save")) !== -1;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
    btn.textContent = on ? "♥ Saved" : "♡ Save";
  }
  document.querySelectorAll(".ev-actions").forEach(function (row) {
    var save = row.querySelector("[data-save]");
    if (save) paint(save);
    row.hidden = false;
  });
  document.addEventListener("click", function (e) {
    var t = e.target.closest ? e.target.closest("[data-save],[data-ics]") : null;
    if (!t) return;
    if (t.hasAttribute("data-ics")) {
      var blob = new Blob([t.getAttribute("data-ics").replace(/\r?\n/g, "\r\n")], { type: "text/calendar" });
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = t.getAttribute("data-file");
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
      return;
    }
    var id = t.getAttribute("data-save");
    var faves = read("rjdd:faves", []), days = read("rjdd:favedays", {});
    var i = faves.indexOf(id);
    if (i === -1) { faves.push(id); days[id] = t.getAttribute("data-day"); }
    else { faves.splice(i, 1); delete days[id]; }
    try {
      localStorage.setItem("rjdd:faves", JSON.stringify(faves));
      localStorage.setItem("rjdd:favedays", JSON.stringify(days));
    } catch (_) { return; }
    paint(t);
  });

  function pageUrl() {
    var c = document.querySelector('link[rel="canonical"]');
    return (c && c.href) || location.href.split("#")[0];
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest("[data-share]") : null;
    if (!btn) return;
    e.preventDefault();
    var url = btn.getAttribute("data-url") || pageUrl();
    var title = btn.getAttribute("data-title") || document.title;
    var label = btn.getAttribute("data-label") || btn.textContent;

    function copied() {
      btn.textContent = "LINK COPIED ✓";
      setTimeout(function () { btn.textContent = label; }, 2000);
    }

    if (navigator.share) {
      navigator.share({ title: title, url: url }).catch(function (err) {
        // Closing the sheet is a choice, not a failure.
        if (!err || err.name !== "AbortError") copy();
      });
      return;
    }
    copy();

    function copy() {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(copied, fallback);
      } else {
        fallback();
      }
    }
    function fallback() { window.prompt("Copy this link", url); }
  });
})();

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

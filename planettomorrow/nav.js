// Planet Tomorrow side nav: fills the Patch Notes and Developer Blog groups with their entries.
// Each page carries the nav's static markup (headers + "All ..." links), so it works without this
// script. The entries are read from the two index pages themselves, so nothing here needs editing
// when a build or a post is added: patch notes from article.notes on /planettomorrow/patchnotes/,
// posts from .post-list on /planettomorrow/blog/.
(function () {
  var nav = document.querySelector(".pt-nav");
  if (!nav) return;

  var SOURCES = {
    patchnotes: {
      url: "/planettomorrow/patchnotes/",
      pick: function (doc) {
        return Array.prototype.map.call(doc.querySelectorAll("article.notes[id]"), function (a) {
          var build = a.querySelector(".build");
          var h = a.querySelector("h2");
          return {
            href: "/planettomorrow/patchnotes/#" + a.id,
            kicker: build ? build.textContent.split("·")[0].trim() : a.id,
            title: h ? titleCase(h.textContent) : ""
          };
        });
      }
    },
    blog: {
      url: "/planettomorrow/blog/",
      pick: function (doc) {
        return Array.prototype.map.call(doc.querySelectorAll(".post-list a"), function (a) {
          var d = a.querySelector(".post-date");
          var n = a.querySelector(".post-name");
          return {
            href: a.getAttribute("href"),
            kicker: d ? d.textContent.trim() : "",
            title: n ? n.textContent.trim() : a.textContent.trim()
          };
        });
      }
    }
  };

  // "THE CREW FINDS ITS VOICE" -> "The Crew Finds Its Voice"
  function titleCase(s) {
    return s.trim().toLowerCase().replace(/(^|[\s(\-])([a-z])/g, function (m, p, c) {
      return p + c.toUpperCase();
    });
  }

  function samePath(a, b) {
    return a.replace(/index\.html$/, "").replace(/\/?$/, "/") === b.replace(/index\.html$/, "").replace(/\/?$/, "/");
  }

  function markCurrent() {
    var links = nav.querySelectorAll("ul a");
    var best = null;
    Array.prototype.forEach.call(links, function (a) {
      a.removeAttribute("aria-current");
      var u = new URL(a.getAttribute("href"), location.href);
      if (u.hash ? (samePath(u.pathname, location.pathname) && u.hash === location.hash) : samePath(u.pathname, location.pathname)) {
        if (!best || u.hash) best = a;
      }
    });
    if (best) best.setAttribute("aria-current", "page");
  }

  function fill(group, items) {
    var ul = group.querySelector("ul");
    if (!ul || !items.length) return;
    items.forEach(function (it) {
      var li = document.createElement("li");
      var a = document.createElement("a");
      a.href = it.href;
      if (it.kicker) {
        var k = document.createElement("small");
        k.textContent = it.kicker;
        a.appendChild(k);
      }
      a.appendChild(document.createTextNode(it.title));
      li.appendChild(a);
      ul.appendChild(li);
    });
    markCurrent();
  }

  var current = nav.getAttribute("data-current");
  Array.prototype.forEach.call(nav.querySelectorAll(".pt-nav-group"), function (group) {
    var key = group.getAttribute("data-group");
    var src = SOURCES[key];
    if (key === current) {
      // Side column on wide screens: open the page's own group. On phones the nav sits above the
      // page, so every group starts closed to keep the content near the top.
      group.open = window.matchMedia("(min-width: 861px)").matches;
      group.classList.add("is-current");
    }
    if (!src) return;
    if (samePath(location.pathname, src.url)) {
      fill(group, src.pick(document));
      return;
    }
    fetch(src.url)
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { fill(group, src.pick(new DOMParser().parseFromString(html, "text/html"))); })
      .catch(function () { /* the static "All ..." link stays */ });
  });
  if (current === "home") {
    var head = nav.querySelector(".pt-nav-head");
    if (head) head.setAttribute("aria-current", "page");
  }
  markCurrent();
  window.addEventListener("hashchange", markCurrent);
})();

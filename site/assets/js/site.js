(function () {
  "use strict";
  var root = document.documentElement;
  var reduce = matchMedia("(prefers-reduced-motion: reduce)");
  var coarse = matchMedia("(pointer: coarse)");

  /* ---------- theme: one button, system until the first click ---------- */
  function resolvedDark(pref) {
    return pref === "dark" || (pref === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  }
  function applyTheme(pref) {
    var dark = resolvedDark(pref);
    root.setAttribute("data-theme", dark ? "dark" : "light");
    root.setAttribute("data-theme-pref", pref);
    try { localStorage.setItem("flywheel-theme", pref); } catch (e) {}
    var t = document.querySelector("[data-theme-toggle]");
    if (t) t.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
    swapImages();
    document.dispatchEvent(new CustomEvent("flywheel:theme"));
  }
  function swapImages() {
    var dark = root.getAttribute("data-theme") === "dark";
    var imgs = document.querySelectorAll("img[data-src-dark]");
    for (var i = 0; i < imgs.length; i++) {
      var img = imgs[i];
      if (!img.getAttribute("data-src-light")) img.setAttribute("data-src-light", img.getAttribute("src"));
      var next = dark ? img.getAttribute("data-src-dark") : img.getAttribute("data-src-light");
      if (next && img.getAttribute("src") !== next) img.setAttribute("src", next);
    }
  }
  var stored = "system";
  try { stored = localStorage.getItem("flywheel-theme") || "system"; } catch (e) {}
  applyTheme(stored);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
    if (root.getAttribute("data-theme-pref") === "system") applyTheme("system");
  });
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-theme-toggle]");
    if (!b) return;
    var pref = root.getAttribute("data-theme-pref");
    if (pref === "light" || pref === "dark") applyTheme(pref === "dark" ? "light" : "dark");
    else applyTheme(resolvedDark("system") ? "light" : "dark");
  });

  /* ---------- hero clip: one recording per theme, and only the one in use is fetched ---------- */
  var heroVideos = [].slice.call(document.querySelectorAll("[data-hero-video]"));
  function heroClips() {
    var dark = root.getAttribute("data-theme") === "dark";
    heroVideos.forEach(function (v) {
      var want = v.getAttribute("data-hero-theme") === "dark" ? dark : !dark;
      var url = v.getAttribute("data-src") || "";
      if (want) {
        if (url && v.getAttribute("src") !== url) { v.setAttribute("src", url); v.load(); }
      } else if (v.getAttribute("src")) {
        v.pause();
        v.removeAttribute("src");
        v.load();
      }
    });
  }
  heroClips();
  document.addEventListener("flywheel:theme", heroClips);

  /* ---------- header state ---------- */
  var header = document.querySelector("[data-header]");
  function onScroll() {
    if (header) header.setAttribute("data-scrolled", String(window.scrollY > 20));
  }
  onScroll();
  addEventListener("scroll", onScroll, { passive: true });

  /* ---------- reveals ---------- */
  var revealables = document.querySelectorAll("[data-reveal]");
  if (!reduce.matches) {
    root.setAttribute("data-motion", "on");
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) {
          if (en.isIntersecting) { en.target.classList.add("is-in"); io.unobserve(en.target); }
        });
      }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
      for (var r = 0; r < revealables.length; r++) io.observe(revealables[r]);
    } else {
      for (var r2 = 0; r2 < revealables.length; r2++) revealables[r2].classList.add("is-in");
    }
  }

  /* ---------- copy buttons ---------- */
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-copy]");
    if (!b) return;
    var text = b.getAttribute("data-copy") || "";
    var done = function () {
      b.setAttribute("data-copied", "true");
      var old = b.textContent;
      b.textContent = "Copied";
      setTimeout(function () { b.removeAttribute("data-copied"); b.textContent = old; }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, function () {});
  });

  /* ---------- mobile menu ---------- */
  var menu = document.querySelector(".mobile-menu");
  if (menu) {
    menu.addEventListener("click", function (e) { if (e.target.closest("a")) menu.removeAttribute("open"); });
    document.addEventListener("click", function (e) {
      if (menu.hasAttribute("open") && !menu.contains(e.target)) menu.removeAttribute("open");
    });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") menu.removeAttribute("open"); });
  }

  /* ---------- tilt ---------- */
  if (!reduce.matches && !coarse.matches) {
    var tilts = [].slice.call(document.querySelectorAll("[data-tilt]"));
    var px = 0, py = 0, inside = false, raf = 0;
    var items = tilts.map(function (el) { return { el: el, max: Number(el.getAttribute("data-tilt-max")) || 4, x: 0, y: 0, tx: 0, ty: 0, rect: null }; });
    function frame() {
      raf = 0;
      items.forEach(function (it) {
        if (inside) {
          if (!it.rect) it.rect = it.el.getBoundingClientRect();
          var w = it.rect.width || 1, h = it.rect.height || 1;
          var nx = ((px - it.rect.left) / w - 0.5) * 2, ny = ((py - it.rect.top) / h - 0.5) * 2;
          it.ty = Math.max(-1, Math.min(1, nx)) * it.max;
          it.tx = -Math.max(-1, Math.min(1, ny)) * it.max;
        } else { it.tx = 0; it.ty = 0; }
        it.x += (it.tx - it.x) * 0.12;
        it.y += (it.ty - it.y) * 0.12;
        it.el.style.setProperty("--tilt-x", it.x.toFixed(2) + "deg");
        it.el.style.setProperty("--tilt-y", it.y.toFixed(2) + "deg");
        if (Math.abs(it.tx - it.x) > 0.01 || Math.abs(it.ty - it.y) > 0.01) kick();
      });
    }
    function kick() { if (!raf) raf = requestAnimationFrame(frame); }
    addEventListener("pointermove", function (e) {
      if (e.pointerType === "touch") return;
      px = e.clientX; py = e.clientY; inside = true; kick();
    }, { passive: true });
    addEventListener("pointerleave", function () { inside = false; kick(); });
    addEventListener("scroll", function () { items.forEach(function (it) { it.rect = null; }); kick(); }, { passive: true });
  }

  /* ---------- plate zoom ---------- */
  [].forEach.call(document.querySelectorAll("figure.plate img"), function (img) {
    img.title = "Open full size";
    img.addEventListener("click", function () { window.open(img.currentSrc || img.src, "_blank", "noopener"); });
  });

  /* ---------- flywheel gear train behind the hero ---------- */
  var fw = document.querySelector("[data-fw]");
  if (fw) {
    /* A train of three gears with honest ratios: a 96-tooth ring, a 24-tooth
       pinion meshing it, and a 48-tooth wheel the pinion drives. The pinion
       turns four times for each turn of the ring and the second wheel twice,
       in the opposite direction. Each gear's tooth phase is set to the mesh
       point, so the teeth stay engaged at any angle. */
    var GEARS = [
      { n: 96, rp: 300, cx: 400, cy: 400, phase: 0, ratio: 1 },
      { n: 24, rp: 75, cx: 724.8, cy: 587.5, phase: 7.5, ratio: -4 },
      { n: 48, rp: 150, cx: 810.9, cy: 795.4, phase: 3.75, ratio: 2 }
    ];
    function pt(g, a, r) {
      var t = a * Math.PI / 180;
      return (g.cx + Math.cos(t) * r).toFixed(2) + " " + (g.cy + Math.sin(t) * r).toFixed(2);
    }
    function toothPath(g) {
      var m = 2 * g.rp / g.n, P = 360 / g.n, tip = g.rp + m, root = g.rp - 1.25 * m, d = "";
      for (var i = 0; i < g.n; i++) {
        var a = i * P + g.phase;
        d += (i ? "L" : "M") + pt(g, a - 0.32 * P, root) +
          "L" + pt(g, a - 0.15 * P, tip) +
          "L" + pt(g, a + 0.15 * P, tip) +
          "L" + pt(g, a + 0.32 * P, root);
      }
      return d + "Z";
    }
    [].forEach.call(fw.querySelectorAll("[data-fw-teeth]"), function (el) {
      var g = GEARS[+el.getAttribute("data-fw-teeth")];
      if (g) el.setAttribute("d", toothPath(g));
    });
    var dialEl = fw.querySelector("[data-fw-dial]");
    if (dialEl && !dialEl.childElementCount) {
      var gd = GEARS[0], d = "";
      for (var t = 0; t < 96; t++) {
        var ang = (t * 3.75 - 90) * Math.PI / 180, lg = t % 8 === 0, r1 = 330, r2 = lg ? 348 : 340;
        d += '<line' + (lg ? ' class="lg"' : '') +
          ' x1="' + (gd.cx + Math.cos(ang) * r1).toFixed(2) + '" y1="' + (gd.cy + Math.sin(ang) * r1).toFixed(2) +
          '" x2="' + (gd.cx + Math.cos(ang) * r2).toFixed(2) + '" y2="' + (gd.cy + Math.sin(ang) * r2).toFixed(2) + '"/>';
      }
      dialEl.innerHTML = d;
    }
    var spEl = fw.querySelector("[data-fw-spokes]");
    if (spEl && !spEl.childElementCount) {
      var gs = GEARS[0], ds = "";
      for (var k = 0; k < 6; k++) {
        var sa = (k * 60 - 90) * Math.PI / 180;
        ds += '<line x1="' + (gs.cx + Math.cos(sa) * 74).toFixed(2) + '" y1="' + (gs.cy + Math.sin(sa) * 74).toFixed(2) +
          '" x2="' + (gs.cx + Math.cos(sa) * 268).toFixed(2) + '" y2="' + (gs.cy + Math.sin(sa) * 268).toFixed(2) + '"/>';
      }
      spEl.innerHTML = ds;
    }
    var sp2 = fw.querySelector("[data-fw-spokes2]");
    if (sp2 && !sp2.childElementCount) {
      var g2 = GEARS[2], d2 = "";
      for (var k2 = 0; k2 < 5; k2++) {
        var a2 = (k2 * 72 - 90) * Math.PI / 180;
        d2 += '<line x1="' + (g2.cx + Math.cos(a2) * 26).toFixed(2) + '" y1="' + (g2.cy + Math.sin(a2) * 26).toFixed(2) +
          '" x2="' + (g2.cx + Math.cos(a2) * 80).toFixed(2) + '" y2="' + (g2.cy + Math.sin(a2) * 80).toFixed(2) + '"/>';
      }
      sp2.innerHTML = d2;
    }
    var arcEl = fw.querySelector("[data-fw-arc]");
    var C = 2 * Math.PI * 286;
    if (arcEl) { arcEl.style.strokeDasharray = C.toFixed(1); arcEl.style.strokeDashoffset = C.toFixed(1); }
    var gearEls = [].map.call(fw.querySelectorAll("[data-fw-gear]"), function (el, i) { return { el: el, g: GEARS[i] }; });
    /* The train turns on its own: the ring at one slow rate, the pinion four
       times faster the other way, the second wheel twice the ring's rate. */
    var FW_RATE = 2.2;
    var fwAngle = 22, fwArc = 0, fwArcTarget = 0, fwRaf = 0, fwPrev = 0, fwOn = false;
    function fwPaint() {
      for (var i = 0; i < gearEls.length; i++) {
        var o = gearEls[i];
        o.el.setAttribute("transform", "rotate(" + (fwAngle * o.g.ratio).toFixed(2) + " " + o.g.cx + " " + o.g.cy + ")");
      }
      if (arcEl) {
        arcEl.style.strokeDashoffset = (C * (1 - fwArc)).toFixed(1);
        arcEl.style.opacity = fwArc > 0.01 ? (0.9 * Math.min(1, fwArc * 4)).toFixed(2) : "0";
      }
    }
    function fwFrame(now) {
      fwRaf = 0;
      var dt = fwPrev ? Math.min((now - fwPrev) / 1000, 0.05) : 0.016;
      fwPrev = now;
      fwAngle = (fwAngle + FW_RATE * dt) % 360;
      fwArc += (fwArcTarget - fwArc) * Math.min(1, dt * 2.4);
      fwPaint();
      if (fwOn && !reduce.matches) fwRaf = requestAnimationFrame(fwFrame);
    }
    function fwStart() { if (!fwRaf && fwOn && !reduce.matches) { fwPrev = 0; fwRaf = requestAnimationFrame(fwFrame); } }
    function fwStop() { if (fwRaf) { cancelAnimationFrame(fwRaf); fwRaf = 0; } }
    fwPaint();
    if ("IntersectionObserver" in window) {
      new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) { fwOn = entry.isIntersecting; if (fwOn) fwStart(); else fwStop(); });
      }, { threshold: 0 }).observe(fw);
    } else {
      fwOn = true; fwStart();
    }
    if (reduce.addEventListener) {
      reduce.addEventListener("change", function () { if (reduce.matches) fwStop(); else fwStart(); });
    }
    document.addEventListener("flywheel:run", function (e) {
      var st = e.detail && e.detail.state;
      fwArcTarget = st === "running" ? 0.88 : st === "review" ? 1 : 0;
      if (reduce.matches) { fwArc = fwArcTarget; fwPaint(); }
    });
  }

  /* ---------- stage stepper ---------- */
  var stageData = {
    item:   { k: "Intake", h: "Work arrives from the source you connect.", d: "GitHub, Jira, or a file you upload. Flywheel shows what it will pick up before you turn a source on.", rows: [["source", "github · jira"], ["label", "needs-review"], ["preview", "3 items"], ["state", "enabled"]] },
    brief:  { k: "Brief", h: "One change, named before any code runs.", d: "The brief names the change, its acceptance criteria and the files in scope. You review it, and you can edit it, before the worker starts.", rows: [["scope", "3 files"], ["criteria", "4 checks"], ["reviewed by", "you"], ["state", "approved"]] },
    run:    { k: "Run", h: "A pinned checkout, a container, one candidate patch.", d: "Hermes works inside a pinned checkout in a container and returns one candidate patch. Every tool call is recorded against the run, so you can read how it got there.", rows: [["worker", "hermes · coding"], ["checkout", "pinned commit"], ["tool calls", "streamed"], ["output", "1 patch"]] },
    verify: { k: "Verify", h: "An independent check, outside the container.", d: "The patch is rebuilt outside the agent's container and checked there. A patch that runs out of time or steps still gets checked, and it has to pass the same check as any other patch.", rows: [["runner", "clean checkout"], ["checks", "tests · build"], ["limit hit", "still checked"], ["result", "passed"]] },
    review: { k: "Review", h: "A named reviewer reads the diff and the check.", d: "The reviewer sees the diff and the check output, then approves or asks for changes. A revision keeps the earlier evidence, so you can compare the two attempts.", rows: [["reviewer", "assigned"], ["sees", "diff · checks"], ["decision", "approve"], ["history", "kept per attempt"]] },
    publish:{ k: "Publish", h: "The approved change leaves however you set it.", d: "Today the step opens a draft pull request and the merge stays with the reviewer. Nothing leaves the run without an approval, and you can change what the step does.", rows: [["step", "draft pull request"], ["merge", "reviewer"], ["configurable", "yes"], ["record", "kept"]] }
  };
  var stageWrap = document.querySelector("[data-stages]");
  if (stageWrap) {
    var art = stageWrap.querySelector("[data-stage-art]");
    var kEl = stageWrap.querySelector("[data-stage-k]");
    var hEl = stageWrap.querySelector("[data-stage-h]");
    var dEl = stageWrap.querySelector("[data-stage-d]");
    function setStage(key) {
      var s = stageData[key]; if (!s) return;
      kEl.textContent = s.k; hEl.textContent = s.h; dEl.textContent = s.d;
      art.innerHTML = s.rows.map(function (row) {
        return '<div class="sa-row"><span class="sa-k">' + row[0] + '</span><b>' + row[1] + '</b></div>';
      }).join("");
      [].forEach.call(stageWrap.querySelectorAll(".stage"), function (b) {
        var on = b.getAttribute("data-stage") === key;
        b.classList.toggle("is-active", on);
        b.setAttribute("aria-selected", String(on));
      });
    }
    stageWrap.addEventListener("click", function (e) {
      var b = e.target.closest && e.target.closest("[data-stage]");
      if (b) setStage(b.getAttribute("data-stage"));
    });
    setStage("item");
  }

})();

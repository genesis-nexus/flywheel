# Flywheel landing site

A static landing page for Flywheel. Plain HTML, CSS and vanilla JS: no build step, no
dependencies, no server. Open `index.html` and it runs.

## Preview locally

    cd site
    python3 -m http.server 8000

Then open <http://127.0.0.1:8000/>. Some browsers need a local server for the self-hosted fonts.

## What is here

    site/
      index.html              the page
      assets/css/site.css     tokens, layout, components, both themes, responsive rules
      assets/js/site.js       theme, header, reveals, tilt, copy, stage stepper
      assets/js/demos.js      the hero workbench mock and the run demo
      assets/img/             the README visuals, favicon
      assets/fonts/           Inter and JetBrains Mono (SIL Open Font License, licences included)

## The interactive parts

**Hero flywheel.** A hairline wheel sits behind the hero mock: rim, 72 tick marks, six spokes and
a hub, drawn as inline SVG in `index.html` and rotated by the flywheel block in `site.js`. It
turns slowly at rest, spins up while a run is live in the mock, fills an amber arc along the rim
as the run builds, and eases back down when the run is published. The mock tells it what is
happening through a `flywheel:run` event with a `state` of `running`, `review` or `done`. Under
`prefers-reduced-motion` the wheel is held still and the arc still tracks the run. It is hidden
below 900px, where the mock stacks under the copy.

**Workbench mock.** The window in the hero is a small working model of the task board: lanes
filter the list, a card opens its run record, and **Start run** fills that record in as the run
works: attempt, brief, the tool calls it made, the candidate patch, the verifier result, then the
amber **Approve**. Approving moves the card to published. Everything is rendered from the `items`
array at the top of the workbench block in `demos.js`, so editing a work item is editing one
object.

**Run demo.** The section called "Watch it work" plays one run against a stage track: brief, run,
verify, review, publish, each stamp carrying a time and a state. Cards in the console fill as the
track advances, and the cursor approves and publishes. Two scripts ship, `delivery` and
`selfbuild`, in the `scripts` object in `demos.js`; the second is reached through the link in the
caption, not a tab. Clicking a stamp highlights the card it produced. It plays once when it
scrolls into view, has a **Play run** control, and renders its finished state directly under
reduced motion.

## Where the content comes from

The README on the `public-readiness` branch (PR #146) and the docs it links to. Nothing on the
page claims a benchmark, a user number or a testimonial, because there are none to cite yet.

Vocabulary follows the newer naming: the first stage is a **work item**, the last is **publish**.
The page does not pin intake to GitHub issues or publish to draft pull requests in its own copy.
Real interface labels are used as they are in the product, which is why "Open draft pull request"
appears as a button in the demo, and the one prose mention says the publish step "today opens a
draft pull request", which is what the README says.

## Swapping the run diagram

The page ships `12b` (the strip that ends at the stamp). If the other variant wins, the files are
already in `assets/img/`:

    cd assets/img
    cp run-fold-light.png run-light.png
    cp run-fold-dark.png run-dark.png

## About the images

- `hero-light.png` / `hero-dark.png`: the README hero, kept in `assets/img/` but not used on the
  page. The hero is built from type and the workbench mock; drop the plate back
  in if you want it there.
- `run-light.png` / `run-dark.png`: the README run diagram, unchanged.
- `self-build-light-diagram.png` / `self-build-dark-diagram.png`: the self-build loop, drawn for
  this page. Five nodes in the ring (work item, run, verify, publish, review and merge), GitHub and
  Jira as the intake examples, and the last arrow closing back to the first. The source is
  `assets/diagram/self-build.html`; open it over a local server and screenshot at 1600x1060 to
  regenerate either theme.

## Light and dark

One button in the header flips between light and dark. Until it is clicked the page follows the
system setting, and the button shows the theme you would switch to. The choice is stored in
`localStorage` under `flywheel-theme`, and a small inline script applies it before first paint so
there is no flash.
Images swap by theme through `data-src-dark`; `site.js` also records `data-src-light` on first
run, so switching back and forth keeps the right file. With JavaScript off the light image and
the whole page still read correctly.

## Motion

Reveals are gated on `data-motion="on"`, which is only set when JavaScript is on and
`prefers-reduced-motion` is not. Without JavaScript, or with reduced motion, every section is
simply visible, the demo shows its finished state and transitions are
zeroed by a media query. The tilt effect on the hero mock is also skipped on coarse pointers.

## Links and the repo

All repository links point at `https://github.com/genesis-nexus/flywheel` on `main`. If the docs
move, the `href`s in `index.html` are the only place to change them. There is no licence claim on
the page: the repository has no LICENSE file yet.

## Deploying

Not deployed, and not wired to anything. The folder works as-is on GitHub Pages, Netlify,
Cloudflare Pages or any static host, and it is laid out to sit in a `site/` folder in the
repository. Hosting and the domain are his call.

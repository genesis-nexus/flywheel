# Flywheel landing page

The static site that introduces Flywheel. No build step and no dependencies: open `index.html` in a browser, or serve the folder:

```sh
python3 -m http.server 8080 --directory site
```

## What is here

- `index.html` - the page itself, light and dark theme with the toggle in the header.
- `assets/css/site.css` - all styling, including the light and dark tokens.
- `assets/js/site.js`, `assets/js/demos.js` - theme toggle, section reveals and the recorded run playback.
- `assets/img/` - the screens captured from Flywheel's offline preview, plus the hero posters and diagrams.
- `assets/video/` - the two hero clips, light and dark.
- `assets/fonts/` - Inter and JetBrains Mono, self-hosted so the page needs no third-party font request.

The screens and clips are real captures from the offline preview, not reconstructions.

## Links into the repository

The page links to `README.md`, `CONTRIBUTING.md`, `SECURITY.md` and two documents under `docs/`. Those links point at the `release/2` branch, which is the line this page describes; they move to `main` if and when `main` becomes the branch we publish from.

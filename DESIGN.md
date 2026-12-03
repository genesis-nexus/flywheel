# Flywheel interface

The library is the landing view in both consoles. A template picker and the selected workflow share one workbench. Users can compare templates while keeping the steps, cost ceiling and launch button in the same place. A compact picker frees space for the workflow on a phone.

## Visual system

| Element | Implementation |
| --- | --- |
| Shell | Charcoal canvas `#0c0e12`, raised work surface `#141820`, fine rules and persistent top navigation |
| Typography | Local Inter variable across the consoles and Work intake. Page titles are 32 px on desktop and 26 px on phones. The selected workflow gets the largest heading at 36 or 30 px. Section and dialog titles are 20 px, body text 15 px, controls and table entries 14 px, and supporting labels 13 px. Shared rem values follow the browser’s text size. |
| Action | Pale blue primary button for launch or approval, outlined secondary actions, visible focus ring |
| Status | Text plus a dot for run state. Amber indicates review or a blocked budget, green completion, red failure or rejection |
| Figures | Hairline branches for delivery, stacked frames for research, exploded layers for browser work and a relay for assisted review. Step names underneath describe the executable sequence |
| Progress | Running work uses a moving relay. Review uses a loupe. Completion uses stacked frames. Each state has an independent text label |
| Responsive behavior | Desktop uses adjacent picker and inspector. Phones collapse the picker, stack workflow steps and group the run owner, attempt and date beneath its name |

## Interaction

Selecting a template changes its preview without navigating away. Up/down arrows move through desktop template choices. Forms collect launch parameters and review notes. The assigned reviewer can inspect artifacts before deciding. Missing adapters or insufficient step ceilings disable launch and explain which configuration needs attention.

The designer places execution order and the step inspector side by side. The same sequence can be edited by drag, button or keyboard, and the rework target follows its agent. On phones the inspector sits beneath the sequence. The Outcomes view opens on PRs and provides stable repository and PR addresses. Its repository rail becomes a labeled selector on phones.

Control feedback lasts roughly 100–180 ms. Selection and dialog transitions use a short displacement. Hairline figures respond to pointer input and active run indicators can play autonomously. Reduced motion disables playback, pointer-driven figures and transitional movement. Each retired figure is destroyed when its containing screen is replaced.

## Local assets and sources

The Rust server serves the vendored files from `ui/assets` on an explicit allowlist. The UI has no Node build dependency. `figures.js` contains ESM exports tree-shaken from `@lucasmarkes/hairline@0.5.1` using esbuild. The Inter variable font is the Latin subset from `@fontsource-variable/inter@5.3.0`. License texts accompany the assets.

To regenerate the Hairline subset, create an ESM entry that re-exports `branches, stack, exploded, relay, hub, loupe, plot` from the pinned package. Bundle it using `esbuild entry.js --bundle --minify --format=esm --legal-comments=none --outfile=ui/assets/figures.js` and retain its MIT license.

The dark navigation and fine rules draw from LoopForge’s public site. Apple’s motion guidance informed optional and interruptible feedback. UI UX Pro Max informed focus, touch targets and semantic status. [LoopForge](https://loopforge.cn/) · [Hairline](https://github.com/lucasmarkes/hairline) · [Apple Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/motion) · [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)

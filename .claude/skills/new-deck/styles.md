# Card styles

## Questions (one AskUserQuestion round)

1. **Style**: the overall feel. Options from the recipes below, recommended first for the subject (hand-drawn for
   numbers and diagrams, paper for language and history, minimal for dense text, terminal for code).
2. **Mood**: playful and bright, calm and muted, warm and cozy, high contrast.
3. **Emphasis**: what the eye should land on in the answer: highlighted key term or number, bold only, a coloured
   label per part, or nothing.
4. **Front**: centred and big, or left-aligned like a note.

Night mode is always included: every recipe sets colours as CSS variables on `.card` and overrides them in
`.nightMode.card, .nightMode .card`.

## Recipes

| Style | Font | Shapes | Starting point |
|---|---|---|---|
| Hand-drawn (Excalidraw) | Virgil, bundled: `font_files: ["<repo>/examples/fonts/Virgil.woff2"]`, CSS `url('_Virgil.woff2')` | wobbly borders (`border-radius: 255px 15px 225px 15px / 15px 225px 15px 255px`), slight rotation, offset solid shadow, dotted paper | `examples/note_types/sd-estimation.json` |
| Paper / notebook | serif (Georgia, `ui-serif`) | cream background, thin rules, small caps labels | `examples/note_types/english-vocab.json` |
| Postcard / travel | `Avenir Next`, system sans | airmail stripe border, tilted stamp, sea blue and sun yellow | `examples/note_types/spanish-postcard.json` |
| Calligraphy page | old-style serif, large script font for the letters | cream page, two writing guide lines behind the script, deep red accent | `examples/note_types/georgian.json` |
| Product console (e.g. AWS) | system sans | dark top bar with breadcrumb, white rounded panels on light grey, one brand accent | `examples/note_types/aws-console.json` |
| Minimal | system sans (`-apple-system, system-ui`) | no boxes, lots of white space, one accent colour | write from scratch |
| Terminal | `ui-monospace, Menlo` | dark background, green or amber text, `>` prompt before the front | `examples/note_types/yanki-terminal.css` (calm dark IDE, muted amber and blue, keeps Shiki code colours) |
| Index card | system sans | white card with a red top rule and blue lines, on a grey background | write from scratch |

Fonts other than system fonts must be bundled through `font_files` (the phone has no web access during review).
Only use fonts whose licence allows redistribution (OFL, Apache); keep the licence next to the file.

Mood sets the palette: playful → saturated pastels (Excalidraw's `#d0ebff`, `#ffec99`, `#ffc9c9`); calm → greys and
one muted accent; warm → cream, brown, terracotta; high contrast → near-black on white, one strong accent.

# Hand-drawn SVG recipe

The card's own CSS can't reach inside an `<img>`, but it does reach inline SVG, so `currentColor` follows the card's
text colour in light and night mode, and the deck's font (Virgil, if the note type bundles it) applies to labels.

## Rules

- Wrap: `<div class="diagram" style="margin-top:12px;text-align:center">` + `<svg>` + `</div>`.
- `<svg viewBox="0 0 340 H" width="100%" style="max-width:340px" role="img" aria-label="<one sentence>">`.
  340 wide fits a phone; keep H under 260. Text at `font-size="14"` or more.
- Ink: `stroke="currentColor"` and text `fill="currentColor"`, so night mode works. Fills: Excalidraw pastels with
  `fill-opacity="0.5"` (blue `#a5d8ff`, yellow `#ffec99`, red `#ffc9c9`, green `#b2f2bb`, violet `#d0bfff`); one
  colour per role (client, service, store), not per box. On a dark-only theme (e.g. the `Ex-Yanki - Basic` blueprint)
  pastel fills turn muddy: give boxes the pastel as `stroke` with `fill-opacity="0.15"` instead.
- Font: `font-family="Virgil, 'Chalkboard SE', 'Comic Sans MS', cursive"` on the `<svg>`. Virgil only loads when the
  note type's CSS has its `@font-face`; the others are the phone's fallbacks.
- Hand-drawn look: a displacement filter on the shapes group only (text stays crisp), and `stroke-linecap="round"`.
- Ids (`filter`, `marker`) must be unique on the page: suffix them with the note id (`rough-1712345`).
- At most about 8 boxes, labels of 1–3 words. The diagram repeats the answer's structure; the text still carries the
  answer, so the card works without the picture.
- Plain SVG only: shapes, `<path>`, `<text>`, `<marker>`, `<filter>`. Leave out `<script>`, `<foreignObject>`,
  `<style>`, external `href`s and embedded images.
- Under 4 KB per diagram: round coordinates to whole numbers.
- More than a couple of diagrams: generate them with a small Python script in the scratchpad (box/arrow/text helpers),
  so fixes after the preview are one-line edits and every diagram shares the same defs.

## Example: request through a load balancer

```html
<div class="diagram" style="margin-top:12px;text-align:center"><svg viewBox="0 0 340 120" width="100%" style="max-width:340px" role="img" aria-label="Client sends requests to a load balancer that spreads them over two servers" font-family="Virgil, 'Chalkboard SE', 'Comic Sans MS', cursive" font-size="14">
<defs>
<filter id="rough-1712345"><feTurbulence type="fractalNoise" baseFrequency="0.04" numOctaves="2" seed="3"/><feDisplacementMap in="SourceGraphic" scale="3"/></filter>
<marker id="arrow-1712345" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1 L9 5 L1 9" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></marker>
</defs>
<g filter="url(#rough-1712345)" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
<rect x="8" y="42" width="70" height="36" rx="6" fill="#a5d8ff" fill-opacity="0.5"/>
<rect x="128" y="42" width="80" height="36" rx="6" fill="#ffec99" fill-opacity="0.5"/>
<rect x="258" y="8" width="74" height="36" rx="6" fill="#b2f2bb" fill-opacity="0.5"/>
<rect x="258" y="76" width="74" height="36" rx="6" fill="#b2f2bb" fill-opacity="0.5"/>
<path d="M80 60 L124 60" fill="none" marker-end="url(#arrow-1712345)"/>
<path d="M210 54 Q232 30 254 27" fill="none" marker-end="url(#arrow-1712345)"/>
<path d="M210 66 Q232 90 254 93" fill="none" marker-end="url(#arrow-1712345)"/>
</g>
<g fill="currentColor" text-anchor="middle">
<text x="43" y="65">client</text><text x="168" y="65">LB</text><text x="295" y="31">server A</text><text x="295" y="99">server B</text>
</g>
</svg></div>
```

Sequences (time flows down): one vertical dashed lifeline per actor (`stroke-dasharray="4 4"`), horizontal arrows
between them, a label above each arrow. States: rounded boxes, curved arrows with the event as the label. Trees:
circles (`r="16"`) in rows 50 apart, straight edges.

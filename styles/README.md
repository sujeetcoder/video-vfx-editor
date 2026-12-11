# Styles

Learned profiles land here as `styles/<name>/style.json` +
`style.md` + `refs.md` + `frames/`.

```bash
python scripts/style.py learn ref1.mp4 ref2.mp4 ref3.mp4 --name kiki
```

Profiles are data: commit them if the user wants to share the look, but never
commit the reference media itself.

## Caption presets

`styles/captions/*.json` holds one file per animated caption look. All files use
the same keys, so a new look is a copy with new values:

| key | meaning |
|---|---|
| `font`, `size_pct`, `bold` | typeface and size as a share of the frame height |
| `primary`, `highlight`, `inactive_alpha` | spoken word colour, current word colour, dimming of the rest |
| `outline`, `shadow` | text edge and drop shadow |
| `backing.colour`, `backing.padding` | dark bar colour and padding (padding 0 = no bar) |
| `pop_ms`, `pop_scale` | pop-in length and starting scale (150 ms, 88 %) |
| `max_chars`, `max_words` | words per line and line length |
| `margin_bottom_pct` | distance of the caption line from the bottom edge |

Bundled presets: `shorts-pop` (default), `minimal`, `bold-yellow`. Pick one with
`python scripts/caption.py clip.mp4 --style bold-yellow --burn --json`.

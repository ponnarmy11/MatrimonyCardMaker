# Matrimony Card Maker – Progress Handoff

Project folder: `D:\MatrimonyCardMaker`
Python: 3.12.6 in `.venv` (Pillow 13.0.0, google-genai 3.9.0)
Run the app: `python MatrimonyCardMaker_Enhanced.py` (no dot at the end)

---

## 1. What works now

- The app starts, the form works, the live preview shows the card, and Save PNG writes a 1240 × 1754 file.
- Tamil text is correct. Pillow on this PC has no HarfBuzz (`raqm = False`), so all Tamil is drawn
  through Windows GDI (`tamil_text.py`) with `vijaya.ttf` / `vijayab.ttf`, then pasted into the card.
- Gemini extraction is unchanged: `google-genai`, model `gemini-3.5-flash-lite`, JSON schema
  (`name`, `dob_and_time`, `star`, `address`, portrait box), then the portrait is cropped from the poster.
- The card layout adapts to the text: wrapping, line spacing, smaller font (never below 80%),
  dropping optional rows, trimming the address, and moving the footer rule down when the text is long.
- Checked with the project `.venv`: render, app window, preview image, PNG export, `py_compile`.

## 2. Files

| File | Role |
| --- | --- |
| `MatrimonyCardMaker_Enhanced.py` | The app: UI, fields, Gemini call, preview, save. Only the drawing call changed. |
| `card_renderer.py` | All card drawing (paper, frame, corners, lotus, header, arch, info rows, footer). |
| `tamil_text.py` | GDI text rendering (Tamil shaping, tracked Latin text, wrapping helpers). |
| `MatrimonyCardMaker_Enhanced.py.bak` | Your original file, before any change. |
| `card_renderer_v1_backup.py.bak` | First working renderer (before the ornament upgrade). |
| `preview/` | Latest PNGs, the expected-vs-actual sheet, and an app window screenshot. |

## 3. Changes made in this session

1. `MatrimonyCardMaker_Enhanced.py`
   - Removed the old `make_card()` drawing and the unused helpers (`tamil_font`, `text_width`, `wrap_text`, `_draw_corner`).
   - Added `build_card()`, which sends the form values to `card_renderer.render_card(data, self.portrait)`.
   - Preview thumbnail is 440 × 620; the size note now says 1240 × 1754.
   - UI, fields, Gemini code, preview and save flow are untouched.
2. `card_renderer.py`
   - New portrait card, 1240 × 1754 (A4 at 150 dpi).
   - Thin double gold frame with rounded corners.
   - Line-art gold corner sprays, one motif rotated into all four corners.
   - Solid gold lotus with a soft glow, flanked by curls.
   - Gold divider with curls, leaves and a maroon diamond (header and footer).
   - Arched portrait with concentric gold rings, soft shadow, and `ImageOps.fit` for any aspect ratio.
   - Info rows: gold 4-petal bullet, maroon label, dark maroon value, optional time sub-line.
   - Maroon phone number with a gold medallion and a handset icon.
   - Adaptive layout: wrap, line spacing, 80% minimum scale, drop optional rows, trim address to 2 lines,
     footer rule between y 1400 and 1560, phone never below y 1648.
3. `tamil_text.py` – unchanged in this session.
4. Formatting layer in `MatrimonyCardMaker_Enhanced.py` (added after the handoff):
   - `clean_value()` drops placeholders (`-`, `n/a`, `இல்லை`) and extra spaces.
   - `clean_address()` joins multi-line address text with commas and removes empty lines.
   - `clean_phone()` keeps digits and a leading `+`, so a long number cannot overflow.
   - `split_date_time()` moves the time out of the date field
     (`2.2.1997 (நேரம்: 3.40pm)` becomes date `2.2.1997` plus the small time line `3.40pm`).
     It acts only when the text gives a time cue, so a plain date is never damaged.
   - `format_profile()` builds the dict for the renderer; `build_card()` uses it.
   - Checked: 7 date/time cases pass, address and phone cases pass, card renders at 1240 × 1754.

## 4. What still needs to be done

1. **Corner ornaments are still too light.** The reference has a denser cluster of curls and leaf sprigs.
   Improve `_corner_motif()` in `card_renderer.py`: more leaf clusters, a second flower, tighter grouping near the corner.
2. **Lotus** is close but simple. The reference has a small, bright lotus with a warm glow.
   Tune `_lotus()`: petal count, glow strength, size (currently 122 px).
3. **Divider** is thin compared with the reference. Widen the curls and add a small central ornament.
4. **Info block balance.** With only 1–2 rows the block sits high; check the vertical centring rule
   (`y = top + min(110, ...)` in `_info_panel`).
5. **Live Gemini call is not tested** (no API key). Test one real extraction before delivery.
6. Optional: a small gold rule under the heading, and a soft inner shadow on the frame.

## 5. Known issues

- None that stop the app. All four test cards render without errors.
- The corner spray is a work in progress (see item 1).
- `_stroke()` draws a tapering line by overlapping dots. It is solid now, but it is slow at large sizes
  (about 0.9 s per full card).

## 6. How to continue

1. Open `D:\MatrimonyCardMaker` and run `python MatrimonyCardMaker_Enhanced.py`.
2. To change the design, edit only `card_renderer.py`. Keep the function names
   (`render_card`, `_frame`, `_header`, `_arch_portrait`, `_info_panel`, `_footer`).
3. Quick render test without the UI:

```python
import card_renderer as cr
cr.render_card({"name": "வ. நித்யா", "date": "2.2.1997", "time": "3.40pm",
                "star": "அனுஷம்", "address": "24, பத்திநாதர் தெரு, மாயனூர், K.R.புரம், சென்னை",
                "phone": "9994855768"}, r"photo.jpg").save("test.png")
```

4. Compare against `preview/expected_card.jpg` after every change.
5. Test these cases before delivery: long name, long address, 1 row only, no phone, no photo.
6. Keep `card_renderer_v1_backup.py.bak` until the new design is accepted.

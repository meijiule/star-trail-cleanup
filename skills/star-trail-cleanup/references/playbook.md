# Playbook — star-trail-cleanup

Reference notes for the `star-trail-cleanup` skill: how the stages work, which knob to
turn when something looks wrong, and the numbers measured on the reference video
(1920×1080, MJPEG AVI, 851 frames, 29.97 fps, 28.4 s).

---

## 0. What kind of video this assumes

A **cumulative "max / lighten" stack timelapse**: frame N = per-pixel brightest value of
the first N source photos. Consequences you can rely on:

- Star trails and light trails **grow / persist**; they never get darker.
- Brightness ramps up during the first seconds (noise floor of a running max converges)
  and then stabilises. In the reference video the dark sky rises ~ +4..+6 levels
  (BGR) over frames 0→240, then stays put, with a slight fall-off towards the end.
- **Frame 0 is almost a clean plate**: static lights are already there, moving lights
  have barely started. (Frame 0 still contains short "seeds" of the car trails and the
  moon dot — both are handled.)
- Camera is fixed: static scene pixels never move, only their brightness follows the
  global ramp.

`sta_analyze.py` verifies this (`cumulative-max-stack` vs `not-cumulative`).
If a video is **not** cumulative (e.g. already-stacked single photos, or moving camera)
the `bottom` stage does not apply; `sky` and `color` are per-frame and still work.

---

## 1. Stage `sky` — one thick bright moving-light trail (moon, laser, rocket)

**Detection.** `luma > min_lum (110)` → erode with an 11×11 ellipse: every thin star
trail disappears, only the thick trail core survives (largest component, area ≥ 6;
frame 0 in the reference is a 12-px dot). Dilate the core by `trail_dilate (8)` inside
the threshold mask → trail mask `T`. If erosion finds nothing, the stage is a no-op
for that frame — safe to leave enabled for the whole video (it only acts on frames
where the trail exists).

**Halo measurement.** Fit a robust 2-D polynomial (deg 3, Cauchy IRLS) per channel on
a ring 55–140 px from `T` → background `B`. Then take the median of `frame − B` per
integer distance from `T` → radial glow profile `G(r)` per channel (smoothed,
monotonically non-increasing, tapered to 0 at `rmax = 90`). Measured on the reference:

| r (px from T) | 1 | 2 | 3 | 4 | 6 | 8 | 10 | 14 | 20 | 30 | 40 | 55 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| glow (G ch) | 61 | 48 | 38 | 31 | 22 | 17 | 14 | 8.8 | 4.2 | 1.7 | 0.9 | 0.4 |

**Removal.**
- `excess = max_c(frame − B − G(r))`; smoothed (σ 0.7).
- `replace zone M` = connected component (closing 5×5, fill holes) of
  `excess > replace_thr (2.0) | T` that contains `T`, dilated 3 px.
  The `dilate 3 px` is important: without it the soft alpha edge lets 5–15 levels of
  bright shoulder leak at the steep parts.
- **Protect other star trails**: pixels with `excess > protect_excess (12)` farther than
  3.5 px from `T` that belong to a structure extending beyond `protect_far (24)` px are
  carved out of M and get full weight back (they sit on top of the sky). This keeps a
  bright thin star trail that runs 10 px parallel to the moon trail intact.
- Output inside window:
  `alpha = gauss(M, 1.5) * (1 − protect)`;
  `out = B + (1 − alpha)·max(frame − G(r)·[d>0] − B, 0) + noise · weight`,
  noise weight = `alpha + (1−alpha)·[clamped]`, grain σ = `noise_sig` (BGR
  1.15/1.00/1.05; empty list ⇒ use the fit residual σ).
  Clamping to `B` is what prevents **dark rings / shadows** where the glow model
  over-subtracts (end caps, rays): the result is never darker than background.

**Knobs / failure → fix**

| symptom | cause | fix |
|---|---|---|
| trail not detected at all | trail thinner than `erode_ksize` | lower `erode_ksize` to 9 or 7 (star trails are 2–4 px, a 7×7 erosion still removes them) |
| dark ring / dark "C" at trail ends | glow over-subtracted at caps | covered by clamp; if still visible in stretched view raise `replace_thr` slightly (3) or `dilate_iters` (4) |
| bright thin arc left around the head | starburst rays at the current position exceed the radial model | `replace_thr` 2.0 + closing 5 already captures them; if not, lower `replace_thr` to 1.5 (do NOT go below ~1 — noise joins M) |
| neighbour star trail cut | protection didn't trigger | check `protect_excess` (default 12) vs the measured excess of the thin trail (reference trail: excess ≈ +10..+25 near the crossings → 12 works); keep `protect_far` 24 |
| faint capsule outline in 3–5× stretched view | residual excess at soft edge | dilate 3 px + alpha σ 1.5 already absorb it; alternatively raise `dilate_iters` |
| second thick bright trail in sky | only the largest component is treated | enable `sky` only where needed, or add a manual ROI by setting `sky_max_y`; for two independent trails a second pass with a `min_lum` that excludes the first is needed (not implemented) |

Auto `sky_max_y`: set it to `bottom.top` (the horizon gap) so ground lights are never
considered.

---

## 2. Stage `bottom` — car light ribbons / reflections via clean plate

Requires cumulative max-stack.

**prepare(cap, cfg)** (reads the video twice, sampled every `sample_step = 5` frames):
1. `touched` = pixels that brighten > 10 vs frame 0 at *any* sampled frame (sky star
   trails are included in `touched`; that's fine — `touched` is only used to find the
   bottom-anchored dynamic block for auto `top` and to define never-touched pixels).
2. Never-touched pixels (`~touched`, rows ≥ 0.75 H, 30 000 random samples): used as the
   tone-regression set.
3. `dyn_strong` = max over sampled frames of `max_c(frame − (a·f0 + b))`, where `a,b`
   per channel are the affine fit on the never-touched pixels → "how much brighter than
   the tone-mapped frame 0 did this pixel ever get".
4. `top` (auto): bottom-anchored block of rows with `touched` coverage > 0.03 %,
   minus `top_pad 16`. Reference: first dynamic rows at 861–877 (thin trail tips near
   the horizon) → top 845. **This must be ≤ the topmost trail pixel**; if auto lands
   too low, set `top` explicitly from `sta_analyze`'s `dynamic top row − 16`.
5. **Plate** = frame 0 with trail seeds inpainted (Telea):
   `seed = (dyn_strong > 25) & (L0 > local_dark_base + 8) & (y ≥ seed_min_y)`,
   plus optional `water_extra`: `(L0 > dark_base + 3) & (y ≥ water_min_y)`.
   `dark_base` = morphological opening of frame-0 luma with 31×31 ellipse.
   `keep_boxes` exclude static lights from the seed mask (reference: a green traffic
   signal at x 1866–1892, y 976–1010 standing on the water; bright static lamps above
   the shore line are already protected by `seed_min_y`).
   Auto defaults: `seed_min_y = top + 0.47·(H − top)` (reference 956), `water_min_y =
   seed_min_y + 19` (975). Tune from a **brightened** (×3.5) view of frame 0: seeds are
   the short dashes/clusters + their vertical reflections on the water; static lights
   are on the skyline / shore (rows above `seed_min_y`).

**process_bottom(frame)**: `Pn = a·plate + b`; `raw = max_c(frame − Pn) > diff_thr (14)`
→ drop components < 8 px → dilate r 5, fill holes → `alpha = gauss(…, 1.6)` →
`out = alpha·Pn + (1−alpha)·frame` (rows ≥ top only).

| symptom | fix |
|---|---|
| residual trail fringe / glow around replaced bands | `mask_dilate_r` 5 → 6–7 (bloom around the brightest ribbons is ~10 px) |
| static light vanished in cleaned video | it was inside the seed zone → add its box to `keep_boxes` (generous by ±3 px) |
| faint smears left on the water in brightened view | lower `water_excess` 3 → 2, or lower `seed_min_y` |
| static city lights get replaced/flare | they were flagged as dynamic; fine (plate keeps them) — only check they don't flicker: the tone fit keeps them matched |
| bottom trails above `top` remain | `top` too low? No — too high: lower it (`min trail row − 16`) |
| a static light flickers dimmer | raise `diff_thr` to 16–18 so noise around bright static pixels isn't masked |

Reference numbers: bottom region = rows 845–1079, dynamic coverage 0.56, plate seed
mask ≈ 25 k px, per-frame mask 2.7 % (frame 0) → 44 % (frame 60) → 70 % (frame 850).

---

## 3. Stage `color` — coloured aircraft beacon trails (red / green / blue)

Per-frame, works also on non-cumulative videos. `color` picks the target channel
(`R`, `G` or `B`, i.e. BGR index 2/1/0); the same code removes green or blue beacons.

**Detection (quick scan, every frame).** `ex_c = frame_c − medianBlur(frame_c, 31)`.
`score = ex_tgt − max(ex_other1, ex_other2)`; a pixel is a beacon pixel only if
`score > 18` **and** `max(ex_other) < 0.45 · ex_tgt` (dominance). Components
< `min_comp_area` (30) are dropped; a frame is contaminated if ≥ `min_pixels` (80)
survive. Reference: red target → 0 hits in frames 0–154, onset exactly frame 155
(5.2 s), present through 850. Blue target: only ≤ 45-px blobs from blue star trails →
no hits. (Without the dominance rule a warm/orange star trail produced 51–3 858
false pixels per frame.)

**Mask (window = union bbox + margin 80, clipped to `sky_max_y`).** For the first
`weak_frames_after_onset` (50) frames (step 2) and the rest (step 15):
- `core`: σ 0.6 smoothed score > `core_thr 6`, components ≥ 6 px, inside bbox+32;
- `weak`: σ 0.8 smoothed score > `weak_thr 2.2` counted per pixel; kept where it
  persists ≥ `weak_persist 2` frames and lies within `weak_near 25` px of the core
  (faint red echoes below / beside the lines). Persistence is essential: a simple
  union of `> 1.8` filled the whole 25-px band with noise (mask 15 001 px vs 7 907 px).
- `M = dilate(raw, 4)`, `alpha = gauss(M, 1.5)`.

**Per-frame removal** (frames onset..last):
`B` = robust poly fit (excl. dilate(M,10)); `synth = B + noise (BGR 1.10/0.85/1.00)`;
`out = alpha·synth + (1−alpha)·frame`.

**Restoring star trails under the lines** (`restore_trails: true`).
On pre-onset frames the faint white-ish excess `W = min(ex_other1, ex_other2)` is
segmented (`W > 3`), elongated components (≥ 40 px, perpendicular std ≤ 1.6) whose
fitted line passes within 2.5 px of `M` are accepted. An iterative weighted PCA gives
`p0, d, nv`, t-range, cross-section `sigma` (≈ 0.85 px), band gain and per-channel
ratios (reference: B 1.00 / G 1.38 / R 0.99 of W — the trail is slightly cyan-white).
Each frame: amplitude profile along the trail is measured on the visible pixels (1.5-px
bins, 3-bin smoothing, gaps interpolated) and re-drawn inside `M` as
`A(t)·exp(−s²/2σ²)·ratios`. If fewer than 8 bins are visible (trail not grown yet) the
restore is skipped for that frame.

| symptom | fix |
|---|---|
| residual red glow in stretched view | lower `core_thr` 6 → 4, or `weak_thr` 2.2 → 1.8 with `weak_persist` 3 |
| unrelated faint trails cut near the lines | mask too fat → `dilate_r` 4 → 3, `weak_near` 25 → 15 |
| warm/orange star trail triggers false detection | ensure `dominant_ratio` 0.45 and `min_comp_area` ≥ 30 |
| restored trail too bright/dim | ratios and band gain are auto-measured; check `model.lines[0].ratios` / `band_gain` in a debug run (`sta_run` prints `restored trail lines = N`) |
| beacon appears mid-video only for a few frames | `scan_thr` 18 → 12, `min_pixels` 80 → 40 |

---

## 4. Manual inspection recipes (do this after every config change)

```python
import cv2, numpy as np
cap = cv2.VideoCapture("OUT.mp4"); cap.set(cv2.CAP_PROP_POS_FRAMES, 160)
ok, f = cap.read()
crop = f[y0:y1, x0:x1].astype(np.float32)
enh = np.clip((crop - 38) * 4.0, 0, 255).astype(np.uint8)          # contrast stretch
big = cv2.resize(enh, (crop.shape[1]*4, crop.shape[0]*4), interpolation=cv2.INTER_NEAREST)
cv2.imwrite("check.png", big)
```
- Sky trail zone (reference): x 990–1310, y 320–700.
- Red-line zone (reference): x 1660–1920, y 480–670.
- Bottom strips: rows 845–1079 in three 640-px-wide columns, brightened ×3.5.
- Also compute `hp = out − GaussianBlur(out, 4)` maps (×12 + 128) — thin coherent
  lines/arcs that are not star trails show up immediately (this is how the capsule-end
  "hook" artifact and the mask-boundary leak were found).

---

## 5. Encoding

`sta_run.py` pipes `bgr24` rawvideo into:

```
ffmpeg -f rawvideo -pix_fmt bgr24 -s WxH -r <exact fps, e.g. 30000/1001> -i - \
  -vf scale=in_range=full:out_range=full:out_color_matrix=bt601:in_color_matrix=bt601,format=yuvj420p \
  -c:v libx264 -preset slow -crf 14 -tune grain -x264-params keyint=60:min-keyint=30 \
  -color_range pc -colorspace bt470bg -color_primaries bt709 -color_trc bt709 \
  -movflags +faststart -an OUT.mp4
```

Reference: 851 frames → 26 MB (7.3 Mbps), PSNR ≈ 47 dB vs the processed frames, channel
mean drift < 0.5 level. `-tune grain` matters for the noisy night sky.

**Colour tagging.** Source MJPEG is full-range BT.470BG (≈ BT.601), so encode with
matrix `bt470bg` + full range. Tag the *primaries* as `bt709`, not `bt470bg`:
AVFoundation/QuickTime reports a colour space of "unknown" for `bt470bg` primaries in
HD which makes players colour-manage the file unpredictably; with `bt709` primaries
AVFoundation renders it as standard CoreMedia709 and matches the source AVI.

**Quality / bitrate ladder** (measured on the reference clip, 60-frame samples):

| setting | full-clip size | sky PSNR vs source | note |
|---|---|---|---|
| `-crf 14 -tune grain` | ~26 MB (7.3 Mbps) | ≈ 50.8 dB | quick preview / sharing |
| `-crf 8 -tune grain` | ~74 MB (21 Mbps) | ≈ 52.8 dB | High profile, maximum compatibility |
| `-crf 0 -tune grain -preset medium` | ~85–95 MB (25 Mbps) | ≈ 63.8 dB | x264 lossless (YUV); writes "High 4:4:4 Predictive" profile — plays in QuickTime/AVFoundation, VLC, ffmpeg, but some mobile/hardware decoders refuse that profile |

Set it in the config: `"encode": {"crf": 0, "preset": "medium"}` for lossless.
Note the untouched sky (star trails + grain) is already visually identical to the
source at CRF 14 (high-frequency detail energy ratio 1.00–1.01); verify with
`sta_verify.py` rather than by bitrate. If a viewer perceives "less sharp", check
first whether they are looking at the README GIF preview (480 px, 96 colours), then
whether the player mis-handles colour tags (see above).

---

## 6. Worked example — reference video

Input: 1920×1080 MJPEG 4:2:2 full-range, 851 frames, 29.97 fps, 28.4 s, no audio.

Analyzer output:
- `cumulative-max-stack` (brighter 1.8 %, darker 0 %)
- dynamic foreground: top row 877 (sampled), trails really start at row 861 → `bottom.top = 845`
- thick bright trail: frames 0–850, core 12 px dot → bbox [1067..1217, 388..646]
- coloured R trail: onset frame 155, last 850, bbox [1694..1919, 520..603]

Example config (`examples/config.json`):

```json
{
  "sky":    {"sky_max_y": 845},
  "bottom": {"top": 845, "seed_min_y": 956, "water_min_y": 975,
             "keep_boxes": [[1866, 1892, 976, 1010]]},
  "color":  {"color": "R", "sky_max_y": 845},
  "encode": {"crf": 14, "preset": "slow", "tune": "grain",
             "pix_fmt": "yuvj420p", "colorspace": "bt470bg", "keyint": 60}
}
```

Regression check: generalized pipeline vs the original hand-tuned run on frames
148–164 → PSNR 47.0–47.4 dB everywhere (codec-noise level), red zone identical.

Other things this video contained that were deliberately **kept**: city skyline and
shore lights (static), a row of blue-white lamps on the left, a green traffic signal
on the water (keep box), warm-tinted and faint cyan star trails, and a faint thin star
trail crossing right under the two red lines (auto-detected line, restored).

---

## 7. When a new video breaks assumptions

- **Not cumulative** (verdict `not-cumulative`): disable `bottom`. If the foreground
  still needs cleaning, a clean plate must come from elsewhere (e.g. a neighbouring
  still, or spatial inpainting per frame).
- **Moving camera / handheld**: the sky stages assume the artifact mask is fixed in
  frame coordinates across frames (the colour mask is a static union). Small drift
  (< 3 px) is tolerated; large drift needs per-frame masks (build `M` per frame from
  the frame's own score instead of the union).
- **Two different thick sky trails at different times** (e.g. two lasers): run `sky`
  in two passes over sub-ranges, or raise `min_lum` so only the brighter one is
  detected first.
- **Green / blue beacons**: just set `"color": "G"` or `"B"`; thresholds are the same
  (dominance rule handles the blue-night-sky bias via background subtraction).
- **Performance**: ~0.35–0.45 s/frame at 1080p (sky 0.15–0.26 s, bottom 0.06 s, colour
  0.14 s) + one-time preparation (≈ 1–2 min: sampled passes + one colour scan pass
  with medianBlur 31 over all frames). Memory is a few hundred MB.

---
name: star-trail-cleanup
description: "Clean star-trail timelapse videos (星轨延时 / 星轨叠加视频, cumulative star-trail stacking): remove unwanted moving-light artifacts while keeping the star trails — the thick moon trail (the 'biggest bright bar' in the sky), car light ribbons and their water reflections in the foreground, and thin coloured aircraft beacon trails (red / green / blue lines in the sky). Use when the user asks to erase, remove or delete light trails, the moon streak, airplane red lines, or car lights from a star-trail / night-sky timelapse video, or wants a clean-plate version of one. Works on cumulative 'max / lighten' stacked night timelapses with ffmpeg + Python (OpenCV, NumPy, SciPy)."
license: MIT
---

# Star-trail timelapse cleanup

Three independent, optionally combined stages, all well-tested on a 1080p / 851-frame
cumulative star-trail timelapse:

| stage  | removes | config key |
|---|---|---|
| **sky**    | one thick, very bright moving-light trail (the accumulated **moon trail**, laser, rocket) with its halo | `"sky"` |
| **bottom** | dynamic foreground light ribbons (**car head/tail-light trails**, reflections on water) while keeping static city lights / lamps | `"bottom"` |
| **color**  | thin strongly-coloured trails in the sky (**aircraft red / green / blue beacon lines**), restoring faint star trails that run underneath | `"color"` |

## Files

All scripts sit in `scripts/` next to this file
(plugin installs: `${CLAUDE_PLUGIN_ROOT}/skills/star-trail-cleanup/scripts/`):

- `sta_analyze.py` — probe + calibrate: cumulative-stack check, dynamic foreground top row, thick-trail scan, coloured-trail scan (writes `analyze_report.json` + `dynamic_overlay.png`)
- `sta_run.py` — runs the enabled stages frame-by-frame, pipes raw frames to ffmpeg (libx264, full-range BT.601, `-tune grain`), no intermediate files
- `sta_verify.py` — post-encode checks on the decoded output + contact sheet + before/after crops
- `sta_clean_sky.py`, `sta_clean_bottom.py`, `sta_clean_color.py`, `sta_common.py` — the stage implementations (importable, dataclass configs)
- `examples/config.json` — full worked config for the reference video (in this skill folder)
- `references/playbook.md` — how each stage works, parameter cheat-sheet, failure modes and fixes. **Read it before tuning.**

## Requirements

- `ffmpeg` on PATH, Python 3 with `opencv-python`, `numpy`, `scipy`.
  On macOS/Homebrew, `/opt/homebrew/bin/python3.10 -I` is a known-good interpreter
  (the default `python3` may have a broken numpy). ~0.35 s/frame at 1080p.
- Work in a scratch/output dir, e.g. `sta_work/`. Input video is never modified.

## Workflow

1. **Analyze first** — never guess parameters:

   ```bash
   python sta_analyze.py --video IN.AVI --out-dir sta_work/analyze
   ```

   It prints and saves:
   - `cumulative: cumulative-max-stack` — required for the *bottom* stage (frame 0 is
     then an almost clean plate). If it says `not-cumulative`, disable `bottom`
     (the sky/color stages work per-frame and are still fine).
   - `dynamic foreground: top row … suggested bottom.top=…` → use as `bottom.top`
     (the tool also auto-detects it; a manual value overrides).
   - `thick bright trail (sky): …` → if found, enable `sky`.
   - `coloured trail R/G/B: … onset ~frame N, bbox […]` → if found, enable `color`
     with that channel. Warm-tinted or blue star trails are ignored by the
     dominance rule; only large saturated blobs count.

2. **Write a config** (copy `examples/config.json` (same folder as this SKILL.md), delete stages you don't need):

   ```json
   {
     "sky":    {"sky_max_y": 845},
     "bottom": {"top": 845, "seed_min_y": 956, "water_min_y": 975,
                "keep_boxes": [[1866, 1892, 976, 1010]]},
     "color":  {"color": "R", "sky_max_y": 845},
     "encode": {"crf": 14}
   }
   ```
   `sky_max_y` = top of the bottom region (`bottom.top`): sky stages ignore rows below it.
   `bottom` without `top`/`seed_min_y`/`water_min_y` auto-calibrates; set them from the
   analysis when the auto values are off (see playbook). `keep_boxes` = static lights
   inside the seed zone you must NOT inpaint (e.g. a traffic signal on the water).

3. **Test a short range around the interesting frames BEFORE the full run.** The frame
   ranges where artifacts appear are in the analyze output (thick trail: first/last
   sampled frame; coloured: onset..last):

   ```bash
   python sta_run.py --video IN.AVI --out sta_work/test.mp4 --config cfg.json --start 148 --end 165
   ```

   Preparation passes (bottom plate, colour scan) always scan the whole video once —
   that is expected; only the encode is limited to the range. Strip the first 148
   frames with `ffmpeg -i test.mp4 -vf "select=gte(n\,0)"` or simply decode with cv2
   and index relative to `--start`.

4. **Look at the result with your own eyes** (not only metrics): decode a couple of
   frames from `sta_work/test.mp4` and save enlarged, contrast-stretched crops of each
   edited zone (recipe in the playbook: `(img - 38) * 4` at 4–6× nearest-neighbour).
   Also look at a normal-contrast full frame. If anything looks off, see the
   *Failure → fix* table in the playbook before touching parameters.

5. **Full run** (≈0.3–0.5 s/frame, a few minutes for 1080p):

   ```bash
   python sta_run.py --video IN.AVI --out OUT.mp4 --config cfg.json
   ```

6. **Verify** the encoded file:

   ```bash
   python sta_verify.py --video OUT.mp4 --config cfg.json --src IN.AVI --out-dir sta_work/verify
   ```

   Expect `VERDICT: PASS`: no frames with thick trail (sky check), 0 frames with
   coloured-trail pixels (color check), lower region not brightening vs frame 0
   (bottom check), no brightness pops. Open `contact_sheet.jpg` and `before_after.jpg`.

## Hard rules (learned the hard way)

- **Do not just paint a big blob over a bright sky trail**: the glow halo around the
  moon trail is 30–40 px wide and neighbouring thin star trails pass within 10 px.
  The `sky` stage replaces only the core + excess zone and subtracts a measured radial
  glow model everywhere else; thin star trails are protected. Keep it that way.
- **The bottom plate is frame 0 of a max-stack** — trail "seeds" already present in
  frame 0 (below the water/shore line) are inpainted; static lights are kept. The
  lower part of the frame slowly brightens over the first seconds (stack brightness
  ramp) — the stage regresses a per-frame affine tone map on never-touched pixels;
  don't disable it.
- **Coloured beacons**: only pixels where the target channel's excess dominates the
  other two count (ratio < 0.45). Without that rule, orange/blue star trails trigger
  false detections. Weak red "echo" dashes are captured by persistence (≥2 frames).
- **Don't hard-code frame ranges or pixel boxes in scripts** — everything per-video
  goes in the config JSON; anything the analyzer can measure should be auto-detected.
- **Check the seams**: the boundary between sky and bottom processing (`sky_max_y`
  vs `bottom.top`) must leave a gap with no trails in it; the analyzer's
  `dynamic top row` tells you where trails start.
- Output encoding: libx264 CRF 14, `-tune grain`, `yuvj420p` full-range BT.601,
  exact source frame rate (`30000/1001`), `+faststart`, no audio. This kept SNR ≈ 47 dB
  vs the processed frames and small files (~26 MB for 28 s of grainy 1080p).

## 中文速览

- 适用：逐帧 max/lighten 叠加的星轨延时视频（帧 N = 前 N 张里每像素最亮值）。
- 三步：`sta_analyze.py` 探测 → 写 config → `sta_run.py`（先跑一小段测试帧、放大目检）→ 全片 → `sta_verify.py` 验证。
- 天空粗亮条（月轨）= `sky`；底部车流灯带及倒影 = `bottom`（第 0 帧干净底图 + 逐帧色调回归 + 差异蒙版）；飞机红/绿/蓝细线 = `color`（色度主导判定 + 被压星轨续画）。
- 静态城市灯光、路灯、其余星轨默认保留；细节和调参见 `references/playbook.md`。

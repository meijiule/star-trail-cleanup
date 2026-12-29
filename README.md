# star-trail-cleanup

A [Claude Code](https://claude.com/claude-code) **skill** (with standalone Python
scripts) that cleans up **star-trail timelapse videos**: it removes unwanted moving
lights while keeping the star trails themselves.

| Stage | Removes | Keeps |
|---|---|---|
| `sky` | the thick bright **moon trail** (the "biggest bright bar" in the sky) and its glow halo | every thin star trail, even ones running right next to / underneath the glow |
| `bottom` | **car head/tail-light ribbons** and their reflections on water | static city skyline, street lamps and other fixed lights |
| `color` | thin **aircraft beacon trails** (red / green / blue lines) | faint star trails crossing underneath (continuity is restored) |

Verified on a 1920×1080, 851-frame (28.4 s) cumulative star-trail timelapse: all three
artifacts removed in one pass, output re-encoded with libx264 CRF 14 (~26 MB, PSNR ≈
47 dB vs the processed frames, channel drift < 0.5 level).

## Before / After

Animated comparison (top: original, bottom: cleaned) over the whole clip:

<img src="docs/before_after_timelapse.gif" width="480" alt="Animated before/after of the cleaned star-trail timelapse">

Full frame, last frame of the clip — the moon trail, the car light ribbons and the red
beacon lines are gone, the star trails remain:

<img src="docs/before_after_full.jpg" width="900" alt="Full frame before/after">

| moon trail (sky) | red beacon lines |
|---|---|
| <img src="docs/before_after_moon.jpg" width="440" alt="Moon trail before/after"> | <img src="docs/before_after_red_beacons.jpg" width="440" alt="Red beacon lines before/after — crossing star trail restored"> |

Car light ribbons and their reflections on the water (bottom strip, same frame):

<img src="docs/before_after_car_lights.jpg" width="900" alt="Car light trails before/after">

## Install

### As a Claude Code plugin (recommended)

```
/plugin marketplace add meijiule/star-trail-cleanup
/plugin install star-trail-cleanup@star-trail-cleanup-marketplace
```

or one step (Claude Code ≥ 2.1.337):

```
/plugin install meijiule/star-trail-cleanup
```

In the desktop app's Code tab, `/plugin` and **+ → Add plugins** use the same
`~/.claude` configuration as the CLI.

### Manually as a personal skill

Copy the skill folder to `~/.claude/skills/star-trail-cleanup/`:

```bash
cp -r skills/star-trail-cleanup ~/.claude/skills/
```

Then just ask Claude Code, e.g. *"把这段星轨延时视频里的月亮亮条和下面车流的灯删掉"*.

## Usage (from a shell, without Claude)

```bash
S=skills/star-trail-cleanup/scripts

# 1. probe + calibrate: stack type, dynamic foreground top, thick sky trail, coloured trails
python $S/sta_analyze.py --video IN.AVI --out-dir sta_work/analyze

# 2. copy/adjust skills/star-trail-cleanup/examples/config.json -> my_config.json (delete stages you don't need)

# 3. test a short range around the interesting frames first
python $S/sta_run.py --video IN.AVI --out sta_work/test.mp4 --config my_config.json --start 148 --end 165

# 4. full run
python $S/sta_run.py --video IN.AVI --out OUT.mp4 --config my_config.json

# 5. verify the encoded output (checks + contact sheet + before/after crops)
python $S/sta_verify.py --video OUT.mp4 --config my_config.json --src IN.AVI --out-dir sta_work/verify
```

### Example config (all stages)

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

Most fields have sensible defaults and can be auto-detected — see the parameter
cheat-sheet and failure→fix table in
[`skills/star-trail-cleanup/references/playbook.md`](skills/star-trail-cleanup/references/playbook.md).

## Requirements

- `ffmpeg` on `PATH`
- Python 3 with `opencv-python`, `numpy`, `scipy`
- ~0.35–0.45 s per 1080p frame on a laptop CPU; frames are streamed through pipes, no
  intermediate image dumps

## How it works (short)

- **sky**: detect the thick trail by threshold + erosion (thin star trails vanish),
  fit a smooth sky polynomial around it, measure the radial glow profile, replace the
  core + excess zone with background + matched grain, and *subtract* the glow model
  everywhere else (never below background) so neighbouring star trails survive.
- **bottom**: for cumulative "max / lighten" stack timelapses frame 0 is an almost
  clean plate; trail seeds in frame 0 are inpainted, static lights kept, a per-frame
  affine tone map follows the stack's brightness ramp, and a difference mask against
  the tone-mapped plate is replaced by the plate.
- **color**: beacon trails are pure-chroma (target channel dominates); warm/blue star
  trails are ignored by a dominance rule. The removal mask is a union over frames,
  and faint white star trails sitting under the lines are fitted as lines on pre-onset
  frames and re-drawn through the gap.

Everything is per-frame and self-calibrating where possible; per-video parameters live
in a JSON config, not in code.

## Limitations

- The `bottom` stage assumes a cumulative max-stack and a fixed camera.
- The sky stages assume the artifact is static in frame coordinates once present
  (small drift is tolerated).
- Only the single largest thick bright trail is handled per pass.

## Repository layout

```
.claude-plugin/plugin.json        plugin manifest
.claude-plugin/marketplace.json   marketplace manifest (install directly from GitHub)
skills/star-trail-cleanup/
  SKILL.md                        instructions for the agent
  scripts/                        sta_analyze / sta_run / sta_verify + stage modules
  references/playbook.md          method details, parameter cheat-sheet, fixes
skills/star-trail-cleanup/examples/config.json  full worked config for the reference video
docs/                             before/after screenshots + animated comparison GIF
LICENSE                           MIT
```

## 中文简介

这是一个 Claude Code 技能 + 独立 Python 工具集，用于清理**星轨延时视频**：

- 去掉天空中最粗最亮的条（月亮轨迹 / 激光等）及其光晕，保留其余星轨；
- 去掉画面下方的车流灯光轨迹与水面倒影，保留城市天际线、路灯等静态灯光；
- 去掉飞机红/绿/蓝航行灯细线，并自动补全被压住的星轨。

安装：`/plugin marketplace add meijiule/star-trail-cleanup`，然后
`/plugin install star-trail-cleanup@star-trail-cleanup-marketplace`；或把
`skills/star-trail-cleanup/` 复制到 `~/.claude/skills/`。

## License

MIT

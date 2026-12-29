"""Remove dynamic light trails from the lower (foreground) part of a cumulative
star-trail timelapse (car light ribbons on a highway, reflections on water)
using a clean plate derived from the first frame.

Works when the video is a running "max / lighten" stack of night photos:
frame N = brightest-so-far per pixel.  Then frame 0 is almost free of trails and
static scene lights (city skyline, lamps) are identical in every frame.

  prepare(cap, cfg)  -> BottomModel
      * scans sampled frames, finds the "dynamic" area (pixels that get much
        brighter than a tone-adjusted frame 0), its top row and the never-touched
        static pixels used for the per-frame tone regression
      * builds the clean plate = frame 0 with the small trail "seeds" of frame 0
        (below seed_min_y where water/ground starts) inpainted away
  process_bottom(f, model, cfg) -> out
      * per frame: fit affine tone map fn ~ a*plate + b on never-touched static
        pixels (the stack brightness ramps up over the first seconds)
      * mask = pixels where the frame exceeds the tone-mapped plate by diff_thr
        (trails, reflections, glare around trails), dilated and feathered
      * out = alpha * tone_mapped_plate + (1 - alpha) * frame
"""
from dataclasses import dataclass, field
import cv2
import numpy as np
from scipy import ndimage

from sta_common import lum, read_frame, ellipse


@dataclass
class BottomConfig:
    top: int = 0                 # first row of the dynamic foreground region; 0 = auto-detect
    top_pad: int = 16
    sample_step: int = 5         # frame sampling for the dynamic map
    dyn_thr: float = 25.0        # "dynamic" = gets this much brighter than tone-mapped frame 0
    bright_excess: float = 8.0   # frame-0 elevation above local dark base that counts as a light
    base_open_ksize: int = 31    # morphological opening size for the local dark base
    seed_min_y: int = 0          # below this row f0-bright pixels in the dynamic area are trail seeds; 0 = auto (0.47 of the lower region)
    water_extra: bool = True     # also inpaint anything above dark base near the water/shore line
    water_min_y: int = 0         # 0 = auto (seed_min_y + 19)
    water_excess: float = 3.0
    keep_boxes: list = field(default_factory=list)   # [[x0, x1, y0, y1], ...] static lights to keep on the plate
    seed_dilate: int = 7
    inpaint_radius: int = 6
    diff_thr: float = 14.0
    mask_dilate_r: int = 5
    feather_sigma: float = 1.6
    min_comp: int = 8
    fit_samples: int = 30000


class BottomModel:
    pass


def _cfg(cfg):
    return cfg if isinstance(cfg, BottomConfig) else BottomConfig(**(cfg or {}))


def prepare(cap, cfg=None, progress=None):
    cfg = _cfg(cfg)
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)); W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    n_frames = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    f0 = read_frame(cap, 0)
    L0 = lum(f0)
    top_guess = cfg.top if cfg.top > 0 else int(H * 0.75)

    # ---- pass 1: never-touched pixels (for the tone regression) ----
    touched = np.zeros((H, W), bool)
    for i in range(0, n_frames, cfg.sample_step):
        f = read_frame(cap, i)
        touched |= (lum(f) - L0) > 10
        if progress and i % 200 == 0:
            progress(f"prepare: touched map frame {i}/{n_frames}")
    nt = ~touched
    nt[:top_guess] = False
    ys, xs = np.where(nt)
    rng = np.random.RandomState(0)
    idx = rng.choice(len(ys), size=min(cfg.fit_samples, len(ys)), replace=False)
    sy, sx = ys[idx], xs[idx]
    v0 = f0[sy, sx].astype(np.float32)

    # ---- pass 2: dyn_strong = max over frames of (frame - tone_mapped(f0)) ----
    dyn_strong = np.zeros((H, W), np.float32)
    for i in range(0, n_frames, cfg.sample_step):
        f = read_frame(cap, i)
        Tn = np.empty((H, W, 3), np.float32)
        for c in range(3):
            x = v0[:, c]; y = f[sy, sx, c].astype(np.float32)
            xm = x.mean(); ym = y.mean()
            a = ((x - xm) * (y - ym)).sum() / (((x - xm) ** 2).sum() + 1e-6)
            b = ym - a * xm
            Tn[..., c] = a * f0[..., c] + b
        dev = (f.astype(np.float32) - Tn).max(axis=2)
        dyn_strong = np.maximum(dyn_strong, dev)
        if progress and i % 200 == 0:
            progress(f"prepare: dynamic map frame {i}/{n_frames}")

    dyn = dyn_strong > cfg.dyn_thr
    dys, dxs = np.where(dyn)
    if cfg.top > 0:
        top = cfg.top
    else:
        # bottom-anchored block of rows that change over time
        cov = touched.mean(axis=1)
        r = H - 1
        while r > 0 and cov[r - 1] > 0.0003:
            r -= 1
        top = max(0, r - cfg.top_pad)
    dyn[:top] = False

    # ---- clean plate from frame 0 ----
    k = ellipse(cfg.base_open_ksize)
    baseL = cv2.morphologyEx(L0, cv2.MORPH_OPEN, k)
    seed_min_y = cfg.seed_min_y if cfg.seed_min_y > 0 else int(top + 0.47 * (H - top))
    water_min_y = cfg.water_min_y if cfg.water_min_y > 0 else seed_min_y + 19
    seed = (dyn_strong > cfg.dyn_thr) & (L0 > baseL + cfg.bright_excess)
    seed[:seed_min_y] = False
    if cfg.water_extra:
        water = (L0 > baseL + cfg.water_excess)
        water[:water_min_y] = False
        seed |= water
    for (bx0, bx1, by0, by1) in cfg.keep_boxes:
        seed[by0:by1, bx0:bx1] = False
    n, lab, stats, _ = cv2.connectedComponentsWithStats(seed.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    for i in range(1, n):
        if stats[i, 4] >= 4:
            keep[i] = True
    seed = keep[lab]
    inp = cv2.dilate(seed.astype(np.uint8), ellipse(cfg.seed_dilate))
    inp[:seed_min_y] = 0
    plate = cv2.inpaint(f0, inp, cfg.inpaint_radius, cv2.INPAINT_TELEA)
    plate[:top] = f0[:top]

    m = BottomModel()
    m.plate = plate
    m.f0 = f0
    m.touched = touched
    m.top = top
    m.sy, m.sx = sy, sx
    m.v0 = v0
    m.seed_min_y = seed_min_y
    m.water_min_y = water_min_y
    m.plate_f = plate[top:].astype(np.float32)
    return m


def tone_fit(f, m):
    coef = np.zeros((3, 2), np.float32)
    for c in range(3):
        x = m.v0[:, c]; y = f[m.sy, m.sx, c].astype(np.float32)
        xm = x.mean(); ym = y.mean()
        a = ((x - xm) * (y - ym)).sum() / (((x - xm) ** 2).sum() + 1e-6)
        coef[c] = (a, ym - a * xm)
    return coef


def process_bottom(f, m, cfg=None, debug=False):
    cfg = _cfg(cfg)
    top = m.top
    coef = tone_fit(f, m)
    Pn = np.clip(m.plate_f * coef[:, 0][None, None, :] + coef[:, 1][None, None, :], 0, 255)
    sub = f[top:].astype(np.float32)
    dmax = (sub - Pn).max(axis=2)
    raw = dmax > cfg.diff_thr
    lab, n = ndimage.label(raw, structure=np.ones((3, 3)))
    if n:
        sizes = ndimage.sum(raw, lab, np.arange(1, n + 1))
        good = np.zeros(n + 1, bool); good[1:] = sizes >= cfg.min_comp
        raw = good[lab]
    k = ellipse(2 * cfg.mask_dilate_r + 1)
    M = cv2.dilate(raw.astype(np.uint8), k) > 0
    M = ndimage.binary_fill_holes(M)
    alpha = ndimage.gaussian_filter(M.astype(np.float32), cfg.feather_sigma)
    res = alpha[..., None] * Pn + (1 - alpha[..., None]) * sub
    out = f.copy()
    out[top:] = np.clip(res + 0.5, 0, 255).astype(np.uint8)
    if debug:
        return out, dict(coef=coef, mask=M, alpha=alpha)
    return out, dict(mask_frac=float(M.mean()))

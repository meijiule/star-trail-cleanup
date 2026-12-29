"""Remove one thick, very bright moving-light trail from the sky.

Typical targets: the accumulated moon trail ("biggest bright bar" in a star-trail
timelapse), a bright laser/rocket trail, a very bright planet trail.

How it works (per frame, no temporal dependency):
  1. Detect the bright core: luma > min_lum, then an erosion of erode_ksize
     removes every thin star trail and keeps only the thick trail.  The largest
     surviving component is the target; dilating it back inside the threshold
     mask gives the full trail mask T.
  2. Fit a smooth sky background B per channel (robust 2-D polynomial over a
     ring at distance fit_rmin..fit_rmax from T).
  3. Measure the halo: median of (frame - B) per integer distance r from T
     -> radial glow profile G(r) (monotone, per channel).
  4. Inside the replacement zone M (trail + anything that exceeds G by more
     than replace_thr, connected to T, excluding other long bright trails)
     paint B + matched grain.  Outside M subtract G(r) but never below B, so
     the broad halo disappears without touching thin star trails that happen
     to sit in the halo.
"""
from dataclasses import dataclass, field, asdict
import cv2
import numpy as np
from scipy import ndimage

from sta_common import lum, fit_poly_bg, ellipse


@dataclass
class SkyConfig:
    sky_max_y: int = 0            # 0 = whole frame height; else rows >= this are ignored (horizon)
    min_lum: float = 110.0        # core brightness threshold (0..255 luma)
    erode_ksize: int = 11         # trail must be thicker than this kernel -> thin star trails vanish
    min_core_area: int = 6
    trail_dilate: int = 8         # dilate eroded core by this radius to recover the full trail mask
    fit_margin: int = 90          # window = trail bbox + margin
    fit_rmin: int = 55            # ring used for the background fit (outside the glow)
    fit_rmax: int = 140
    poly_deg: int = 3
    rmax: int = 90                # glow profile max radius
    replace_thr: float = 2.0      # excess over radial glow model that forces replacement
    closing_ksize: int = 5
    dilate_iters: int = 3
    feather_sigma: float = 1.5
    protect_excess: float = 12.0  # other bright structures (star trails) inside the zone ...
    protect_far: float = 24.0     # ... that extend beyond this distance from T are preserved
    noise_sig: list = field(default_factory=lambda: [1.15, 1.0, 1.05])  # grain sigma BGR; [] = use fit sigma


def _cfg(cfg):
    return cfg if isinstance(cfg, SkyConfig) else SkyConfig(**(cfg or {}))


def detect_trail(f, cfg=None):
    """Return (T, centroid) for the thick bright trail, or (None, None)."""
    cfg = _cfg(cfg)
    H = f.shape[0]
    sky_rows = H if not cfg.sky_max_y else min(H, cfg.sky_max_y)
    L = lum(f)[:sky_rows]
    m = (L > cfg.min_lum).astype(np.uint8)
    er = cv2.erode(m, ellipse(cfg.erode_ksize))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(er)
    if n <= 1:
        return None, None
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    if stats[i, cv2.CC_STAT_AREA] < cfg.min_core_area:
        return None, None
    core = (lab == i).astype(np.uint8)
    dil = cv2.dilate(core, ellipse(2 * cfg.trail_dilate + 1))
    T = np.zeros((H, f.shape[1]), np.uint8)
    T[:sky_rows] = ((m > 0) & (dil > 0)).astype(np.uint8)
    return T, cent[i]


def _glow_profile(D, d, T_shape, rmax):
    prof = np.zeros((rmax + 1, 3), np.float32)
    ri = np.floor(d).astype(np.int32)
    sel = (d > 0.5) & (d < rmax + 1)
    rr = ri[sel]; Ds = D[sel]
    for r in range(1, rmax + 1):
        mm = rr == r
        if mm.sum() > 20:
            prof[r] = np.median(Ds[mm], axis=0)
    prof[0] = prof[1]
    for c in range(3):
        g = prof[:, c].copy()
        g2 = ndimage.gaussian_filter1d(g, 1.0, mode='nearest')
        g2 = np.minimum.accumulate(g2)
        g2 = np.clip(g2, 0, None)
        g2 = g2 - g2[rmax] * np.clip((np.arange(rmax + 1) - 55) / max(rmax - 55, 1), 0, 1)
        prof[:, c] = np.clip(g2, 0, None)
    prof[0] = prof[1]
    return prof


def process_sky(f, cfg=None, rng=None, debug=False):
    """Remove the thick bright trail from frame f (uint8 BGR).  Returns (out, info)."""
    cfg = _cfg(cfg)
    out = f.copy()
    T, cent = detect_trail(f, cfg)
    if T is None:
        return out, None
    H, W = f.shape[:2]
    ys, xs = np.where(T > 0)
    x0 = max(0, xs.min() - cfg.fit_margin); x1 = min(W, xs.max() + cfg.fit_margin + 1)
    y0 = max(0, ys.min() - cfg.fit_margin); y1 = min(cfg.sky_max_y or H, ys.max() + cfg.fit_margin + 1)
    sub_in = f[y0:y1, x0:x1].astype(np.float32)
    full_d = cv2.distanceTransform(1 - T, cv2.DIST_L2, 5)
    d = full_d[y0:y1, x0:x1]
    # 1) background fit from a ring beyond the glow
    excl = (d < cfg.fit_rmin) | (d > cfg.fit_rmax)
    B, sig = fit_poly_bg(sub_in, exclude=excl, deg=cfg.poly_deg)
    # 2) radial glow profile of the halo
    D = sub_in - B
    prof = _glow_profile(D, d, T.shape, cfg.rmax)
    rr = np.clip(np.round(d).astype(np.int32), 0, cfg.rmax)
    G = prof[rr]
    # 3) replacement zone: trail + connected excess, protecting other bright trails
    excess = (D - G).max(axis=2)
    excess_s = ndimage.gaussian_filter(excess, 0.7)
    T_win = T[y0:y1, x0:x1] > 0
    thin = (excess_s > cfg.protect_excess) & (d > 3.5) & (d <= 45)
    if cfg.protect_far > 0 and thin.any():
        lab_t, nt = ndimage.label(thin)
        far_ids = np.unique(lab_t[(d > cfg.protect_far) & (lab_t > 0)])
        thin = np.isin(lab_t, far_ids[far_ids > 0])
    thin_prot = ndimage.binary_dilation(thin, np.ones((3, 3)), iterations=1)
    cand = (excess_s > cfg.replace_thr) & (d <= 45)
    cand |= T_win
    cand = ndimage.binary_closing(cand, np.ones((cfg.closing_ksize, cfg.closing_ksize)))
    cand = ndimage.binary_fill_holes(cand)
    lab, n = ndimage.label(cand)
    keep = np.unique(lab[T_win & (lab > 0)])
    M = np.isin(lab, keep)
    M = ndimage.binary_dilation(M, np.ones((3, 3)), iterations=cfg.dilate_iters)
    M &= ~ndimage.binary_dilation(thin, np.ones((3, 3)), iterations=2)
    alpha = ndimage.gaussian_filter(M.astype(np.float32), cfg.feather_sigma)
    p = np.clip(ndimage.gaussian_filter(thin_prot.astype(np.float32), 0.8) * 1.8, 0, 1)
    alpha = alpha * (1 - p)
    # 4) glow subtraction outside / grain-matched fill inside
    raw = sub_in - G * (d > 0.5)[..., None]
    exc_pos = np.maximum(raw - B, 0)
    if rng is None:
        rng = np.random.default_rng(0)
    nsig = np.array(cfg.noise_sig, np.float32) if len(cfg.noise_sig) == 3 else sig.astype(np.float32)
    nz = rng.normal(0, 1, size=(y1 - y0, x1 - x0, 3)).astype(np.float32) * nsig[None, None, :]
    nzw = alpha[..., None] + (1 - alpha)[..., None] * (raw - B <= 0.5)
    res = B + (1 - alpha)[..., None] * exc_pos + nzw * nz
    out[y0:y1, x0:x1] = np.clip(res + 0.5, 0, 255).astype(np.uint8)
    if debug:
        info = dict(T=T, mask=M, alpha=alpha, win=(x0, y0, x1, y1), B=B, profile=prof, sigma=sig, centroid=cent)
        return out, info
    return out, dict(window=(x0, y0, x1, y1), replaced_px=int(M.sum()))

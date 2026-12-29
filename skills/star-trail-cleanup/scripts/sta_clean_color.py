"""Remove thin, strongly coloured light trails from the sky (aircraft red / green
/ blue beacon trails, coloured laser dots) while keeping the faint white star
trails that run underneath them.

Detection is colour-based: for target channel C the "chroma excess" is
    (C - bg_C) - max(C1 - bg_C1, C2 - bg_C2)
White star trails contribute ~0 to it; only lights dominated by channel C do.
The trails are static in sky coordinates once they appear (and usually fade
slowly), so the removal mask is built once as a union over contaminated frames.

Optionally (restore_trails=True) faint white star trails that the coloured
trails sit on are detected on pre-onset frames, fitted with a straight line and
re-drawn through the removed band, so they stay continuous.
"""
from dataclasses import dataclass, field
import cv2
import numpy as np
from scipy import ndimage

from sta_common import lum, fit_poly_bg, read_frame


@dataclass
class ColorConfig:
    color: str = "R"               # target channel of the beacon trails: R, G or B
    sky_max_y: int = 0             # 0 = whole frame; else ignore rows >= this
    scan_bg_ksize: int = 31        # median filter size for the quick per-frame scan
    scan_thr: float = 18.0         # chroma excess threshold for the quick scan
    dominant_ratio: float = 0.45   # other channels must stay below this fraction of the target excess
    min_comp_area: int = 30        # anomaly blobs smaller than this are ignored (warm/blue star trails)
    min_pixels: int = 80           # min anomalous pixels (in kept blobs) for a frame to count as contaminated
    core_thr: float = 6.0          # smoothed chroma excess that defines the trail core
    weak_thr: float = 2.2          # faint halo / echoes near the core
    weak_persist: int = 2          # weak evidence must persist in at least this many frames
    weak_near: int = 25            # weak pixels must lie within this distance of a core pixel
    weak_frames_after_onset: int = 50
    margin: int = 80               # processing window = mask bbox + margin
    poly_deg: int = 3
    dilate_r: int = 4
    feather_sigma: float = 1.5
    noise_sig: list = field(default_factory=lambda: [1.10, 0.85, 1.00])  # BGR
    restore_trails: bool = True
    restore_thr: float = 3.0       # white-ish excess that counts as trail
    restore_min_len: int = 40      # min length (px) of a trail worth restoring


_CH = {"B": (0, 1, 2), "G": (1, 0, 2), "R": (2, 0, 1)}


def _cfg(cfg):
    return cfg if isinstance(cfg, ColorConfig) else ColorConfig(**(cfg or {}))


class ColorModel:
    pass


def _chroma(ex, t):
    tgt, o1, o2 = t
    return ex[..., tgt] - np.maximum(ex[..., o1], ex[..., o2])


def quick_scan(cap, cfg=None, progress=None):
    """Frame-by-frame cheap scan.  Returns list of (frame, n_pixels, bbox) hits.

    A pixel counts as a beacon-trail pixel only when the target channel's excess
    dominates the other two channels (warm/cool-tinted star trails raise all
    channels together and are ignored).  Kept blobs must also be big enough.
    """
    cfg = _cfg(cfg)
    tgt, o1, o2 = _CH[cfg.color]
    n_frames = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    hits = []
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    for i in range(n_frames):
        ok, f = cap.read()
        if not ok:
            break
        ex = np.empty(f.shape, np.float32)
        for c in range(3):
            bg = cv2.medianBlur(np.ascontiguousarray(f[..., c]), cfg.scan_bg_ksize).astype(np.float32)
            ex[..., c] = f[..., c] - bg
        rows = cfg.sky_max_y or f.shape[0]
        et = ex[:rows, :, tgt]
        other = np.maximum(ex[:rows, :, o1], ex[:rows, :, o2])
        m = ((et - other) > cfg.scan_thr) & (other < cfg.dominant_ratio * et) & (et > 0)
        if m.any():
            lab, n = ndimage.label(m, structure=np.ones((3, 3)))
            sizes = ndimage.sum(m, lab, np.arange(1, n + 1))
            good = np.zeros(n + 1, bool); good[1:] = sizes >= cfg.min_comp_area
            kept = good[lab]
            cnt = int(kept.sum())
            if cnt >= cfg.min_pixels:
                ys, xs = np.where(kept)
                hits.append((i, cnt, [int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())]))
        if progress and i % 150 == 0:
            progress(f"color scan frame {i}/{n_frames}")
    return hits


def _fit_bg_window(f, win, exclude=None, deg=3):
    x0, y0, x1, y1 = win
    sub = f[y0:y1, x0:x1].astype(np.float32)
    B, sig = fit_poly_bg(sub, exclude=exclude, deg=deg)
    return sub, B, sig


class _Line:
    pass


def _fit_lines(cap, cfg, first, win, M):
    """Detect faint white star trails that cross the removal mask, using pre-onset frames."""
    t = _CH[cfg.color]; o1, o2 = t[1], t[2]
    x0, y0, x1, y1 = win
    pre_frames = [fi for fi in (first - 1, first - 3, first - 5, first - 8) if fi >= 0]
    if not pre_frames:
        return []
    near_m = ndimage.binary_dilation(M, np.ones((3, 3)), iterations=1)
    pts_all, ws_all, exs_all = [], [], []
    for fi in pre_frames:
        f = read_frame(cap, fi)
        sub, B, sig = _fit_bg_window(f, win)
        ex = sub - B
        W = np.maximum(np.minimum(ex[..., o1], ex[..., o2]), 0)
        score = _chroma(ex, t)
        cand = (W > cfg.restore_thr) & (~near_m) & (score < 1.2)
        ys, xs = np.where(cand)
        if len(xs) == 0:
            continue
        lab, n = ndimage.label(cand, structure=np.ones((3, 3)))
        for i in range(1, n + 1):
            mm = lab[ys, xs] == i
            if mm.sum() < cfg.restore_min_len // 2:
                continue
            P = np.stack([xs[mm], ys[mm]], 1).astype(np.float64)
            ww = W[ys[mm], xs[mm]].astype(np.float64)
            m0 = (P * ww[:, None]).sum(0) / ww.sum()
            Q = (P - m0) * np.sqrt(ww)[:, None]
            _, sv, vt = np.linalg.svd(Q)
            d = vt[0]
            if d[0] < 0:
                d = -d
            nv = np.array([-d[1], d[0]])
            s = (P - m0) @ nv
            t_ = (P - m0) @ d
            if np.abs(s).mean() > 1.6 or t_.max() - t_.min() < cfg.restore_min_len:
                continue
            pts_all.append(P + [x0, y0]); ws_all.append(ww); exs_all.append(ex[ys[mm], xs[mm]])
    if not pts_all:
        return []
    pts = np.vstack(pts_all); wts = np.concatenate(ws_all); exv = np.vstack(exs_all)
    # robust iterative line fit (rejects stray bright pixels)
    keep = np.ones(len(pts), bool)
    m0 = d = None
    for it in range(6):
        P = pts[keep]; ww = wts[keep]
        m0 = (P * ww[:, None]).sum(0) / ww.sum()
        Q = (P - m0) * np.sqrt(ww)[:, None]
        _, _, vt = np.linalg.svd(Q)
        d = vt[0]
        if d[0] < 0:
            d = -d
        nv = np.array([-d[1], d[0]])
        s = (pts - m0) @ nv
        keep = np.abs(s) < (2.5 if it == 0 else 1.5)
        if keep.sum() < 15:
            return []
    tt = (pts[keep] - m0) @ d
    ss = (pts[keep] - m0) @ nv
    # does the line actually pass under the removal mask?
    mys, mxs = np.where(M)
    mp = np.stack([mxs + x0, mys + y0], 1).astype(np.float64)
    ms = (mp - m0) @ nv
    mt = (mp - m0) @ d
    near_line = np.abs(ms) < 2.5
    if not near_line.any():
        return []
    if not ((mt[near_line] > tt.min() - 40) & (mt[near_line] < tt.max() + 40)).any():
        return []
    ln = _Line()
    ln.p0 = m0; ln.d = d; ln.nv = nv
    ln.tmin, ln.tmax = float(tt.min()), float(tt.max())
    # cross-section sigma and band gain from the pre-onset samples
    prof = np.abs(ss) < 2.5
    s2 = ss[prof]; w2 = wts[keep][prof]
    ln.sigma = float(np.clip(np.sqrt((s2 * s2 * w2).sum() / w2.sum()), 0.6, 1.4))
    band = np.abs(ss) < 1.3
    peak = float(np.percentile(w2, 90)) if len(w2) else 1.0
    ln.band_gain = float(np.clip(wts[keep][band].mean() / max(peak, 0.5), 0.25, 1.0))
    # channel ratios of this trail (excess per channel / W)
    exk = exv[keep]
    wk = wts[keep]
    ln.ratios = [float(np.median(exk[:, c] / np.maximum(wk, 1e-3))) for c in range(3)]
    return [ln]


def detect(cap, cfg=None, progress=None):
    """Build a ColorModel: onset/last frames, window, removal mask, trail lines."""
    cfg = _cfg(cfg)
    hits = quick_scan(cap, cfg, progress=progress)
    m = ColorModel()
    m.hits = hits
    if not hits:
        m.onset = None
        return m
    first = hits[0][0]; last = hits[-1][0]
    bx0 = min(h[2][0] for h in hits); bx1 = max(h[2][1] for h in hits)
    by0 = min(h[2][2] for h in hits); by1 = max(h[2][3] for h in hits)
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)); W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    x0 = max(0, bx0 - cfg.margin); x1 = min(W, bx1 + cfg.margin + 1)
    y0 = max(0, by0 - cfg.margin); y1 = min(cfg.sky_max_y or H, by1 + cfg.margin + 1)
    win = (x0, y0, x1, y1)
    t = _CH[cfg.color]
    # frames used for building the mask
    fr = list(range(first, min(first + cfg.weak_frames_after_onset, last + 1), 2)) + list(range(first, last + 1, 15))
    fr = sorted(set(fr))
    core_cnt = np.zeros((y1 - y0, x1 - x0), np.int16)
    weak_cnt = np.zeros_like(core_cnt)
    box_in = np.zeros((y1 - y0, x1 - x0), bool)
    box_in[max(0, by0 - 32 - y0):by1 + 33 - y0, max(0, bx0 - 32 - x0):bx1 + 33 - x0] = True
    near_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * cfg.weak_near + 1, 2 * cfg.weak_near + 1))
    for fi in fr:
        f = read_frame(cap, fi)
        sub, B, sig = _fit_bg_window(f, win)
        ex = sub - B
        score = _chroma(ex, t)
        rs = ndimage.gaussian_filter(score, 0.6)
        core = (rs > cfg.core_thr) & box_in
        lab, n = ndimage.label(core, structure=np.ones((3, 3)))
        if n:
            sizes = ndimage.sum(core, lab, np.arange(1, n + 1))
            good = np.zeros(n + 1, bool); good[1:] = sizes >= 6
            core = good[lab]
        core_cnt += core.astype(np.int16)
        weak_cnt += (ndimage.gaussian_filter(score, 0.8) > cfg.weak_thr).astype(np.int16)
    core_u = core_cnt >= 1
    if not core_u.any():
        m.onset = None
        return m
    # faint red echoes: weak but persistent across frames, close to the core lines
    near = cv2.dilate(core_u.astype(np.uint8), near_k) > 0
    weak_u = (weak_cnt >= cfg.weak_persist) & near
    raw = core_u | weak_u
    lab, n = ndimage.label(raw, structure=np.ones((3, 3)))
    keep = np.zeros(n + 1, bool)
    for i in range(1, n + 1):
        if (lab == i).sum() >= 3:
            keep[i] = True
    raw = keep[lab]
    M = cv2.dilate(raw.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * cfg.dilate_r + 1, 2 * cfg.dilate_r + 1))) > 0
    m.onset, m.last, m.win = first, last, win
    m.M, m.raw, m.alpha = M, raw, ndimage.gaussian_filter(M.astype(np.float32), cfg.feather_sigma)
    m.lines = _fit_lines(cap, cfg, first, win, M) if cfg.restore_trails else []
    return m


def process_color(f, n, model, cfg=None, rng=None, debug=False):
    cfg = _cfg(cfg)
    if model.onset is None or n < model.onset or n > model.last:
        return f, None
    x0, y0, x1, y1 = model.win
    M = model.M
    excl = ndimage.binary_dilation(M, np.ones((3, 3)), iterations=10)
    sub, B, sig = _fit_bg_window(f, model.win, exclude=excl, deg=cfg.poly_deg)
    if rng is None:
        rng = np.random.default_rng(7000 + n)
    nsig = np.array(cfg.noise_sig, np.float32)
    nz = rng.normal(0, 1, size=B.shape).astype(np.float32) * nsig[None, None, :]
    synth = B + nz
    if model.lines:
        t = _CH[cfg.color]; o1, o2 = t[1], t[2]
        exc = sub - B
        W = np.maximum(np.minimum(exc[..., o1], exc[..., o2]), 0)
        yy, xx = np.mgrid[0:y1 - y0, 0:x1 - x0]
        XX = xx + x0; YY = yy + y0
        near_m = ndimage.binary_dilation(M, np.ones((3, 3)), iterations=1)
        for ln in model.lines:
            tt = (XX - ln.p0[0]) * ln.d[0] + (YY - ln.p0[1]) * ln.d[1]
            ss = (XX - ln.p0[0]) * ln.nv[0] + (YY - ln.p0[1]) * ln.nv[1]
            tb = np.arange(np.floor(ln.tmin), np.ceil(ln.tmax) + 0.01, 1.5)
            amp = np.full(len(tb), np.nan)
            for i, tv in enumerate(tb):
                mm = (~near_m) & (np.abs(ss) < 1.3) & (tt >= tv) & (tt < tv + 1.5)
                if mm.sum() >= 2:
                    amp[i] = W[mm].mean()
            ok = ~np.isnan(amp)
            if ok.sum() < 8:
                continue
            ta = tb[ok]; aa = amp[ok]
            if len(aa) >= 3:
                aa = ndimage.uniform_filter1d(aa, 3, mode='nearest')
            gap = M & (np.abs(ss) <= 2.6) & (tt > ta.min() - 1) & (tt < ta.max() + 2)
            if not gap.any():
                continue
            A = np.interp(tt[gap], ta + 0.75, aa) / ln.band_gain
            prof = np.exp(-(ss[gap] ** 2) / (2 * ln.sigma ** 2))
            val = (A * prof).astype(np.float32)
            for c in range(3):
                synth[..., c][gap] += val * ln.ratios[c]
    res = model.alpha[..., None] * synth + (1 - model.alpha[..., None]) * sub
    out = f.copy()
    out[y0:y1, x0:x1] = np.clip(res + 0.5, 0, 255).astype(np.uint8)
    if debug:
        return out, dict(B=B, sigma=sig)
    return out, dict(mask_px=int(M.sum()))

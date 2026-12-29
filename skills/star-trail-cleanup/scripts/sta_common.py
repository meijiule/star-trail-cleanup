"""Shared helpers for the star-trail-cleanup toolkit (OpenCV + NumPy + SciPy)."""
import cv2
import numpy as np
from scipy import ndimage


def lum(f):
    """Luma (0..255 float32) of a BGR uint8/float frame."""
    f = f.astype(np.float32)
    return 0.114 * f[..., 0] + 0.587 * f[..., 1] + 0.299 * f[..., 2]


def poly_design(u, v, deg=3):
    cols = [np.ones_like(u), u, v, u * u, u * v, v * v]
    if deg >= 3:
        cols += [u ** 3, u * u * v, u * v * v, v ** 3]
    if deg >= 4:
        cols += [u ** 4, u ** 3 * v, u * u * v * v, u * v ** 3, v ** 4]
    return np.stack(cols, axis=-1)


def fit_poly_bg(sub, exclude=None, deg=3, iters=5, clip_k=2.5):
    """Robust 2D polynomial background fit, per channel.

    sub: (H, W, 3) float array (window crop).
    exclude: optional (H, W) bool mask of pixels to ignore (e.g. the hole + glow).
    Thin bright structures (star trails) in the fit region are rejected by a
    Cauchy IRLS loop.  Returns (B, sigma): fitted background (H, W, 3) float32
    and the per-channel robust residual scale used as grain sigma.
    """
    h, w = sub.shape[:2]
    sub = sub.astype(np.float64)
    yy, xx = np.mgrid[0:h, 0:w]
    u = (xx - w / 2.0) / (w / 2.0)
    v = (yy - h / 2.0) / (h / 2.0)
    sel = np.ones((h, w), bool) if exclude is None else ~exclude
    A = poly_design(u[sel], v[sel], deg)
    Y = sub[sel]
    wgt = np.ones(len(Y))
    sig = np.ones(3)
    coef = None
    for _ in range(iters):
        Aw = A * wgt[:, None]
        coef, *_ = np.linalg.lstsq(Aw.T @ A, Aw.T @ Y, rcond=None)
        R = Y - A @ coef
        sig = np.array([1.4826 * np.median(np.abs(R[:, c] - np.median(R[:, c]))) for c in range(3)])
        wgt = (1.0 / (1.0 + (R / (clip_k * sig[None, :] + 1e-6)) ** 2)).min(axis=1)
    B = (poly_design(u.ravel(), v.ravel(), deg) @ coef).reshape(h, w, 3).astype(np.float32)
    return B, sig


def read_frame(cap, idx):
    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
    ok, f = cap.read()
    if not ok:
        raise RuntimeError(f"cannot read frame {idx}")
    return f


def open_video(path):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {path}")
    return cap


def video_info(cap):
    return dict(
        frames=int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT))),
        fps=float(cap.get(cv2.CAP_PROP_FPS)),
        width=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
        height=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
    )


def fmt_fps(fps):
    """29.97 -> '30000/1001' so ffmpeg keeps the exact source rate."""
    cands = {"29.97": "30000/1001", "23.976": "24000/1001", "59.94": "60000/1001", "119.88": "120000/1001"}
    for k, v in cands.items():
        if abs(fps - float(k)) < 0.02:
            return v
    return f"{fps:.6f}".rstrip("0").rstrip(".")


def ellipse(k):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))


def ring_noise_sigma(f, x0, y0, x1, y1):
    """Grain sigma per channel (BGR) from a clean patch via high-pass MAD."""
    p = f[y0:y1, x0:x1].astype(np.float32)
    out = []
    for c in range(3):
        hv = p[..., c] - cv2.GaussianBlur(p[..., c], (0, 0), 2.5)
        out.append(float(np.median(np.abs(hv - np.median(hv))) * 1.4826))
    return np.array(out, np.float32)

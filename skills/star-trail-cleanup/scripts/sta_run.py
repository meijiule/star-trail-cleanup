"""Orchestrator: run the enabled cleaning stages on a video and encode the result.

    python sta_run.py --video IN.AVI --out OUT.mp4 --config config.json [--start 0] [--end N]

config.json sections (all optional):
    "sky":    SkyConfig fields     -> remove one thick bright trail (moon / laser)
    "bottom": BottomConfig fields  -> remove dynamic foreground trails (car lights)
    "color":  ColorConfig fields   -> remove thin coloured beacon trails (red/green/blue)
    "encode": ffmpeg/libx264 options (crf, preset, tune, pix_fmt, colorspace)

Frames are streamed through the stages and piped to ffmpeg (no intermediate files).
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cv2
import numpy as np

import sta_common as sc
import sta_clean_sky as sky
import sta_clean_bottom as bottom
import sta_clean_color as color

DEFAULT_ENCODE = dict(crf=14, preset="slow", tune="grain", pix_fmt="yuvj420p",
                      colorspace="bt470bg", keyint=60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=0, help="exclusive; 0 = until the last frame")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    cfg = json.load(open(a.config, encoding="utf-8"))
    cap = sc.open_video(a.video)
    info = sc.video_info(cap)
    end = a.end or info["frames"]
    enc = dict(DEFAULT_ENCODE)
    enc.update(cfg.get("encode") or {})

    log = (lambda *x: None) if a.quiet else (lambda *x: print(*x, flush=True))

    # ---- stage preparation (reads the source video once) ----
    use_sky = bool(cfg.get("sky"))
    use_bottom = bool(cfg.get("bottom"))
    use_color = bool(cfg.get("color"))
    bmodel = cmodel = None
    if use_bottom:
        log("preparing bottom clean-plate model ...")
        bmodel = bottom.prepare(cap, cfg["bottom"], progress=log)
        log(f"  dynamic region top row = {bmodel.top}, seed_min_y = {bmodel.seed_min_y}, water_min_y = {bmodel.water_min_y}")
    if use_color:
        log("detecting coloured trails ...")
        cmodel = color.detect(cap, cfg["color"], progress=log)
        log(f"  contaminated frames: {cmodel.onset}..{cmodel.last}, mask px = {int(cmodel.M.sum()) if cmodel.onset is not None else 0}, restored trail lines = {len(cmodel.lines) if cmodel.onset is not None else 0}")

    # ---- encoder ----
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{info['width']}x{info['height']}",
        "-r", sc.fmt_fps(info["fps"]), "-i", "-",
        "-vf", f"scale=in_range=full:out_range=full:out_color_matrix=bt601:in_color_matrix=bt601,format={enc['pix_fmt']}",
        "-c:v", "libx264", "-preset", str(enc["preset"]), "-crf", str(enc["crf"]), "-tune", str(enc["tune"]),
        "-x264-params", f"keyint={enc['keyint']}:min-keyint={max(1, enc['keyint'] // 2)}",
        "-color_range", "pc", "-colorspace", enc["colorspace"], "-color_primaries", "bt470bg", "-color_trc", "bt709",
        "-movflags", "+faststart", "-an", a.out,
    ]
    encp = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    # ---- main loop ----
    cap.set(cv2.CAP_PROP_POS_FRAMES, a.start)
    t0 = time.time()
    for n in range(a.start, end):
        ok, f = cap.read()
        if not ok:
            log(f"read failed at frame {n}")
            break
        if use_sky:
            f, _ = sky.process_sky(f, cfg["sky"], rng=np.random.default_rng(1000 + n))
        if use_bottom:
            f, _ = bottom.process_bottom(f, bmodel, cfg["bottom"])
        if use_color:
            f, _ = color.process_color(f, n, cmodel, cfg["color"], rng=np.random.default_rng(7000 + n))
        encp.stdin.write(np.ascontiguousarray(f).tobytes())
        if (n - a.start) % 50 == 0:
            el = time.time() - t0
            log(f"frame {n} ({el:.0f}s, {(n - a.start + 1) / max(el, 1e-3):.2f} fps)")
    encp.stdin.close()
    rc = encp.wait()
    log(f"done. ffmpeg exit {rc}, {time.time() - t0:.0f}s -> {a.out}")
    if rc != 0:
        sys.exit(rc)


if __name__ == "__main__":
    main()

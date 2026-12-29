"""Probe + calibrate a star-trail timelapse video before cleaning.

    python sta_analyze.py --video IN.AVI [--out-dir DIR]

Reports:
  * basic info (frames / fps / size) and whether the video behaves like a
    running "max / lighten" stack (everything only gets brighter over time)
  * the dynamic foreground region (bottom rows that change over time) -> `bottom.top`
  * any thick very bright trail in the sky (moon / laser) -> enables `sky`
  * any strongly coloured thin trails in the sky (aircraft beacons) -> enables `color`
Also writes an overlay PNG + JSON report into --out-dir for visual inspection.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cv2
import numpy as np

import sta_common as sc
from sta_common import lum, read_frame, ellipse


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--out-dir", default="sta_analyze")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    cap = sc.open_video(a.video)
    info = sc.video_info(cap)
    n = info["frames"]; H = info["height"]; W = info["width"]
    print(f"video: {W}x{H} {n} frames @ {info['fps']:.3f} fps")
    report = dict(info=info)

    f0 = read_frame(cap, 0)
    L0 = lum(f0)
    mid = read_frame(cap, n // 2)
    last = read_frame(cap, n - 1)
    # ---- cumulative stack check (sky part only: rows < 0.75 H) ----
    top = int(H * 0.75)
    d = lum(last)[:top] - L0[:top]
    brighter = float((d > 20).mean()); darker = float((d < -20).mean())
    report["cumulative"] = dict(brighter_frac=round(brighter, 4), darker_frac=round(darker, 4),
                                verdict="cumulative-max-stack" if brighter > 4 * max(darker, 1e-4) else "not-cumulative")
    print(f"cumulative check (upper 75%): brighter>20: {brighter:.3f}  darker<-20: {darker:.3f}  -> {report['cumulative']['verdict']}")

    # ---- dynamic map (bottom region) ----
    dyn_max = np.zeros((H, W), np.float32)
    for i in range(0, n, max(1, n // 120)):
        f = read_frame(cap, i)
        dyn_max = np.maximum(dyn_max, lum(f) - L0)
    dyn = dyn_max > 15
    rows = dyn.mean(axis=1)
    # the foreground is the bottom-anchored block of rows with dynamic coverage
    r = H - 1
    while r > 0 and rows[r - 1] > 0.0003:
        r -= 1
    dyn_top = r if rows[H - 1] > 0.02 and (H - 1 - r) > 8 else None
    report["dynamic"] = dict(top_row=dyn_top, frac_below_top=float(dyn[dyn_top:].mean()) if dyn_top else 0.0,
                             suggested_bottom_top=max(0, dyn_top - 16) if dyn_top else None)
    print(f"dynamic foreground: top row {dyn_top}, coverage below = {report['dynamic']['frac_below_top']:.2f}, suggested bottom.top = {report['dynamic']['suggested_bottom_top']}")
    # overlay image
    vis = f0.copy()
    vis[dyn] = (vis[dyn] * 0.4 + np.array([0, 0, 255]) * 0.6).astype(np.uint8)
    if dyn_top:
        cv2.line(vis, (0, dyn_top), (W, dyn_top), (0, 255, 255), 2)
    cv2.imwrite(os.path.join(a.out_dir, "dynamic_overlay.png"), cv2.resize(vis, (W // 2, H // 2)))

    # ---- thick bright trail scan (sky) ----
    sky_rows = (dyn_top - 10) if dyn_top else int(H * 0.78)
    k = ellipse(11)
    hits = []
    for i in range(0, n, max(1, n // 60)):
        f = read_frame(cap, i)
        L = lum(f)[:sky_rows]
        er = cv2.erode((L > 110).astype(np.uint8), k)
        nn, lab, stats, cent = cv2.connectedComponentsWithStats(er)
        for j in range(1, nn):
            if stats[j, 4] >= 6:
                hits.append(dict(frame=i, area=int(stats[j, 4]),
                                 bbox=[int(stats[j, 0]), int(stats[j, 0] + stats[j, 2]), int(stats[j, 1]), int(stats[j, 1] + stats[j, 3])]))
    report["thick_trail"] = dict(frames_found=len(hits), first=hits[0] if hits else None, last=hits[-1] if hits else None)
    if hits:
        print(f"thick bright trail (sky): found in {len(hits)} sampled frames, first frame {hits[0]['frame']} area {hits[0]['area']}, last frame {hits[-1]['frame']} bbox {hits[-1]['bbox']}")
    else:
        print("thick bright trail (sky): none detected")

    # ---- coloured beacon-trail scan (single pass, all 3 targets) ----
    targets = {"R": (2, 0, 1), "G": (1, 0, 2), "B": (0, 1, 2)}
    acc = {c: dict(frames=0, first=None, last=None, bbox=None) for c in targets}
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    for i in range(n):
        ok, f = cap.read()
        if not ok:
            break
        if i % 2 != 0 and i not in (0, n - 1):
            continue
        ex = np.empty(f.shape, np.float32)
        for c in range(3):
            bg = cv2.medianBlur(np.ascontiguousarray(f[..., c]), 31).astype(np.float32)
            ex[..., c] = f[..., c] - bg
        for name, (t, o1, o2) in targets.items():
            et = ex[:sky_rows, :, t]
            other = np.maximum(ex[:sky_rows, :, o1], ex[:sky_rows, :, o2])
            m = ((et - other) > 18) & (other < 0.45 * et) & (et > 0)
            if m.sum() < 30:
                continue
            nn, lab = cv2.connectedComponents(m.astype(np.uint8), connectivity=8)
            sizes = np.bincount(lab.ravel(), minlength=nn)
            good = sizes >= 30
            good[0] = False
            kept = good[lab]
            if kept.sum() >= 80:
                ys, xs = np.where(kept)
                bb = [int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())]
                d_ = acc[name]
                d_["frames"] += 1
                d_["first"] = i if d_["first"] is None else d_["first"]
                d_["last"] = i
                d_["bbox"] = bb if d_["bbox"] is None else [min(d_["bbox"][0], bb[0]), max(d_["bbox"][1], bb[1]), min(d_["bbox"][2], bb[2]), max(d_["bbox"][3], bb[3])]
    report["colored_trails"] = {k: v for k, v in acc.items() if v["frames"]}
    if report["colored_trails"]:
        for k, v in report["colored_trails"].items():
            print(f"coloured trail {k}: {v['frames']} sampled frames, onset ~frame {v['first']}, last ~frame {v['last']}, bbox {v['bbox']}")
    else:
        print("coloured trails: none detected")

    with open(os.path.join(a.out_dir, "analyze_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"report + overlay written to {a.out_dir}/")


if __name__ == "__main__":
    main()

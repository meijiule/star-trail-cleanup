"""Post-encode verification of a cleaned star-trail timelapse.

    python sta_verify.py --video OUT.mp4 [--config config.json] [--src SRC.AVI] [--out-dir DIR]

Checks (when the matching stage is enabled in the config):
  * sky   : the thick bright trail is no longer detected in the output
  * color : no frames with coloured-trail pixels remain
  * bottom: the lower region no longer brightens vs frame 0 (no dynamic trails)
Always: temporal smoothness (no sudden brightness pops), contact sheet, and
(before | after) crops against the source when --src is given.
Writes verify_report.json + contact_sheet.jpg into --out-dir.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cv2
import numpy as np

import sta_common as sc
import sta_clean_sky as sky
import sta_clean_color as color


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default="")
    ap.add_argument("--src", default="")
    ap.add_argument("--out-dir", default="sta_verify")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    cfg = json.load(open(a.config, encoding="utf-8")) if a.config else {}
    cap = sc.open_video(a.video)
    info = sc.video_info(cap)
    n = info["frames"]; H = info["height"]; W = info["width"]
    report = dict(info=info, checks={})
    ok_all = True

    # ---- full decode: luminance smoothness track ----
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    means_sky, means_bot, diffs = [], [], []
    prev = None
    first_f = last_f = None
    for i in range(n):
        ok, f = cap.read()
        if not ok:
            break
        L = sc.lum(f)
        if first_f is None:
            first_f = f.copy()
        last_f = f
        means_sky.append(float(L[int(H * 0.05):int(H * 0.70)].mean()))
        means_bot.append(float(L[int(H * 0.80):].mean()))
        if prev is not None:
            diffs.append(float(np.abs(L - prev).mean()))
        prev = L
    means_sky = np.array(means_sky); means_bot = np.array(means_bot); diffs = np.array(diffs)
    dsky = np.abs(np.diff(means_sky)); dbot = np.abs(np.diff(means_bot))
    msky, mbot = float(np.median(dsky)), float(np.median(dbot))
    flag_sky = [(int(i + 1), round(float(v), 2)) for i, v in enumerate(dsky) if v > max(1.0, 6 * msky + 0.05)]
    flag_bot = [(int(i + 1), round(float(v), 2)) for i, v in enumerate(dbot) if v > max(0.8, 6 * mbot + 0.05)]
    report["smoothness"] = dict(median_dsky=round(msky, 3), median_dbot=round(mbot, 3), flagged_sky=flag_sky[:10], flagged_bottom=flag_bot[:10])
    print(f"temporal smoothness: median |d mean-lum| sky {msky:.3f} bottom {mbot:.3f}; flagged jumps sky={flag_sky[:5]} bottom={flag_bot[:5]}")
    if flag_sky or flag_bot:
        ok_all = False

    # ---- sky stage: thick trail should be gone ----
    if cfg.get("sky"):
        hit = 0; checked = 0
        for i in range(0, n, max(1, n // 40)):
            f = sc.read_frame(cap, i)
            T, _ = sky.detect_trail(f, cfg["sky"])
            checked += 1
            if T is not None:
                hit += 1
        report["checks"]["sky_trail_remaining_frames"] = f"{hit}/{checked}"
        print(f"sky check: thick trail detected in {hit}/{checked} sampled frames (expect 0)")
        if hit: ok_all = False

    # ---- color stage: coloured trails should be gone ----
    if cfg.get("color"):
        hits = color.quick_scan(cap, cfg["color"])
        report["checks"]["color_hits_remaining"] = len(hits)
        print(f"color check: {len(hits)} frames with coloured-trail pixels remain (expect 0)")
        if hits: ok_all = False

    # ---- bottom stage: lower region should be static (vs frame 0) ----
    if cfg.get("bottom") and first_f is not None:
        top = (cfg["bottom"] or {}).get("top", 0) or int(H * 0.78)
        d = sc.lum(last_f)[top:] - sc.lum(first_f)[top:]
        frac = float((d > 30).mean())
        report["checks"]["bottom_brightened_frac_vs_frame0"] = round(frac, 4)
        print(f"bottom check: fraction of lower region brightening >30 vs frame 0 = {frac:.4f} (expect ~0)")
        if frac > 0.02: ok_all = False

    report["verdict"] = "PASS" if ok_all else "REVIEW"

    # ---- contact sheet ----
    tiles = []
    for i in np.linspace(0, n - 1, 12).astype(int):
        f = sc.read_frame(cap, int(i))
        t = cv2.resize(f, (480, 270), interpolation=cv2.INTER_AREA)
        cv2.putText(t, f"f{i}", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        tiles.append(t)
    rows = [np.hstack(tiles[k:k + 4]) for k in range(0, 12, 4)]
    cv2.imwrite(os.path.join(a.out_dir, "contact_sheet.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 90])

    # ---- before / after crops ----
    if a.src:
        scap = sc.open_video(a.src)
        idxs = sorted(set([n - 1, n // 2]))
        if cfg.get("color"):
            shits = color.quick_scan(scap, cfg["color"])
            if shits:
                idxs = sorted(set(idxs + [max(0, shits[0][0] - 1), min(n - 1, shits[0][0] + 1)]))
        rows = []
        for i in idxs:
            if i < 0 or i >= n:
                continue
            fs = sc.read_frame(scap, i); fo = sc.read_frame(cap, i)
            if cfg.get("color"):
                cx0, cx1 = int(W * 0.80), W; cy0, cy1 = int(H * 0.40), int(H * 0.66)
            else:
                cx0, cx1, cy0, cy1 = 0, W, int(H * 0.72), H
            A = fs[cy0:cy1, cx0:cx1]; B_ = fo[cy0:cy1, cx0:cx1]
            sep = np.full((A.shape[0], 4, 3), 255, np.uint8)
            r = np.hstack([A, sep, B_])
            r = cv2.resize(r, (900, int(900 * r.shape[0] / r.shape[1])))
            rows.append(r)
        if rows:
            cv2.imwrite(os.path.join(a.out_dir, "before_after.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 92])

    with open(os.path.join(a.out_dir, "verify_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"VERDICT: {report['verdict']}  (report + contact sheet in {a.out_dir}/)")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()

"""
Rep detection from hip height.

In plain English:
  1. Take the hip's height on every frame (from landmarks.json).
  2. Smooth it with a short moving average so tiny jitters don't matter.
     The window size comes from squat_skill.yaml -> app_settings.jitter_window_frames.
  3. Find the lifter's standing height: the highest the hip gets
     (a low percentile of the hip's position, so one odd frame can't fool it).
  4. Use the lifter's thigh length (hip-to-knee distance) as a ruler, so the
     rules work whatever the video size or camera distance.
  5. A rep is counted only when the hip drops MORE than rep_min_drop_thighs
     thigh lengths below standing. Small wobbles, shifting feet and bar
     re-racking never get that deep, so they are ignored.
  6. For each deep dip:
       - bottom = the frame where the smoothed hip is lowest;
       - start  = the last frame before the dip where the lifter is standing
                  (hip within rep_standing_tolerance_thighs of standing height);
       - end    = the first frame after the dip where the lifter is standing again.
     If there is no standing frame before AND after (e.g. the video starts or
     ends mid-squat), or the hip is missing during the rep, it is NOT counted;
     it is listed under "not_counted" with the reason. We never guess.

The smoothing window and both rep thresholds are read from
squat_skill.yaml -> app_settings (labelled there as app assumptions).

Frame numbers in reps.json are called frame_index_from_0: the first frame
of the video is 0. The page shows frame_index_from_0 + 1.

No angles, depth or judgements are calculated here.
"""

import json
import math
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = ROOT / "squat_skill.yaml"

# APP ASSUMPTIONS kept here (not from the reference document):
STANDING_PERCENTILE = 5      # standing height = 5th percentile of hip height (highest positions)
MAX_MISSING_FRACTION = 0.2   # give up if the hip is missing on more than 20% of frames


def read_settings() -> dict:
    """Read the rep settings from squat_skill.yaml -> app_settings (read-only)."""
    with open(SKILL_PATH, "r", encoding="utf-8") as f:
        s = yaml.safe_load(f)["app_settings"]
    return {
        "window": int(s["jitter_window_frames"]),
        "min_drop": float(s["rep_min_drop_thighs"]),
        "standing_tol": float(s["rep_standing_tolerance_thighs"]),
    }


def smooth(values, window):
    """Centred moving average that skips missing values (None)."""
    half = window // 2
    out = []
    for i in range(len(values)):
        chunk = [v for v in values[max(0, i - half): i + half + 1] if v is not None]
        out.append(sum(chunk) / len(chunk) if chunk and values[i] is not None else None)
    return out


def percentile(sorted_vals, pct):
    k = (len(sorted_vals) - 1) * pct / 100
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def find_reps(landmarks_path: Path, out_path: Path) -> dict:
    lm = json.loads(landmarks_path.read_text(encoding="utf-8"))
    W, H = lm["video"]["width"], lm["video"]["height"]
    frames = lm["frames"]
    n = len(frames)
    settings = read_settings()
    window = settings["window"]
    min_drop = settings["min_drop"]
    standing_tol = settings["standing_tol"]

    def usable(p):
        return p["status"] in ("observed", "estimated") and p["x"] is not None

    # Hip height in pixels from the top of the picture (bigger number = lower hip).
    hip_y = [f["points"]["hip"]["y"] * H if usable(f["points"]["hip"]) else None for f in frames]
    thighs = sorted(
        math.hypot((f["points"]["hip"]["x"] - f["points"]["knee"]["x"]) * W,
                   (f["points"]["hip"]["y"] - f["points"]["knee"]["y"]) * H)
        for f in frames if usable(f["points"]["hip"]) and usable(f["points"]["knee"])
    )

    result = {
        "about": "Repetitions found from the hip's height over time. frame_index_from_0 counts the video's "
                 "first frame as 0; the page shows frame_index_from_0 + 1. "
                 "No angles, depth or judgements are included.",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "method": {
            "signal": "hip height (y) of the chosen body side, from landmarks.json (observed or estimated points only)",
            "smoothing": f"centred moving average over {window} frames",
            "smoothing_source": "squat_skill.yaml -> app_settings.jitter_window_frames",
            "ruler": "thigh length = median hip-to-knee distance in pixels",
            "standing_height": f"{STANDING_PERCENTILE}th percentile of smoothed hip height (the highest the hip gets)",
            "rep_rule": f"the smoothed hip drops more than {min_drop} thigh lengths below standing height",
            "bottom_rule": "frame where the smoothed hip is lowest within the dip",
            "start_end_rule": f"last/first frame before/after the dip where the hip is within "
                              f"{standing_tol} thigh lengths of standing height",
            "thresholds_source": "squat_skill.yaml -> app_settings.rep_min_drop_thighs and "
                                 "app_settings.rep_standing_tolerance_thighs (app_assumption, not from the document)",
            "min_drop_thighs": min_drop,
            "standing_tolerance_thighs": standing_tol,
        },
        "fps": lm["video"]["fps"],
        "rep_count": 0,
        "reps": [],
        "not_counted": [],
        "message": "",
        "signal": {},
    }

    def done(message):
        result["message"] = message
        out_path.write_text(json.dumps(result, indent=1), encoding="utf-8")
        return result

    missing = sum(v is None for v in hip_y)
    if n == 0 or missing / n > MAX_MISSING_FRACTION or not thighs:
        return done("No clear repetitions found in this video. The hip could not be seen on enough frames.")

    thigh = thighs[len(thighs) // 2]
    ys = smooth(hip_y, window)
    standing = percentile(sorted(v for v in ys if v is not None), STANDING_PERCENTILE)
    drop = [None if v is None else (v - standing) / thigh for v in ys]   # in thigh lengths, + = lower

    result["thigh_length_px"] = round(thigh, 1)
    result["standing_hip_y_px"] = round(standing, 1)
    result["signal"] = {
        "about": "Smoothed hip drop below standing height, in thigh lengths, one value per frame, listed in frame_index_from_0 order (null = hip missing).",
        "drop_thighs": [None if d is None else round(d, 3) for d in drop],
    }

    def t(i):
        return frames[i]["time_s"]

    def mark(i):
        return {"frame_index_from_0": i, "time_s": t(i)}

    # Walk through the frames and collect each "deep" stretch (hip lower than the rep threshold).
    i = 0
    while i < n:
        if drop[i] is None or drop[i] <= min_drop:
            i += 1
            continue
        deep_start = i
        while i < n and drop[i] is not None and drop[i] > min_drop:
            i += 1
        deep_end = i - 1

        # Widen to where the lifter was standing before and after.
        s = deep_start
        while s >= 0 and drop[s] is not None and drop[s] > standing_tol:
            s -= 1
        e = deep_end
        while e < n and drop[e] is not None and drop[e] > standing_tol:
            e += 1
        bottom = max(range(deep_start, deep_end + 1), key=lambda k: drop[k])

        reason = None
        if s < 0:
            reason = "the video starts before the lifter is standing"
        elif e >= n:
            reason = "the video ends before the lifter stands back up"
        elif drop[s] is None or drop[e] is None:
            reason = "the hip could not be seen during part of this movement"

        if reason:
            result["not_counted"].append({"bottom": mark(bottom), "reason": reason})
            # Skip the whole movement (including any frames where the hip is
            # missing) up to the next time the lifter is clearly standing.
            while e < n and (drop[e] is None or drop[e] > standing_tol):
                e += 1
        else:
            result["reps"].append({
                "rep": len(result["reps"]) + 1,
                "start": mark(s),
                "bottom": mark(bottom),
                "end": mark(e),
                "duration_s": round(t(e) - t(s), 3),
            })
        # Carry on after this rep's end (two dips with no standing in between are one movement).
        i = max(i, e + 1)

    result["rep_count"] = len(result["reps"])
    if result["rep_count"] == 0:
        return done("No clear repetitions found in this video.")
    word = "rep" if result["rep_count"] == 1 else "reps"
    return done(f"{result['rep_count']} {word} found.")

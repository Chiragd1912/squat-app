"""
Measurements for each rep. MEASUREMENT ONLY, NOT A JUDGEMENT.

In plain English, for every rep found in reps.json:
  1. Depth: how far the hip dot is above (+) or below (-) the knee dot,
     in thigh lengths, at the lowest hip point within 5 frames of the bottom.
  2. Back angle: angle of the shoulder-to-hip line above horizontal, at the
     bottom. Not measured if the shoulder is hidden behind the bar.
  3. Bar drift: the furthest the bar moves sideways from where it was at the
     start of the rep, in thigh lengths.
  4. Bar vs midfoot: how far the bar is in front of (+, towards the toes) or
     behind (-, towards the heel) the middle of the foot, in foot lengths,
     at the bottom.
  5. Knee vs toe: how far the knee is in front of (+) or behind (-) the toe,
     in foot lengths, at the bottom.
  6. Noise: how much the hip and knee dots jump around near the bottom.

Rules:
  - Every point a measurement needs must be "observed" (seen by the pose
    model with visibility at or above the threshold) and, for the shoulder,
    not hidden behind the bar. "estimated", "missing" or hidden points make
    the measurement "not_measurable", with the reason. The bar must be
    "tracked" (not "lost") on every frame it is needed.
  - Every result says which frame(s) and which points were used, and the
    status of each point on each of those frames.

Frame numbers are frame_index_from_0 (first frame = 0). The page shows them + 1.
Distances are worked out in pixels, so the picture's width and height are
treated fairly, then divided by a body-based ruler.
"""

import json
import math
import time
from pathlib import Path

# From the slice-5 instructions: depth uses the lowest hip point within this
# many frames either side of the rep's bottom frame. The noise estimate uses
# the same window around the bottom.
SEARCH_FRAMES = 5


def compute(folder: Path) -> dict:
    lm = json.loads((folder / "landmarks.json").read_text(encoding="utf-8"))
    reps = json.loads((folder / "reps.json").read_text(encoding="utf-8"))
    bar_path = folder / "bar.json"
    bar = json.loads(bar_path.read_text(encoding="utf-8")) if bar_path.exists() else None
    # You chose "No barbell in this video": nothing can be hidden behind a bar.
    no_bar = (folder / "no_bar.json").exists()
    if no_bar:
        bar = None
    no_bar_words = 'no bar tracked (you chose "No barbell in this video")'

    W, H = lm["video"]["width"], lm["video"]["height"]
    frames = lm["frames"]
    n = len(frames)

    def pt(i, name):
        return frames[i]["points"][name]

    def px(i, name):
        p = pt(i, name)
        return (p["x"] * W, p["y"] * H)

    def observed(i, name):
        return pt(i, name)["status"] == "observed"

    def hidden(i, name):
        return bool(bar) and name in bar["frames"][i]["hidden_behind_bar"]

    def status(i, name):
        if hidden(i, name):
            return f"hidden behind the bar ({pt(i, name)['status']} by the pose model)"
        return pt(i, name)["status"]

    def dist(a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1])

    # ---- Rulers (from observed frames across the whole video) --------------
    def median(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2] if vals else None

    thigh = median(dist(px(i, "hip"), px(i, "knee")) for i in range(n)
                   if observed(i, "hip") and observed(i, "knee"))
    foot = median(dist(px(i, "heel"), px(i, "toe")) for i in range(n)
                  if observed(i, "heel") and observed(i, "toe"))
    # Which way the lifter faces: the side the toes point to.
    toe_minus_heel = median(px(i, "toe")[0] - px(i, "heel")[0] for i in range(n)
                            if observed(i, "heel") and observed(i, "toe"))
    facing = None if toe_minus_heel is None else ("right" if toe_minus_heel > 0 else "left")
    forward = 1 if facing == "right" else -1   # turns "x to the right" into "towards the toes"

    def frame_info(i):
        return {"frame_index_from_0": i, "time_s": frames[i]["time_s"]}

    def used(i, names):
        return [{"point": nm, "frame_index_from_0": i, "status": status(i, nm)} for nm in names]

    def not_measurable(name, unit, i, names, reason, extra=None):
        out = {"name": name, "result": "not_measurable", "value": None, "unit": unit,
               **frame_info(i), "points_used": used(i, names), "reason": reason}
        if extra:
            out.update(extra)
        return out

    def first_problem(i, names):
        """Reason why a point is unusable on frame i, or None."""
        for nm in names:
            if hidden(i, nm):
                return f"{nm} hidden behind the bar"
            if not observed(i, nm):
                return f"{nm} is {pt(i, nm)['status']}, not observed"
        return None

    def bar_tracked(i):
        return bool(bar) and bar["frames"][i]["status"] == "tracked"

    def bar_px(i):
        b = bar["frames"][i]
        return (b["x"] * W, b["y"] * H)

    def bar_point(i):
        if not bar:
            st = "not tracked (no barbell in this video)" if no_bar else "not tracked (no plate click yet)"
        else:
            st = bar["frames"][i]["status"]
        return {"point": "bar (plate centre)", "frame_index_from_0": i, "status": st}

    def front_words(value, subject, reference):
        """e.g. 'bar is 0.10 foot-lengths in front of midfoot (towards the toes)'."""
        if round(value, 2) == 0:
            return f"{subject} is level with {reference}"
        where = "in front of" if value > 0 else "behind"
        toward = "towards the toes" if value > 0 else "towards the heel"
        return f"{subject} is {abs(value):.2f} foot-lengths {where} {reference} ({toward})"

    results = []
    for rep in reps["reps"]:
        b = rep["bottom"]["frame_index_from_0"]
        lo, hi = max(0, b - SEARCH_FRAMES), min(n - 1, b + SEARCH_FRAMES)
        m = {}

        # 1. Depth ---------------------------------------------------------
        unit = "thigh lengths (+ = hip above knee, - = hip below knee)"
        hip_frames = [i for i in range(lo, hi + 1) if observed(i, "hip")]
        if thigh is None:
            m["depth"] = not_measurable("Depth", unit, b, ["hip", "knee"],
                                        "no frame with both hip and knee observed, so no thigh length")
        elif not hip_frames:
            m["depth"] = not_measurable("Depth", unit, b, ["hip", "knee"],
                                        f"hip not observed on any frame within {SEARCH_FRAMES} frames of the bottom")
        else:
            d = max(hip_frames, key=lambda i: px(i, "hip")[1])   # lowest hip = biggest y
            problem = first_problem(d, ["hip", "knee"])
            if problem:
                m["depth"] = not_measurable("Depth", unit, d, ["hip", "knee"], problem)
            else:
                value = (px(d, "knee")[1] - px(d, "hip")[1]) / thigh
                if round(value, 2) == 0:
                    words = "hip is level with the knee dot"
                else:
                    words = f"hip is {abs(value):.2f} thigh-lengths {'above' if value > 0 else 'below'} the knee dot"
                m["depth"] = {
                    "name": "Depth", "result": "measured", "value": round(value, 3), "unit": unit,
                    "plain_words": words, **frame_info(d), "points_used": used(d, ["hip", "knee"]),
                    "how": f"(knee height - hip height) / thigh length, on the frame with the lowest observed hip "
                           f"within {SEARCH_FRAMES} frames of the rep's bottom frame ({b})",
                }

        # 2. Back angle ----------------------------------------------------
        unit = "degrees above horizontal"
        problem = first_problem(b, ["shoulder", "hip"])
        if not problem and not bar and not no_bar:
            problem = "the bar has not been tracked, so it is unknown whether the shoulder is hidden behind it"
        if problem:
            m["back_angle"] = not_measurable("Back angle", unit, b, ["shoulder", "hip"], problem)
        else:
            sx, sy = px(b, "shoulder")
            hx, hy = px(b, "hip")
            angle = math.degrees(math.atan2(abs(hy - sy), abs(sx - hx)))
            m["back_angle"] = {
                "name": "Back angle", "result": "measured", "value": round(angle, 1), "unit": unit,
                "plain_words": f"the shoulder-to-hip line is {angle:.1f} degrees above horizontal",
                **frame_info(b), "points_used": used(b, ["shoulder", "hip"]),
                "how": "angle of the line from hip to shoulder against horizontal, on the rep's bottom frame",
            }

        # 3. Bar drift -----------------------------------------------------
        unit = "thigh lengths"
        s, e = rep["start"]["frame_index_from_0"], rep["end"]["frame_index_from_0"]
        lost = [i for i in range(s, e + 1) if not bar_tracked(i)]
        drift_points = [{"point": "bar (plate centre)", "frames_index_from_0": [s, e],
                         "status": ("not tracked (no barbell in this video)" if no_bar else
                                    "not tracked (no plate click yet)" if not bar else
                                    f"tracked on {e - s + 1 - len(lost)} of {e - s + 1} frames")}]
        if not bar or lost or thigh is None:
            reason = (no_bar_words if no_bar else "the bar has not been tracked yet" if not bar else
                      f"bar lost on {len(lost)} frame(s) of this rep" if lost else "no thigh length")
            m["bar_drift"] = {"name": "Bar drift", "result": "not_measurable", "value": None, "unit": unit,
                              **frame_info(s), "frame_range": {"start": s, "end": e},
                              "points_used": drift_points, "reason": reason}
        else:
            x0 = bar_px(s)[0]
            far = max(range(s, e + 1), key=lambda i: abs(bar_px(i)[0] - x0))
            px_shift = bar_px(far)[0] - x0
            value = abs(px_shift) / thigh
            direction = "towards the toes" if px_shift * forward > 0 else "towards the heel"
            m["bar_drift"] = {
                "name": "Bar drift", "result": "measured", "value": round(value, 3), "unit": unit,
                "plain_words": (f"the bar moves at most {value:.2f} thigh-lengths sideways from its start position "
                                f"({direction})" if round(value, 2) > 0 else
                                "the bar stays at its start position sideways (less than 0.01 thigh-lengths)"),
                **frame_info(far), "frame_range": {"start": s, "end": e},
                "points_used": drift_points,
                "how": "largest sideways distance of the plate centre from its position on the rep's start frame, "
                       "over all frames from start to end; the frame given is where it is largest",
            }

        # 4. Bar vs midfoot ------------------------------------------------
        unit = "foot lengths (+ = towards the toes, - = towards the heel)"
        names = ["heel", "toe"]
        problem = first_problem(b, names)
        if not bar_tracked(b):
            problem = (no_bar_words if no_bar else "the bar has not been tracked yet" if not bar
                       else "bar lost on this frame")
        if problem or foot is None:
            out = not_measurable("Bar vs midfoot", unit, b, names, problem or "no foot length")
            out["points_used"].insert(0, bar_point(b))
            m["bar_vs_midfoot"] = out
        else:
            mid_x = (px(b, "heel")[0] + px(b, "toe")[0]) / 2
            value = (bar_px(b)[0] - mid_x) * forward / foot
            m["bar_vs_midfoot"] = {
                "name": "Bar vs midfoot", "result": "measured", "value": round(value, 3), "unit": unit,
                "plain_words": front_words(value, "bar", "midfoot"),
                **frame_info(b), "points_used": [bar_point(b)] + used(b, names),
                "how": "(bar x - midpoint of heel and toe x) / foot length, on the rep's bottom frame",
            }

        # 5. Knee vs toe ---------------------------------------------------
        unit = "foot lengths (+ = knee in front of toe, - = knee behind toe)"
        names = ["knee", "toe"]
        problem = first_problem(b, names)
        if problem or foot is None:
            m["knee_vs_toe"] = not_measurable("Knee vs toe", unit, b, names, problem or "no foot length")
        else:
            value = (px(b, "knee")[0] - px(b, "toe")[0]) * forward / foot
            m["knee_vs_toe"] = {
                "name": "Knee vs toe", "result": "measured", "value": round(value, 3), "unit": unit,
                "plain_words": front_words(value, "knee", "the toe"),
                **frame_info(b), "points_used": used(b, names),
                "how": "(knee x - toe x) / foot length, on the rep's bottom frame",
            }

        # 6. Noise ---------------------------------------------------------
        for name in ("hip", "knee"):
            key = f"noise_{name}"
            label = f"Noise ({name} dot)"
            unit = "thigh lengths"
            window = list(range(lo, hi + 1))
            unobserved = [i for i in window if not observed(i, name)]
            pts_used = [{"point": name, "frames_index_from_0": [lo, hi],
                         "status": f"observed on {len(window) - len(unobserved)} of {len(window)} frames"}]
            if unobserved or thigh is None or len(window) < 3:
                reason = (f"{name} not observed on frame_index_from_0 {unobserved}" if unobserved else
                          "no thigh length" if thigh is None else "too few frames")
                m[key] = {"name": label, "result": "not_measurable", "value": None, "unit": unit,
                          **frame_info(b), "frame_range": {"start": lo, "end": hi},
                          "points_used": pts_used, "reason": reason}
                continue
            # For each frame, how far the dot is from the halfway point between
            # where it was one frame before and one frame after. Smooth motion
            # gives ~0; jumpy dots give bigger numbers.
            jumps = []
            for i in window[1:-1]:
                a, c, p = px(i - 1, name), px(i + 1, name), px(i, name)
                jumps.append((dist(p, ((a[0] + c[0]) / 2, (a[1] + c[1]) / 2)), i))
            avg = sum(j for j, _ in jumps) / len(jumps)
            worst, worst_i = max(jumps)
            m[key] = {
                "name": label, "result": "measured", "value": round(avg / thigh, 4), "unit": unit,
                "plain_words": f"the {name} dot is on average {avg / thigh:.3f} thigh-lengths ({avg:.1f} px) off a smooth "
                               f"path; largest single jump {worst / thigh:.3f} thigh-lengths ({worst:.1f} px) on page frame "
                               f"{worst_i + 1}",
                "average_px": round(avg, 2), "largest": {"value": round(worst / thigh, 4), "px": round(worst, 2),
                                                         "frame_index_from_0": worst_i},
                **frame_info(worst_i), "frame_range": {"start": lo, "end": hi},
                "points_used": pts_used,
                "how": f"on frames {lo}-{hi} (bottom +/- {SEARCH_FRAMES}), the distance of each dot from the midpoint "
                       "of its positions one frame before and one frame after, averaged; the frame given is the "
                       "largest jump",
            }

        results.append({"rep": rep["rep"], "bottom_frame_index_from_0": b, "measurements": m})

    data = {
        "about": "Measurements for each rep. MEASUREMENT ONLY, NOT A JUDGEMENT. frame_index_from_0 counts the video's "
                 "first frame as 0; the page shows frame_index_from_0 + 1.",
        "note": "measurement only, not a judgement",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rulers": {
            "thigh_length_px": None if thigh is None else round(thigh, 1),
            "thigh_how": "median hip-to-knee distance over all frames where both are observed",
            "foot_length_px": None if foot is None else round(foot, 1),
            "foot_how": "median heel-to-toe distance over all frames where both are observed",
            "facing": facing,
            "facing_how": "the side the toes point to (median toe x minus heel x); used so + means towards the toes",
        },
        "point_rule": "Every point used must be 'observed' and not hidden behind the bar; the bar must be 'tracked'. "
                      "Otherwise the measurement is not_measurable, with the reason.",
        "search_frames": SEARCH_FRAMES,
        "search_frames_source": "slice-5 instructions (lowest hip point within 5 frames either side of the bottom)",
        "reps": results,
    }
    (folder / "measurements.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data

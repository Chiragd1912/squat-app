"""
Side-view check.

In plain English: filmed from the side, the left and right hips sit almost on
top of each other in the picture; filmed from the front they are far apart.
So we measure the sideways gap between the two hips on every frame where
both are seen, take the middle value (median), and divide it by the thigh
length. If that number is above app_settings.side_view_max_hip_gap_thighs in
squat_skill.yaml (an app assumption), the video doesn't look like a side view.
"""

import json
import math
import statistics

import yaml

from .pose import SKILL_PATH

# Measurements that only mean something when filmed from the side. When the
# side-view check fails, the page shows NOT_SHOWN instead of their numbers.
# The raw numbers stay in measurements.json on disk, for debugging only.
NOT_SHOWN = "Not shown: measurements from this camera angle would be misleading"
SIDE_VIEW_MEASUREMENT_KEYS = ["depth", "back_angle", "knee_vs_toe", "bar_vs_midfoot"]   # keys in measurements.json
SIDE_VIEW_MEASUREMENT_NAMES = {                                                        # measurement.name in the YAML
    "hip_vs_knee_height_at_bottom",      # Depth
    "torso_angle_to_horizontal",         # Back angle
    "knee_x_minus_toe_x",                # Knee vs toe
    "bar_x_minus_midfoot_x",             # Bar vs midfoot
    "back_angle_change_early_ascent",    # Hip drive
}


def hide_side_view_numbers(measurements: dict) -> dict:
    """A copy of measurements.json for the page, with the side-view-only
    numbers replaced by NOT_SHOWN. Frames and points used are kept."""
    out = json.loads(json.dumps(measurements))
    for rep in out["reps"]:
        for key in SIDE_VIEW_MEASUREMENT_KEYS:
            m = rep["measurements"].get(key)
            if m:
                rep["measurements"][key] = {
                    k: m[k] for k in ("name", "unit", "frame_index_from_0", "time_s", "frame_range", "points_used") if k in m}
                rep["measurements"][key].update(result="not_shown", message=NOT_SHOWN)
    return out


def rule_text(check: dict) -> str:
    return (f"Side-view check (app assumption, app_settings.side_view_max_hip_gap_thighs): the left-right hip gap "
            f"must be at most {check.get('cutoff')} thigh lengths for a side view. This video: "
            f"{check.get('hip_gap_thighs')} thigh lengths, so it does not look like a side view and every "
            f"criterion is cannot_assess.")


def check(landmarks: dict, skill: dict | None = None) -> dict:
    if skill is None:
        with open(SKILL_PATH, "r", encoding="utf-8") as f:
            skill = yaml.safe_load(f)
    s = skill.get("app_settings") or {}
    cutoff = s.get("side_view_max_hip_gap_thighs")
    vis_min = s.get("visibility_min")
    out = {
        "looks_side_view": None,
        "hip_gap_thighs": None,
        "cutoff": cutoff,
        "cutoff_source": "squat_skill.yaml -> app_settings.side_view_max_hip_gap_thighs "
                         f"(threshold_origin: {s.get('threshold_origin')})",
        "how": "median over frames of |left hip x - right hip x| (pixels), divided by thigh length "
               "(median hip-to-knee distance on the side used, observed frames only). "
               "Only frames where both hips have visibility at or above visibility_min are used.",
        "frames_used": 0,
        "note": None,
    }
    if cutoff is not None and (isinstance(cutoff, bool) or not isinstance(cutoff, (int, float))):
        out["note"] = f"side_view_max_hip_gap_thighs must be a number, but it is {cutoff!r}, so the check was not made."
        out["cutoff"] = None
        return out

    frames = landmarks["frames"]
    if not any(f.get("hips_left_right") for f in frames):
        out["note"] = ("This video was processed before the side-view check existed, so the check was not made. "
                       "Upload it again to check it.")
        return out

    w, h = landmarks["video"]["width"], landmarks["video"]["height"]
    thighs = []
    for f in frames:
        hip, knee = f["points"]["hip"], f["points"]["knee"]
        if hip["status"] == "observed" and knee["status"] == "observed":
            thighs.append(math.hypot((hip["x"] - knee["x"]) * w, (hip["y"] - knee["y"]) * h))
    gaps = []
    for f in frames:
        pair = f.get("hips_left_right")
        if pair and min(pair["left"]["visibility"], pair["right"]["visibility"]) >= vis_min:
            gaps.append(abs(pair["left"]["x"] - pair["right"]["x"]) * w)
    out["frames_used"] = len(gaps)
    if not thighs or not gaps:
        out["note"] = "Both hips, or the hip and knee, were not seen clearly enough to make the check."
        return out

    thigh = statistics.median(thighs)
    ratio = statistics.median(gaps) / thigh if thigh > 0 else None
    if ratio is None:
        out["note"] = "The thigh length came out as zero, so the check was not made."
        return out
    out["hip_gap_thighs"] = round(ratio, 3)
    out["thigh_px"] = round(thigh, 1)
    if cutoff is None:
        out["note"] = "side_view_max_hip_gap_thighs is null in squat_skill.yaml, so there is no cut-off to compare against."
        return out
    out["looks_side_view"] = ratio <= cutoff
    return out

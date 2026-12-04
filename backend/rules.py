"""
The rule engine (no AI model).

In plain English:
  - Every time it runs it reads squat_skill.yaml afresh. All numbers
    (tolerances, bands, the 45-degree reference, the depth uncertainty band,
    the noise rule) and all rule texts come from there. Nothing is copied
    into this file.
  - For each rep and each criterion under assessable_criteria it returns one
    of the results listed in global.results_allowed, following that
    criterion's decision_logic.
  - Which measurement belongs to which criterion is looked up by the
    criterion's measurement.name in the YAML. This file only knows HOW to
    compare each kind of measurement with the YAML field that holds its
    threshold (tolerance, tolerance_degrees, band, ...).
  - A null threshold always means cannot_assess, and the measurement is still
    shown.
  - Reasons are fill-in-the-blank templates (REASONS below), never AI text.
"""

import json
import time
from pathlib import Path

import yaml

from . import view

ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = ROOT / "squat_skill.yaml"

MEETS, FAILS, CANNOT = "meets_standard", "does_not_meet_standard", "cannot_assess"

# Why a finding is cannot_assess (reason_type), and the message the page shows for each.
NO_STD, VIDEO, CLOSE, NOT_BUILT = "no_document_standard", "video_limit", "too_close_to_call", "not_measured_by_app"
REASON_TYPE_MESSAGES = {
    NO_STD: "The reference document describes this but gives no measurable limit, so we show your measurement "
            "without a pass or fail.",
    VIDEO: "We can't tell from this video because {detail}. A clearer side view may help.",
    CLOSE: "Your measurement was too close to the line the document uses for this app to call reliably.",
    NOT_BUILT: "This app does not measure this yet, so there is no pass or fail.",
}

# One-line reason templates. {placeholders} are filled from the YAML and the measurements.
REASONS = {
    "not_measured": "The measurement could not be made: {why}.",
    "threshold_null": "The YAML has no number for {field} (null, threshold_origin: {origin}), so there is no "
                      "standard to compare the measured {what} against.",
    "both": "{first} Also, {second}",
    "not_computed": "The app does not compute '{measure}' yet. YAML default for this criterion: \"{default}\"",
    "only_cannot": "The YAML only allows cannot_assess for this criterion: \"{default}\"",
    "band_not_range": "The YAML band for this criterion is {band!r}; it must be a [lowest, highest] pair to compare against.",
    # Depth
    "depth_in_band": "Hip is {margin:.3f} thigh-lengths {side} the knee dot, inside the uncertainty band of "
                     "+/-{band} thigh-lengths.",
    "depth_noise": "Hip is {margin:.3f} thigh-lengths {side} the knee dot, which is less than the largest "
                   "single-frame jump of the {point} dot near the bottom ({jump:.3f} thigh-lengths).",
    "depth_noise_unknown": "The noise rule is on, but the jump size near the bottom could not be measured: {why}.",
    "depth_noise_rule_unknown": "squat_skill.yaml has noise_rule: {rule!r}, which this app does not know, so it "
                                "cannot apply it.",
    "depth_band_null": "app_settings.depth_uncertainty_band_fraction_of_thigh is null, so the uncertainty band is unknown.",
    "depth_below": "Hip is {margin:.3f} thigh-lengths below the knee dot, beyond the +/-{band} uncertainty band"
                   "{noise_note}.",
    "depth_above": "Hip is {margin:.3f} thigh-lengths above the knee dot, beyond the +/-{band} uncertainty band"
                   "{noise_note}.",
    # Tolerance comparisons
    "within": "Measured {what} {value} is within the tolerance of {tol} {unit}{note}.",
    "outside": "Measured {what} {value} is outside the tolerance of {tol} {unit}{note}.",
    "angle_within": "Back angle {value:.1f} degrees is within +/-{tol} of the {ref}-degree reference.",
    "angle_outside": "Back angle {value:.1f} degrees is outside +/-{tol} of the {ref}-degree reference: {direction}.",
    "band_within": "Knee is {value:.3f} foot-lengths from the toe (+ = in front), inside the band {lo} to {hi}.",
    "band_outside": "Knee is {value:.3f} foot-lengths from the toe (+ = in front), outside the band {lo} to {hi}: {direction}.",
}


class SkillError(Exception):
    """squat_skill.yaml is missing something the engine needs, or a value has the wrong type."""


def load_skill() -> dict:
    try:
        with open(SKILL_PATH, "r", encoding="utf-8") as f:
            skill = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise SkillError(f"squat_skill.yaml could not be read (check spacing and colons): {e}")
    for key in ("global", "app_settings", "assessable_criteria", "not_assessable_from_side_view"):
        if key not in skill:
            raise SkillError(f"squat_skill.yaml has no '{key}' section.")
    return skill


def number_or_none(value, where):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SkillError(f"{where} must be a number or null, but it is {value!r}.")
    return float(value)


def fmt(v):
    """Numbers in reasons: up to 3 decimals, no trailing zeros (0.15, 0.205, 10)."""
    return f"{v:.3f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


# ---- Handlers: one per measurement.name used in the YAML ---------------------
# Each returns (result, reason, thresholds_used, reason_type, detail) for one rep.
# reason_type and detail are None unless the result is cannot_assess; detail is
# the specific video problem for video_limit.

def cannot_from(problems, used):
    """problems: list of (reason text, reason_type, detail). A missing standard wins,
    because even a perfect video could not be judged without one."""
    reason = problems[0][0] if len(problems) == 1 else REASONS["both"].format(
        first=problems[0][0], second=problems[1][0][0].lower() + problems[1][0][1:])
    for text, rtype, detail in problems:
        if rtype == NO_STD:
            return CANNOT, reason, used, NO_STD, None
    return CANNOT, reason, used, problems[0][1], problems[0][2]

def judge_depth(c, m, ms, skill):
    s = skill["app_settings"]
    band = number_or_none(s.get("depth_uncertainty_band_fraction_of_thigh"),
                          "app_settings.depth_uncertainty_band_fraction_of_thigh")
    rule = s.get("noise_rule")
    used = {
        "depth_uncertainty_band_fraction_of_thigh": {"value": band, "origin": c.get("proxy_threshold_origin", s.get("threshold_origin"))},
        "noise_rule": {"value": rule, "origin": s.get("threshold_origin")},
    }
    if m["result"] != "measured":
        return CANNOT, REASONS["not_measured"].format(why=m["reason"]), used, VIDEO, m["reason"]
    if band is None:
        return CANNOT, REASONS["depth_band_null"], used, NO_STD, None
    v = m["value"]
    margin = abs(v)
    side = "above" if v > 0 else "below"
    if margin <= band:
        return CANNOT, REASONS["depth_in_band"].format(margin=margin, side=side, band=fmt(band)), used, CLOSE, None

    noise_note = ""
    if rule is not None:
        if rule != "cannot_assess_if_margin_below_largest_jump":
            return CANNOT, REASONS["depth_noise_rule_unknown"].format(rule=rule), used, NO_STD, None
        jumps = []
        for point in ("hip", "knee"):
            nm = ms[f"noise_{point}"]
            if nm["result"] != "measured":
                return CANNOT, REASONS["depth_noise_unknown"].format(why=nm["reason"]), used, VIDEO, nm["reason"]
            jumps.append((nm["largest"]["value"], point))
        jump, point = max(jumps)
        used["largest_single_frame_jump"] = {"value": jump, "origin": "measured (noise rows)"}
        if margin < jump:
            return CANNOT, REASONS["depth_noise"].format(margin=margin, side=side, point=point, jump=jump), used, CLOSE, None
        noise_note = f", and larger than the largest single-frame jump ({jump:.3f}, {point} dot)"

    key = "depth_below" if v < 0 else "depth_above"
    result = MEETS if v < 0 else FAILS
    return result, REASONS[key].format(margin=margin, band=fmt(band), noise_note=noise_note), used, None, None


def judge_tolerance(field, what, unit, use_abs, note_when_decided=""):
    """For rules of the form 'value <= tolerance' (or abs(value) <= tolerance)."""
    def judge(c, m, ms, skill):
        tol = number_or_none(c.get(field), f"{c['id']}.{field}")
        origin = c.get("threshold_origin")
        used = {field: {"value": tol, "origin": origin}}
        problems = []
        if m["result"] != "measured":
            problems.append((REASONS["not_measured"].format(why=m["reason"]), VIDEO, m["reason"]))
        if tol is None:
            problems.append((REASONS["threshold_null"].format(field=f"{field}", origin=origin, what=what), NO_STD, None))
        if problems:
            return cannot_from(problems, used)
        value = abs(m["value"]) if use_abs else m["value"]
        shown = f"{'|' if use_abs else ''}{m['value']:.3f}{'|' if use_abs else ''}"
        key = "within" if value <= tol else "outside"
        return (MEETS if value <= tol else FAILS,
                REASONS[key].format(what=what, value=shown, tol=fmt(tol), unit=unit, note=note_when_decided), used,
                None, None)
    return judge


def judge_back_angle(c, m, ms, skill):
    ref = number_or_none(c.get("reference_value_degrees"), f"{c['id']}.reference_value_degrees")
    tol = number_or_none(c.get("tolerance_degrees"), f"{c['id']}.tolerance_degrees")
    used = {
        "reference_value_degrees": {"value": ref, "origin": c.get("reference_value_origin")},
        "tolerance_degrees": {"value": tol, "origin": c.get("tolerance_origin")},
    }
    problems = []
    if m["result"] != "measured":
        problems.append((REASONS["not_measured"].format(why=m["reason"]), VIDEO, m["reason"]))
    if tol is None or ref is None:
        field = "tolerance_degrees" if tol is None else "reference_value_degrees"
        problems.append((REASONS["threshold_null"].format(field=field, origin=c.get("tolerance_origin"),
                                                          what="back angle"), NO_STD, None))
    if problems:
        return cannot_from(problems, used)
    v = m["value"]
    if abs(v - ref) <= tol:
        return MEETS, REASONS["angle_within"].format(value=v, tol=fmt(tol), ref=fmt(ref)), used, None, None
    direction = "too vertical" if v > ref else "too horizontal"
    return FAILS, REASONS["angle_outside"].format(value=v, tol=fmt(tol), ref=fmt(ref), direction=direction), used, None, None


def judge_knee_band(c, m, ms, skill):
    band = c.get("band")
    used = {"band": {"value": band, "origin": c.get("threshold_origin")}}
    problems = []
    if m["result"] != "measured":
        problems.append((REASONS["not_measured"].format(why=m["reason"]), VIDEO, m["reason"]))
    if band is None:
        problems.append((REASONS["threshold_null"].format(field="band", origin=c.get("threshold_origin"),
                                                          what="knee-to-toe offset"), NO_STD, None))
    elif not (isinstance(band, list) and len(band) == 2):
        problems.append((REASONS["band_not_range"].format(band=band), NO_STD, None))
    if problems:
        return cannot_from(problems, used)
    lo = number_or_none(band[0], f"{c['id']}.band[0]")
    hi = number_or_none(band[1], f"{c['id']}.band[1]")
    v = m["value"]
    if lo <= v <= hi:
        return MEETS, REASONS["band_within"].format(value=v, lo=fmt(lo), hi=fmt(hi)), used, None, None
    direction = "knee further in front of the toe than the band" if v > hi else "knee further back than the band"
    return FAILS, REASONS["band_outside"].format(value=v, lo=fmt(lo), hi=fmt(hi), direction=direction), used, None, None


# Measurements that need the bar. If you chose "No barbell in this video", their
# criteria are cannot_assess with the reason "no bar tracked".
NEEDS_BAR = {"horizontal_bar_drift", "bar_x_minus_midfoot_x"}

# measurement.name in the YAML -> (key in measurements.json, handler)
HANDLERS = {
    "hip_vs_knee_height_at_bottom": ("depth", judge_depth),
    "horizontal_bar_drift": ("bar_drift", judge_tolerance("tolerance", "bar drift", "thigh lengths", use_abs=False)),
    "bar_x_minus_midfoot_x": ("bar_vs_midfoot", judge_tolerance(
        "tolerance", "bar-to-midfoot offset", "foot lengths", use_abs=True,
        note_when_decided=" (checked at the bottom frame only; the app does not yet measure the rest of the rep)")),
    "torso_angle_to_horizontal": ("back_angle", judge_back_angle),
    "knee_x_minus_toe_x": ("knee_vs_toe", judge_knee_band),
}


def assess(folder: Path) -> dict:
    skill = load_skill()                      # fresh read, every run
    allowed = skill["global"].get("results_allowed") or []
    for r in (MEETS, FAILS, CANNOT):
        if r not in allowed:
            raise SkillError(f"global.results_allowed in squat_skill.yaml does not list '{r}'.")

    measurements = json.loads((folder / "measurements.json").read_text(encoding="utf-8"))
    reps = json.loads((folder / "reps.json").read_text(encoding="utf-8"))
    lm = json.loads((folder / "landmarks.json").read_text(encoding="utf-8"))
    view_check = view.check(lm, skill)                   # uses the cut-off from this fresh read
    not_side_view = view_check["looks_side_view"] is False
    no_bar = (folder / "no_bar.json").exists()

    findings = []
    for rep_m in measurements["reps"]:
        ms = rep_m["measurements"]
        bottom = rep_m["bottom_frame_index_from_0"]
        for c in skill["assessable_criteria"]:
            logic = c.get("decision_logic") or {}
            mname = (c.get("measurement") or {}).get("name")
            origins = {k: c[k] for k in ("threshold_origin", "proxy_threshold_origin", "reference_value_origin",
                                         "tolerance_origin") if k in c}
            finding = {
                "rep": rep_m["rep"],
                "criterion_id": c["id"],
                "title": c.get("title"),
                "source": c.get("source"),
                "side_view": c.get("side_view"),
                "threshold_origin": c.get("threshold_origin"),
                "origins": origins,
                "feedback_from_document": (c.get("feedback_from_document") or "").strip() or None,
                "proxy_caveat": (c.get("proxy_caveat") or "").strip() or None,
            }
            if mname in HANDLERS:
                key, handler = HANDLERS[mname]
                m = ms[key]
                result, reason, used, rtype, detail = handler(c, m, ms, skill)
                finding.update({
                    "measurement_name": mname,
                    "measured": {"result": m["result"], "value": m["value"], "unit": m["unit"],
                                 "plain_words": m.get("plain_words"), "reason": m.get("reason")},
                    "evidence": {"frame_index_from_0": m["frame_index_from_0"], "time_s": m["time_s"],
                                 "note": "frame used for the measurement"},
                    "points_used": m["points_used"],
                    "thresholds_used": used,
                })
            else:
                default = logic.get(CANNOT, "")
                only_cannot = set(logic) <= {CANNOT}
                result, rtype, detail = CANNOT, NOT_BUILT, None
                reason = (REASONS["only_cannot"].format(default=default) if only_cannot else
                          REASONS["not_computed"].format(measure=mname or "(no measurement named in the YAML)",
                                                         default=default))
                finding.update({
                    "measurement_name": mname,
                    "measured": None,
                    "evidence": {"frame_index_from_0": bottom, "time_s": lm["frames"][bottom]["time_s"],
                                 "note": "rep bottom frame (no measurement for this criterion)"},
                    "points_used": [],
                    "thresholds_used": {},
                })
            if no_bar and mname in NEEDS_BAR:
                result, reason, rtype, detail = CANNOT, "no bar tracked", VIDEO,                     'no bar was tracked (you chose "No barbell in this video")'
            if not_side_view:
                # Not a side view: nothing is judged, whatever the measurements say.
                result, reason, rtype, detail = CANNOT, "not a side view", VIDEO, "it does not look like a side view"
                if mname in view.SIDE_VIEW_MEASUREMENT_NAMES:
                    # Raw numbers stay in measurements.json only.
                    unit = (finding.get("measured") or {}).get("unit")
                    finding["measured"] = {"result": "not_shown", "message": view.NOT_SHOWN, "unit": unit}
                finding["thresholds_used"] = {"side_view_max_hip_gap_thighs": {
                    "value": view_check.get("cutoff"), "origin": skill["app_settings"].get("threshold_origin")}}
            if result not in allowed:
                raise SkillError(f"Result '{result}' is not in global.results_allowed.")
            finding["result"] = result
            finding["reason"] = reason
            finding["reason_type"] = rtype if result == CANNOT else None
            finding["reason_type_message"] = (REASON_TYPE_MESSAGES[rtype].format(detail=detail)
                                              if result == CANNOT else None)
            finding["yaml_rule_for_result"] = view.rule_text(view_check) if not_side_view else logic.get(result)
            findings.append(finding)

    # ---- Summary ------------------------------------------------------------
    s = skill["app_settings"]
    counts = {r: sum(f["result"] == r for f in findings) for r in (MEETS, FAILS, CANNOT)}
    min_reps = s.get("min_reps_for_summary")
    per_rep = []
    for rep_m in measurements["reps"]:
        fs = [f for f in findings if f["rep"] == rep_m["rep"]]
        per_rep.append({"rep": rep_m["rep"],
                        "assessed": sum(f["result"] != CANNOT for f in fs),
                        "not_assessed": sum(f["result"] == CANNOT for f in fs),
                        "criteria": len(fs)})
    summary = {
        "reps_found": reps["rep_count"],
        "criteria_per_rep": len(skill["assessable_criteria"]),
        "findings": len(findings),
        "assessed": counts[MEETS] + counts[FAILS],
        "not_assessed": counts[CANNOT],
        "counts": counts,
        "per_rep": per_rep,
        "min_reps_for_summary": min_reps,
        "enough_reps": min_reps is None or reps["rep_count"] >= min_reps,
        "document_form": (skill["global"].get("document_form") or "").strip(),
        "skill_version": skill["global"].get("skill_version"),
    }

    data = {
        "about": "Rule-engine results, decided in code from squat_skill.yaml (no AI model). "
                 "frame_index_from_0 counts the video's first frame as 0; the page shows frame_index_from_0 + 1.",
        "assessed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "skill_file": "squat_skill.yaml",
        "summary": summary,
        "view_check": view_check,
        "no_bar": no_bar,
        "findings": findings,
        "not_assessed_from_this_video": [
            {"id": x.get("id"), "statement": x.get("statement"), "source": x.get("source"), "reason": x.get("reason")}
            for x in skill["not_assessable_from_side_view"]
        ],
    }
    (folder / "assessment.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data

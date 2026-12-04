"""
Barbell (plate) tracking for one video.

In plain English:
  1. You click the centre of the plate end on the first frame (a MANUAL step).
  2. We look for a circle around your click to learn how big the plate is.
     If no circle is found, we guess the size from the body (see below).
  3. OpenCV's CSRT tracker follows that square around the plate, frame by frame.
  4. A frame is marked "lost" if the tracker says it failed, or if the plate
     seems to jump further than a real bar could move in one frame. While
     lost, we look for a plate-sized circle near where it was last seen and,
     if we find one, restart the tracker there.
  5. For every frame we also note which head/shoulder points (shoulder, ear,
     nose) are inside the plate circle: those are "hidden behind the bar".
  6. Everything is saved to bar.json. No measuring or judging happens here.

Why CSRT? It is the most accurate of OpenCV's built-in classic trackers.
It copes with the plate moving fast up and down and with slight blur, and
it needs no extra model files. Faster trackers (KCF, MOSSE) drift more on
a plain black plate, and the deep-learning trackers (Nano, Vit, DaSiamRPN)
need separate model downloads. Our videos are at most 60 s, so CSRT's speed
is fine.
"""

import json
import math
import time
from pathlib import Path

import cv2
import numpy as np

TRACKER_NAME = "OpenCV CSRT (cv2.TrackerCSRT)"

# Points that can be covered by the plate in a side view.
HIDEABLE_POINTS = ["shoulder", "ear", "nose"]

# APP ASSUMPTIONS (not from the reference document or squat_skill.yaml):
# - A tracked position counts as a failure ("lost") if the plate centre moves
#   more than this many plate radii in one frame. A real bar moves about
#   0.15 radii per frame at 30 fps even when standing up quickly.
MAX_JUMP_RADII_PER_FRAME = 0.5
# - Plate size search range, as a fraction of the shorter side of the frame.
MIN_RADIUS_FRACTION = 0.04
MAX_RADIUS_FRACTION = 0.30
# - If no circle is found: plate radius = this x the shoulder-to-hip distance
#   (a 45 cm plate is roughly 0.45 x 50 cm torso).
FALLBACK_RADIUS_TORSO_FRACTION = 0.45
# - When looking for the plate again after losing it, accept circles within
#   this fraction of the original plate size.
RADIUS_TOLERANCE = 0.2
# - A re-found plate must appear in two frames in a row, no more than this many
#   plate radii apart, before tracking restarts.
CONFIRM_RADII = 0.3


def find_plate_radius(frame_bgr, cx, cy):
    """Look for a circle centred near the click. Returns (x, y, radius) in pixels, or None."""
    h, w = frame_bgr.shape[:2]
    short = min(w, h)
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.medianBlur(gray, 5)
    circles = cv2.HoughCircles(
        gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=short * 0.05,
        param1=100, param2=40,
        minRadius=int(short * MIN_RADIUS_FRACTION), maxRadius=int(short * MAX_RADIUS_FRACTION),
    )
    if circles is None:
        return None
    # Circles come strongest first. Take the strongest one whose centre is
    # close to where you clicked.
    for x, y, r in circles[0]:
        if math.hypot(x - cx, y - cy) <= 0.35 * r:
            return float(x), float(y), float(r)
    return None


def square_box(centre, radius, w, h):
    """Square box around the plate, kept inside the picture."""
    side = int(round(2 * radius))
    bx = int(round(min(max(centre[0] - radius, 0), w - side)))
    by = int(round(min(max(centre[1] - radius, 0), h - side)))
    return (bx, by, side, side)


def refind_plate(frame_bgr, last_centre, radius, max_distance):
    """After the bar is lost: look for a circle of about the plate's size near
    its last known position. Returns the new centre or None."""
    gray = cv2.medianBlur(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), 5)
    circles = cv2.HoughCircles(
        gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=radius,
        param1=100, param2=40,
        minRadius=int(radius * (1 - RADIUS_TOLERANCE)), maxRadius=int(radius * (1 + RADIUS_TOLERANCE)),
    )
    if circles is None:
        return None
    for x, y, _r in circles[0]:  # strongest first
        if math.hypot(x - last_centre[0], y - last_centre[1]) <= max_distance:
            return (float(x), float(y))
    return None


def fallback_radius(landmarks, w, h):
    """Guess the plate size from the shoulder-to-hip distance on the first frame where both are seen."""
    for f in landmarks["frames"]:
        s, hip = f["points"]["shoulder"], f["points"]["hip"]
        if s["x"] is not None and hip["x"] is not None:
            d = math.hypot((s["x"] - hip["x"]) * w, (s["y"] - hip["y"]) * h)
            if d > 0:
                return d * FALLBACK_RADIUS_TORSO_FRACTION
    return min(w, h) * 0.12


def recompute_hidden(bar_path: Path, landmarks_path: Path) -> dict:
    """Redo the "hidden behind the bar" lists in an existing bar.json after the
    body points were relabelled. The bar positions themselves are kept."""
    data = json.loads(bar_path.read_text(encoding="utf-8"))
    lm = json.loads(landmarks_path.read_text(encoding="utf-8"))
    w, h = data["video"]["width"], data["video"]["height"]
    radius = data["plate"]["radius_px"]
    for entry in data["frames"]:
        entry["hidden_behind_bar"] = []
        i = entry["frame_index_from_0"]
        if entry["status"] != "tracked" or i >= len(lm["frames"]):
            continue
        for name in HIDEABLE_POINTS:
            p = lm["frames"][i]["points"].get(name)
            if p and p.get("x") is not None:
                if math.hypot(p["x"] * w - entry["x"] * w, p["y"] * h - entry["y"] * h) <= radius:
                    entry["hidden_behind_bar"].append(name)
    bar_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def track(video_path: Path, landmarks_path: Path, out_path: Path, click_x: float, click_y: float, on_progress=None):
    """click_x / click_y are fractions of the frame width / height (0..1)."""
    landmarks = json.loads(landmarks_path.read_text(encoding="utf-8"))

    cap = cv2.VideoCapture(str(video_path))
    ok, first = cap.read()
    if not ok:
        raise ValueError("Could not read the first frame of the video.")
    h, w = first.shape[:2]
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)

    cx, cy = click_x * w, click_y * h
    found = find_plate_radius(first, cx, cy)
    if found:
        # Start from the circle's exact centre; your click is kept on record.
        cx, cy, radius = found
        radius_source = "circle found around your click (OpenCV Hough circles); tracking starts at its centre"
    else:
        radius = fallback_radius(landmarks, w, h)
        radius_source = (f"no clear circle found; guessed as {FALLBACK_RADIUS_TORSO_FRACTION} x shoulder-to-hip "
                         "distance (app_assumption)")

    tracker = cv2.TrackerCSRT_create()
    tracker.init(first, square_box((cx, cy), radius, w, h))

    frames = []
    last_tracked = (cx, cy)
    last_tracked_index = 0
    candidate = None   # a possible re-found plate waiting for confirmation
    index = 0
    frame = first
    while True:
        if index == 0:
            ok_t, centre, recovered = True, (cx, cy), False
            status = "tracked"
        else:
            allowed = MAX_JUMP_RADII_PER_FRAME * radius * (index - last_tracked_index)
            ok_t, box = tracker.update(frame)
            if ok_t:
                bx_, by_, bw_, bh_ = box
                centre = (bx_ + bw_ / 2, by_ + bh_ / 2)
                ok_t = math.hypot(centre[0] - last_tracked[0], centre[1] - last_tracked[1]) <= allowed
            recovered = False
            if ok_t:
                candidate = None
            else:
                # Try to find the plate again: a circle of the same size near
                # where it was last seen. To avoid being fooled by one odd
                # frame, it must be found in two frames in a row, in about the
                # same place, before tracking restarts.
                again = refind_plate(frame, last_tracked, radius, allowed)
                if again and candidate and math.hypot(again[0] - candidate[0], again[1] - candidate[1]) <= CONFIRM_RADII * radius:
                    centre, ok_t, recovered = again, True, True
                    tracker = cv2.TrackerCSRT_create()
                    tracker.init(frame, square_box(centre, radius, w, h))
                    candidate = None
                else:
                    candidate = again
            status = "tracked" if ok_t else "lost"
            if ok_t:
                last_tracked, last_tracked_index = centre, index

        lm_frame = landmarks["frames"][index] if index < len(landmarks["frames"]) else None
        entry = {
            "frame_index_from_0": index,
            "time_s": lm_frame["time_s"] if lm_frame else round(index / fps, 4),
            "status": status,
            "refound": recovered,
            "x": round(centre[0] / w, 5) if status == "tracked" else None,
            "y": round(centre[1] / h, 5) if status == "tracked" else None,
            "hidden_behind_bar": [],
        }
        if status == "tracked" and lm_frame:
            for name in HIDEABLE_POINTS:
                p = lm_frame["points"].get(name)
                if p and p.get("x") is not None:
                    if math.hypot(p["x"] * w - centre[0], p["y"] * h - centre[1]) <= radius:
                        entry["hidden_behind_bar"].append(name)
        frames.append(entry)

        index += 1
        if on_progress and index % 5 == 0:
            on_progress(index, total)
        ok, frame = cap.read()
        if not ok:
            break
    cap.release()

    data = {
        "about": "Position of the plate centre (the bar end) on every frame. x and y are fractions of the frame "
                 "width/height. 'lost' frames have no position. frame_index_from_0 counts the video's first frame "
                 "as 0; the page shows frame_index_from_0 + 1. No measurements or judgements are included.",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "manual_step": {"description": "The user clicked the centre of the plate end on the first frame.",
                        "click_x": round(click_x, 5), "click_y": round(click_y, 5),
                        "start_x": round(cx / w, 5), "start_y": round(cy / h, 5)},
        "tracker": TRACKER_NAME,
        "video": {"width": w, "height": h, "fps": fps, "frame_count": len(frames)},
        "plate": {"radius_px": round(radius, 1), "radius_fraction_of_width": round(radius / w, 5),
                  "radius_fraction_of_height": round(radius / h, 5), "radius_source": radius_source},
        "hidden_rule": {
            "points_checked": HIDEABLE_POINTS,
            "rule": "A point is 'hidden behind the bar' if it lies inside the plate circle (tracked centre, plate "
                    "radius) on that frame, whatever the pose model's visibility score says.",
        },
        "lost_rule": {
            "rule": "Lost if the tracker reports failure, or the centre moves more than max_jump_radii_per_frame "
                    "plate radii per frame since the last tracked frame. While lost, the app looks for a circle of "
                    "the plate's size (within radius_tolerance) near the last known position; if it finds one in "
                    "two frames in a row (within confirm_radii of each other), the tracker restarts there and that "
                    "frame is marked refound.",
            "radius_tolerance": RADIUS_TOLERANCE,
            "confirm_radii": CONFIRM_RADII,
            "max_jump_radii_per_frame": MAX_JUMP_RADII_PER_FRAME,
            "source": "app_assumption (set in backend/bar.py)",
        },
        "summary": {"tracked": sum(f["status"] == "tracked" for f in frames),
                    "lost": sum(f["status"] == "lost" for f in frames)},
        "frames": frames,
    }
    out_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data

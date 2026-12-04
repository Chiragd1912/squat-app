"""
Pose detection for one video.

In plain English:
  1. Open the video and read it one frame (picture) at a time.
  2. Ask MediaPipe Pose where the body points are in each frame.
  3. Keep only the points we care about, for BOTH sides of the body.
  4. Pick the side (left or right) the camera can see better on average.
  5. Label every point on every frame: observed / estimated / missing.
  6. Save everything to landmarks.json.

No angles, no reps, no judging happens here. That comes in later slices.
"""

import json
import time
from pathlib import Path

import cv2
import mediapipe as mp
import yaml

ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "models" / "pose_landmarker_full.task"
SKILL_PATH = ROOT / "squat_skill.yaml"

# MediaPipe numbers each body point. These are the ones we need.
# "nose" sits in the middle of the face, so it has no left/right version.
POINTS = {
    "nose":     {"left": 0,  "right": 0},
    "ear":      {"left": 7,  "right": 8},
    "shoulder": {"left": 11, "right": 12},
    "hip":      {"left": 23, "right": 24},
    "knee":     {"left": 25, "right": 26},
    "ankle":    {"left": 27, "right": 28},
    "heel":     {"left": 29, "right": 30},
    "toe":      {"left": 31, "right": 32},   # MediaPipe calls this "foot_index"
}
SIDED_POINTS = [name for name in POINTS if name != "nose"]

# APP ASSUMPTION (not from the reference document or squat_skill.yaml):
# a point that drops below the visibility threshold is only filled in
# ("estimated") if the gap is at most this long. Longer gaps stay "missing",
# because guessing across a long gap would be making things up.
MAX_GAP_SECONDS = 0.5


def read_visibility_threshold() -> float:
    """Read app_settings.visibility_min from squat_skill.yaml (read-only)."""
    with open(SKILL_PATH, "r", encoding="utf-8") as f:
        skill = yaml.safe_load(f)
    return float(skill["app_settings"]["visibility_min"])


def video_info(video_path: Path) -> dict:
    """Frame rate, frame count, duration and size, as OpenCV sees the file."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError("The backend could not open this video file. It may be damaged or use an unsupported codec.")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    cap.release()
    duration = frames / fps if fps > 0 else 0
    return {"fps": fps, "frame_count": frames, "duration_s": duration, "width": width, "height": height}


def detect(video_path: Path, out_path: Path, on_progress=None) -> dict:
    """Run pose detection on every frame and write landmarks.json."""
    if not MODEL_PATH.exists():
        raise FileNotFoundError(f"MediaPipe model file is missing: {MODEL_PATH}")

    threshold = read_visibility_threshold()
    info = video_info(video_path)

    options = mp.tasks.vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(MODEL_PATH)),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_poses=1,
    )

    cap = cv2.VideoCapture(str(video_path))
    frames = []          # one entry per frame, with BOTH sides' raw numbers
    last_ts_ms = -1
    index = 0
    with mp.tasks.vision.PoseLandmarker.create_from_options(options) as landmarker:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            # Time of this frame in the video, in milliseconds.
            ts_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            if info["fps"] > 0 and (ts_ms <= 0 and index > 0):
                ts_ms = index * 1000.0 / info["fps"]
            # MediaPipe insists every timestamp is bigger than the last one.
            ts_int = max(int(round(ts_ms)), last_ts_ms + 1)
            last_ts_ms = ts_int

            if index == 0:
                # Size of the decoded picture (already includes any phone rotation).
                frame_h, frame_w = bgr.shape[:2]
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = landmarker.detect_for_video(image, ts_int)

            entry = {"frame_index_from_0": index, "time_s": round(ts_ms / 1000.0, 4), "pose_found": False, "left": {}, "right": {}}
            if result.pose_landmarks:
                lms = result.pose_landmarks[0]
                entry["pose_found"] = True
                for side in ("left", "right"):
                    for name, idx in POINTS.items():
                        lm = lms[idx[side]]
                        entry[side][name] = {
                            "x": round(float(lm.x), 5),
                            "y": round(float(lm.y), 5),
                            "visibility": round(float(lm.visibility or 0.0), 4),
                        }
            frames.append(entry)
            index += 1
            if on_progress and (index % 5 == 0):
                on_progress(index, info["frame_count"])
    cap.release()

    if not frames:
        raise ValueError("No frames could be read from this video.")
    if not any(f["pose_found"] for f in frames):
        raise ValueError("No person was detected in any frame. Make sure the full body is in view and well lit.")

    # ---- Pick the side the camera sees better --------------------------------
    avg_vis = {}
    for side in ("left", "right"):
        values = [f[side][n]["visibility"] if f["pose_found"] else 0.0 for f in frames for n in SIDED_POINTS]
        avg_vis[side] = round(sum(values) / len(values), 4)
    side = "left" if avg_vis["left"] >= avg_vis["right"] else "right"

    # ---- Label each point: observed / estimated / missing --------------------
    fps = info["fps"] if info["fps"] > 0 else 30.0
    max_gap_frames = max(1, int(round(MAX_GAP_SECONDS * fps)))
    tracks = {name: label_track(frames, side, name, threshold, max_gap_frames) for name in POINTS}

    output_frames = []
    for i, f in enumerate(frames):
        pts = {name: tracks[name][i] for name in POINTS}
        # Both hips (raw MediaPipe numbers), kept only for the side-view check (view.py).
        hips = ({s: f[s]["hip"] for s in ("left", "right")} if f["pose_found"] else None)
        output_frames.append({"frame_index_from_0": f["frame_index_from_0"], "time_s": f["time_s"], "pose_found": f["pose_found"],
                              "points": pts, "hips_left_right": hips})

    data = {
        "about": "Body points from MediaPipe Pose for one side of the body. "
                 "x and y are fractions of the frame width/height (0 = left/top, 1 = right/bottom). "
                 "frame_index_from_0 counts the video's first frame as 0; the page shows frame_index_from_0 + 1. "
                 "No angles, reps or judgements are included.",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "video": {"fps": info["fps"], "frame_count": len(frames), "duration_s": round(info["duration_s"], 3),
                  "width": frame_w, "height": frame_h},
        "model": "MediaPipe Pose Landmarker (full), models/pose_landmarker_full.task",
        "side": {"chosen": side, "average_visibility": avg_vis,
                 "rule": "Side with the higher average visibility across ear, shoulder, hip, knee, ankle, heel and toe over all frames."},
        "labels": {
            "visibility_threshold": threshold,
            "threshold_source": "squat_skill.yaml -> app_settings.visibility_min (app_assumption)",
            "observed": "visibility at or above the threshold; x/y are MediaPipe's own numbers",
            "estimated": "visibility below the threshold, but filled in by drawing a straight line between the "
                         "nearest observed positions before and after the gap",
            "missing": "visibility below the threshold and not filled in; x/y are null",
            "max_gap_seconds": MAX_GAP_SECONDS,
            "max_gap_source": "app_assumption (set in backend/pose.py, not in the document or squat_skill.yaml)",
        },
        "frames": output_frames,
    }
    out_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def relabel(landmarks_path: Path) -> dict:
    """Redo the observed / estimated / missing labels in an existing
    landmarks.json using the CURRENT visibility_min from squat_skill.yaml.
    Uses the raw MediaPipe numbers already saved, so no video work is needed."""
    data = json.loads(landmarks_path.read_text(encoding="utf-8"))
    threshold = read_visibility_threshold()
    side = data["side"]["chosen"]
    fps = data["video"]["fps"] or 30.0
    max_gap_frames = max(1, int(round(MAX_GAP_SECONDS * fps)))

    # Rebuild the shape label_track expects, from the saved raw numbers.
    frames = []
    for f in data["frames"]:
        pts = {name: {"x": p["raw_x"], "y": p["raw_y"], "visibility": p["visibility"]}
               for name, p in f["points"].items() if p["raw_x"] is not None}
        frames.append({"pose_found": f["pose_found"], side: pts})
    for name in POINTS:
        track = label_track(frames, side, name, threshold, max_gap_frames)
        for f, p in zip(data["frames"], track):
            f["points"][name] = p
    data["labels"]["visibility_threshold"] = threshold
    data["labels"]["relabelled_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    landmarks_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def label_track(frames, side, name, threshold, max_gap_frames):
    """Label one body point across all frames.

    Each result keeps the raw MediaPipe numbers (raw_x, raw_y, visibility)
    and adds: status, plus x/y to draw (null when missing).
    """
    n = len(frames)
    raw = []
    for f in frames:
        p = f[side].get(name) if f["pose_found"] else None
        raw.append(p)

    observed = [p is not None and p["visibility"] >= threshold for p in raw]
    out = []
    for i, p in enumerate(raw):
        base = {
            "raw_x": p["x"] if p else None,
            "raw_y": p["y"] if p else None,
            "visibility": p["visibility"] if p else 0.0,
        }
        if observed[i]:
            out.append({**base, "status": "observed", "x": p["x"], "y": p["y"]})
        else:
            out.append({**base, "status": "missing", "x": None, "y": None})

    # Fill short gaps that have an observed frame on BOTH sides.
    i = 0
    while i < n:
        if observed[i]:
            i += 1
            continue
        start = i
        while i < n and not observed[i]:
            i += 1
        end = i  # first observed frame after the gap (or n)
        gap = end - start
        if start > 0 and end < n and gap <= max_gap_frames:
            a, b = out[start - 1], out[end]
            for k in range(start, end):
                t = (k - (start - 1)) / (end - (start - 1))
                out[k]["status"] = "estimated"
                out[k]["x"] = round(a["x"] + (b["x"] - a["x"]) * t, 5)
                out[k]["y"] = round(a["y"] + (b["y"] - a["y"]) * t, 5)
    return out

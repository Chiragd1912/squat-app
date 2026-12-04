"""
The Python backend (FastAPI).

In plain English, it does four jobs:
  - Shows the web page (the files in the "public" folder).
  - Receives an uploaded video and saves it in uploads/<id>/.
  - Runs pose detection on it in the background (see pose.py).
  - Answers the page's questions: "How far along are you?" and
    "Give me the body points" (landmarks.json).

Start it with start-app.bat, or see the README steps.
"""

import json
import secrets
import threading
import traceback
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import bar, explain, measure, pose, reps, rules, view

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT / "public"
UPLOAD_DIR = ROOT / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

# Slice 8: ANTHROPIC_API_KEY / ANTHROPIC_MODEL may also be written in a .env file
# next to start-app.bat. Already-set environment variables win. Never printed.
explain.load_dotenv(ROOT / ".env")

ALLOWED_EXTS = {".mp4", ".mov", ".webm"}
MAX_SECONDS = 60
MAX_BYTES = 500 * 1024 * 1024

app = FastAPI(title="Squat Form Checker")


@app.middleware("http")
async def always_check_for_new_page_files(request: Request, call_next):
    """Tell the browser to check for a newer copy of the page's own files
    (index.html, app.js, style.css) every time, instead of quietly reusing an
    old copy. Without this, a browser can show a new page with an old app.js,
    and new buttons do nothing."""
    response = await call_next(request)
    path = request.url.path
    if not path.startswith("/api/") and not path.startswith("/uploads/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# Progress of each video being processed, kept in memory while the app runs.
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()


def set_job(job_id: str, **fields):
    with jobs_lock:
        jobs.setdefault(job_id, {}).update(fields)


def fail(status: int, message: str):
    raise HTTPException(status_code=status, detail=message)


@app.post("/api/videos")
async def upload_video(request: Request):
    name = unquote(request.headers.get("x-file-name", ""))
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        fail(400, f'"{name}" is not a supported video type. Please choose an MP4, MOV or WebM file.')

    job_id = secrets.token_hex(6)
    folder = UPLOAD_DIR / job_id
    folder.mkdir()
    video_path = folder / f"video{ext}"

    # Save the upload to disk piece by piece.
    size = 0
    with open(video_path, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BYTES:
                f.close()
                remove_folder(folder)
                fail(413, "This file is too large (over 500 MB).")
            f.write(chunk)
    if size == 0:
        remove_folder(folder)
        fail(400, "The uploaded file was empty.")

    # Double-check the length here too (the page already checked it).
    try:
        info = pose.video_info(video_path)
    except ValueError as e:
        remove_folder(folder)
        fail(400, str(e))
    if info["duration_s"] > MAX_SECONDS + 0.5:
        remove_folder(folder)
        fail(400, f"This video is {info['duration_s']:.1f} seconds long. The maximum is {MAX_SECONDS} seconds.")

    set_job(job_id, state="processing", message="Detecting body points...",
            frames_done=0, frames_total=info["frame_count"], file_name=name)
    threading.Thread(target=run_detection, args=(job_id, video_path), daemon=True).start()

    return {"id": job_id, "video_url": f"/uploads/{job_id}/video{ext}", "name": name}


def run_detection(job_id: str, video_path: Path):
    def progress(done, total):
        set_job(job_id, frames_done=done, frames_total=total)

    try:
        pose.detect(video_path, video_path.parent / "landmarks.json", on_progress=progress)
        set_job(job_id, message="Finding reps...")
        reps.find_reps(video_path.parent / "landmarks.json", video_path.parent / "reps.json")
        set_job(job_id, state="done", message="Body points ready.")
    except Exception as e:  # report any failure to the page in plain words
        traceback.print_exc()
        set_job(job_id, state="error", message=f"Pose detection failed: {e}")


@app.get("/api/videos/{job_id}/status")
def video_status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
    if job:
        return {"id": job_id, **job}
    # The app may have been restarted: fall back to what is on disk.
    if (UPLOAD_DIR / job_id / "landmarks.json").exists():
        return {"id": job_id, "state": "done", "message": "Body points ready."}
    fail(404, "Unknown video. Please upload it again.")


@app.get("/api/videos/{job_id}/landmarks")
def video_landmarks(job_id: str):
    if not job_id.isalnum():
        fail(400, "Invalid video id.")
    path = UPLOAD_DIR / job_id / "landmarks.json"
    if not path.exists():
        fail(404, "Body points are not ready yet.")
    # Add the side-view check, worked out with the cut-off in squat_skill.yaml as it is now.
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        data["view_check"] = view.check(data)
    except Exception as e:
        traceback.print_exc()
        data["view_check"] = {"looks_side_view": None, "note": f"The side-view check could not be made: {e}"}
    return JSONResponse(data)


# ---- Bar tracking (slice 3) -------------------------------------------------
# The page sends the spot you clicked on the first frame; tracking runs in the
# background, like pose detection.

@app.post("/api/videos/{job_id}/bar")
async def start_bar_tracking(job_id: str, request: Request):
    folder = video_folder(job_id)
    landmarks_path = folder / "landmarks.json"
    if not landmarks_path.exists():
        fail(409, "Body points are not ready yet. Wait for them before clicking the plate.")
    try:
        body = await request.json()
        x, y = float(body["x"]), float(body["y"])
    except Exception:
        fail(400, "The click position was not understood. Please click the plate again.")
    if not (0 <= x <= 1 and 0 <= y <= 1):
        fail(400, "Please click inside the video picture.")
    videos = [p for p in folder.glob("video.*")]
    if not videos:
        fail(404, "The video file is missing. Please upload it again.")

    key = f"{job_id}:bar"
    set_job(key, state="processing", message="Tracking the bar...", frames_done=0, frames_total=0)
    (folder / "bar.json").unlink(missing_ok=True)
    (folder / "no_bar.json").unlink(missing_ok=True)
    (folder / "measurements.json").unlink(missing_ok=True)
    threading.Thread(target=run_bar_tracking, args=(key, videos[0], landmarks_path, x, y), daemon=True).start()
    return {"id": job_id, "state": "processing"}


def run_bar_tracking(key: str, video_path: Path, landmarks_path: Path, x: float, y: float):
    def progress(done, total):
        set_job(key, frames_done=done, frames_total=total)

    try:
        bar.track(video_path, landmarks_path, video_path.parent / "bar.json", x, y, on_progress=progress)
        # Slice 5: measurements need the bar, so they are worked out right after it.
        set_job(key, message="Measuring...")
        make_measurements(video_path.parent)
        # Slice 6: the rule engine. A problem in squat_skill.yaml is reported
        # when the page asks for the assessment, so bar tracking still counts as done.
        set_job(key, message="Applying the rules...")
        (video_path.parent / "assessment.json").unlink(missing_ok=True)
        (video_path.parent / "explanation.json").unlink(missing_ok=True)
        try:
            rules.assess(video_path.parent)
            # Slice 8: Claude explains the results (code has already decided them).
            set_job(key, message="Writing the explanation...")
            make_explanation(video_path.parent)
        except rules.SkillError:
            traceback.print_exc()
        set_job(key, state="done", message="Bar tracked.")
    except Exception as e:
        traceback.print_exc()
        set_job(key, state="error", message=f"Bar tracking failed: {e}")


@app.post("/api/videos/{job_id}/no-bar")
def choose_no_bar(job_id: str):
    """You chose "No barbell in this video": skip bar tracking, then measure
    and apply the rules (the bar rules become cannot_assess: "no bar tracked")."""
    folder = video_folder(job_id)
    if not (folder / "landmarks.json").exists():
        fail(409, "Body points are not ready yet. Wait for them first.")
    for name in ("bar.json", "measurements.json", "assessment.json", "explanation.json"):
        (folder / name).unlink(missing_ok=True)
    with jobs_lock:
        jobs.pop(f"{job_id}:bar", None)
    (folder / "no_bar.json").write_text(json.dumps(
        {"no_bar": True, "about": 'You chose "No barbell in this video". Bar tracking was skipped.'}), encoding="utf-8")
    try:
        make_measurements(folder)
    except Exception as e:
        traceback.print_exc()
        fail(500, f"Measuring failed: {e}")
    try:
        rules.assess(folder)
        make_explanation(folder)
    except rules.SkillError:
        traceback.print_exc()   # reported when the page asks for the assessment
    return {"id": job_id, "state": "done", "no_bar": True}


@app.get("/api/videos/{job_id}/bar/status")
def bar_status(job_id: str):
    folder = video_folder(job_id)
    with jobs_lock:
        job = jobs.get(f"{job_id}:bar")
    if job:
        return {"id": job_id, **job}
    if (folder / "bar.json").exists():
        return {"id": job_id, "state": "done", "message": "Bar tracked."}
    fail(404, "The bar has not been tracked for this video yet.")


@app.get("/api/videos/{job_id}/bar")
def bar_result(job_id: str):
    path = video_folder(job_id) / "bar.json"
    if not path.exists():
        fail(404, "Bar positions are not ready yet.")
    return FileResponse(path, media_type="application/json")


# ---- Reps (slice 4) ---------------------------------------------------------

@app.get("/api/videos/{job_id}/reps")
def reps_result(job_id: str):
    folder = video_folder(job_id)
    path = folder / "reps.json"
    if not path.exists():
        # Videos uploaded before slice 4: work the reps out now.
        if not (folder / "landmarks.json").exists():
            fail(404, "Body points are not ready yet.")
        try:
            reps.find_reps(folder / "landmarks.json", path)
        except Exception as e:
            traceback.print_exc()
            fail(500, f"Finding reps failed: {e}")
    return FileResponse(path, media_type="application/json")


# ---- Measurements (slice 5): measurement only, not a judgement --------------

def make_measurements(folder: Path):
    if not (folder / "reps.json").exists():
        reps.find_reps(folder / "landmarks.json", folder / "reps.json")
    measure.compute(folder)


@app.get("/api/videos/{job_id}/measurements")
def measurements_result(job_id: str):
    folder = video_folder(job_id)
    path = folder / "measurements.json"
    if not path.exists():
        if not (folder / "bar.json").exists() and not (folder / "no_bar.json").exists():
            fail(404, "Measurements are made after the bar is tracked. Click the plate first.")
        try:
            make_measurements(folder)
        except Exception as e:
            traceback.print_exc()
            fail(500, f"Measuring failed: {e}")
    # If the video doesn't look like a side view, the page gets "Not shown" in place
    # of the side-view-only numbers. measurements.json on disk keeps the raw numbers.
    data = json.loads(path.read_text(encoding="utf-8"))
    check = view.check(json.loads((folder / "landmarks.json").read_text(encoding="utf-8")))
    data["view_check"] = check
    if check["looks_side_view"] is False:
        data = view.hide_side_view_numbers(data)
        data["view_check"] = check
        data["raw_numbers_note"] = "Raw numbers are kept in measurements.json on disk, for debugging only."
    return JSONResponse(data)


# ---- Rule engine (slice 6) --------------------------------------------------

@app.get("/api/videos/{job_id}/assessment")
def assessment_result(job_id: str):
    folder = video_folder(job_id)
    path = folder / "assessment.json"
    if not path.exists():
        if not (folder / "measurements.json").exists():
            fail(404, "The assessment is made after the bar is tracked. Click the plate first.")
        try:
            rules.assess(folder)
            (folder / "explanation.json").unlink(missing_ok=True)
        except rules.SkillError as e:
            fail(400, f"The rules could not be applied: {e}")
    return FileResponse(path, media_type="application/json")


@app.post("/api/videos/{job_id}/reassess")
def reassess(job_id: str):
    """Re-read squat_skill.yaml and redo every step that uses its numbers,
    without re-uploading: point labels (visibility_min), hidden-behind-bar
    flags, reps (rep thresholds, smoothing), measurements, and the rules.
    MediaPipe and the bar tracker are NOT run again."""
    folder = video_folder(job_id)
    has_bar = (folder / "bar.json").exists()
    if not has_bar and not (folder / "no_bar.json").exists():
        fail(409, "Click the plate (or choose \"No barbell in this video\") first.")
    try:
        rules.load_skill()   # check the YAML can be read before changing anything
        pose.relabel(folder / "landmarks.json")
        if has_bar:
            bar.recompute_hidden(folder / "bar.json", folder / "landmarks.json")
        reps.find_reps(folder / "landmarks.json", folder / "reps.json")
        measure.compute(folder)
        data = rules.assess(folder)
        (folder / "explanation.json").unlink(missing_ok=True)
        make_explanation(folder)          # Re-run writes a fresh explanation too
    except rules.SkillError as e:
        fail(400, f"The rules could not be applied: {e}")
    except (KeyError, TypeError, ValueError) as e:
        traceback.print_exc()
        fail(400, f"Something in squat_skill.yaml could not be used: {e!r}. Check app_settings.")
    return {"id": job_id, "state": "done", "assessed_at": data["assessed_at"]}


# ---- Explanation (slice 8): Claude explains, code decides --------------------

def make_explanation(folder: Path):
    try:
        explain.explain(folder)
    except Exception:
        # Never let the explanation break the assessment itself.
        traceback.print_exc()


@app.get("/api/videos/{job_id}/explanation")
def explanation_result(job_id: str):
    folder = video_folder(job_id)
    path = folder / "explanation.json"
    if not path.exists():
        if not (folder / "assessment.json").exists():
            fail(404, "The explanation is written after the assessment.")
        make_explanation(folder)
        if not path.exists():
            fail(500, "The explanation could not be written.")
    return FileResponse(path, media_type="application/json")


def video_folder(job_id: str) -> Path:
    if not job_id.isalnum():
        fail(400, "Invalid video id.")
    folder = UPLOAD_DIR / job_id
    if not folder.is_dir():
        fail(404, "Unknown video. Please upload it again.")
    return folder


def remove_folder(folder: Path):
    for p in folder.glob("*"):
        p.unlink(missing_ok=True)
    folder.rmdir()


# Uploaded videos (supports skipping around), then the web page itself.
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
app.mount("/", StaticFiles(directory=PUBLIC_DIR, html=True), name="page")

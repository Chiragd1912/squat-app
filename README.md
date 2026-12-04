# Squat Form Checker

## What the app does

You upload a **side-view video of a barbell back squat**. The app then:

1. finds body points (hip, knee, ankle, shoulder and so on) on every frame with MediaPipe Pose, and draws them over the video;
2. follows the barbell plate after **you click its centre** once (see "Using the app" below), and draws the bar path;
3. finds each repetition from how the hip moves up and down, and shows the reps on a timeline;
4. measures each rep (depth, back angle, bar drift, bar vs midfoot, knee vs toe);
5. checks each rep against the rules in **`squat_skill.yaml`**. Each check gets one of three results:
   `meets_standard`, `does_not_meet_standard` or `cannot_assess`. **Plain code decides every result. No AI model does.**
6. asks Claude to explain those results in plain English (a summary, one line per result, and up to 3 next steps).
   Claude only explains: it cannot change a result, and its reply is checked in code before it is shown.
   Only the text of `squat_skill.yaml` and the results are sent; **the video is never sent**.

Everything except the Claude explanation runs on your own computer. Uploads are kept in `uploads/`.

## Setup from a fresh clone (Windows)

1. **Install Python 3.12** (if you don't have it):
   ```powershell
   winget install --id Python.Python.3.12 -e --scope user
   ```
2. **Create the private Python folder (`.venv`)** inside the project folder:
   ```powershell
   cd path\to\squat-app
   & "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv
   ```
3. **Install the add-ons** listed in `backend/requirements.txt`:
   ```powershell
   .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
   ```
4. **Download the MediaPipe pose model** (Google, Apache 2.0 licence, about 9 MB) into `models\`,
   if `models\pose_landmarker_full.task` isn't already there:
   ```powershell
   New-Item -ItemType Directory -Force models
   Invoke-WebRequest https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task -OutFile models\pose_landmarker_full.task
   ```
   This is Google's official link from the MediaPipe Pose Landmarker guide:
   https://ai.google.dev/edge/mediapipe/solutions/vision/pose_landmarker
5. **Set the two settings** (see the next section).
6. **Start the app:** double-click **`start-app.bat`**. A black window opens, and a few seconds later your browser
   opens **http://localhost:8000**. Keep the black window open while you use the app; close it to stop the app.
   After any change to the code, close the black window and start the app again, because a running app keeps
   using the old code.

## Settings (environment variables)

| Name | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key, used only for the Claude explanation. |
| `ANTHROPIC_MODEL` | Optional. The Claude model to use. If empty, the app uses `claude-opus-5-5`. |

Either set them as Windows environment variables, or copy `.env.example` to `.env` (same folder) and fill in the
values there. `.env` is listed in `.gitignore`, so it is never committed. Never put a real key in `.env.example`
or in any other file. The app never prints or logs the key.

Without a key the app still works: the results are the same, and the explanations are built from templates,
marked "Explanation written from templates."

## Using the app

1. Choose a video (MP4, MOV or WebM, at most 60 seconds). Film from the side, level with the lifter, with the whole
   body and the bar in the frame and the camera still.
2. Wait while the body points are found.
3. **Manual step: click the centre of the barbell plate** on the first frame. The app can't find the plate by
   itself, so it waits for this click before it tracks the bar. If you clicked the wrong place, use
   **Redo plate click**. If there is no barbell, click **No barbell in this video** instead; the bar checks are then
   `cannot_assess`.
4. Wait while the bar is tracked, the reps are found, the rules are applied and the explanation is written.
5. Read the Assessment: the summary and next steps at the top, then one card per rep and check. Click
   **Show details** on a card for the rule, the numbers from the YAML, the frame used and the points used.
   **Re-run assessment** re-reads `squat_skill.yaml` and writes a new explanation without uploading again.

## Known limits

- **Side view only.** Front or angled videos fail the side-view check: every result is `cannot_assess`, and numbers
  that only make sense from the side are not shown. Some parts of the squat can't be judged from the side at all
  (stance width, toe angle, knees out, back flatness, bar position on the back, grip, thumbs and wrists, rack
  height); they are listed under "Not assessed from this video".
- **Many results will be `cannot_assess`.** Where the reference document gives no number to check against, the app
  doesn't make one up. Depth close to the knee (within 0.15 thigh lengths), or closer than the dots' own jitter, is
  "too close to call". Points that are hidden, not seen clearly, or behind the bar also give `cannot_assess`.
- **The plate click is manual**, and the bar tracker can lose the plate (fast movement, blur, the plate leaving
  the frame). Frames where the bar is lost aren't used for bar checks.
- **One lifter, one camera angle, a still camera.** Other people in the frame, zooming or panning will confuse it.
- **Video limits:** MP4, MOV or WebM; at most 60 seconds and 500 MB.
- **Body points are estimates** from MediaPipe and can be off, especially with baggy clothes, poor light or a plate
  covering the body. The app marks each point as observed, estimated or missing, and only observed points are used
  for measurements.
- **The explanation needs the internet and an API key**, and each run costs money (about $0.12 with
  `claude-opus-5-5` on the sample video; every run is recorded in `uploads/<id>/run_cost.json`). Every upload and
  every "Re-run assessment" makes a new call.
- **Windows only as set up:** `start-app.bat` and the commands above are for Windows.
- **Uploads are never deleted by the app.** They stay in `uploads/` (not committed) until you delete them.
- Videos uploaded with older versions of the app may be missing newer files (for example the side-view check);
  upload them again.
- This is a form-checking aid based on one reference document, not coaching or medical advice.

## Not included in this repo

- **The reference PDF** (`Document_for_skill.pdf`) and **the sample side-view squat video** were supplied with the
  assignment. They are left out on purpose (listed in `.gitignore`). `squat_skill.yaml` cites the PDF's pages,
  but the app never reads the PDF itself.
- **To try the app with your own video:** you don't need to put it in any folder. Start the app, click
  **Pick a video file** and choose a side-view squat video from anywhere on your computer. The app copies it into
  `uploads/<id>/` and writes all its results there. `uploads/` is not committed either.
- **The "unsuitable video" test** (the side-view check failing) used a front-view clip that is not published.
  Screenshots of that test are in the `evidence/` folder instead.

## Where things are

| Path | What it is |
|---|---|
| `public/` | The web page (HTML, CSS and the JavaScript that draws the overlay) |
| `backend/app.py` | The FastAPI backend: serves the page, receives uploads, reports progress |
| `backend/pose.py` | Pose detection, side choice and observed/estimated/missing labels |
| `backend/bar.py` | Plate tracking (CSRT), lost frames, and which points are hidden behind the plate |
| `backend/reps.py` | Rep detection from smoothed hip height (start, bottom, end) |
| `backend/measure.py` | Per-rep measurements (measurement only, not a judgement) |
| `backend/view.py` | Side-view check (left-right hip gap ÷ thigh length) |
| `backend/explain.py` | Claude explanation layer: builds what is sent, checks the reply, template fallback, token cost |
| `.env.example` | The names of the two settings (`ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`); copy to `.env` and fill in |
| `backend/rules.py` | The rule engine: reads `squat_skill.yaml` on every run and writes `assessment.json` |
| `models/pose_landmarker_full.task` | The MediaPipe model file |
| `uploads/<id>/` | Each uploaded video plus its `landmarks.json`, `bar.json`, `reps.json`, `measurements.json`, `assessment.json`, `explanation.json` and `run_cost.json` (or `no_bar.json` instead of `bar.json` if you chose "No barbell in this video") |
| `squat_skill.yaml` | The rules. Read-only for the app. The app reads `app_settings.visibility_min`, `jitter_window_frames`, `rep_min_drop_thighs`, `rep_standing_tolerance_thighs`, `depth_uncertainty_band_fraction_of_thigh`, `noise_rule`, `side_view_max_hip_gap_thighs`, `min_reps_for_summary`, plus `assessable_criteria`, `not_assessable_from_side_view`, `global.results_allowed` and `document_form` |

## App assumptions (not from the reference document)

- Visibility threshold for "observed": `app_settings.visibility_min` in `squat_skill.yaml` (currently 0.5).
- Gaps are only filled in ("estimated") if they're at most **0.5 seconds** long. This is set as `MAX_GAP_SECONDS` in `backend/pose.py`.
- Bar tracking settings live at the top of `backend/bar.py`:
  - a frame is "lost" if the plate centre jumps more than **0.5 plate radii per frame**;
  - after a loss, a plate-sized circle (within **±20%**) must be found in **2 frames in a row** before tracking restarts;
  - if no circle is found around your click, the plate radius is guessed as **0.45 × shoulder-to-hip distance**.
- "Hidden behind the bar" = the point lies inside the tracked plate circle on that frame.
- Rep detection (`backend/reps.py`):
  - the hip height is smoothed over `app_settings.jitter_window_frames` frames (from `squat_skill.yaml`);
  - a rep needs the hip to drop **more than `app_settings.rep_min_drop_thighs`** thigh lengths below standing
    (from `squat_skill.yaml`, currently 0.5);
  - "standing" = within **`app_settings.rep_standing_tolerance_thighs`** thigh lengths of standing height
    (from `squat_skill.yaml`, currently 0.15);
  - both rep thresholds are shown on the page under the rep timeline, marked "app assumption, not from the document";
  - set in `backend/reps.py`: standing height = the 5th percentile of hip height, and if the hip is missing on more
    than 20% of frames, no reps are reported.

## Measurements (`backend/measure.py`)

Measurement only, not a judgement. Distances are worked out in pixels, then divided by a ruler.

- **Rulers:**
  - thigh length = median hip-to-knee distance over all frames where both are observed;
  - foot length = median heel-to-toe distance over all frames where both are observed;
  - "in front" = towards the toes, worked out from which way the toes point in the picture.
- **Which points count:** every point a measurement uses must be **observed**. The shoulder must also not be hidden
  behind the bar, and the bar must be **tracked** (not lost). Otherwise the result is "not measurable", with the reason.
- **Depth:** (knee height − hip height) ÷ thigh length, on the frame with the lowest observed hip within 5 frames
  either side of the rep's bottom frame. + = hip above the knee dot.
- **Back angle:** angle of the hip-to-shoulder line above horizontal, on the rep's bottom frame.
- **Bar drift:** the furthest the plate centre moves sideways from its position on the rep's start frame, over the
  whole rep, ÷ thigh length.
- **Bar vs midfoot:** (bar x − midpoint of heel and toe) ÷ foot length, on the bottom frame. + = towards the toes.
- **Knee vs toe:** (knee x − toe x) ÷ foot length, on the bottom frame. + = knee in front of the toe.
- **Noise (hip, knee):** on the 11 frames around the bottom, how far each dot is from the midpoint of where it was
  one frame before and one frame after, averaged, ÷ thigh length. The largest single jump is also stored.

## Assessment (`backend/rules.py`)

- **Every number and rule comes from `squat_skill.yaml`**, read again on every run. Nothing is hard-coded and no AI model is used.
  If the YAML can't be read or a value has the wrong type, the page shows "The rules could not be applied: ..." and nothing is changed.
- For each rep and each criterion in `assessable_criteria`, the code follows that criterion's `decision_logic`:
  - a needed number that is `null` in the YAML (for example a tolerance the document doesn't give) → `cannot_assess`,
    with the measurement still shown;
  - a measurement that is "not measurable" → `cannot_assess`, with the measurement's reason;
  - a criterion the app has no measurement for yet → `cannot_assess`.
- **Depth** (`DEPTH_01`) has two extra app assumptions, both in `app_settings` and labelled `app_assumption`:
  - `depth_uncertainty_band_fraction_of_thigh: 0.15` → if the hip is within 0.15 thigh lengths of the knee dot
    (above or below), the result is `cannot_assess`;
  - `noise_rule: cannot_assess_if_margin_below_largest_jump` → if the hip-to-knee gap is smaller than the largest
    single-frame jump of the hip or knee dot near the bottom, the result is `cannot_assess`.
- Choices made in code (not numbers): bar vs midfoot is checked on the bottom frame only; a knee-vs-toe `band` must be
  written as two numbers `[low, high]`.
- Every `cannot_assess` finding has a **reason type** (`reason_type` in `assessment.json`), shown on its card with a
  matching message:
  - `no_document_standard`: a tolerance or band is null, or not usable (the document gives no measurable limit);
  - `video_limit`: a point hidden or not observed, the bar lost, or the dot jumps not measurable. The message names the specific reason;
  - `too_close_to_call`: depth inside the uncertainty band, or the gap smaller than the dot noise;
  - `not_measured_by_app`: the app has no measurement for this criterion yet.
  If a finding has both a missing standard and a video problem, `no_document_standard` is used, because a better video
  would not help. Only `does_not_meet_standard` shows the document's feedback text; `meets_standard` shows none.
- Each finding shows: rep, criterion id, YAML page (source), result, evidence frame and time with a jump button,
  measured value, points used (observed / estimated / hidden), `threshold_origin`, the YAML feedback text and a one-line reason.
- The page also lists `not_assessable_from_side_view` under "Not assessed from this video".
- **Re-run assessment** re-reads the YAML and redoes the point labels, hidden-behind-bar flags, reps, measurements and
  rules. It does not upload the video again or re-run MediaPipe or the bar tracker. To try it: change a number in
  `squat_skill.yaml`, save, click the button.

## Side-view check and "No barbell" (`backend/view.py`)

- **Side-view check.** Filmed from the side, the left and right hips sit almost on top of each other; from the front
  they are far apart. The app takes the sideways gap between the two hips on every frame where both are seen
  (visibility at or above `visibility_min`), uses the middle value (median), and divides it by the thigh length.
  - Measured: sample side-view video **0.082**; front-view video **0.557**.
  - Cut-off: `app_settings.side_view_max_hip_gap_thighs: 0.3` in `squat_skill.yaml` (app assumption), between the two.
  - Above the cut-off, a banner says "This doesn't look like a side-view video, so we can't assess your form from it.",
    and every finding is `cannot_assess`, reason type `video_limit`, reason "not a side view".
  - Numbers that only mean something from the side (Depth, Back angle, Knee vs toe, Bar vs midfoot, Hip drive) are
    replaced on the page, in the measurements table and on the finding cards, by "Not shown: measurements from this
    camera angle would be misleading". The raw numbers stay in `measurements.json` on disk, for debugging only.
  - On every finding card, "YAML rule for this result" shows the side-view check, and "Numbers from YAML" shows
    `side_view_max_hip_gap_thighs` (app assumption).
  - Videos that pass the check are shown exactly as before.
  - The number and the cut-off are shown under the video ("Side-view check: ...").
  - Videos uploaded before this check existed show "Side-view check not made"; upload them again.
- **No barbell in this video.** A button next to the plate click. Bar tracking is skipped, no bar path is drawn,
  nothing is marked "hidden behind the bar", and the bar rules (bar drift, bar vs midfoot) are `cannot_assess`,
  reason type `video_limit`, reason "no bar tracked". "Redo plate click" switches back to tracking a bar.

## Explanations by Claude (`backend/explain.py`)

- **Code decides, Claude explains.** After the rules run, the app sends Claude the text of `squat_skill.yaml` and
  the findings (rep, criterion, pages, result, reason type, measured value in words, uncertainty). **The video is
  never sent.** When the side-view check fails, the side-view-only numbers are not sent either.
- Claude is told to use only the skill, never change a result, never add a rule, number or page, write plainly,
  be honest about what can't be assessed, and say first if the video isn't a side view. It must reply in JSON:
  a 3-5 sentence summary, 1-2 sentences per finding, and up to 3 next steps.
- **Checked in code** before anything is shown: every result must match the code's result (one explanation per
  finding), every page cited must be in `squat_skill.yaml`, every number must appear in the input, at most 3 next
  steps, no "good"/"bad", and the summary must start with the side-view warning when the check failed. If a check
  fails, Claude gets one retry with the list of problems. If that also fails, or the API can't be reached (no key,
  no internet, a refusal), the page shows text built from templates, marked "Explanation written from templates."
- **Settings:** the key comes from `ANTHROPIC_API_KEY`, the model from `ANTHROPIC_MODEL` (default `claude-opus-5-5`).
  Either set them as Windows environment variables, or copy `.env.example` to `.env` and fill them in there.
  `.env` is in `.gitignore`. The key is never printed or logged.
- **Cost:** each run's input/output/cache tokens and an estimated cost are added to `uploads/<id>/run_cost.json`
  (and shown in the app's black window). Prices come from https://platform.claude.com/docs/en/about-claude/pricing
  (checked 2026-12-04; Claude Opus 5.5: $4 per million input tokens, $20 per million output tokens).
- **Re-run assessment** writes a new explanation (and adds a new run to `run_cost.json`).
- On the page: the summary and next steps sit at the top of the Assessment; each card starts with its explanation,
  and the technical rows are under "Show details".

## Frame numbers

- **The files** (`landmarks.json`, `bar.json`, `reps.json`) store every frame number in a field called
  **`frame_index_from_0`**: the video's first frame is 0.
- **The page** shows frame numbers **counting from 1**: page frame number = `frame_index_from_0` + 1.
  So "Frame 60" on the page is `frame_index_from_0: 59` in the files.
- Videos uploaded before this change used a field called `frame`; upload them again to get the new files.

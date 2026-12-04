// What happens when you pick a file:
// 1. Check the file type (MP4, MOV or WebM).
// 2. Read the video's length in the browser. Reject anything over 60 seconds.
// 3. Upload it to the Python backend, showing a progress bar.
// 4. Play the uploaded copy back.
// 5. Ask the backend how pose detection is going ("Detecting body points...").
// 6. When it's done, fetch the body points and draw them over the video,
//    matched to whatever moment of the video is showing.
// 7. MANUAL STEP: show the first frame and ask you to click the plate centre.
// 8. The backend follows the plate; draw the bar's path, and draw head and
//    shoulder points that sit inside the plate as "hidden behind the bar".
// Also: show the reps the backend found on a timeline under the video.

const MAX_SECONDS = 60;
const ALLOWED = {
  mp4: 'video/mp4',
  mov: 'video/quicktime',
  webm: 'video/webm',
};

// Lines to draw between body points (all on the one chosen side).
const BONES = [
  ['nose', 'ear'],
  ['ear', 'shoulder'],
  ['shoulder', 'hip'],
  ['hip', 'knee'],
  ['knee', 'ankle'],
  ['ankle', 'heel'],
  ['heel', 'toe'],
  ['toe', 'ankle'],
];
const COLOR = '#22d3ee';        // body points
const BAR_COLOR = '#f97316';    // bar path and plate
const HIDDEN_COLOR = '#e879f9'; // points hidden behind the bar

const $ = (id) => document.getElementById(id);
const fileInput = $('file-input');
const fileName = $('file-name');
const errorBox = $('error');
const progressWrap = $('progress-wrap');
const progressBar = $('progress-bar');
const progressText = $('progress-text');
const progressPercent = $('progress-percent');
const statusBox = $('status');
const playerCard = $('player-card');
const player = $('player');
const canvas = $('overlay');
const ctx = canvas.getContext('2d');
const videoInfo = $('video-info');
const overlayInfo = $('overlay-info');
const showOverlay = $('show-overlay');

const manualStep = $('manual-step');
const barControls = $('bar-controls');
const showBar = $('show-bar');

let landmarks = null;   // contents of landmarks.json once ready
let barData = null;     // contents of bar.json once ready
let repData = null;     // contents of reps.json once ready
let measureData = null; // contents of measurements.json once ready
let assessData = null;  // contents of assessment.json once ready
let assessError = '';   // why the rules could not be applied (e.g. a YAML problem)
let explainData = null; // contents of explanation.json (Claude's or the template text)
let explainError = '';  // why the explanation could not be loaded (shown, never hidden)

// Load explanation.json. On failure, keep the reason so the page can show it.
async function loadExplanation() {
  explainData = null;
  explainError = '';
  try {
    const ex = await fetch(`/api/videos/${videoId}/explanation`);
    if (ex.ok) explainData = await ex.json();
    else explainError = ex.status === 404
      ? "the app's server does not have the explanation step (it is running older code). Restart the app, then click 'Re-run assessment'."
      : await errorText(ex, 'the server could not write it.');
  } catch (err) {
    explainError = `the server could not be reached (${err.message}).`;
  }
}
let videoId = null;     // the backend's id for the current video
let picking = false;    // true while waiting for your plate click
let currentRun = 0;     // stops an older upload's results replacing a newer one

fileInput.addEventListener('change', async () => {
  const file = fileInput.files[0];
  const run = ++currentRun;
  resetView();
  if (!file) return;

  fileName.textContent = `Selected: ${file.name} (${formatSize(file.size)})`;

  // 1. File type
  const ext = file.name.split('.').pop().toLowerCase();
  if (!ALLOWED[ext]) {
    showError(`"${file.name}" is not a supported video type. Please choose an MP4, MOV or WebM file.`);
    return;
  }

  // 2. Length
  let seconds;
  try {
    seconds = await readDuration(file);
  } catch {
    showError(`We couldn't read "${file.name}" as a video. The file may be damaged, or it uses a format your browser can't open. Try exporting it again as MP4.`);
    return;
  }
  if (seconds > MAX_SECONDS) {
    showError(`This video is ${formatTime(seconds)} long. The maximum is ${MAX_SECONDS} seconds. Please trim it and try again.`);
    return;
  }

  // 3. Upload
  let uploaded;
  try {
    uploaded = await upload(file, ext);
  } catch (err) {
    showError(err.message);
    return;
  }
  if (run !== currentRun) return;

  // 4. Play back
  videoId = uploaded.id;
  progressText.textContent = 'Upload complete';
  player.src = uploaded.video_url;
  playerCard.hidden = false;
  videoInfo.textContent = `${file.name} · ${formatTime(seconds)} · ${formatSize(file.size)}`;

  // 5. Wait for pose detection
  try {
    await waitForJob(`/api/videos/${uploaded.id}/status`, 'Detecting body points...', run);
    if (run !== currentRun) return;
    const res = await fetch(`/api/videos/${uploaded.id}/landmarks`);
    if (!res.ok) throw new Error(await errorText(res, 'Could not load the body points.'));
    landmarks = await res.json();
  } catch (err) {
    if (run === currentRun) showError(err.message);
    return;
  }
  if (run !== currentRun) return;

  // 6. Show the overlay
  setStatus(`Body points ready: ${landmarks.frames.length} frames analysed.`);
  $('threshold').textContent = landmarks.labels.visibility_threshold;
  const s = landmarks.side;
  $('side-info').textContent =
    `Using the ${s.chosen} side of the body (average visibility: left ${s.average_visibility.left.toFixed(2)}, right ${s.average_visibility.right.toFixed(2)}).`;
  overlayInfo.hidden = false;
  renderViewCheck();
  drawOverlay();

  // Reps (found by the backend from the hip height)
  try {
    const res = await fetch(`/api/videos/${uploaded.id}/reps`);
    if (!res.ok) throw new Error(await errorText(res, 'Could not load the reps.'));
    repData = await res.json();
  } catch (err) {
    if (run === currentRun) showError(err.message);
    return;
  }
  if (run !== currentRun) return;
  renderReps();

  // 7. Manual step: ask for the plate click
  startPicking();
});

// ---- Rep timeline ------------------------------------------------------------
// A strip under the video: one shaded band per rep (start to end), a line at
// start and end, a triangle at the bottom, the hip-height curve, and an orange
// playhead. Clicking a rep jumps to its bottom frame; clicking anywhere else
// jumps to that moment.
const SVG_NS = 'http://www.w3.org/2000/svg';
const timeline = $('timeline');

function svgEl(tag, attrs) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
}

function videoDuration() {
  const f = landmarks.frames;
  return f[f.length - 1].time_s + 1 / (landmarks.video.fps || 30);
}

function renderReps() {
  $('reps').hidden = false;
  timeline.replaceChildren();
  $('timeline-labels').replaceChildren();
  $('rep-list').replaceChildren();

  const reps = repData.reps;
  $('rep-summary').textContent = reps.length === 0
    ? 'No clear repetitions found in this video'
    : `${reps.length} ${reps.length === 1 ? 'rep' : 'reps'} found`;

  // Extra explanation (e.g. "The hip could not be seen on enough frames.") and
  // any movement that was left out, with the reason.
  const notes = [repData.message.replace(/^(No clear repetitions found in this video\.|\d+ reps? found\.)\s*/, '')];
  for (const n of repData.not_counted) {
    notes.push(`A movement with its lowest point at ${n.bottom.time_s.toFixed(2)} s was not counted: ${n.reason}.`);
  }
  $('rep-note').textContent = notes.filter(Boolean).join(' ');

  // The two rep thresholds, as read by the backend from squat_skill.yaml.
  const m = repData.method;
  $('rep-settings').textContent =
    `Rep settings: "standing" = hip within ${m.standing_tolerance_thighs} thigh lengths of standing height; ` +
    `a real squat = hip drops more than ${m.min_drop_thighs} thigh lengths below standing ` +
    '(app assumption, not from the document).';

  const dur = videoDuration();
  const X = (t) => (t / dur) * 1000;

  // Hip-height curve (only drawn where the hip was seen).
  const drops = (repData.signal && repData.signal.drop_thighs) || [];
  const maxDrop = Math.max(0.5, ...drops.filter((d) => d !== null));
  let path = '';
  let pen = false;
  drops.forEach((d, i) => {
    if (d === null) { pen = false; return; }
    const x = X(landmarks.frames[i].time_s);
    const y = 18 + (Math.max(d, 0) / maxDrop) * 56;
    path += `${pen ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`;
    pen = true;
  });

  reps.forEach((rep) => {
    const band = svgEl('rect', { class: 'band', x: X(rep.start.time_s), y: 0,
      width: Math.max(2, X(rep.end.time_s) - X(rep.start.time_s)), height: 80 });
    band.dataset.rep = rep.rep;
    const title = svgEl('title', {});
    title.textContent = `Rep ${rep.rep}: click to jump to its bottom (${rep.bottom.time_s.toFixed(2)} s)`;
    band.appendChild(title);
    timeline.appendChild(band);
    for (const edge of [rep.start, rep.end]) {
      timeline.appendChild(svgEl('line', { class: 'edge', x1: X(edge.time_s), x2: X(edge.time_s), y1: 0, y2: 80 }));
    }
    const bx = X(rep.bottom.time_s);
    timeline.appendChild(svgEl('polygon', { class: 'tri', points: `${bx - 9},62 ${bx + 9},62 ${bx},78` }));

    const label = document.createElement('span');
    label.className = 'timeline-label';
    label.style.left = `${(X(rep.bottom.time_s) / 10).toFixed(2)}%`;
    label.textContent = `Rep ${rep.rep}`;
    $('timeline-labels').appendChild(label);

    const row = document.createElement('div');
    row.className = 'rep-row';
    row.dataset.rep = rep.rep;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'secondary';
    btn.innerHTML = `<strong>Rep ${rep.rep}</strong> · start ${rep.start.time_s.toFixed(2)} s · ` +
      `bottom ${rep.bottom.time_s.toFixed(2)} s (frame ${rep.bottom.frame_index_from_0 + 1}) · end ${rep.end.time_s.toFixed(2)} s`;
    btn.addEventListener('click', () => jumpToFrame(rep.bottom.frame_index_from_0));
    row.appendChild(btn);
    for (const [name, mark] of [['start', rep.start], ['end', rep.end]]) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'secondary small';
      b.textContent = `Go to ${name} (frame ${mark.frame_index_from_0 + 1})`;
      b.addEventListener('click', () => jumpToFrame(mark.frame_index_from_0));
      row.appendChild(b);
    }
    $('rep-list').appendChild(row);
  });

  if (path) timeline.appendChild(svgEl('path', { class: 'curve', d: path }));
  timeline.appendChild(svgEl('line', { id: 'playhead', class: 'playhead', x1: 0, x2: 0, y1: 0, y2: 80 }));
  updatePlayhead(player.currentTime);
}

// Jump to exactly one frame (frame numbers as in the JSON files, from 0).
// We aim for the middle of that frame's time on screen, halfway to the next
// frame, so the browser, the frame counter and the dots all land on it.
function jumpToFrame(index) {
  if (picking) {
    setStatus('Finish the manual step first: click the centre of the plate end on the first frame.');
    return;
  }
  const frames = landmarks.frames;
  const start = frames[index].time_s;
  const next = index + 1 < frames.length ? frames[index + 1].time_s : start + 1 / (landmarks.video.fps || 30);
  player.pause();
  player.currentTime = (start + next) / 2;
}

// What a click on the timeline does depends only on WHERE along the strip you
// click, not on which drawn shape is under the mouse:
//   - near a rep's start or end line -> that start or end frame
//   - anywhere else inside a rep      -> that rep's bottom frame
//   - outside every rep               -> that moment of the video
const EDGE_GRAB_PX = 8;
timeline.addEventListener('click', (e) => {
  if (!repData) return;
  if (picking) {
    setStatus('Finish the manual step first: click the centre of the plate end on the first frame.');
    return;
  }
  const rect = timeline.getBoundingClientRect();
  const dur = videoDuration();
  const t = ((e.clientX - rect.left) / rect.width) * dur;
  const px = (time) => (time / dur) * rect.width + rect.left;
  for (const rep of repData.reps) {
    for (const mark of [rep.start, rep.end]) {
      if (Math.abs(e.clientX - px(mark.time_s)) <= EDGE_GRAB_PX) { jumpToFrame(mark.frame_index_from_0); return; }
    }
  }
  const rep = repData.reps.find((r) => t >= r.start.time_s && t <= r.end.time_s);
  if (rep) { jumpToFrame(rep.bottom.frame_index_from_0); return; }
  player.currentTime = t;
});

function updatePlayhead(t) {
  const ph = document.getElementById('playhead');
  if (!ph || !landmarks || !repData) return;
  const x = (t / videoDuration()) * 1000;
  ph.setAttribute('x1', x);
  ph.setAttribute('x2', x);
  // Highlight the rep button you're currently inside.
  for (const row of $('rep-list').children) {
    const rep = repData.reps.find((r) => String(r.rep) === row.dataset.rep);
    row.firstChild.classList.toggle('active', !!rep && t >= rep.start.time_s && t <= rep.end.time_s + 0.04);
  }
}

// ---- Manual step: clicking the plate ---------------------------------------
function startPicking() {
  picking = true;
  setBarLegend(true);
  barData = null;
  measureData = null;
  $('measurements').hidden = true;
  assessData = null;
  explainData = null;
  $('assessment-card').hidden = true;
  player.pause();
  player.currentTime = 0;          // first frame
  player.controls = false;         // so the click doesn't start playback
  canvas.classList.add('picking');
  manualStep.hidden = false;
  barControls.hidden = true;
  $('bar-info').textContent = '';
  setStatus('Manual step: click the centre of the plate end on the video.');
  manualStep.scrollIntoView({ behavior: 'smooth', block: 'start' });
  drawOverlay();
}

function stopPicking() {
  picking = false;
  player.controls = true;
  canvas.classList.remove('picking');
  manualStep.hidden = true;
}

canvas.addEventListener('click', async (e) => {
  if (!picking) return;
  const rect = canvas.getBoundingClientRect();
  const pic = pictureRect();
  const x = (e.clientX - rect.left - pic.ox) / pic.pw;
  const y = (e.clientY - rect.top - pic.oy) / pic.ph;
  if (x < 0 || x > 1 || y < 0 || y > 1) {
    setStatus('That click was outside the video picture. Please click the centre of the plate end.');
    return;
  }
  stopPicking();
  const run = currentRun;
  errorBox.hidden = true;
  try {
    const res = await fetch(`/api/videos/${videoId}/bar`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ x, y }),
    });
    if (!res.ok) throw new Error(await errorText(res, 'Could not start bar tracking.'));
    await waitForJob(`/api/videos/${videoId}/bar/status`, 'Tracking the bar...', run);
    if (run !== currentRun) return;
    const got = await fetch(`/api/videos/${videoId}/bar`);
    if (!got.ok) throw new Error(await errorText(got, 'Could not load the bar positions.'));
    barData = await got.json();
    const mres = await fetch(`/api/videos/${videoId}/measurements`);
    if (!mres.ok) throw new Error(await errorText(mres, 'Could not load the measurements.'));
    measureData = await mres.json();
    await loadAssessment();
  } catch (err) {
    if (run !== currentRun) return;
    showError(err.message + ' Click "Redo plate click" to try again.');
    barControls.hidden = false;
    return;
  }
  if (run !== currentRun) return;
  const s = barData.summary;
  setStatus(`Bar tracked: ${s.tracked} frames followed, ${s.lost} lost.`);
  $('bar-info').textContent =
    `Tracker: ${barData.tracker}. Plate size: ${barData.plate.radius_source}.`;
  barControls.hidden = false;
  drawOverlay();
  renderMeasurements();
  renderAssessment();
});

$('redo-bar').addEventListener('click', startPicking);

// "No barbell in this video": skip bar tracking; measure and apply the rules.
$('no-bar').addEventListener('click', async () => {
  if (!picking) return;
  stopPicking();
  const run = currentRun;
  errorBox.hidden = true;
  setStatus('No barbell: skipping bar tracking. Measuring and applying the rules...');
  try {
    const res = await fetch(`/api/videos/${videoId}/no-bar`, { method: 'POST' });
    if (!res.ok) throw new Error(await errorText(res, 'Could not skip bar tracking.'));
    barData = null;
    const mres = await fetch(`/api/videos/${videoId}/measurements`);
    if (!mres.ok) throw new Error(await errorText(mres, 'Could not load the measurements.'));
    measureData = await mres.json();
    await loadAssessment();
  } catch (err) {
    if (run !== currentRun) return;
    showError(err.message + ' Click "Redo plate click" to try again.');
    barControls.hidden = false;
    return;
  }
  if (run !== currentRun) return;
  setStatus('No barbell in this video: bar tracking skipped.');
  setBarLegend(false);
  $('bar-info').textContent = 'No barbell in this video (your choice): bar tracking skipped, so no bar path is drawn.';
  barControls.hidden = false;
  drawOverlay();
  renderMeasurements();
  renderAssessment();
});

// The bar-path and "hidden behind the bar" legend lines only make sense with a bar.
function setBarLegend(show) {
  for (const li of document.querySelectorAll('.bar-legend')) li.hidden = !show;
}

// Side-view check (worked out by the backend; the cut-off is in squat_skill.yaml).
function renderViewCheck() {
  const v = landmarks && landmarks.view_check;
  const notSide = !!v && v.looks_side_view === false;
  $('view-banner').hidden = !notSide;
  if (!v) { $('view-info').textContent = ''; return; }
  $('view-info').textContent = v.hip_gap_thighs === null || v.hip_gap_thighs === undefined
    ? `Side-view check not made: ${v.note || 'no reason given'}`
    : `Side-view check: left-right hip gap = ${v.hip_gap_thighs} thigh lengths (median over ${v.frames_used} frames); ` +
      `cut-off ${v.cutoff ?? 'null'} (app assumption, from squat_skill.yaml) → ` +
      (v.looks_side_view === true ? 'looks like a side view.' : v.looks_side_view === false
        ? "doesn't look like a side view." : `not decided: ${v.note}`);
}

// ---- Assessment (slice 6): results decided in code from squat_skill.yaml ----
async function loadAssessment() {
  assessData = null;
  assessError = '';
  const res = await fetch(`/api/videos/${videoId}/assessment`);
  if (res.ok) assessData = await res.json();
  else { assessError = await errorText(res, 'The assessment could not be loaded.'); return; }
  await loadExplanation();
}

// Summary, next steps and who wrote them, at the top of the Assessment card.
function renderExplanation() {
  const box = $('explanation-box');
  box.replaceChildren();
  const ex = explainData;
  $('model-name').textContent = !ex ? 'nobody yet (no explanation loaded)'
    : ex.source === 'claude' ? ex.model : 'templates (no model was used for this run)';
  if (!ex) {
    // Never fail silently: say that the explanation is missing, and why.
    box.appendChild(el('h3', 'What this means'));
    box.appendChild(el('p', `No explanation could be loaded: ${explainError || 'no reason given.'}`, 'template-note'));
    box.hidden = false;
    return;
  }
  box.appendChild(el('h3', 'What this means'));
  if (ex.source !== 'claude') {
    box.appendChild(el('p', ex.note, 'template-note'));
    if (ex.why_templates) box.appendChild(el('p', `Why: ${ex.why_templates}.`, 'muted small-note'));
  }
  box.appendChild(el('p', ex.summary, 'summary-text'));
  if (ex.next_steps && ex.next_steps.length) {
    box.appendChild(el('h4', 'What to do next'));
    const ol = el('ol');
    for (const n of ex.next_steps) ol.appendChild(el('li', n.text));
    box.appendChild(ol);
  }
  box.hidden = false;
}

const RESULT_WORDS = {
  meets_standard: 'meets_standard',
  does_not_meet_standard: 'does_not_meet_standard',
  cannot_assess: 'cannot_assess',
};

function addRow(dl, label, content) {
  dl.appendChild(el('dt', label));
  const dd = el('dd');
  if (content instanceof Node) dd.appendChild(content); else dd.textContent = content;
  dl.appendChild(dd);
}

function renderAssessment() {
  const card = $('assessment-card');
  card.hidden = false;
  const sumBox = $('assessment-summary');
  const list = $('findings');
  const na = $('not-assessed');
  sumBox.replaceChildren();
  list.replaceChildren();
  na.replaceChildren();

  if (!assessData) {
    sumBox.appendChild(el('p', assessError || 'No assessment yet.', 'error'));
    return;
  }
  renderExplanation();
  const s = assessData.summary;
  $('assess-view-banner').hidden = !(assessData.view_check && assessData.view_check.looks_side_view === false);
  $('rerun-status').textContent = `Last run: ${assessData.assessed_at} (squat_skill.yaml version ${s.skill_version ?? '?'})`;

  // Summary
  const grid = el('div', null, 'summary-grid');
  const stat = (num, label) => { const d = el('div', null, 'stat'); d.appendChild(el('b', String(num))); d.appendChild(el('span', label)); return d; };
  grid.appendChild(stat(s.reps_found, s.reps_found === 1 ? 'rep found' : 'reps found'));
  grid.appendChild(stat(s.criteria_per_rep, 'criteria per rep'));
  grid.appendChild(stat(s.assessed, 'findings assessed'));
  grid.appendChild(stat(s.not_assessed, 'findings not assessed (cannot_assess)'));
  sumBox.appendChild(grid);
  sumBox.appendChild(el('p',
    `Of ${s.findings} findings (${s.reps_found} reps × ${s.criteria_per_rep} criteria): ` +
    `${s.counts.meets_standard} meets_standard, ${s.counts.does_not_meet_standard} does_not_meet_standard, ` +
    `${s.counts.cannot_assess} cannot_assess.`));
  for (const r of s.per_rep) {
    sumBox.appendChild(el('p', `Rep ${r.rep}: ${r.assessed} of ${r.criteria} criteria assessed, ${r.not_assessed} not assessed.`, 'muted'));
  }
  if (!s.enough_reps) {
    sumBox.appendChild(el('p', `Fewer reps than app_settings.min_reps_for_summary (${s.min_reps_for_summary}).`, 'muted'));
  }
  if (s.document_form) {
    sumBox.appendChild(el('p', `Form note from the YAML: ${s.document_form} This app does not check which squat form the video shows.`, 'form-note'));
  }

  // Findings, grouped by rep
  let lastRep = null;
  for (const f of assessData.findings) {
    if (f.rep !== lastRep) { list.appendChild(el('h4', `Rep ${f.rep}`, 'rep-heading')); lastRep = f.rep; }
    const box = el('article', null, 'finding');
    const head = el('div', null, 'finding-head');
    head.appendChild(el('span', f.criterion_id, 'cid'));
    head.appendChild(el('span', f.title, 'title'));
    head.appendChild(el('span', RESULT_WORDS[f.result] || f.result, `badge ${f.result}`));
    box.appendChild(head);
    // The explanation goes first; the technical rows sit under "Show details".
    const fid = `rep${f.rep}-${f.criterion_id}`;
    const explanation = explainData && explainData.explanations ? explainData.explanations[fid] : null;
    if (explanation) box.appendChild(el('p', explanation, 'explain-text'));
    const toggle = el('button', 'Show details', 'secondary small details-toggle');
    toggle.type = 'button';
    toggle.setAttribute('aria-expanded', 'false');
    box.appendChild(toggle);
    const details = el('div', null, 'finding-details');
    details.hidden = true;
    toggle.addEventListener('click', () => {
      details.hidden = !details.hidden;
      toggle.textContent = details.hidden ? 'Show details' : 'Hide details';
      toggle.setAttribute('aria-expanded', String(!details.hidden));
    });
    box.appendChild(details);
    details.appendChild(el('p', f.reason, 'reason'));

    const dl = el('dl');
    addRow(dl, 'Rep', String(f.rep));
    addRow(dl, 'Criterion', f.criterion_id);
    addRow(dl, 'Pages (from YAML)', f.source || '–');
    addRow(dl, 'Result', f.result);

    const ev = el('span');
    ev.appendChild(document.createTextNode(
      `frame ${pageFrame(f.evidence.frame_index_from_0)} at ${f.evidence.time_s.toFixed(2)} s (${f.evidence.note}) `));
    const jump = el('button', `Show frame ${pageFrame(f.evidence.frame_index_from_0)}`, 'secondary small');
    jump.type = 'button';
    jump.addEventListener('click', () => jumpToFrame(f.evidence.frame_index_from_0));
    ev.appendChild(jump);
    addRow(dl, 'Evidence frame', ev);

    let measured = 'not computed by this app';
    if (f.measured) {
      measured = f.measured.result === 'measured'
        ? `${f.measured.value} ${f.measured.unit}${f.measured.plain_words ? ` — ${f.measured.plain_words}` : ''}`
        : f.measured.result === 'not_shown' ? f.measured.message
        : `not measurable: ${f.measured.reason}`;
    }
    addRow(dl, 'Measured value', measured);

    if (f.points_used.length) {
      const ul = el('ul');
      for (const p of f.points_used) {
        const where = p.frames_index_from_0
          ? `frames ${pageFrame(p.frames_index_from_0[0])}–${pageFrame(p.frames_index_from_0[1])}`
          : `frame ${pageFrame(p.frame_index_from_0)}`;
        ul.appendChild(el('li', `${p.point}: ${p.status} (${where})`));
      }
      addRow(dl, 'Points used', ul);
    } else {
      addRow(dl, 'Points used', 'none');
    }

    const origins = Object.entries(f.origins).map(([k, v]) => `${k}: ${v}`).join('; ');
    addRow(dl, 'threshold_origin', origins || f.threshold_origin || '–');
    const used = Object.entries(f.thresholds_used || {})
      .map(([k, v]) => `${k} = ${v.value === null ? 'null' : JSON.stringify(v.value)} (${v.origin ?? 'origin not given'})`);
    if (used.length) addRow(dl, 'Numbers from YAML', used.join('; '));
    if (f.yaml_rule_for_result) addRow(dl, 'YAML rule for this result', f.yaml_rule_for_result);
    if (f.proxy_caveat) addRow(dl, 'Caveat (YAML)', f.proxy_caveat);
    // Feedback depends on the result: document text only for does_not_meet_standard,
    // the reason type and its message for cannot_assess, nothing for meets_standard.
    if (f.result === 'does_not_meet_standard') {
      addRow(dl, 'Feedback from the document (YAML)', f.feedback_from_document || 'none given in the YAML');
    } else if (f.result === 'cannot_assess') {
      const rt = el('code', f.reason_type || 'not given (click Re-run assessment)');
      addRow(dl, 'Reason type', rt);
      if (f.reason_type_message) addRow(dl, 'Feedback', f.reason_type_message);
    }
    details.appendChild(dl);
    list.appendChild(box);
  }

  // Not assessed from this video
  for (const x of assessData.not_assessed_from_this_video) {
    const li = el('li');
    li.appendChild(el('strong', `${x.id}: `));
    li.appendChild(document.createTextNode(`${x.statement}. Not assessed: ${x.reason} (${x.source})`));
    na.appendChild(li);
  }
}

// Re-run: re-read squat_skill.yaml on the backend and redo every step that
// uses it, then reload everything the page shows.
$('rerun').addEventListener('click', async () => {
  const btn = $('rerun');
  btn.disabled = true;
  $('rerun-status').textContent = 'Re-reading squat_skill.yaml and re-running...';
  const keepTime = player.currentTime;
  try {
    const res = await fetch(`/api/videos/${videoId}/reassess`, { method: 'POST' });
    if (!res.ok) throw new Error(await errorText(res, 'Re-run failed.'));
    const get = async (what) => {
      const r = await fetch(`/api/videos/${videoId}/${what}`);
      if (!r.ok) throw new Error(await errorText(r, `Could not reload ${what}.`));
      return r.json();
    };
    landmarks = await get('landmarks');
    const barRes = await fetch(`/api/videos/${videoId}/bar`);
    barData = barRes.ok ? await barRes.json() : null;   // null when "No barbell in this video" was chosen
    repData = await get('reps');
    measureData = await get('measurements');
    assessData = await get('assessment');
    await loadExplanation();                  // written again by Re-run; a failure is shown, not thrown
    assessError = '';
    $('threshold').textContent = landmarks.labels.visibility_threshold;
    renderViewCheck();
    setBarLegend(!!barData);
    renderReps();
    renderMeasurements();
    renderAssessment();
    player.currentTime = keepTime;
    drawOverlay();
  } catch (err) {
    $('rerun-status').textContent = `Re-run failed: ${err.message} The page still shows the previous results.`;
  } finally {
    btn.disabled = false;
  }
});

// ---- Measurements (measurement only, not a judgement) ----------------------
// One table per rep. Every row says which frame and which points were used,
// and has a button that jumps the video to that frame.
const MEASURE_ORDER = ['depth', 'back_angle', 'bar_drift', 'bar_vs_midfoot', 'knee_vs_toe', 'noise_hip', 'noise_knee'];
const DECIMALS = { back_angle: 1, noise_hip: 3, noise_knee: 3 };

function el(tag, text, className) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (className) e.className = className;
  return e;
}

const pageFrame = (i) => i + 1;   // the page counts frames from 1

function renderMeasurements() {
  const box = $('measure-tables');
  box.replaceChildren();
  if (!measureData) { $('measurements').hidden = true; return; }

  const r = measureData.rulers;
  $('rulers').textContent =
    `Rulers: thigh length ${r.thigh_length_px ?? '–'} px (${r.thigh_how}); ` +
    `foot length ${r.foot_length_px ?? '–'} px (${r.foot_how}). ` +
    `The lifter faces ${r.facing ?? 'an unknown direction'} in the picture, so "in front" means towards the toes.`;

  if (measureData.reps.length === 0) {
    box.appendChild(el('p', 'No reps were found, so there is nothing to measure.', 'muted'));
  }

  for (const rep of measureData.reps) {
    const wrap = el('div', null, 'table-scroll');
    const table = el('table', null, 'measure-table');
    table.appendChild(el('caption', `Rep ${rep.rep}`));
    const head = el('thead');
    const hr = el('tr');
    for (const h of ['Measurement', 'Value', 'In plain words', 'Frame used', 'Points used', '']) hr.appendChild(el('th', h));
    head.appendChild(hr);
    table.appendChild(head);
    const body = el('tbody');

    for (const key of MEASURE_ORDER) {
      const m = rep.measurements[key];
      if (!m) continue;
      const tr = el('tr');

      const name = el('th', m.name);
      name.scope = 'row';
      name.appendChild(el('span', m.unit, 'unit'));
      tr.appendChild(name);

      if (m.result === 'measured') {
        tr.appendChild(el('td', m.value.toFixed(DECIMALS[key] ?? 2), 'value'));
        tr.appendChild(el('td', m.plain_words));
      } else if (m.result === 'not_shown') {
        // Not a side view: the number would be misleading, so it is not shown.
        const td = el('td', m.message, 'na');
        td.colSpan = 2;
        tr.appendChild(td);
      } else {
        tr.appendChild(el('td', 'not measurable', 'value na'));
        tr.appendChild(el('td', `not measurable: ${m.reason}`));
      }

      let frameText = `frame ${pageFrame(m.frame_index_from_0)} (${m.time_s.toFixed(2)} s)`;
      if (m.frame_range) {
        const range = `frames ${pageFrame(m.frame_range.start)}–${pageFrame(m.frame_range.end)}`;
        frameText = key === 'bar_drift'
          ? `${range}; largest at ${frameText}`
          : `${range}; largest jump at ${frameText}`;
        if (m.result !== 'measured') frameText = range;
      }
      tr.appendChild(el('td', frameText));

      const ul = el('ul');
      for (const p of m.points_used) {
        const where = p.frames_index_from_0
          ? `frames ${pageFrame(p.frames_index_from_0[0])}–${pageFrame(p.frames_index_from_0[1])}`
          : `frame ${pageFrame(p.frame_index_from_0)}`;
        ul.appendChild(el('li', `${p.point}: ${p.status} (${where})`));
      }
      const pts = el('td');
      pts.appendChild(ul);
      tr.appendChild(pts);

      const btnCell = el('td');
      const btn = el('button', `Show frame ${pageFrame(m.frame_index_from_0)}`, 'secondary small');
      btn.type = 'button';
      btn.addEventListener('click', () => jumpToFrame(m.frame_index_from_0));
      btnCell.appendChild(btn);
      tr.appendChild(btnCell);

      body.appendChild(tr);
    }
    table.appendChild(body);
    wrap.appendChild(table);
    box.appendChild(wrap);
  }
  $('measurements').hidden = false;
}
showBar.addEventListener('change', drawOverlay);

player.addEventListener('error', () => {
  if (playerCard.hidden || !player.getAttribute('src')) return;
  showError('The video uploaded, but your browser cannot play it. This often happens with iPhone MOV files (HEVC). Try converting it to MP4 (H.264).');
});

// ---- Keeping the overlay in step with the video --------------------------
// Redraw on every new video frame while playing, and whenever you pause,
// scrub, or resize the window.
['loadedmetadata', 'seeking', 'seeked', 'pause', 'timeupdate'].forEach((ev) =>
  player.addEventListener(ev, drawOverlay));
window.addEventListener('resize', drawOverlay);
showOverlay.addEventListener('change', drawOverlay);

if ('requestVideoFrameCallback' in HTMLVideoElement.prototype) {
  const onFrame = (_now, meta) => {
    drawOverlay(meta.mediaTime);
    player.requestVideoFrameCallback(onFrame);
  };
  player.requestVideoFrameCallback(onFrame);
} else {
  const tick = () => { if (!player.paused) drawOverlay(); requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}

function drawOverlay(time) {
  // Match the canvas to the video's on-screen size (sharp on high-DPI screens).
  const dpr = window.devicePixelRatio || 1;
  const w = player.clientWidth, h = player.clientHeight;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!landmarks || !player.videoWidth) return;

  const t = typeof time === 'number' ? time : player.currentTime;
  const frame = frameAt(t);
  if (!frame) return;
  updatePlayhead(t);
  $('frame-info').textContent = `Frame ${frame.frame_index_from_0 + 1} of ${landmarks.frames.length} · ${t.toFixed(2)} s`;

  const { pw, ph, ox, oy } = pictureRect();
  const toScreen = (p) => [ox + p.x * pw, oy + p.y * ph];
  const visible = (p) => p && p.status !== 'missing' && p.x !== null;
  const r = Math.max(4, Math.min(pw, ph) * 0.012);

  // Bar info for this same frame (if the bar has been tracked).
  const barFrame = barData ? barData.frames[frame.frame_index_from_0] : null;
  const hidden = new Set(barFrame ? barFrame.hidden_behind_bar : []);

  if (barData && showBar.checked) drawBar(frame.frame_index_from_0, toScreen, pw, r);
  if (!showOverlay.checked) return;

  const pts = frame.points;
  ctx.lineWidth = Math.max(2, r * 0.5);
  ctx.strokeStyle = COLOR;
  for (const [a, b] of BONES) {
    const pa = pts[a], pb = pts[b];
    if (!visible(pa) || !visible(pb)) continue;
    // Dashed line if either end is an estimate or hidden behind the bar.
    const unsure = pa.status === 'estimated' || pb.status === 'estimated' || hidden.has(a) || hidden.has(b);
    ctx.setLineDash(unsure ? [6, 5] : []);
    ctx.beginPath();
    ctx.moveTo(...toScreen(pa));
    ctx.lineTo(...toScreen(pb));
    ctx.stroke();
  }
  ctx.setLineDash([]);

  const labels = [];
  for (const [name, p] of Object.entries(pts)) {
    if (!visible(p)) continue;
    const [x, y] = toScreen(p);
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    if (hidden.has(name)) {
      // Inside the plate: hollow, whatever the model's confidence says.
      ctx.lineWidth = Math.max(2, r * 0.45);
      ctx.strokeStyle = HIDDEN_COLOR;
      ctx.stroke();
      labels.push([name, x, y]);
    } else if (p.status === 'observed') {
      ctx.fillStyle = COLOR;
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = '#0b3b45';
      ctx.stroke();
    } else {
      // Estimated: hollow ring
      ctx.lineWidth = Math.max(2, r * 0.45);
      ctx.strokeStyle = COLOR;
      ctx.stroke();
    }
  }
  drawHiddenLabels(labels, r);
}

// Bar path from the start up to now, broken wherever the bar was lost.
function drawBar(currentIndex, toScreen, pw, r) {
  const frames = barData.frames;
  ctx.strokeStyle = BAR_COLOR;
  ctx.lineWidth = Math.max(2, r * 0.5);
  ctx.lineJoin = 'round';
  ctx.beginPath();
  let penDown = false;
  for (let i = 0; i <= currentIndex && i < frames.length; i++) {
    const f = frames[i];
    if (f.status !== 'tracked') { penDown = false; continue; }  // lost: leave a gap
    const [x, y] = toScreen(f);
    if (penDown) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    penDown = true;
  }
  ctx.stroke();

  const now = frames[currentIndex];
  if (now && now.status === 'tracked') {
    const [x, y] = toScreen(now);
    // Outline of the tracked plate, and its centre.
    ctx.lineWidth = 2;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.arc(x, y, barData.plate.radius_fraction_of_width * pw, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = BAR_COLOR;
    ctx.beginPath();
    ctx.arc(x, y, r * 1.3, 0, Math.PI * 2);
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = '#fff';
    ctx.stroke();
  } else if (now) {
    drawTag('Bar lost on this frame', 10, 10, BAR_COLOR);
  }
}

function drawHiddenLabels(labels, r) {
  if (!labels.length) return;
  // Stack the labels to the left of the highest hidden point.
  labels.sort((a, b) => a[2] - b[2]);
  const [, x0, y0] = labels[0];
  labels.forEach(([name], i) => {
    drawTag(`${name}: hidden behind the bar`, x0, y0 + i * 24, HIDDEN_COLOR, 'right', r);
  });
}

function drawTag(text, x, y, color, align = 'left', r = 0) {
  const pic = pictureRect();
  ctx.font = `600 ${pic.pw < 360 ? 11 : 13}px system-ui, sans-serif`;
  const tw = ctx.measureText(text).width;
  const padX = 6, boxH = 20, boxW = tw + padX * 2;
  let bx = align === 'right' ? x - r * 2 - boxW : pic.ox + x;
  // Keep the label inside the video picture.
  bx = Math.max(pic.ox + 2, Math.min(bx, pic.ox + pic.pw - boxW - 2));
  const by = y - boxH / 2;
  ctx.fillStyle = 'rgba(0,0,0,0.72)';
  ctx.fillRect(bx, by, boxW, boxH);
  ctx.fillStyle = color;
  ctx.textBaseline = 'middle';
  ctx.fillText(text, bx + padX, y);
}

// Where the picture actually sits inside the player (it is centred, with black bars).
function pictureRect() {
  const w = player.clientWidth, h = player.clientHeight;
  if (!player.videoWidth) return { pw: w, ph: h, ox: 0, oy: 0 };
  const scale = Math.min(w / player.videoWidth, h / player.videoHeight);
  const pw = player.videoWidth * scale, ph = player.videoHeight * scale;
  return { pw, ph, ox: (w - pw) / 2, oy: (h - ph) / 2 };
}

// The frame the browser is showing at time t: the last frame that starts at
// or before t. (A video frame stays on screen until the next one starts, so
// this must never round forward to the next frame. The 1 ms tolerance only
// covers the rounding of times in landmarks.json.)
function frameAt(t) {
  const frames = landmarks.frames;
  const eps = 0.001;
  let lo = 0, hi = frames.length - 1, best = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid].time_s <= t + eps) { best = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  return frames[best];
}

// ---- Talking to the backend ----------------------------------------------
function upload(file, ext) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/videos');
    xhr.setRequestHeader('Content-Type', ALLOWED[ext]);
    xhr.setRequestHeader('X-File-Name', encodeURIComponent(file.name));

    progressWrap.hidden = false;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body = {};
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status === 200 && body.id) {
        setProgress(1);
        resolve(body);
      } else {
        reject(new Error(body.detail || `Upload failed (the backend said ${xhr.status}).`));
      }
    };
    xhr.onerror = () => reject(new Error('Upload failed: could not reach the backend. Is the black server window still open?'));
    xhr.send(file);
  });
}

// Ask the backend every half second how a background job is going.
async function waitForJob(url, label, run) {
  setStatus(label);
  while (run === currentRun) {
    let res;
    try {
      res = await fetch(url);
    } catch {
      throw new Error('Lost contact with the backend. Is the black server window still open?');
    }
    if (!res.ok) throw new Error(await errorText(res, 'Could not check on the backend.'));
    const job = await res.json();
    if (job.state === 'done') return;
    if (job.state === 'error') throw new Error(job.message || 'Something went wrong in the backend.');
    const text = job.message || label;
    const total = job.frames_total && text === label ? ` (frame ${job.frames_done} of ${job.frames_total})` : '';
    setStatus(`${text}${total}`);
    await new Promise((r) => setTimeout(r, 500));
  }
}

async function errorText(res, fallback) {
  try { const b = await res.json(); return b.detail || fallback; } catch { return fallback; }
}

// ---- Small helpers ---------------------------------------------------------
function readDuration(file) {
  return new Promise((resolve, reject) => {
    const probe = document.createElement('video');
    const url = URL.createObjectURL(file);
    probe.preload = 'metadata';
    probe.onloadedmetadata = () => {
      URL.revokeObjectURL(url);
      // Some WebM files report Infinity until fully read; treat as unknown.
      if (!isFinite(probe.duration)) reject(new Error('unknown duration'));
      else resolve(probe.duration);
    };
    probe.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('unreadable'));
    };
    probe.src = url;
  });
}

function setProgress(fraction) {
  const pct = Math.round(fraction * 100);
  progressBar.style.width = pct + '%';
  progressPercent.textContent = pct + '%';
}

function setStatus(text) {
  statusBox.textContent = text;
  statusBox.hidden = false;
}

function resetView() {
  landmarks = null;
  barData = null;
  repData = null;
  $('reps').hidden = true;
  $('view-banner').hidden = true;
  $('view-info').textContent = '';
  measureData = null;
  $('measurements').hidden = true;
  assessData = null;
  explainData = null;
  $('assessment-card').hidden = true;
  videoId = null;
  stopPicking();
  barControls.hidden = true;
  $('bar-info').textContent = '';
  errorBox.hidden = true;
  errorBox.textContent = '';
  progressWrap.hidden = true;
  progressText.textContent = 'Uploading…';
  setProgress(0);
  statusBox.hidden = true;
  overlayInfo.hidden = true;
  playerCard.hidden = true;
  player.removeAttribute('src');
  player.load();
  drawOverlay();
}

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = false;
  progressWrap.hidden = true;
  statusBox.hidden = true;
}

function formatTime(s) {
  const m = Math.floor(s / 60);
  const sec = Math.round(s % 60);
  return m > 0 ? `${m} min ${sec} s` : `${s.toFixed(1)} s`;
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

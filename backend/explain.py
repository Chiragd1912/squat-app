"""
The Claude explanation layer (slice 8).

In plain English:
  - The code has ALREADY decided every result (rules.py). This file only asks
    Claude to explain those results in plain language. Claude never decides.
  - What is sent to Claude: the text of squat_skill.yaml and the findings
    (rep, criterion, pages, result, reason type, measured value in words,
    uncertainty). The video is never sent; no pictures are sent.
  - Claude's reply is checked in code (validate()). If it breaks a rule, Claude
    gets one more try, told what was wrong. If that also fails, or the API
    can't be reached, the page shows text built from templates instead, with
    the note "Explanation written from templates."
  - The API key comes from the ANTHROPIC_API_KEY environment variable (or a
    .env file, see app.py) and is never printed or logged. The model comes
    from ANTHROPIC_MODEL (default below).
  - Token counts and an estimated cost are saved to run_cost.json.
"""

import json
import logging
import os
import re
import time
from pathlib import Path

from . import rules

log = logging.getLogger("uvicorn.error")   # shows in the app's black window

DEFAULT_MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 16000
TEMPLATE_NOTE = "Explanation written from templates."

# Standard Claude API prices in USD per million tokens, copied from
# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-04).
PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-04)"
PRICES = {
    #  model id            input  output  5-min cache write  cache read
    "claude-opus-5-5":   {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-opus-5":     {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-haiku-5-5":  {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},  # prompts up to 100,000 tokens
    "claude-fable-5-2":  {"input": 8.00, "output": 40.00, "cache_write": 10.00, "cache_read": 0.20},
}
# Models that accept Anthropic's server-side refusal fallback.
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}

SYSTEM_RULES = """You explain the results of an automatic squat-video check to a person who is not technical.
Every result was already decided by code, using the skill file below. Your only job is to explain those results.

Rules you must follow:
- Use only the skill file and the findings you are given. Do not use outside knowledge about squats or training.
- Never change a result. Each explanation must carry exactly the result the code gave for that finding id.
- Never add a rule, a number, or a page reference that is not in the input. Only cite pages that appear in the input. If you mention a number, copy it exactly as it is written in the input. You may leave numbers out.
- Write short, plain sentences for someone with no technical background. Avoid jargon such as "landmark", "threshold", "YAML", "criterion id" or "cannot_assess"; describe the result in words instead.
- Never describe the lifter or the lift as "good" or "bad".
- Be honest about what could not be assessed from this video, and why.
- If the input says the video does not look like a side view, the first sentence of the summary must say that the video does not look like a side view.

What to return (JSON only, matching the schema):
- summary: 3 to 5 sentences about the whole video.
- explanations: exactly one entry for every finding id in the input, each 1 or 2 sentences, with the same result as the input.
- next_steps: at most 3 items, the most useful first.
  - For a does_not_meet_standard finding, the step must come from that finding's feedback_from_document.
  - For a cannot_assess finding, the step says what would give a clear answer, matching its reason_type:
      video_limit -> how filming could fix the specific problem stated;
      too_close_to_call -> the measurement was too close to the line to call, so a clearer, steadier side view;
      no_document_standard -> the document gives no measurable limit, so a clearer video would not change this;
      not_measured_by_app -> this app does not measure this yet.
  - In "based_on", list the finding ids the step comes from.
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "explanations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "result": {"type": "string", "enum": [rules.MEETS, rules.FAILS, rules.CANNOT]},
                    "explanation": {"type": "string"},
                },
                "required": ["id", "result", "explanation"],
                "additionalProperties": False,
            },
        },
        "next_steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "based_on": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "based_on"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "explanations", "next_steps"],
    "additionalProperties": False,
}


# ---- .env support (no extra package) ------------------------------------------

def load_dotenv(path: Path):
    """Copy NAME=value lines from .env into the environment, without
    overwriting anything already set. Values are never printed."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip().strip('"').strip("'")
        if name and value and name not in os.environ:
            os.environ[name] = value


def model_name() -> str:
    return os.environ.get("ANTHROPIC_MODEL", "").strip() or DEFAULT_MODEL


# ---- What is sent ---------------------------------------------------------------

def finding_id(f) -> str:
    return f"rep{f['rep']}-{f['criterion_id']}"


def measured_in_words(f) -> str:
    m = f.get("measured")
    if not m:
        return "not computed by this app"
    if m["result"] == "measured":
        return m.get("plain_words") or f"{m['value']} {m['unit']}"
    if m["result"] == "not_shown":
        return m["message"]
    return f"not measurable: {m.get('reason')}"


def uncertainty_in_words(f) -> str:
    """The numbers and allowances the code used, in words."""
    parts = []
    for name, t in (f.get("thresholds_used") or {}).items():
        value = "not set (null)" if t.get("value") is None else t["value"]
        parts.append(f"{name} = {value} (origin: {t.get('origin')})")
    return "; ".join(parts) or "no number was used for this finding"


def build_input(assessment: dict) -> dict:
    findings = []
    for f in assessment["findings"]:
        item = {
            "id": finding_id(f),
            "rep": f["rep"],
            "criterion": f["criterion_id"],
            "title": f.get("title"),
            "pages": f.get("source"),
            "result": f["result"],
            "reason_type": f.get("reason_type"),
            "code_reason": f.get("reason"),
            "measured_value_in_words": measured_in_words(f),
            "uncertainty": uncertainty_in_words(f),
            "evidence_frame_on_page": f["evidence"]["frame_index_from_0"] + 1,
            "evidence_time_s": f["evidence"]["time_s"],
        }
        if f["result"] == rules.FAILS:
            item["feedback_from_document"] = f.get("feedback_from_document")
        findings.append(item)
    vc = assessment.get("view_check") or {}
    s = assessment["summary"]
    return {
        "video": {
            "reps_found": s["reps_found"],
            "checks_per_rep": s["criteria_per_rep"],
            "findings_total": s["findings"],
            "counts": s["counts"],
            "looks_like_side_view": vc.get("looks_side_view"),
            "side_view_check_note": vc.get("note"),
            "no_barbell_chosen": assessment.get("no_bar", False),
        },
        "findings": findings,
    }


# ---- Validation -------------------------------------------------------------------

NUMBER_RE = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")
PAGE_RE = re.compile(r"\b(?:pp?|pages?)\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?", re.IGNORECASE)
BANNED_WORDS_RE = re.compile(r"\b(good|bad)\b", re.IGNORECASE)


def numbers_in(text: str) -> set:
    return {round(float(n), 6) for n in NUMBER_RE.findall(text)}


def pages_in(text: str) -> set:
    pages = set()
    for a, b in PAGE_RE.findall(text):
        pages.add(int(a))
        if b:
            pages.update(range(int(a), int(b) + 1))
    return pages


def texts_of(reply: dict) -> list:
    return ([("summary", reply.get("summary", ""))]
            + [(f"explanation {e.get('id')}", e.get("explanation", "")) for e in reply.get("explanations", [])]
            + [(f"next step {i + 1}", n.get("text", "")) for i, n in enumerate(reply.get("next_steps", []))])


def validate(reply: dict, sent: dict, skill_text: str) -> list:
    """Every problem found, in plain words. An empty list means the reply passed."""
    problems = []
    code_results = {f["id"]: f["result"] for f in sent["findings"]}

    # 1. Each result must match the code's result, one explanation per finding.
    seen = set()
    for e in reply.get("explanations", []):
        fid = e.get("id")
        if fid not in code_results:
            problems.append(f"explanation for unknown finding id {fid!r}")
        elif fid in seen:
            problems.append(f"two explanations for {fid}")
        elif e.get("result") != code_results[fid]:
            problems.append(f"{fid}: result {e.get('result')!r} does not match the code's result {code_results[fid]!r}")
        seen.add(fid)
    missing = [fid for fid in code_results if fid not in seen]
    if missing:
        problems.append(f"no explanation for: {', '.join(missing)}")
    if len(reply.get("next_steps", [])) > 3:
        problems.append(f"{len(reply['next_steps'])} next steps; at most 3 are allowed")
    for i, n in enumerate(reply.get("next_steps", [])):
        bad_ids = [b for b in n.get("based_on", []) if b not in code_results]
        if bad_ids:
            problems.append(f"next step {i + 1} is based on unknown finding ids {bad_ids}")

    # 2. Every page cited must appear in the skill. 3. Every number must appear in the input.
    allowed_pages = pages_in(skill_text)
    allowed_numbers = numbers_in(skill_text) | numbers_in(json.dumps(sent))
    for where, text in texts_of(reply):
        for p in sorted(pages_in(text) - allowed_pages):
            problems.append(f"{where} cites page {p}, which is not in squat_skill.yaml")
        for n in sorted(numbers_in(text) - allowed_numbers):
            problems.append(f"{where} contains the number {n:g}, which is not in the input")
        if BANNED_WORDS_RE.search(text):
            problems.append(f"{where} uses the word 'good' or 'bad'")

    # If the video is not a side view, the summary must say so first.
    if sent["video"]["looks_like_side_view"] is False:
        first = re.split(r"(?<=[.!?])\s+", reply.get("summary", "").strip(), maxsplit=1)[0].lower()
        if "side view" not in first and "side-view" not in first:
            problems.append("the summary's first sentence does not say the video does not look like a side view")
    return problems


# ---- Templates (used when Claude is unavailable or fails validation twice) ---------

def template_explanation(assessment: dict, why: str) -> dict:
    s = assessment["summary"]
    c = s["counts"]
    vc = assessment.get("view_check") or {}
    sentences = []
    if vc.get("looks_side_view") is False:
        sentences.append("This doesn't look like a side-view video, so we can't assess your form from it.")
    sentences.append(f"{s['reps_found']} {'rep was' if s['reps_found'] == 1 else 'reps were'} found, "
                     f"and {s['criteria_per_rep']} checks were looked at for each rep.")
    sentences.append(f"{c[rules.MEETS]} meet the document's standard, {c[rules.FAILS]} do not, "
                     f"and {c[rules.CANNOT]} could not be assessed from this video.")
    if c[rules.CANNOT]:
        sentences.append("Each check below says why it could not be assessed.")

    explanations, steps, seen_steps = {}, [], set()
    for f in assessment["findings"]:
        fid = finding_id(f)
        if f["result"] == rules.CANNOT:
            text = f.get("reason_type_message") or f.get("reason")
            step = f.get("reason_type_message")
        elif f["result"] == rules.FAILS:
            text = f.get("reason")
            step = f.get("feedback_from_document")
        else:
            text, step = f.get("reason"), None
        explanations[fid] = text
        # Next steps: the document's feedback first, then the cannot_assess messages.
        if step and step not in seen_steps:
            seen_steps.add(step)
            steps.append({"text": step, "based_on": [fid], "priority": 0 if f["result"] == rules.FAILS else 1})
    steps.sort(key=lambda n: n["priority"])
    return {
        "source": "templates",
        "note": TEMPLATE_NOTE,
        "why_templates": why,
        "model": None,
        "summary": " ".join(sentences),
        "explanations": explanations,
        "next_steps": [{"text": n["text"], "based_on": n["based_on"]} for n in steps[:3]],
    }


# ---- Calling Claude -----------------------------------------------------------------

def usage_of(response) -> dict:
    u = response.usage
    return {
        "input_tokens": getattr(u, "input_tokens", 0) or 0,
        "output_tokens": getattr(u, "output_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
    }


def cost_of(usage: dict, model: str):
    p = PRICES.get(model)
    if not p:
        return None
    return round((usage["input_tokens"] * p["input"] + usage["output_tokens"] * p["output"]
                  + usage["cache_creation_input_tokens"] * p["cache_write"]
                  + usage["cache_read_input_tokens"] * p["cache_read"]) / 1_000_000, 6)


def call_claude(client, model: str, skill_text: str, user_text: str):
    import anthropic
    kwargs = dict(
        model=model,
        max_tokens=MAX_TOKENS,
        # The rules and the skill file come first and stay the same between runs,
        # so a Re-run within 5 minutes reads them from the prompt cache.
        system=[{"type": "text", "text": SYSTEM_RULES + "\n<skill_file name=\"squat_skill.yaml\">\n"
                 + skill_text + "\n</skill_file>", "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user_text}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )
    if model in FALLBACK_MODELS:
        try:
            return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except anthropic.BadRequestError as e:
            if "fallback" not in str(e).lower():
                raise
            log.warning("[explain] server-side fallback not accepted; retrying without it")
    return client.messages.create(**kwargs)


def reply_from(response) -> dict:
    if response.stop_reason == "refusal":
        raise ValueError("Claude declined to answer (refusal)")
    if response.stop_reason == "max_tokens":
        raise ValueError("Claude's reply was cut off (max_tokens)")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise ValueError("Claude's reply had no text")
    return json.loads(text)


def explain(folder: Path, client=None) -> dict:
    """Write explanation.json (and add a run to run_cost.json). Never raises
    for API problems: those fall back to templates."""
    assessment = json.loads((folder / "assessment.json").read_text(encoding="utf-8"))
    skill_text = rules.SKILL_PATH.read_text(encoding="utf-8")
    sent = build_input(assessment)
    model = model_name()
    run = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "model_requested": model, "attempts": [],
           "price_source": PRICE_SOURCE}
    result = None
    why = None

    if client is None and not os.environ.get("ANTHROPIC_API_KEY"):
        why = "the Claude API is unavailable: ANTHROPIC_API_KEY is not set"
    else:
        try:
            if client is None:
                import anthropic
                client = anthropic.Anthropic(max_retries=2, timeout=120.0)
            user_text = ("Findings decided by the code (JSON):\n" + json.dumps(sent, indent=1)
                         + "\n\nExplain them following the rules. Reply with the JSON only.")
            for attempt in (1, 2):
                response = call_claude(client, model, skill_text, user_text)
                usage = usage_of(response)
                served_by = getattr(response, "model", model) or model
                run["attempts"].append({"attempt": attempt, "served_by": served_by, **usage,
                                        "estimated_cost_usd": cost_of(usage, served_by)})
                log.info("[explain] %s attempt %d: input %d, output %d, cache write %d, cache read %d tokens",
                            served_by, attempt, usage["input_tokens"], usage["output_tokens"],
                            usage["cache_creation_input_tokens"], usage["cache_read_input_tokens"])
                try:
                    reply = reply_from(response)
                    problems = validate(reply, sent, skill_text)
                except (ValueError, json.JSONDecodeError) as e:
                    problems = [str(e)]
                run["attempts"][-1]["validation_problems"] = problems
                if not problems:
                    result = {
                        "source": "claude", "note": None, "why_templates": None, "model": served_by,
                        "summary": reply["summary"],
                        "explanations": {e["id"]: e["explanation"] for e in reply["explanations"]},
                        "next_steps": reply["next_steps"],
                    }
                    break
                if attempt == 1:
                    user_text += ("\n\nYour previous reply failed these checks; fix them and reply again:\n- "
                                  + "\n- ".join(problems))
            if result is None:
                why = "Claude's reply failed the checks twice: " + "; ".join(run["attempts"][-1]["validation_problems"])
        except Exception as e:   # API unavailable, bad key, network, ...
            # Only the error type and message; the SDK's messages never contain the key.
            why = f"the Claude API is unavailable ({type(e).__name__}: {getattr(e, 'message', str(e))[:300]})"
            log.warning("[explain] %s", why)

    if result is None:
        result = template_explanation(assessment, why)
    result.update({"made_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "assessed_at": assessment.get("assessed_at"),
                   "sent_to_claude": "squat_skill.yaml text and the findings below; never the video"})
    result["input_findings"] = sent
    (folder / "explanation.json").write_text(json.dumps(result, indent=1), encoding="utf-8")

    # ---- run_cost.json: tokens and estimated cost for this run --------------------
    totals = {k: sum(a[k] for a in run["attempts"]) for k in
              ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    costs = [a["estimated_cost_usd"] for a in run["attempts"]]
    run.update(totals)
    run["estimated_cost_usd"] = round(sum(costs), 6) if costs and None not in costs else (0.0 if not costs else None)
    run["used"] = result["source"]
    cost_path = folder / "run_cost.json"
    data = json.loads(cost_path.read_text(encoding="utf-8")) if cost_path.exists() else {"runs": []}
    data["runs"].append(run)
    data["prices_usd_per_million_tokens"] = PRICES
    data["price_source"] = PRICE_SOURCE
    data["total_estimated_cost_usd_for_this_video"] = round(
        sum(r["estimated_cost_usd"] or 0 for r in data["runs"]), 6)
    cost_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    log.info("[explain] run done: used %s; estimated cost $%s", result["source"], run["estimated_cost_usd"])
    return result

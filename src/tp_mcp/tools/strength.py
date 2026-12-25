"""Structured strength / gym workouts via the Peaksware strength API.

Endurance workouts (`tp_create_workout`) use the main TrainingPeaks fitness API
with power/HR/pace interval structures. Strength workouts are a completely
different model — `workoutType: "StructuredStrength"` posted to the Peaksware
strength API (`api.peakswaresb.com`, same Bearer token we already use for
`tp_analyze_workout`). Exercises come from a library (numeric string IDs): the
built-in ones are baked into `tp_mcp/data/exercises.json`, and the live list
(`GET libraryContent`) adds the user's own custom exercises. `tp_search_exercises`
merges both and falls back to the baked catalogue when the live call fails.

Verified against the live API:
  • create  → POST   /rx/activity/v1/workouts/save        (returns numeric id)
  • update  → POST   /rx/activity/v1/workouts/save        (SAME endpoint — it is an
              UPSERT keyed on the numeric `id`; posting a document that carries an
              existing id edits in place and returns that same id, with no duplicate
              appearing on the calendar)
  • list    → GET    /rx/activity/v1/workouts/calendar/{calendarId}/{start}/{end}
              (bare JSON array of workout summaries — the ONLY discovery route;
              strength workouts never appear in the /fitness/v6 endpoints)
  • detail  → GET    /rx/activity/v1/workouts/{id}         (full blocks/sets, {data} wrapper)
  • summary → GET    /rx/activity/v1/workouts/{id}/summary
  • delete  → DELETE /rx/activity/v1/workouts/{id}
  • start time → `prescribedStartTime` ("HH:mm:ss", optional; probed 2026-08-25).
    `prescribedDate` is DATE-ONLY — posting a datetime there returns 400
    ("expected format: yyyy-MM-dd"). The UI's hh:mm am/pm field writes
    `prescribedStartTime`, and the calendar orders same-day workouts by it.
    (`orderOnDay` also exists; it is not needed once a start time is set.)
  • library → GET    /rx/activity/v1/libraryContent
              ({data: {exercises, blocks, muscleGroups}}; each exercise is
              {exerciseId, title, canEdit, ownerId, searchAttributes{primaryMuscleGroups,
              secondaryMuscleGroups, alternateTitles}} — no parameters; `canEdit`
              marks the user's own exercises)
  • custom exercises (probed 2026-12-20, live API):
      GET    /rx/activity/v1/exercises/{id}       → {data: exercise}
      POST   /rx/activity/v1/exercises (no body)  → {data: blank model} with a
             temporary UUID id and default Reps + WeightLb parameters; nothing
             is stored yet (GET on that id is 404)
      PUT    /rx/activity/v1/exercises (full exercise) → {data: exercise}; for a
             model from POST it creates the exercise and replaces the UUID with a
             numeric id, for an existing id it updates. A partial body is 404
             "Could not find exercise", so an update is GET → mutate → PUT.
             Empty title → 400 {errors: {title: [...]}}; unknown parameter or
             more than 3 parameters → 400 "Invalid exercise".
      DELETE /rx/activity/v1/exercises/{id}       → {data: <numeric id>}; 404 after
      GET    /rx/activity/v1/parameters/exercise  → bare list of the parameter
             objects an exercise may carry ({parameter, title, unit, category, range})
    A workout prescription needs only `exercise: {id, title, parameters: []}` for
    a custom id too; the server enriches it exactly like a built-in one.
  • exercise history (probed 2026-12-20, live API):
      GET /rx/activity/v1/analytics/{calendarId}/exercise/{exerciseId}?limit=N
      → bare list, newest first, of {workoutId, title, prescribedDateTime,
      completedDateTime, prescriptions[]} with the same prescription shape as a
      workout detail. Without `limit` it returns one entry; an unused or unknown
      exercise id returns [].
  • a prescription must declare its own `parameters` (the prescribed columns),
    distinct from the exercise's library parameters and each set's values;
  • parameter metadata may be minimal (`{parameter, inputFormat}`);
  • Superset/Circuit blocks require an equal number of sets across exercises.

Update semantics (probed 2026-08-02, live API):
  • PARTIAL PAYLOADS ARE REJECTED. Posting `{id, blocks}` alone returns 400 with
    `calendarId`, `workoutType` and `prescribedDate` all "required". An update
    must therefore GET the full document, mutate it, and post the whole thing
    back — which is also what makes updates non-destructive.
  • A full-document round-trip preserves EVERYTHING the server owns. Verified on
    a Garmin-synced workout: `completedTss`, `completedTssSource`,
    `completedIntensityFactor`, `completionSource`, `startDateTime`,
    `completedDateTime`, `executedDurationInSeconds` and the attached FIT `files`
    all survived untouched; `lastUpdatedAt` was the only field the server changed.
    This is why editing a device-synced workout must never be done as
    delete-then-recreate: the exercise detail is reconstructible, the HR-derived
    training load is not.
  • Sets and blocks are flagged with `isComplete` — NOT `completed`, which the
    server accepts with a 200 and silently ignores, leaving
    `complianceState: "NoCompletion"`. Set `isComplete` on each block and set
    plus each parameter's `executedValue`, and the server recomputes compliance
    correctly (`Compliant` / 100%). Prescriptions carry no `isComplete` key at
    all, not even on a workout ticked in the TrainingPeaks app (checked
    2026-12-23 on three live workouts).
  • COMPLIANT IS NOT COMPLETED. Compliance is computed from the set flags. The
    workout itself counts as completed only when it carries a workout-level
    stamp. Ticking a workout in the TrainingPeaks app writes (observed
    2026-12-23): `completionSource` and `structureCompletionSource` both
    "CompletedAsPlanned"; `startDateTime` and `completedDateTime` set to the
    same value, the moment of the tick, as "YYYY-MM-DDTHH:MM:SS" with no zone;
    and `executedDurationInSeconds` 0 on a workout with no prescribed duration.
    Without that stamp the apps show a workout dated TODAY as not done even
    though it reads back Compliant; past days are drawn from compliance alone,
    so the same workout shows as done from the next day. The stamp also
    decides what TrainingPeaks counts as done elsewhere: the exercise
    history (`analytics/{calendarId}/exercise/{id}`) lists only workouts
    that carry a completion time (checked 2026-12-25). `mark_complete`
    therefore writes the stamp too, when none is there already (a
    device-synced workout keeps its own), for a workout dated today or
    earlier. The apps write the time of the action, also on an earlier day:
    "complete as planned" on the web and a session in the mobile app, each
    done on an entry dated the day before, both wrote the time of the action
    (observed 2026-12-25), and the workout then appeared in the exercise
    history. This tool is used to log a session after the event, so it
    writes when the session was done instead: `completed_at` when the
    caller gives it; otherwise the time of the call for a workout dated
    today, and for an earlier day the workout's own date at its planned
    start time (12:00 when it has none) - the same shape as a tick made on
    the day itself. A workout dated after today is left alone.
    WHAT EACH APP WRITES (observed 2026-12-25). The web app can only
    complete a whole workout as planned: both sources "CompletedAsPlanned",
    start = completed, every set complete with executed = prescribed. Its
    edit screen changes the PLAN (prescribed values, sets with `setOrigin`
    "Prescribed"), not the execution. The mobile app runs a session set by
    set and writes both sources "MobileExecution" with start and completed
    as the span of the session, even when only some sets were ticked (the
    workout then reads NonCompliant and shows orange). Un-ticking a set
    there clears its `isComplete` and KEEPS its executed values and the
    workout's stamp. A set added during the session is `setOrigin`
    "AddedDuringExecution" with `prescribedValue` null and an executed
    value. A block's `isComplete` is false while any of its sets is not
    complete. `mark_sets` writes these same shapes; from this tool start and
    completed are the same moment, since there is no session to time.
    Not yet known: whether the app's
    stamp is the athlete's local time or UTC (the observation was made at
    UTC+0); and what the app writes for `executedDurationInSeconds` when a
    duration is prescribed (the prescribed value is assumed here).
    "Today" and the stamp both come from this machine's clock. Where the
    server runs in another time zone from the athlete (a container on UTC,
    say), the date test can be a day out near midnight and the stamp is off
    by the difference: set TZ. A completion time given by the caller
    (`completed_at`) is written as given, which removes that dependence
    for the stamp; the date test still uses this machine's clock.
    An existing stamp is changed or removed only on request
    (`replace_completed_at`, `clear_completion`), and only when its source
    is one a person writes ("CompletedAsPlanned", "MobileExecution"). A
    device recording's ("DeviceFile") belongs to the recording.
    A CLEARED STAMP KEEPS ITS SOURCES (seen 2026-12-25). Sent null for all
    five stamp fields, TrainingPeaks clears `startDateTime`,
    `completedDateTime` and `executedDurationInSeconds` and keeps
    `completionSource` and `structureCompletionSource` as they were. The
    workout then drops out of the exercise history. So a workout counts
    as completed here when it has a completion TIME; a source left
    behind without one does not make it completed.
  • Sets carry an undocumented `setOrigin` field; it round-trips harmlessly.

This tool is intentionally unit-agnostic: it passes through whatever weight
parameter the caller supplies (`WeightKg`, `WeightLb`, `WeightPercentage`, …).
Choosing a default unit (e.g. kg) is the caller's concern, not the connector's.
"""

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime, timedelta
from datetime import time as _time
from functools import lru_cache
from typing import Any, TypeGuard

import httpx

from tp_mcp.client import TPClient

logger = logging.getLogger("tp-mcp")

STRENGTH_API_BASE = "https://api.peakswaresb.com"
STRENGTH_TIMEOUT = 30.0
# Covers sign-in and the library fetch, so a search never waits long for the live library.
_SEARCH_LIVE_TIMEOUT = 5.0


def _numeric_id(value: Any) -> str | None:
    # ids are put into the URL path; digits only keeps `..` and `/` out of it
    text = str(value if value is not None else "").strip()
    return text if text.isascii() and text.isdigit() else None

# The full parameter catalogue (per exercise sets). Integer-format ones are
# whole counts; everything else is decimal. Anything outside this set is
# rejected so a typo can't silently produce an empty column.
_INTEGER_PARAMS = {"Reps", "RepsPerSide", "Cals"}
_KNOWN_PARAMS = _INTEGER_PARAMS | {
    "WeightKg", "WeightLb", "WeightPerSideKg", "WeightPerSideLb", "WeightPercentage",
    "Duration", "DistanceMeters", "DistanceKm", "DistanceFt", "DistanceYd",
    "DistanceMiles", "HeightCm", "HeightM", "HeightIn", "HeightFt",
    "RPE", "RIR", "Watts", "VelocityMetersPerSec",
}
_BLOCK_TYPES = {"WarmUp", "SingleExercise", "Superset", "Circuit", "CoolDown"}
# Blocks where every exercise must share the same number of sets (verified
# server constraint — otherwise save returns 400).
_EQUAL_SET_BLOCKS = {"Superset", "Circuit"}


def _input_format(parameter: str) -> str:
    return "Integer" if parameter in _INTEGER_PARAMS else "Decimal"


def _err(code: str, message: str) -> dict[str, Any]:
    return {"isError": True, "error_code": code, "message": message}


# ── Exercise catalogue (baked, offline) ─────────────────────────────────────
#
# PROVENANCE of `tp_mcp/data/exercises.json` (944 exercises):
#   The Peaksware strength API lists the library (`GET libraryContent`) without
#   parameters or video; each exercise IS readable individually by its numeric id (same
#   `api.peakswaresb.com` host + Bearer token as the workout endpoints). This
#   file is a one-time static snapshot built by fetching the exercises by id and
#   projecting each to the fields the tools use (id, title, videoUrl,
#   primary/secondary MuscleGroups, parameters). TP's library changes rarely;
#   the snapshot is refreshable by re-fetching by id if it ever drifts. It is
#   data, not code — reviewers can skip its contents.


@lru_cache(maxsize=1)
def _catalogue() -> dict[str, dict[str, Any]]:
    """The built-in exercise library, keyed by string id.

    Static snapshot baked from the per-id Peaksware endpoint — see the
    PROVENANCE note above for how it was generated / how to refresh it."""
    try:
        from importlib.resources import files

        text = files("tp_mcp").joinpath("data/exercises.json").read_text(encoding="utf-8")
    except Exception:  # dev / editable install fallback
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "data" / "exercises.json"
        text = path.read_text(encoding="utf-8")
    return json.loads(text)


async def tp_search_exercises(
    query: str,
    limit: int = 20,
    muscle_group: str | None = None,
    include_custom: bool = True,
) -> dict[str, Any]:
    """Search the exercise library by name: built-in plus the user's custom exercises.

    Custom exercises come from the live library and carry `custom: True`. When
    that lookup fails or takes longer than a few seconds the search answers
    from the baked catalogue alone.

    Args:
        query: Substring to match against exercise titles (case-insensitive).
            Empty query with a muscle_group returns exercises for that muscle.
        limit: Max results (1-100).
        muscle_group: Optional filter on primary/secondary muscle group
            (case-insensitive substring, e.g. "glute", "ham").
        include_custom: False searches the baked catalogue only: offline, with
            no sign-in and no request.

    Returns:
        Dict with `count` and `exercises` (id, title, video_url, muscle_groups,
        and the parameter names the exercise natively prescribes).
    """
    q = (query or "").strip().lower()
    mg = (muscle_group or "").strip().lower()
    limit = max(1, min(int(limit or 20), 100))
    if not q and not mg:
        return _err("VALIDATION_ERROR", "Provide a search query or a muscle_group.")

    baked = _catalogue()
    live_only: dict[str, dict[str, Any]] = {}
    access = None

    async def _from_live() -> tuple[str | None, dict[str, dict[str, Any]]]:
        async with TPClient() as client:
            _, token, err = await _access(client)
            if err or not token:
                return None, {}
            live = await _live_exercises(token)
            return token, {k: v for k, v in live.items() if k not in baked}

    if include_custom:
        try:
            access, live_only = await asyncio.wait_for(_from_live(), _SEARCH_LIVE_TIMEOUT)
        except Exception:
            logger.debug("Live exercise library unavailable; searching the baked catalogue only")

    out: list[dict[str, Any]] = []
    for ex in {**live_only, **baked}.values():
        if q and q not in ex["title"].lower():
            continue
        if mg:
            groups = " ".join(
                ex.get("primaryMuscleGroups", []) + ex.get("secondaryMuscleGroups", [])
            ).lower()
            if mg not in groups:
                continue
        hit = {
            "id": ex["id"],
            "title": ex["title"],
            "video_url": ex.get("videoUrl"),
            "muscle_groups": ex.get("primaryMuscleGroups", []),
            "parameters": [p["parameter"] for p in ex.get("parameters", [])],
        }
        if ex.get("canEdit"):  # only the live library sets it, on the user's own exercises
            hit["custom"] = True
        out.append(hit)
    # Rank exact / prefix matches first for a name query — BEFORE truncating, so
    # an exact match that sits past `limit` in catalogue order isn't dropped.
    if q:
        out.sort(key=lambda e: (e["title"].lower() != q, not e["title"].lower().startswith(q)))
    out = out[:limit]
    # the library list has no video or parameters for exercises outside the baked catalogue
    live_hits = [hit for hit in out if hit["id"] in live_only and _numeric_id(hit["id"])]
    if live_hits and access:
        try:
            details = await asyncio.wait_for(
                asyncio.gather(
                    *(_exercise_call(access, "GET", f"exercises/{hit['id']}") for hit in live_hits)
                ),
                _SEARCH_LIVE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            details = []
        for hit, (detail, _) in zip(live_hits, details, strict=False):
            if detail:
                hit["video_url"] = detail.get("videoUrl")
                hit["parameters"] = [p.get("parameter") for p in detail.get("parameters") or []]
    return {"count": len(out), "exercises": out}


# ── Payload construction ────────────────────────────────────────────────────


def _validate_blocks(
    blocks: list[dict[str, Any]], catalogue: dict[str, dict[str, Any]] | None = None
) -> str | None:
    """Return an error string if the blocks are invalid, else None."""
    if not blocks:
        return "At least one block with one exercise is required."
    catalogue = catalogue or _catalogue()
    for bi, block in enumerate(blocks):
        btype = block.get("type", "SingleExercise")
        if btype not in _BLOCK_TYPES:
            return f"block[{bi}].type {btype!r} is invalid. Allowed: {sorted(_BLOCK_TYPES)}."
        exercises = block.get("exercises") or []
        if not exercises:
            return f"block[{bi}] ({btype}) has no exercises."
        set_counts = []
        for ei, ex in enumerate(exercises):
            eid = str(ex.get("id", "")).strip()
            if eid not in catalogue:
                return f"block[{bi}].exercise[{ei}] id {eid!r} not in the exercise library."
            sets = ex.get("sets") or []
            if not sets:
                return f"block[{bi}].exercise[{ei}] ({catalogue[eid]['title']}) has no sets."
            set_counts.append(len(sets))
            for si, s in enumerate(sets):
                if not isinstance(s, dict) or not s:
                    return f"block[{bi}].exercise[{ei}].set[{si}] must be a non-empty map of parameter→value."
                bad = [p for p in s if p not in _KNOWN_PARAMS]
                if bad:
                    return (
                        f"block[{bi}].exercise[{ei}].set[{si}] has unknown parameter(s) {bad}. "
                        f"Allowed: {sorted(_KNOWN_PARAMS)}."
                    )
        if btype in _EQUAL_SET_BLOCKS and len(set(set_counts)) > 1:
            return (
                f"block[{bi}] ({btype}) requires the same number of sets for every "
                f"exercise (got {set_counts})."
            )
    return None


def _u() -> str:
    return str(uuid.uuid4())


def _build_prescription(ex: dict[str, Any], catalogue: dict[str, Any]) -> dict[str, Any]:
    eid = str(ex["id"])
    meta = catalogue[eid]
    sets_in = ex.get("sets") or []
    # Prescribed columns = union of parameters used across this exercise's sets,
    # in first-seen order.
    columns: list[str] = []
    for s in sets_in:
        for p in s:
            if p not in columns:
                columns.append(p)
    sets_out = []
    for s in sets_in:
        values = [
            {
                "id": _u(),
                "parameter": p,
                "prescribedValue": str(v),
                "executedValue": None,
                "inputFormat": _input_format(p),
            }
            for p, v in s.items()
        ]
        sets_out.append({"id": _u(), "parameterValues": values})
    return {
        "id": _u(),
        # Send only id + title; the server enriches the exercise's parameter
        # metadata from its own library. (Our baked catalogue flattens `unit`
        # to a string for search, which the save API rejects.)
        "exercise": {"id": eid, "title": meta["title"], "parameters": []},
        "parameters": [{"parameter": p, "inputFormat": _input_format(p)} for p in columns],
        "sets": sets_out,
        "coachNotes": ex.get("notes"),
        "setSummaryTemplate": None,
    }


_START_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")


def _normalise_start_time(value: str | None) -> str | None:
    """Normalise a start time to the API's "HH:mm:ss" form; None passes through.

    Accepts "HH:MM" or "HH:MM:SS" (24-hour). Raises ValueError otherwise.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    m = _START_TIME_RE.match(text)
    if not m:
        raise ValueError(f"start_time must be HH:MM or HH:MM:SS (24-hour), got {value!r}.")
    hh, mm, ss = m.group(1), m.group(2), m.group(3) or "00"
    return f"{hh}:{mm}:{ss}"


def _build_payload(
    athlete_id: int,
    date: str,
    title: str,
    blocks: list[dict[str, Any]],
    instructions: str | None,
    catalogue: dict[str, dict[str, Any]] | None = None,
    start_time: str | None = None,
) -> dict[str, Any]:
    catalogue = catalogue or _catalogue()
    blocks_out = []
    total_sets = 0
    for block in blocks:
        prescs = [_build_prescription(ex, catalogue) for ex in block["exercises"]]
        total_sets += sum(len(p["sets"]) for p in prescs)
        blocks_out.append(
            {
                "id": _u(),
                "blockType": block.get("type", "SingleExercise"),
                "title": block.get("title"),
                "coachNotes": block.get("notes"),
                "prescriptions": prescs,
            }
        )
    return {
        "id": _u(),
        "workoutType": "StructuredStrength",
        "calendarId": athlete_id,
        "title": title,
        "prescribedDate": date,
        "prescribedStartTime": start_time,
        "instructions": instructions,
        "blocks": blocks_out,
        "snapshot": {
            "totalBlocks": len(blocks_out),
            "completedBlocks": 0,
            "totalSets": total_sets,
            "completedSets": 0,
        },
    }


# ── Auth boilerplate (mirrors analyze.py — strength API is a different host) ──


async def _access(client: TPClient) -> tuple[int | None, str | None, dict[str, Any] | None]:
    athlete_id = await client.ensure_athlete_id()
    if not athlete_id:
        return None, None, _err("AUTH_INVALID", "Could not get athlete ID. Re-authenticate.")
    token = await client._ensure_access_token()
    if not token.success:
        return None, None, _err("AUTH_INVALID", token.message or "Failed to obtain access token.")
    access = client._token_cache.access_token
    if not access:
        return None, None, _err("AUTH_INVALID", "No access token available. Re-authenticate.")
    return athlete_id, access, None


def _headers(access: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://app.trainingpeaks.com",
        "Referer": "https://app.trainingpeaks.com/",
    }


async def _exercise_call(
    access: str, method: str, path: str, body: Any = None, noun: str = "exercise"
) -> tuple[Any, dict[str, Any] | None]:
    try:
        async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
            r = await h.request(
                method,
                f"{STRENGTH_API_BASE}/rx/activity/v1/{path}",
                headers=_headers(access),
                json=body,
            )
    except httpx.TimeoutException:
        return None, _err("NETWORK_ERROR", "Exercise library request timed out.")
    except httpx.RequestError:
        logger.exception("Network error calling the exercise library")
        return None, _err("NETWORK_ERROR", "A network error occurred.")

    if r.status_code == 200:
        payload = r.json()
        return (payload.get("data") if isinstance(payload, dict) else payload), None
    try:
        errs = r.json().get("errors")
    except Exception:
        errs = None
    if errs:
        return None, _err("API_ERROR", f"Strength API rejected the {noun}: {errs}")
    if r.status_code == 404:
        return None, _err("NOT_FOUND", f"{noun.capitalize()} not found.")
    if method == "PUT" and r.status_code in (402, 403):
        return None, _err(
            "PREMIUM_REQUIRED",
            f"TrainingPeaks refused to save the custom exercise (HTTP {r.status_code}). "
            "Saving custom exercises needs a TrainingPeaks Premium account.",
        )
    return None, _map_status(r.status_code, r.text)


async def _live_exercises(access: str) -> dict[str, dict[str, Any]]:
    data, err = await _exercise_call(access, "GET", "libraryContent")
    if err:
        return {}
    return {
        str(e["exerciseId"]): {
            "id": str(e["exerciseId"]),
            "title": e.get("title") or "",
            "primaryMuscleGroups": (e.get("searchAttributes") or {}).get("primaryMuscleGroups") or [],
            "secondaryMuscleGroups": (e.get("searchAttributes") or {}).get("secondaryMuscleGroups") or [],
            "canEdit": bool(e.get("canEdit")),
        }
        for e in (data or {}).get("exercises") or []
    }


async def _catalogue_with_live(
    blocks: list[dict[str, Any]], access: str
) -> dict[str, dict[str, Any]]:
    catalogue = _catalogue()
    ids = {str(ex.get("id", "")).strip() for b in blocks for ex in b.get("exercises") or []}
    if ids <= catalogue.keys():
        return catalogue
    return {**await _live_exercises(access), **catalogue}


def _map_status(status: int, body: str) -> dict[str, Any]:
    if status == 401:
        return _err("AUTH_EXPIRED", "Session expired. Run 'tp-mcp auth' to re-authenticate.")
    if status == 403:
        return _err("AUTH_INVALID", "Access denied. Check permissions or re-authenticate.")
    if status == 404:
        return _err("NOT_FOUND", "Strength workout not found.")
    if status == 429:
        return _err("RATE_LIMITED", "Rate limited. Please wait before retrying.")
    return _err("API_ERROR", f"Strength API error: {status} {body[:200]}")


# ── Tools ───────────────────────────────────────────────────────────────────


async def tp_create_strength_workout(
    date: str,
    title: str,
    blocks: list[dict[str, Any]],
    instructions: str | None = None,
    start_time: str | None = None,
) -> dict[str, Any]:
    """Create a structured strength (gym) workout on the athlete's calendar.

    Args:
        date: Planned date, YYYY-MM-DD.
        title: Workout title (e.g. "Upper Body").
        blocks: Ordered list of blocks. Each block is
            {"type": "WarmUp"|"SingleExercise"|"Superset"|"Circuit"|"CoolDown",
             "title": optional, "notes": optional,
             "exercises": [{"id": "<library id from tp_search_exercises>",
                            "notes": optional,
                            "sets": [{"Reps": "10", "WeightKg": "60"}, ...]}]}.
            Set values are a map of parameter name → value (strings or numbers).
            Weight unit is the caller's choice (WeightKg / WeightLb / …).
            For Superset / Circuit blocks every exercise must have the same
            number of sets.
        instructions: Optional free-text instructions for the whole session.
        start_time: Optional planned start time of day, "HH:MM" or "HH:MM:SS"
            (24-hour). Sets the calendar's start-time field, which also fixes
            the display order of several workouts on one day (e.g. an AM and a
            PM session). Omit to leave it unset. Note `date` itself must be a
            bare YYYY-MM-DD — the strength API rejects a datetime there.

    Returns:
        Dict with the created `workout_id`, date, start_time, title, and
        block/set counts.
    """
    if not str(date).strip():
        return _err("VALIDATION_ERROR", "date is required (YYYY-MM-DD).")
    try:
        start_time_norm = _normalise_start_time(start_time)
    except ValueError as exc:
        return _err("VALIDATION_ERROR", str(exc))
    if not str(title).strip():
        return _err("VALIDATION_ERROR", "title is required.")
    if not isinstance(blocks, list):
        return _err("VALIDATION_ERROR", "blocks must be a list.")

    async with TPClient() as client:
        athlete_id, access, err = await _access(client)
        if err:
            return err
        catalogue = await _catalogue_with_live(blocks, access)
        invalid = _validate_blocks(blocks, catalogue)
        if invalid:
            return _err("VALIDATION_ERROR", invalid)
        payload = _build_payload(
            athlete_id, date.strip(), title.strip(), blocks, instructions, catalogue,
            start_time=start_time_norm,
        )
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                r = await h.post(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/save",
                    headers=_headers(access),
                    json=payload,
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength create timed out.")
        except httpx.RequestError:
            logger.exception("Network error creating strength workout")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code != 200:
            body = r.text
            # Surface the server's field-level validation verbatim — it is precise.
            try:
                errs = r.json().get("errors")
                if errs:
                    return _err("API_ERROR", f"Strength API rejected the workout: {errs}")
            except Exception:
                pass
            return _map_status(r.status_code, body)

        data = r.json().get("data", {})
        snap = data.get("snapshot") or payload["snapshot"]
        return {
            "workout_id": str(data.get("id")),
            "date": date.strip(),
            "start_time": start_time_norm,
            "title": title.strip(),
            "total_blocks": snap.get("totalBlocks"),
            "total_sets": snap.get("totalSets"),
        }


def _recount(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Recompute the snapshot counters from the blocks themselves.

    Counts actual `isComplete` flags rather than assuming, so the snapshot stays
    honest when a partially-completed workout is edited or appended to. A set
    added as done counts as completed but is left out of `totalSets`, which is
    how TrainingPeaks counts it (seen 2026-12-25: its total stayed at the
    planned sets after one was added).
    """
    total_sets = completed_sets = 0
    total_pres = completed_pres = 0
    completed_blocks = 0
    for b in blocks:
        block_pres = b.get("prescriptions") or []
        total_pres += len(block_pres)
        block_sets = 0
        block_done = 0
        for p in block_pres:
            sets = p.get("sets") or []
            done = sum(1 for s in sets if s.get("isComplete"))
            total_sets += sum(1 for s in sets if s.get("setOrigin") != _ADDED_DURING_EXECUTION)
            completed_sets += done
            block_sets += len(sets)
            block_done += done
            if sets and done == len(sets):
                completed_pres += 1
        if block_sets and block_done == block_sets:
            completed_blocks += 1
    return {
        "totalBlocks": len(blocks),
        "completedBlocks": completed_blocks,
        "totalSets": total_sets,
        "completedSets": completed_sets,
        "totalPrescriptions": total_pres,
        "completedPrescriptions": completed_pres,
    }


def _mark_complete(blocks: list[dict[str, Any]]) -> None:
    """Mark every block/prescription/set complete, mirroring prescribed→executed.

    In-place. Used when logging a session that has already been performed, so
    TrainingPeaks shows executed sets/reps/volume rather than an unstarted plan.
    An existing `executedValue` is never overwritten — only blanks are filled.
    """
    for b in blocks:
        b["isComplete"] = True
        for p in b.get("prescriptions") or []:
            for s in p.get("sets") or []:
                s["isComplete"] = True
                for pv in s.get("parameterValues") or []:
                    if pv.get("executedValue") is None:
                        pv["executedValue"] = pv.get("prescribedValue")


_MARK_SETS_KEYS = {
    "block", "exercise", "sets", "first", "complete", "executed", "add", "clear_executed", "remove",
}
_ADDED_DURING_EXECUTION = "AddedDuringExecution"


def _is_position(value: Any) -> TypeGuard[int]:
    """A 1-based position: a whole number of at least 1 (booleans are not numbers here)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _executed_values(raw: Any, where: str, what: str) -> tuple[dict[str, str], str | None]:
    """Check a {parameter: value} map of executed values. Values come back as strings."""
    example = '{"Reps": 8}'
    if not isinstance(raw, dict) or not raw:
        return {}, f"{where}: {what} must be a non-empty map of parameter to value, e.g. {example}."
    bad = sorted(str(p) for p in raw if p not in _KNOWN_PARAMS)
    if bad:
        return {}, f"{where}: {what} has unknown parameter(s) {bad}. Allowed: {sorted(_KNOWN_PARAMS)}."
    values: dict[str, str] = {}
    for parameter, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, float)) or not str(value).strip():
            return {}, f"{where}: {what} value for {parameter} must be a number or a non-empty string."
        values[parameter] = str(value).strip()
    return values, None


@dataclass
class _SetMarks:
    """What a `mark_sets` selection asks for, as (block, exercise, set) positions from 1."""

    complete: list[tuple[int, int, int]] = field(default_factory=list)
    executed: dict[tuple[int, int, int], dict[str, str]] = field(default_factory=dict)
    uncomplete: list[tuple[int, int, int]] = field(default_factory=list)
    clear: list[tuple[int, int, int]] = field(default_factory=list)
    remove: list[tuple[int, int, int]] = field(default_factory=list)
    add: list[tuple[int, int, dict[str, str]]] = field(default_factory=list)


def _set_parameters(a_set: dict[str, Any]) -> list[str]:
    return [
        str(pv["parameter"])
        for pv in a_set.get("parameterValues") or []
        if isinstance(pv, dict) and pv.get("parameter")
    ]


def _plan_set_marks(blocks: list[dict[str, Any]], selection: Any) -> tuple[_SetMarks | None, str | None]:
    """Turn a `mark_sets` selection into a plan. Nothing is changed here.

    Positions count from 1, in the order `tp_get_strength_workout` lists them.
    Each item names a `block`; `exercise` narrows it to one exercise in that
    block; `sets` picks set positions and `first` the first N sets. Without
    `sets` or `first`, every set of the addressed exercise(s) is meant. The
    chosen sets are completed, or un-completed with `complete: false`;
    `executed` gives the values to record on them and `clear_executed` (with
    `complete: false`) blanks them. An item with `add` instead appends one
    executed-only set to a single exercise, and one with `remove` takes such
    added sets away again.

    Returns (plan, None), or (None, message) for the first problem found.
    """
    if not isinstance(selection, list) or not selection:
        return None, "mark_sets must be a non-empty list, e.g. [{\"block\": 1, \"sets\": [1]}]."
    plan = _SetMarks()
    for n, item in enumerate(selection, start=1):
        where = f"mark_sets item {n}"
        if not isinstance(item, dict):
            return None, f"{where} must be an object such as {{\"block\": 1, \"sets\": [1]}}."
        unknown = sorted(str(k) for k in set(item) - _MARK_SETS_KEYS)
        if unknown:
            return None, (
                f"{where}: unknown key(s) {unknown}; use block, exercise, sets, first, "
                "complete, executed, clear_executed, add, remove."
            )
        block_no = item.get("block")
        if not _is_position(block_no):
            return None, f"{where}: block must be a whole number from 1."
        if block_no > len(blocks):
            return None, f"{where}: block {block_no} does not exist; the workout has {len(blocks)} block(s)."
        prescriptions = blocks[block_no - 1].get("prescriptions") or []
        if "exercise" in item:
            exercise_no = item["exercise"]
            if not _is_position(exercise_no):
                return None, f"{where}: exercise must be a whole number from 1."
            if exercise_no > len(prescriptions):
                return None, (
                    f"{where}: block {block_no} has {len(prescriptions)} exercise(s); "
                    f"exercise {exercise_no} does not exist."
                )
            exercise_nos = [exercise_no]
        else:
            exercise_nos = list(range(1, len(prescriptions) + 1))
        if not exercise_nos:
            return None, f"{where}: block {block_no} has no exercises."

        if "add" in item:
            others = sorted(
                k for k in ("sets", "first", "complete", "executed", "clear_executed", "remove") if k in item
            )
            if others:
                return None, f"{where}: add stands alone with block and exercise; remove {others}."
            if len(exercise_nos) != 1:
                return None, (
                    f"{where}: block {block_no} has {len(exercise_nos)} exercises; "
                    "say which one gets the added set with exercise."
                )
            values, problem = _executed_values(item["add"], where, "add")
            if problem:
                return None, problem
            prescription = prescriptions[exercise_nos[0] - 1]
            columns = [
                str(c["parameter"])
                for c in prescription.get("parameters") or []
                if isinstance(c, dict) and c.get("parameter")
            ]
            for a_set in prescription.get("sets") or []:
                columns.extend(p for p in _set_parameters(a_set) if p not in columns)
            spot = f"block {block_no}, exercise {exercise_nos[0]}"
            if not columns:
                return None, f"{where}: {spot} has no planned parameters, so a done set cannot be added to it."
            strangers = sorted(p for p in values if p not in columns)
            if strangers:
                return None, f"{where}: {spot} does not use {strangers}; it uses {columns}."
            plan.add.append((block_no, exercise_nos[0], values))
            continue

        remove = item.get("remove", False)
        if not isinstance(remove, bool):
            return None, f"{where}: remove must be true or false."
        if remove:
            others = sorted(k for k in ("first", "complete", "executed", "clear_executed") if k in item)
            if others:
                return None, f"{where}: remove goes with block, exercise and sets only; drop {others}."
            if "sets" not in item:
                return None, f"{where}: remove needs sets, the numbers of the added sets to take away."
        complete = item.get("complete", True)
        if not isinstance(complete, bool):
            return None, f"{where}: complete must be true or false."
        clear_executed = item.get("clear_executed", False)
        if not isinstance(clear_executed, bool):
            return None, f"{where}: clear_executed must be true or false."
        if clear_executed and complete:
            return None, f"{where}: clear_executed goes with complete: false (un-mark and blank the values)."
        values = {}
        if "executed" in item:
            if not complete:
                return None, f"{where}: executed values go with completed sets; drop executed or complete: false."
            values, problem = _executed_values(item["executed"], where, "executed")
            if problem:
                return None, problem
        if "sets" in item and "first" in item:
            return None, f"{where}: give sets or first, not both."
        for exercise_no in exercise_nos:
            sets = prescriptions[exercise_no - 1].get("sets") or []
            count = len(sets)
            spot = f"block {block_no}, exercise {exercise_no}"
            if count == 0:
                return None, f"{where}: {spot} has no sets."
            if "sets" in item:
                chosen = item["sets"]
                if not isinstance(chosen, list) or not chosen or not all(_is_position(c) for c in chosen):
                    return None, f"{where}: sets must be a list of set numbers from 1, e.g. [1, 2]."
                too_big = sorted({c for c in chosen if c > count})
                if too_big:
                    return None, f"{where}: {spot} has {count} set(s); set {too_big[0]} does not exist."
                set_nos = sorted(set(chosen))
            elif "first" in item:
                first = item["first"]
                if not _is_position(first):
                    return None, f"{where}: first must be a whole number from 1."
                if first > count:
                    return None, f"{where}: {spot} has {count} set(s); first {first} is too many."
                set_nos = list(range(1, first + 1))
            else:
                set_nos = list(range(1, count + 1))
            for set_no in set_nos:
                target = (block_no, exercise_no, set_no)
                was_added = sets[set_no - 1].get("setOrigin") == _ADDED_DURING_EXECUTION
                if remove:
                    if not was_added:
                        return None, (
                            f"{where}: {spot}, set {set_no} is a planned set; only sets added as done "
                            "(added: true in the read) are removed here. Change the plan with exercise_edits."
                        )
                    plan.remove.append(target)
                    continue
                if clear_executed:
                    if was_added:
                        return None, (
                            f"{where}: {spot}, set {set_no} is an added set with executed values only; "
                            "take it away with remove instead."
                        )
                    plan.clear.append(target)
                if values:
                    present = _set_parameters(sets[set_no - 1])
                    missing = sorted(p for p in values if p not in present)
                    if missing:
                        return None, f"{where}: {spot}, set {set_no} has no {missing}; it has {present}."
                    plan.executed.setdefault(target, {}).update(values)
                (plan.complete if complete else plan.uncomplete).append(target)
    plan.complete = sorted(set(plan.complete))
    plan.uncomplete = sorted(set(plan.uncomplete))
    plan.clear = sorted(set(plan.clear))
    plan.remove = sorted(set(plan.remove))
    gone = sorted(set(plan.remove) & (set(plan.complete) | set(plan.uncomplete)))
    if gone:
        block_no, exercise_no, set_no = gone[0]
        return None, (
            f"mark_sets: block {block_no}, exercise {exercise_no}, set {set_no} is both "
            "removed and marked in this call."
        )
    both = sorted(set(plan.complete) & set(plan.uncomplete))
    if both:
        block_no, exercise_no, set_no = both[0]
        return None, (
            f"mark_sets: block {block_no}, exercise {exercise_no}, set {set_no} is both "
            "completed and un-completed in this call."
        )
    return plan, None


def _grouped(targets: list[tuple[int, int, int]]) -> list[dict[str, Any]]:
    groups: dict[tuple[int, int], list[int]] = {}
    for block_no, exercise_no, set_no in sorted(targets):
        groups.setdefault((block_no, exercise_no), []).append(set_no)
    return [{"block": b, "exercise": e, "sets": set_nos} for (b, e), set_nos in groups.items()]


def _apply_set_marks(blocks: list[dict[str, Any]], plan: _SetMarks) -> dict[str, list[dict[str, Any]]]:
    """Carry out a plan from `_plan_set_marks`, the way the mobile app does. In-place.

    - Completing a set flags it and fills each blank `executedValue` from the
      prescribed one; a value given in `executed` is recorded instead (and
      replaces one already there). An executed value that is already there and
      not named is never overwritten.
    - Un-completing a set clears the flag and keeps its executed values,
      unless the plan also asks to blank them.
    - Removing takes away sets that were added as done; planned sets are
      never removed here.
    - An added set is `setOrigin: "AddedDuringExecution"`, complete, with
      executed values only.
    - A block's own `isComplete` is then whether every one of its sets is
      complete. No other set, exercise or block is touched.

    Returns `marked_sets` (sets newly completed, grouped as
    `[{"block": 1, "exercise": 1, "sets": [1, 2]}]`), plus `unmarked_sets`
    (newly un-completed), `cleared_sets` (values blanked), `removed_sets`
    and `added_sets` when the plan asked for those. Set numbers are those
    before the call, except an added set's, which is its final position.
    """
    def the_set(target: tuple[int, int, int]) -> dict[str, Any]:
        block_no, exercise_no, set_no = target
        found: dict[str, Any] = blocks[block_no - 1]["prescriptions"][exercise_no - 1]["sets"][set_no - 1]
        return found

    marked: list[tuple[int, int, int]] = []
    for target in plan.complete:
        a_set = the_set(target)
        if not a_set.get("isComplete"):
            marked.append(target)
        a_set["isComplete"] = True
        given = plan.executed.get(target, {})
        for pv in a_set.get("parameterValues") or []:
            if pv.get("parameter") in given:
                pv["executedValue"] = given[pv["parameter"]]
            elif pv.get("executedValue") is None:
                pv["executedValue"] = pv.get("prescribedValue")

    unmarked: list[tuple[int, int, int]] = []
    for target in plan.uncomplete:
        a_set = the_set(target)
        if a_set.get("isComplete"):
            unmarked.append(target)
        a_set["isComplete"] = False

    cleared: list[tuple[int, int, int]] = []
    for target in plan.clear:
        for pv in the_set(target).get("parameterValues") or []:
            if pv.get("executedValue") is not None:
                pv["executedValue"] = None
                if target not in cleared:
                    cleared.append(target)

    # Highest set number first, so the earlier positions stay valid.
    for block_no, exercise_no, set_no in sorted(plan.remove, reverse=True):
        del blocks[block_no - 1]["prescriptions"][exercise_no - 1]["sets"][set_no - 1]

    added: list[dict[str, Any]] = []
    for block_no, exercise_no, values in plan.add:
        sets = blocks[block_no - 1]["prescriptions"][exercise_no - 1].setdefault("sets", [])
        sets.append(
            {
                "id": _u(),
                "setOrigin": _ADDED_DURING_EXECUTION,
                "isComplete": True,
                "parameterValues": [
                    {
                        "id": _u(),
                        "parameter": parameter,
                        "prescribedValue": None,
                        "executedValue": value,
                        "inputFormat": _input_format(parameter),
                    }
                    for parameter, value in values.items()
                ],
            }
        )
        added.append({"block": block_no, "exercise": exercise_no, "set": len(sets)})

    touched = {t[0] for t in (*plan.complete, *plan.uncomplete, *plan.remove)} | {a[0] for a in plan.add}
    for block_no in touched:
        block = blocks[block_no - 1]
        all_sets = [s for p in block.get("prescriptions") or [] for s in p.get("sets") or []]
        block["isComplete"] = bool(all_sets) and all(s.get("isComplete") for s in all_sets)

    report: dict[str, list[dict[str, Any]]] = {"marked_sets": _grouped(marked)}
    if plan.uncomplete:
        report["unmarked_sets"] = _grouped(unmarked)
    if plan.clear:
        report["cleared_sets"] = _grouped(cleared)
    if plan.remove:
        report["removed_sets"] = _grouped(plan.remove)
    if plan.add:
        report["added_sets"] = added
    return report


_COMPLETED_AS_PLANNED = "CompletedAsPlanned"
# What the mobile app writes for a session executed set by set, part-done or
# not (observed 2026-12-25). Used for marks made set by set with `mark_sets`.
_MOBILE_EXECUTION = "MobileExecution"


# A completion written by hand, on the web or in the mobile app, or by this
# tool. Anything else (a device recording is "DeviceFile") belongs to the
# recording and is never changed or removed here.
_EDITABLE_COMPLETION_SOURCES = {_COMPLETED_AS_PLANNED, _MOBILE_EXECUTION}
_STAMP_FIELDS = (
    "completionSource", "structureCompletionSource", "startDateTime", "completedDateTime",
    "executedDurationInSeconds",
)


def _has_stamp(doc: dict[str, Any]) -> bool:
    """Completed means: has a completion time. TrainingPeaks keeps the source
    fields when a stamp is cleared, so a source alone says nothing."""
    return doc.get("completedDateTime") is not None


def _locked_completion(doc: dict[str, Any]) -> str | None:
    """Why this workout's completion must not be edited, or None when it may be."""
    source = doc.get("completionSource")
    if source in _EDITABLE_COMPLETION_SOURCES:
        return None
    return (
        f"This workout's completion comes from {source or 'an unknown source'} (a device "
        "recording, for example), not from a manual mark; it is left as it is."
    )


def _retime_completion(doc: dict[str, Any], at: datetime) -> None:
    """Move an existing manual stamp to `at`, keeping the length of the session. In-place."""
    completed = at.replace(microsecond=0, tzinfo=None)
    span = timedelta(0)
    try:
        old_start = datetime.fromisoformat(str(doc.get("startDateTime")))
        old_completed = datetime.fromisoformat(str(doc.get("completedDateTime")))
        if old_completed >= old_start:
            span = old_completed - old_start
    except (ValueError, TypeError):
        pass
    doc["completedDateTime"] = completed.isoformat()
    doc["startDateTime"] = (completed - span).isoformat()


def _clear_completion(doc: dict[str, Any]) -> None:
    """Take the workout-level stamp away, back to a planned workout's nulls. In-place."""
    for key in _STAMP_FIELDS:
        doc[key] = None


_DEFAULT_COMPLETION_TIME = _time(12, 0, 0)


def _on_its_own_day(prescribed: str, start_time: Any) -> datetime:
    """The workout's own date at its planned start time, or at 12:00 when it has none."""
    try:
        clock = _time.fromisoformat(str(start_time).strip()).replace(microsecond=0, tzinfo=None)
    except ValueError:
        clock = _DEFAULT_COMPLETION_TIME
    return datetime.combine(_date.fromisoformat(prescribed), clock)


def _parse_completed_at(value: Any, workout_date: str | None) -> tuple[datetime | None, str | None]:
    """Read `completed_at`: a date and time, or a time alone on the workout's own date.

    Returns (moment, None) or (None, message). Any zone is dropped:
    TrainingPeaks stores these times with none, as wall-clock time.
    """
    hint = 'completed_at must be "YYYY-MM-DDTHH:MM", or "HH:MM" for that time on the workout\'s own date.'
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return None, hint
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        clock = _time.fromisoformat(text)
    except ValueError:
        if len(text) <= 10:  # a date with no time says nothing about when
            return None, hint
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None, hint
    else:
        if workout_date is None:
            return None, "completed_at gives a time only, and the workout has no date to put it on."
        moment = datetime.combine(_date.fromisoformat(workout_date), clock)
    return moment.replace(microsecond=0, tzinfo=None), None


def _stamp_completion(
    doc: dict[str, Any],
    now: datetime | None = None,
    source: str = _COMPLETED_AS_PLANNED,
    at: datetime | None = None,
) -> str:
    """Stamp the workout itself as completed, the way the TrainingPeaks apps do.

    In-place. Flagging every set complete makes a workout Compliant, but the
    apps only show a workout dated today as done when it also carries this
    workout-level stamp, and TrainingPeaks' exercise history lists only
    workouts that carry one (see the module notes).

    The time written is when the session was done: `at` when the caller
    gave one; otherwise the moment of the call for a workout dated today,
    and for a workout dated an earlier day its own date at its planned start
    time (12:00 when it has none). It is not written when:
      - the workout already has a completion time - a device-synced
        one, or one completed in the app - which is left exactly as it
        is. A source with no time is what a cleared stamp leaves behind
        and does not count, unless it is not a hand-made one;
      - the workout is dated after today (by this machine's clock), or has
        no usable date. Completing a workout that has not come round yet is
        something the apps have not been seen to do.

    `source` is written to both source fields, replacing any left behind
    by a cleared stamp: "CompletedAsPlanned" for a
    whole-workout mark (what the web app's "complete as planned" writes),
    "MobileExecution" for marks made set by set.

    Returns "written", "already_completed" or "other_day" (dated after today).
    """
    if _has_stamp(doc):
        return "already_completed"
    leftover = doc.get("completionSource")
    if leftover is not None and leftover not in _EDITABLE_COMPLETION_SOURCES:
        return "already_completed"  # not ours to write over, time or no time
    moment = (now or datetime.now()).replace(microsecond=0, tzinfo=None)
    prescribed = _iso_date(str(doc.get("prescribedDate") or "")[:10])
    if prescribed is None or prescribed > moment.date().isoformat():
        return "other_day"
    if at is not None:
        moment = at.replace(microsecond=0, tzinfo=None)
    elif prescribed < moment.date().isoformat():
        moment = _on_its_own_day(prescribed, doc.get("prescribedStartTime"))
    stamp = moment.isoformat()
    doc["completionSource"] = source
    doc["structureCompletionSource"] = source
    if doc.get("startDateTime") is None:
        doc["startDateTime"] = stamp
    doc["completedDateTime"] = stamp
    if doc.get("executedDurationInSeconds") is None:
        doc["executedDurationInSeconds"] = doc.get("prescribedDurationInSeconds") or 0
    return "written"


def _iso_date(value: Any) -> str | None:
    try:
        return _date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        return None


def _exercise_outline(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "block": bi + 1,
            "id": str((p.get("exercise") or {}).get("id")),
            "title": (p.get("exercise") or {}).get("title"),
            "sets": len(p.get("sets") or []),
        }
        for bi, b in enumerate(blocks)
        for p in b.get("prescriptions") or []
    ]


def _apply_exercise_edits(blocks: list[dict[str, Any]], edits: list[dict[str, Any]]) -> str | None:
    emptied: list[dict[str, Any]] = []
    for i, change in enumerate(edits):
        where = f"exercise_edits[{i}]"
        if not isinstance(change, dict):
            return f"{where} must be an object."
        eid = str(change.get("id", "")).strip()
        only_block = change.get("block")
        hits = [
            (bi, pi)
            for bi, b in enumerate(blocks)
            for pi, p in enumerate(b.get("prescriptions") or [])
            if str((p.get("exercise") or {}).get("id")) == eid and only_block in (None, bi + 1)
        ]
        if not hits:
            return f"{where}: exercise id {eid!r} is not in this workout. Present: {_exercise_outline(blocks)}."
        if len(hits) > 1:
            return (
                f"{where}: exercise id {eid!r} is in blocks {[bi + 1 for bi, _ in hits]}; "
                "pass `block` (counted from 1) to pick one."
            )
        bi, pi = hits[0]
        prescriptions = blocks[bi]["prescriptions"]
        prescription = prescriptions[pi]
        title = prescription["exercise"].get("title")
        # replacing or removing completed sets would erase the logged values
        logged = any(s.get("isComplete") for s in prescription.get("sets") or [])
        if change.get("remove"):
            if logged:
                return f"{where}: {title} already has completed sets; it cannot be removed."
            del prescriptions[pi]
            if not prescriptions:
                emptied.append(blocks[bi])
            continue
        if "sets" not in change and "notes" not in change:
            return f"{where} needs sets, notes or remove."
        if "sets" in change:
            if logged:
                return f"{where}: {title} already has completed sets; its sets cannot be replaced."
            one = {eid: {"title": title}}
            invalid = _validate_blocks([{"exercises": [{"id": eid, "sets": change["sets"]}]}], one)
            if invalid:
                return f"{where}: {invalid}"
            built = _build_prescription({"id": eid, "sets": change["sets"]}, one)
            prescription["parameters"] = built["parameters"]
            prescription["sets"] = built["sets"]
        if "notes" in change:
            prescription["coachNotes"] = change["notes"]
    blocks[:] = [b for b in blocks if not any(b is gone for gone in emptied)]
    for bi, b in enumerate(blocks):
        counts = [len(p.get("sets") or []) for p in b.get("prescriptions") or []]
        if b.get("blockType") in _EQUAL_SET_BLOCKS and len(set(counts)) > 1:
            return (
                f"block {bi + 1} ({b.get('blockType')}) requires the same number of sets "
                f"for every exercise (got {counts})."
            )
    return None


def _blocks_as_input(
    doc: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    catalogue: dict[str, dict[str, Any]] = {}
    blocks = []
    skipped: list[dict[str, Any]] = []
    for bi, b in enumerate(doc.get("blocks") or []):
        exercises = []
        for p in b.get("prescriptions") or []:
            exercise = p.get("exercise") or {}
            eid = str(exercise.get("id"))
            catalogue[eid] = {"title": exercise.get("title")}
            sets = []
            for s in p.get("sets") or []:
                values = {}
                for pv in s.get("parameterValues") or []:
                    planned = pv.get("prescribedValue")
                    value = planned if planned not in (None, "") else pv.get("executedValue")
                    if value not in (None, ""):
                        values[pv.get("parameter")] = value
                if values:
                    sets.append(values)
            if sets:
                exercises.append({"id": eid, "notes": p.get("coachNotes"), "sets": sets})
            empty = len(p.get("sets") or []) - len(sets)
            if empty or not sets:
                skipped.append(
                    {
                        "block": bi + 1,
                        "id": eid,
                        "title": exercise.get("title"),
                        "sets_without_values": empty,
                        "exercise_left_out": not sets,
                    }
                )
        if exercises:
            blocks.append(
                {
                    "type": b.get("blockType"),
                    "title": b.get("title"),
                    "notes": b.get("coachNotes"),
                    "exercises": exercises,
                }
            )
    return blocks, catalogue, skipped


async def tp_copy_strength_workout(
    workout_id: str, date: str, title: str | None = None
) -> dict[str, Any]:
    wid = _numeric_id(workout_id)
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id must be a numeric id.")
    target = _iso_date(date)
    if not target:
        return _err("VALIDATION_ERROR", "date must be YYYY-MM-DD.")
    async with TPClient() as client:
        athlete_id, access, err = await _access(client)
        if err or not access or not athlete_id:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        doc, err = await _exercise_call(access, "GET", f"workouts/{wid}", noun="strength workout")
        if err:
            return err
        if not doc:
            return _err("NOT_FOUND", "Strength workout not found.")
        blocks, catalogue, skipped = _blocks_as_input(doc)
        invalid = _validate_blocks(blocks, catalogue)
        if invalid:
            return _err("VALIDATION_ERROR", f"Cannot copy workout {wid}: {invalid}")
        payload = _build_payload(
            athlete_id,
            target,
            str(title).strip() if title else doc.get("title"),
            blocks,
            doc.get("instructions"),
            catalogue,
        )
        saved, err = await _exercise_call(
            access, "POST", "workouts/save", payload, noun="strength workout"
        )
    if err:
        return err
    return {
        "workout_id": str((saved or {}).get("id")),
        "copied_from": wid,
        "date": target,
        "title": payload["title"],
        "exercises": _exercise_outline(payload["blocks"]),
        "skipped": skipped,
    }


async def tp_update_strength_workout(
    workout_id: str,
    blocks: list[dict[str, Any]] | None = None,
    title: str | None = None,
    instructions: str | None = None,
    mode: str = "replace",
    mark_complete: bool = False,
    dry_run: bool = False,
    date: str | None = None,
    exercise_edits: list[dict[str, Any]] | None = None,
    start_time: str | None = None,
    mark_sets: list[dict[str, Any]] | None = None,
    completed_at: str | None = None,
    replace_completed_at: bool = False,
    clear_completion: bool = False,
) -> dict[str, Any]:
    """Update an existing strength workout in place (blocks, title, instructions, start time).

    Fetches the full workout, applies the requested changes, and posts the whole
    document back to the upsert endpoint. Everything not explicitly changed is
    preserved — including Garmin-derived training load and the attached FIT file
    — which makes this the correct way to fill in a device-synced workout that
    arrived with an empty structure. Never delete-and-recreate for that: the
    exercise detail can be rebuilt, the HR-derived TSS cannot.

    Args:
        workout_id: The strength workout ID (from tp_get_strength_workouts).
        blocks: Optional replacement/additional blocks, same shape as
            tp_create_strength_workout. Omit to leave the structure alone (e.g.
            when only retitling, or only marking an existing plan complete).
        title: Optional new title.
        instructions: Optional new session instructions.
        mode: "replace" (default) swaps the block list for `blocks`; "append"
            adds them after the existing blocks.
        mark_complete: Mark every set complete and copy prescribed values into
            executed ones, so the workout reports real volume and compliance.
            Also stamp the workout itself as completed the way the
            TrainingPeaks apps do, so it shows as done on the day and counts
            in the exercise history. The completion time is `completed_at`
            when given; otherwise the time of the call for a workout dated
            today, and for a workout dated an earlier day its own date at
            its planned start time (12:00 if it has none). A workout dated
            after today is not stamped, and an existing completion stamp is
            never changed. The result's `completion_stamp` says which:
            "written" (the time is then in `completed_at`), "other_day"
            (dated after today) or "already_completed". "Today"
            is the date on the machine running
            the server and the stamp is its clock time, so a server in a
            container on UTC should have TZ set to the athlete's time zone.
            Use when logging a session already performed. Existing executed
            values are left untouched.
        dry_run: Validate and build the update, report what would change, but
            send nothing.
        start_time: Optional new planned start time of day, "HH:MM" or
            "HH:MM:SS" (24-hour) — the calendar's start-time field, which also
            orders same-day workouts. Pass "" to clear it.
        mark_sets: Mark, un-mark or log individual sets, when only part of the
            workout was done or it was done differently. A list of items that
            pick sets by position, counting from 1 in the order
            tp_get_strength_workout lists them: `{"block": 1}` is every set in
            block 1; `{"block": 2, "sets": [1]}` is the first set of block 2;
            `{"block": 2, "first": 2}` is its first two sets; add
            `"exercise": N` to pick one exercise in a block that has several.
            By default the chosen sets are flagged complete, with executed
            values copied from the prescribed ones where blank. Per item:
              - `"executed": {"Reps": 8}` records those values on the chosen
                sets instead (parameters the set already has);
              - `"complete": false` un-marks the chosen sets and keeps their
                executed values, as the mobile app does;
              - `"complete": false, "clear_executed": true` also blanks the
                executed values of the un-marked sets;
              - `"sets": [3], "remove": true` takes away sets that were added
                as done (never planned sets);
              - `"add": {"Reps": 6}` appends one extra done set, one that was
                not planned, to a single exercise (no sets/first with it).
                Not yet tried in a Superset or Circuit block, where
                TrainingPeaks may want equal set counts and refuse it.
            Nothing else is touched. Positions refer to the workout as it
            stands before the marks of this call (after any blocks or
            exercise_edits in the same call). A call that completes or adds a
            set also stamps the workout as completed when it has no stamp
            yet, as the mobile app does even for a part-done session
            (`completion_stamp`, as for mark_complete); un-marking never
            removes a stamp. Cannot be combined with mark_complete. Use
            dry_run first to check the addressing.
        completed_at: When the session was actually done, for a call with
            mark_complete or mark_sets that logs it afterwards:
            "YYYY-MM-DDTHH:MM", or "HH:MM" for that time on the workout's
            own date, in the athlete's local time (any zone is dropped). It
            becomes the workout's completion time when a stamp is written;
            a workout that already has one keeps it, unless
            replace_completed_at is set.
        replace_completed_at: With completed_at, also change the completion
            time of a workout that already has one (the length of the
            session is kept). Works with or without a mark in the same
            call. Only for a completion made by hand (on the web, in the
            mobile app or by this tool); one that comes from a device
            recording is refused.
        clear_completion: Remove the workout's completion time, to undo a
            mark made by mistake: it then no longer counts as completed
            and leaves the exercise history (TrainingPeaks keeps the
            source labels; a later mark writes a fresh stamp). Un-marking
            or removing sets never does this by itself. The sets keep
            their ticks and values:
            un-mark them with mark_sets in the same call if they should go
            too. Refused for a completion that comes from a device
            recording. Not with mark_complete, completed_at, or marks that
            complete or add a set.

    Returns:
        Dict with the workout_id, before/after block and set counts, the fields
        changed, and (for dry runs) `dry_run: True` with nothing written. With
        mark_sets, `marked_sets` lists the sets newly completed, and
        `unmarked_sets` / `cleared_sets` / `removed_sets` / `added_sets` the
        others. When a completion stamp is written or its time replaced
        (`completion_stamp` "written" or "replaced"), `completed_at` is the
        time stored; after clear_completion it is "cleared", or
        "not_stamped" when there was none.
    """
    wid = str(workout_id).strip()
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id is required.")
    if mode not in ("replace", "append"):
        return _err("VALIDATION_ERROR", f"mode must be 'replace' or 'append', got {mode!r}.")
    if blocks is not None and not isinstance(blocks, list):
        return _err("VALIDATION_ERROR", "blocks must be a list.")
    if blocks is not None and exercise_edits:
        return _err("VALIDATION_ERROR", "Pass blocks or exercise_edits, not both.")
    if exercise_edits is not None and not isinstance(exercise_edits, list):
        return _err("VALIDATION_ERROR", "exercise_edits must be a list.")
    if date is not None:
        date = _iso_date(date)
        if not date:
            return _err("VALIDATION_ERROR", "date must be YYYY-MM-DD.")
    if mark_sets is not None and mark_complete:
        return _err(
            "VALIDATION_ERROR",
            "Use mark_complete (everything) or mark_sets (chosen sets), not both.",
        )
    if clear_completion and (mark_complete or completed_at is not None or replace_completed_at):
        return _err(
            "VALIDATION_ERROR",
            "clear_completion removes the completion; it cannot go with mark_complete, "
            "completed_at or replace_completed_at.",
        )
    if replace_completed_at and completed_at is None:
        return _err("VALIDATION_ERROR", "replace_completed_at needs completed_at, the new time.")
    if completed_at is not None:
        if not mark_complete and mark_sets is None and not replace_completed_at:
            return _err(
                "VALIDATION_ERROR",
                "completed_at goes with mark_complete or mark_sets (or with replace_completed_at "
                "to change an existing completion time).",
            )
        _, problem = _parse_completed_at(completed_at, "2000-01-01")
        if problem:
            return _err("VALIDATION_ERROR", problem)
    if (
        blocks is None
        and title is None
        and instructions is None
        and date is None
        and not exercise_edits
        and start_time is None
        and mark_sets is None
        and not mark_complete
        and not clear_completion
        and completed_at is None
    ):
        return _err(
            "VALIDATION_ERROR",
            "Nothing to update: provide blocks, exercise_edits, title, instructions, "
            "date, start_time, mark_sets, mark_complete, clear_completion or "
            "completed_at with replace_completed_at.",
        )
    try:
        start_time_norm = _normalise_start_time(start_time)
    except ValueError as exc:
        return _err("VALIDATION_ERROR", str(exc))

    async with TPClient() as client:
        _, access, err = await _access(client)
        if err:
            return err
        catalogue = _catalogue()
        if blocks is not None:
            catalogue = await _catalogue_with_live(blocks, access)
            invalid = _validate_blocks(blocks, catalogue)
            if invalid:
                return _err("VALIDATION_ERROR", invalid)
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                r = await h.get(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/{wid}",
                    headers=_headers(access),
                )
                if r.status_code != 200:
                    return _map_status(r.status_code, r.text)
                doc = r.json().get("data") or {}
                if not doc:
                    return _err("NOT_FOUND", "Strength workout not found.")

                before = dict(doc.get("snapshot") or {})
                changed: list[str] = []

                if blocks is not None:
                    new_blocks = [
                        {
                            "id": _u(),
                            "blockType": b.get("type", "SingleExercise"),
                            "title": b.get("title"),
                            "coachNotes": b.get("notes"),
                            "prescriptions": [
                                _build_prescription(ex, catalogue) for ex in b["exercises"]
                            ],
                        }
                        for b in blocks
                    ]
                    if mode == "append":
                        doc["blocks"] = (doc.get("blocks") or []) + new_blocks
                    else:
                        doc["blocks"] = new_blocks
                    changed.append(f"blocks ({mode})")

                if exercise_edits:
                    invalid = _apply_exercise_edits(doc.setdefault("blocks", []), exercise_edits)
                    if invalid:
                        return _err("VALIDATION_ERROR", invalid)
                    changed.append("exercise_edits")
                if date is not None:
                    doc["prescribedDate"] = date
                    changed.append("date")

                if title is not None:
                    doc["title"] = str(title).strip()
                    changed.append("title")
                if instructions is not None:
                    doc["instructions"] = instructions
                    changed.append("instructions")
                if start_time is not None:
                    doc["prescribedStartTime"] = start_time_norm
                    changed.append("start_time")
                done_at: datetime | None = None
                if completed_at is not None:
                    # A time alone goes on the workout's date as it stands
                    # after any move in this same call.
                    own_date = _iso_date(str(doc.get("prescribedDate") or "")[:10])
                    done_at, problem = _parse_completed_at(completed_at, own_date)
                    if done_at is None:
                        return _err("VALIDATION_ERROR", problem or "completed_at could not be read.")
                    if done_at > datetime.now() + timedelta(days=1):
                        return _err("VALIDATION_ERROR", "completed_at is in the future.")
                completion_stamp: str | None = None
                set_marks: dict[str, list[dict[str, Any]]] | None = None
                # Whether this call marks something as done, and how it was done.
                done_source: str | None = None
                if mark_complete:
                    _mark_complete(doc.get("blocks") or [])
                    changed.append("mark_complete")
                    done_source = _COMPLETED_AS_PLANNED
                elif mark_sets is not None:
                    # Positions refer to the blocks as they stand after any
                    # replace, append or exercise edit in this same call.
                    current_blocks = doc.get("blocks") or []
                    plan, problem = _plan_set_marks(current_blocks, mark_sets)
                    if plan is None:
                        return _err("VALIDATION_ERROR", problem or "mark_sets could not be read.")
                    set_marks = _apply_set_marks(current_blocks, plan)
                    changed.append("mark_sets")
                    if plan.complete or plan.add:
                        # Something was done: the mobile app stamps even a
                        # part-done session. Un-marking alone stamps nothing.
                        done_source = _MOBILE_EXECUTION

                if clear_completion:
                    if done_source is not None:
                        return _err(
                            "VALIDATION_ERROR",
                            "clear_completion cannot go with marks that complete or add a set.",
                        )
                    if not _has_stamp(doc):
                        completion_stamp = "not_stamped"
                    else:
                        locked = _locked_completion(doc)
                        if locked:
                            return _err("VALIDATION_ERROR", locked)
                        _clear_completion(doc)
                        completion_stamp = "cleared"
                        changed.append("completion stamp cleared")
                elif replace_completed_at and done_at is not None and _has_stamp(doc):
                    locked = _locked_completion(doc)
                    if locked:
                        return _err("VALIDATION_ERROR", locked)
                    _retime_completion(doc, done_at)
                    completion_stamp = "replaced"
                    changed.append("completion time")
                elif done_source is not None:
                    completion_stamp = _stamp_completion(doc, source=done_source, at=done_at)
                    if completion_stamp == "written":
                        changed.append("completion stamp")
                elif replace_completed_at:
                    return _err(
                        "VALIDATION_ERROR",
                        "This workout has no completion to change; complete it with mark_complete "
                        "or mark_sets.",
                    )
                elif done_at is not None:
                    return _err(
                        "VALIDATION_ERROR",
                        "completed_at goes with a call that completes or adds a set; "
                        "this one only un-marks.",
                    )

                doc["snapshot"] = _recount(doc.get("blocks") or [])

                if dry_run:
                    preview: dict[str, Any] = {
                        "workout_id": wid,
                        "dry_run": True,
                        "changed": changed,
                        "sets_before": before.get("totalSets"),
                        "sets_after": doc["snapshot"]["totalSets"],
                        "blocks_before": before.get("totalBlocks"),
                        "blocks_after": doc["snapshot"]["totalBlocks"],
                        "date": doc.get("prescribedDate"),
                        "exercises": _exercise_outline(doc.get("blocks") or []),
                    }
                    if completion_stamp is not None:
                        preview["completion_stamp"] = completion_stamp
                    if completion_stamp in ("written", "replaced"):
                        preview["completed_at"] = doc.get("completedDateTime")
                    if set_marks is not None:
                        preview.update(set_marks)
                    return preview

                r = await h.post(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/save",
                    headers=_headers(access),
                    json=doc,
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength update timed out.")
        except httpx.RequestError:
            logger.exception("Network error updating strength workout")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code != 200:
            try:
                errs = r.json().get("errors")
                if errs:
                    return _err("API_ERROR", f"Strength API rejected the update: {errs}")
            except Exception:
                pass
            return _map_status(r.status_code, r.text)

        data = r.json().get("data") or {}
        snap = data.get("snapshot") or doc["snapshot"]
        returned = str(data.get("id")) if data.get("id") is not None else wid
        result = {
            "workout_id": returned,
            "title": doc.get("title"),
            "date": doc.get("prescribedDate"),
            "changed": changed,
            "blocks_before": before.get("totalBlocks"),
            "blocks_after": snap.get("totalBlocks"),
            "sets_before": before.get("totalSets"),
            "sets_after": snap.get("totalSets"),
            "completed_sets": snap.get("completedSets"),
        }
        if completion_stamp is not None:
            result["completion_stamp"] = completion_stamp
        if completion_stamp in ("written", "replaced"):
            result["completed_at"] = doc.get("completedDateTime")
        if set_marks is not None:
            result.update(set_marks)
        # The upsert must edit in place; a different id means a duplicate was
        # created and the caller needs to know immediately.
        if returned != wid:
            result["warning"] = (
                f"Server returned id {returned}, expected {wid} — a duplicate may "
                f"have been created. Check the calendar for that date."
            )
        return result


async def tp_get_strength_summary(workout_id: str) -> dict[str, Any]:
    """Get a strength workout's compliance summary (blocks / sets completed).

    Args:
        workout_id: The strength workout ID (from tp_create_strength_workout).

    Returns:
        Dict with compliance state/percent and block/prescription/set totals.
    """
    wid = str(workout_id).strip()
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id is required.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err:
            return err
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                r = await h.get(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/{wid}/summary",
                    headers=_headers(access),
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength summary timed out.")
        except httpx.RequestError:
            logger.exception("Network error reading strength summary")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code != 200:
            return _map_status(r.status_code, r.text)
        d = r.json().get("data", {})
        return {
            "workout_id": wid,
            "compliance_state": d.get("complianceState"),
            "compliance_percent": d.get("compliancePercent"),
            "total_blocks": d.get("totalBlocks"),
            "completed_blocks": d.get("completedBlocks"),
            "total_prescriptions": d.get("totalPrescriptions"),
            "completed_prescriptions": d.get("completedPrescriptions"),
            "total_sets": d.get("totalSets"),
            "completed_sets": d.get("completedSets"),
            "rpe": d.get("rpe"),
            "feel": d.get("feel"),
        }


def _min(seconds: Any) -> float | None:
    """Seconds → minutes (1 dp), or None."""
    if seconds is None:
        return None
    try:
        return round(float(seconds) / 60.0, 1)
    except (TypeError, ValueError):
        return None


def _fmt_set(s: dict[str, Any]) -> dict[str, Any]:
    """Flatten one set's parameterValues into prescribed/executed maps."""
    prescribed: dict[str, Any] = {}
    executed: dict[str, Any] = {}
    for pv in s.get("parameterValues") or []:
        p = pv.get("parameter")
        if not p:
            continue
        if pv.get("prescribedValue") is not None:
            prescribed[p] = pv["prescribedValue"]
        if pv.get("executedValue") is not None:
            executed[p] = pv["executedValue"]
    out: dict[str, Any] = {"prescribed": prescribed, "executed": executed, "complete": bool(s.get("isComplete"))}
    if s.get("setOrigin") == _ADDED_DURING_EXECUTION:
        out["added"] = True  # done but not planned (the mobile app, or mark_sets add)
    return out


def _fmt_prescription(p: dict[str, Any]) -> dict[str, Any]:
    """One prescription = one exercise + its sets."""
    ex = p.get("exercise") or {}
    return {
        "exercise": ex.get("title"),
        "exercise_id": str(ex.get("id")) if ex.get("id") is not None else None,
        "video_url": ex.get("videoUrl"),
        "notes": p.get("coachNotes"),
        "compliance_percent": p.get("compliancePercent"),
        "sets": [_fmt_set(s) for s in (p.get("sets") or [])],
    }


def _fmt_workout_detail(d: dict[str, Any]) -> dict[str, Any]:
    """Project a full strength workout detail payload to the fields tools expose."""
    blocks_out = []
    for b in d.get("blocks") or []:
        blocks_out.append(
            {
                "type": b.get("blockType"),
                "title": b.get("title"),
                "notes": b.get("coachNotes"),
                "compliance_percent": b.get("compliancePercent"),
                "exercises": [_fmt_prescription(p) for p in (b.get("prescriptions") or [])],
            }
        )
    snap = d.get("snapshot") or {}
    return {
        "workout_id": str(d.get("id")),
        "date": d.get("prescribedDate"),
        "start_time": d.get("prescribedStartTime"),
        "title": d.get("title"),
        "workout_type": d.get("workoutType"),
        "instructions": d.get("instructions"),
        "prescribed_duration_min": _min(d.get("prescribedDurationInSeconds")),
        "executed_duration_min": _min(d.get("executedDurationInSeconds")),
        "compliance_state": d.get("complianceState"),
        "compliance_percent": d.get("compliancePercent"),
        "rpe": d.get("rpe"),
        "feel": d.get("feel"),
        "total_sets": snap.get("totalSets"),
        "completed_sets": snap.get("completedSets"),
        "blocks": blocks_out,
        # Workout-level completion, as TrainingPeaks stores it. A workout can
        # be Compliant (every set flagged done) and still have none of these:
        # they are what the apps write when a workout is ticked as done.
        "completion": {
            "source": d.get("completionSource"),
            "structure_source": d.get("structureCompletionSource"),
            "compliance_source": d.get("complianceSource"),
            "started_at": d.get("startDateTime"),
            "completed_at": d.get("completedDateTime"),
        },
    }


# ── Diagnostics: the shape of the raw document, with values masked ──────────

# String fields whose values are states or names, not personal or training data.
_SHAPE_VISIBLE_KEYS = frozenset(
    {
        "blockType",
        "complianceSource",
        "complianceState",
        "completedTssSource",
        "completionSource",
        "inputFormat",
        "parameter",
        "setOrigin",
        "structureCompletionSource",
        "workoutType",
    }
)
_SHAPE_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
_SHAPE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHAPE_TIME_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")
_SHAPE_OFFSET_RE = re.compile(r"[+-]\d{2}:?\d{2}$")


def _shape_of_string(value: str) -> str:
    """Name the kind of a string without revealing it."""
    if _SHAPE_DATETIME_RE.match(value):
        if value.endswith("Z"):
            zone = "Z"
        elif _SHAPE_OFFSET_RE.search(value):
            zone = "offset"
        else:
            zone = "no zone"
        return f"datetime ({zone})"
    if _SHAPE_DATE_RE.match(value):
        return "date"
    if _SHAPE_TIME_RE.match(value):
        return "time"
    return "text"


def _raw_shape(value: Any, key: str | None = None) -> Any:
    """Collapse a raw strength document to its shape, for diagnostics.

    Field names, nulls and true/false flags are kept, and a short list of state
    fields (`complianceState`, `completionSource`, ...) keep their values. Every
    other value is replaced by its kind: "number", "text", "date", "time" or
    "datetime (...)". Nothing that says what was trained or when - titles,
    notes, reps, weights, durations, timestamps - survives. The `exercise`
    object is reduced to its field names.
    """
    if isinstance(value, dict):
        if key == "exercise":
            return {"fields": sorted(value)}
        return {k: _raw_shape(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_raw_shape(v, key) for v in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value if key in _SHAPE_VISIBLE_KEYS else _shape_of_string(value)
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


async def tp_get_strength_workouts(start_date: str, end_date: str) -> dict[str, Any]:
    """List structured strength (gym) workouts on the athlete's calendar in a date range.

    Strength workouts from TrainingPeaks' strength builder live on a separate API
    from endurance workouts and do NOT appear in `tp_get_workouts`. Use this to
    discover them (and their IDs), then `tp_get_strength_workout` for full detail.

    Args:
        start_date: Range start, YYYY-MM-DD.
        end_date: Range end, YYYY-MM-DD (inclusive).

    Returns:
        Dict with `count`, `date_range`, and `workouts` — each with workout_id,
        date, title, workout_type, planned duration, compliance, set totals, and
        an ordered `exercises` preview (from the workout's sequence summary).
    """
    start = str(start_date).strip()
    end = str(end_date).strip()
    if not start or not end:
        return _err("VALIDATION_ERROR", "start_date and end_date are required (YYYY-MM-DD).")

    async with TPClient() as client:
        athlete_id, access, err = await _access(client)
        if err:
            return err
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                r = await h.get(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/calendar/{athlete_id}/{start}/{end}",
                    headers=_headers(access),
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength list timed out.")
        except httpx.RequestError:
            logger.exception("Network error listing strength workouts")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code != 200:
            return _map_status(r.status_code, r.text)

        # This endpoint returns a bare JSON array of workout summaries.
        items = r.json()
        if not isinstance(items, list):
            items = items.get("data") or []
        workouts = [
            {
                "workout_id": str(w.get("id")),
                "date": w.get("prescribedDate"),
                "start_time": w.get("prescribedStartTime"),
                "title": w.get("title"),
                "workout_type": w.get("workoutType"),
                "prescribed_duration_min": _min(w.get("prescribedDurationInSeconds")),
                "compliance_state": w.get("complianceState"),
                "compliance_percent": w.get("compliancePercent"),
                "total_sets": w.get("totalSets"),
                "completed_sets": w.get("completedSets"),
                "exercises": [
                    s.get("title") for s in (w.get("sequenceSummary") or []) if s.get("title")
                ],
            }
            for w in items
        ]
        workouts.sort(key=lambda w: (w["date"] or "", w["start_time"] or ""))
        return {
            "count": len(workouts),
            "date_range": {"start": start, "end": end},
            "workouts": workouts,
        }


def _response_field(r: httpx.Response | None, key: str) -> Any:
    if r is None or r.status_code != 200:
        return None
    try:
        payload = r.json()
    except ValueError:
        return None
    return payload.get(key) if isinstance(payload, dict) else None


async def tp_get_strength_workout(workout_id: str, raw_shape: bool = False) -> dict[str, Any]:
    """Get a strength workout's full detail: blocks, exercises, sets, weights.

    Args:
        workout_id: The strength workout ID (from tp_get_strength_workouts).
        raw_shape: Diagnostics. When true, also return `raw_shape`: the field
            names of the raw TrainingPeaks document with every value masked to
            its kind, keeping only nulls, true/false flags and state fields.
            It shows what TrainingPeaks stores (for example which completion
            fields are set) without any training values.

    Returns:
        Dict with the workout metadata (date, title, duration, compliance, RPE,
        feel) and `blocks` → `exercises` → `sets`, each set giving prescribed vs
        executed parameter values (Reps, WeightKg, …) and a completion flag.
        `completion` holds the workout-level completion fields as TrainingPeaks
        stores them (source, structure_source, compliance_source, started_at,
        completed_at); all null means the workout itself is not stamped as
        completed, even when every set is flagged done.
    """
    wid = str(workout_id).strip()
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id is required.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err:
            return err
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                url = f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/{wid}"

                async def _extra(part: str) -> httpx.Response | None:
                    # comments and the note are extras: losing one must not fail the read
                    try:
                        return await h.get(url + part, headers=_headers(access))
                    except httpx.HTTPError:
                        return None

                r, comments, note = await asyncio.gather(
                    h.get(url, headers=_headers(access)),
                    _extra("/comments"),
                    _extra("/privateWorkoutNote"),
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength detail timed out.")
        except httpx.RequestError:
            logger.exception("Network error reading strength workout")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code != 200:
            return _map_status(r.status_code, r.text)
        d = r.json().get("data") or {}
        if not d:
            return _err("NOT_FOUND", "Strength workout not found.")
        result = {
            **_fmt_workout_detail(d),
            "comments": _response_field(comments, "comments") or [],
            "private_note": _response_field(note, "note"),
        }
        if raw_shape:
            result["raw_shape"] = _raw_shape(d)
        return result


async def tp_delete_strength_workout(workout_id: str) -> dict[str, Any]:
    """Delete a strength workout.

    Args:
        workout_id: The strength workout ID to delete.

    Returns:
        Dict confirming deletion.
    """
    wid = str(workout_id).strip()
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id is required.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err:
            return err
        try:
            async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
                r = await h.delete(
                    f"{STRENGTH_API_BASE}/rx/activity/v1/workouts/{wid}",
                    headers=_headers(access),
                )
        except httpx.TimeoutException:
            return _err("NETWORK_ERROR", "Strength delete timed out.")
        except httpx.RequestError:
            logger.exception("Network error deleting strength workout")
            return _err("NETWORK_ERROR", "A network error occurred.")

        if r.status_code not in (200, 204):
            return _map_status(r.status_code, r.text)
        return {"deleted": True, "workout_id": wid}


_MAX_EXERCISE_PARAMETERS = 3
_MAX_EXERCISE_TITLE = 128
_MUSCLE_GROUPS = {
    "Abs", "Biceps", "Calves", "Chest", "Forearms", "Glute", "Hamstrings",
    "LowerBack", "Quads", "Shoulders", "Triceps", "UpperBack",
}


def _fmt_exercise(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(d.get("id")),
        "title": d.get("title"),
        "instructions": d.get("instructions"),
        "video_url": d.get("videoUrl"),
        "parameters": [p.get("parameter") for p in d.get("parameters") or []],
        "primary_muscle_groups": d.get("primaryMuscleGroups") or [],
        "secondary_muscle_groups": d.get("secondaryMuscleGroups") or [],
        "custom": bool(d.get("canEdit")),
    }


async def tp_get_custom_exercises() -> dict[str, Any]:
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        data, err = await _exercise_call(access, "GET", "libraryContent")
    if err:
        return err
    own = [
        {
            "id": str(e.get("exerciseId")),
            "title": e.get("title"),
            "muscle_groups": (e.get("searchAttributes") or {}).get("primaryMuscleGroups") or [],
        }
        for e in (data or {}).get("exercises") or []
        if e.get("canEdit")
    ]
    return {"count": len(own), "exercises": own}


async def tp_get_exercise(exercise_id: str) -> dict[str, Any]:
    eid = _numeric_id(exercise_id)
    if not eid:
        return _err("VALIDATION_ERROR", "exercise_id must be a numeric id.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        data, err = await _exercise_call(access, "GET", f"exercises/{eid}")
    if err:
        return err
    return _fmt_exercise(data or {})


async def tp_save_custom_exercise(
    title: str | None = None,
    exercise_id: str | None = None,
    instructions: str | None = None,
    video_url: str | None = None,
    parameters: list[str] | None = None,
    primary_muscle_groups: list[str] | None = None,
) -> dict[str, Any]:
    eid = str(exercise_id or "").strip()
    if eid and not _numeric_id(eid):
        return _err("VALIDATION_ERROR", "exercise_id must be a numeric id.")
    if title is not None:
        title = str(title).strip()
    if title == "" or (not eid and title is None):
        return _err("VALIDATION_ERROR", "title is required.")
    if title and len(title) > _MAX_EXERCISE_TITLE:
        return _err("VALIDATION_ERROR", f"title allows at most {_MAX_EXERCISE_TITLE} characters.")
    if parameters is not None and (
        not isinstance(parameters, list) or len(parameters) > _MAX_EXERCISE_PARAMETERS
    ):
        return _err(
            "VALIDATION_ERROR",
            f"parameters must be a list of at most {_MAX_EXERCISE_PARAMETERS} parameter names.",
        )
    if primary_muscle_groups is not None:
        if not isinstance(primary_muscle_groups, list):
            return _err("VALIDATION_ERROR", "primary_muscle_groups must be a list.")
        primary_muscle_groups = [str(g).replace(" ", "") for g in primary_muscle_groups]
        bad = [g for g in primary_muscle_groups if g not in _MUSCLE_GROUPS]
        if bad:
            return _err(
                "VALIDATION_ERROR",
                f"Unknown muscle group(s) {bad}. Allowed: {sorted(_MUSCLE_GROUPS)}.",
            )

    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        if eid:
            doc, err = await _exercise_call(access, "GET", f"exercises/{eid}")
        else:
            doc, err = await _exercise_call(access, "POST", "exercises")
        if err:
            return err
        if not doc or not doc.get("canEdit"):
            return _err(
                "VALIDATION_ERROR",
                f"Exercise {eid!r} is a built-in exercise and cannot be edited.",
            )
        if parameters is not None:
            available, err = await _exercise_call(access, "GET", "parameters/exercise")
            if err:
                return err
            by_name = {p["parameter"]: p for p in [*(available or []), *(doc.get("parameters") or [])]}
            bad = [p for p in parameters if p not in by_name]
            if bad:
                return _err(
                    "VALIDATION_ERROR",
                    f"Unknown parameter(s) {bad}. Allowed: {sorted(by_name)}.",
                )
            doc["parameters"] = [by_name[p] for p in parameters]
        if title is not None:
            doc["title"] = title
        if instructions is not None:
            doc["instructions"] = instructions
        if video_url is not None:
            doc["videoUrl"] = video_url
        if primary_muscle_groups is not None:
            doc["primaryMuscleGroups"] = primary_muscle_groups
        saved, err = await _exercise_call(access, "PUT", "exercises", doc)
    if err:
        return err
    return {**_fmt_exercise(saved or {}), "created": not eid}


async def tp_delete_custom_exercise(exercise_id: str) -> dict[str, Any]:
    eid = _numeric_id(exercise_id)
    if not eid:
        return _err("VALIDATION_ERROR", "exercise_id must be a numeric id.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        _, err = await _exercise_call(access, "DELETE", f"exercises/{eid}")
    if err:
        return err
    return {"deleted": True, "exercise_id": eid}


async def tp_get_exercise_history(exercise_id: str, limit: int = 10) -> dict[str, Any]:
    eid = _numeric_id(exercise_id)
    if not eid:
        return _err("VALIDATION_ERROR", "exercise_id must be a numeric id.")
    try:
        limit = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        return _err("VALIDATION_ERROR", "limit must be a whole number.")
    async with TPClient() as client:
        athlete_id, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        data, err = await _exercise_call(
            access, "GET", f"analytics/{athlete_id}/exercise/{eid}?limit={limit}"
        )
    if err:
        return err
    sessions = [
        {
            "workout_id": str(w.get("workoutId")),
            "title": w.get("title"),
            "date": w.get("prescribedDateTime"),
            "completed": w.get("completedDateTime"),
            "prescriptions": [_fmt_prescription(p) for p in w.get("prescriptions") or []],
        }
        for w in data or []
    ]
    return {"exercise_id": eid, "count": len(sessions), "sessions": sessions}


# ── A device recording on the wrong entry: un-pair and pair ─────────────────
#
# Seen in the TrainingPeaks web app on 2026-12-25 and then run from these
# tools against the live service the same day:
#   • un-pair → POST /rx/activity/v1/workouts/{id}/unpair     (no body)
#   • pair    → POST /rx/activity/v1/workouts/pair
#               {noFileWorkoutId, fileWorkoutId}
# The fitness service's split/combine commands (tp_unpair_workout,
# tp_pair_workout) do not know strength ids, hence separate tools.
# A strength workout that carries a device recording has a `files` item,
# `completionSource` "DeviceFile" and `eligibleForUnpair` true; one without
# has `eligibleForUnpair` false.
# WHAT EACH REQUEST DOES (run from these tools on real entries, 2026-12-25):
#   • UN-PAIR answers {originalWorkout, originalWorkoutSummary,
#     deviceCompletedWorkout, deviceCompletedWorkoutSummary}, not wrapped in
#     `data`. The original goes back to an untouched plan: every set
#     `isComplete` false with no executed value, RPE and feel null, both
#     sources and both times null, `files` empty, and its PLANNED START TIME
#     null. The recording becomes a stand-alone entry with a NEW id:
#     `complianceState` "Unplanned", no blocks, the `files` item,
#     `completionSource` "DeviceFile", the recording's times, TSS, RPE and
#     feel, and `eligibleForUnpair` false;
#   • PAIR answers the merged workout document (as a detail read, not
#     wrapped). The planned entry takes the recording and is COMPLETED AS
#     PLANNED by TrainingPeaks itself: every set `isComplete` true with
#     executed = prescribed, `completionSource` "DeviceFile",
#     `structureCompletionSource` "CompletedAsPlanned", the recording's
#     times, RPE and feel, `eligibleForUnpair` true. The stand-alone entry
#     is gone. The planned start time stays null.
# So after a move: put the planned start time back (start_time), and record
# with mark_sets anything that was done differently from the plan.


async def _strength_command(
    access: str, path: str, body: dict[str, Any] | None, what: str
) -> tuple[Any, dict[str, Any] | None]:
    """POST a command to the strength service. Returns (answer or None, error or None)."""
    headers = _headers(access)
    if body is None:
        headers.pop("Content-Type", None)  # the app sends no body here
    try:
        async with httpx.AsyncClient(timeout=STRENGTH_TIMEOUT) as h:
            r = await h.post(f"{STRENGTH_API_BASE}/rx/activity/v1/{path}", headers=headers, json=body)
    except httpx.TimeoutException:
        return None, _err(
            "NETWORK_ERROR",
            f"Strength {what} timed out. It may still have gone through: read the day again before retrying.",
        )
    except httpx.RequestError:
        logger.exception("Network error on a strength %s", what)
        return None, _err("NETWORK_ERROR", "A network error occurred.")
    if r.status_code not in (200, 201, 204):
        try:
            errs = r.json().get("errors")
        except Exception:
            errs = None
        if errs:
            return None, _err("API_ERROR", f"Strength API rejected the {what}: {errs}")
        return None, _map_status(r.status_code, r.text)
    try:
        return r.json(), None
    except ValueError:
        return None, None


def _has_recording(doc: dict[str, Any]) -> bool:
    return bool(doc.get("files"))


def _unwrapped(answer: Any) -> dict[str, Any]:
    """The body of a command's answer, with or without a `data` wrapper."""
    if not isinstance(answer, dict):
        return {}
    inner = answer.get("data")
    return inner if isinstance(inner, dict) else answer


def _workout_id_of(doc: Any) -> str | None:
    if isinstance(doc, dict) and doc.get("id") is not None:
        return str(doc["id"])
    return None


async def tp_unpair_strength_workout(workout_id: str) -> dict[str, Any]:
    """Un-pair the device recording from a strength workout.

    For a recording that TrainingPeaks attached to the wrong strength entry of
    a day: un-pair it here, then attach it to the right entry with
    tp_pair_strength_workout. The strength counterpart of tp_unpair_workout.

    The workout is read first and the call is refused when TrainingPeaks itself
    says it cannot be un-paired (`eligibleForUnpair` false: it carries no
    recording).

    The entry the recording leaves goes back to an untouched plan: its set
    ticks and executed values, its RPE and feel and its planned start time
    are removed. Read it first if they will need putting back. The recording
    becomes a stand-alone entry on the same day, with a new id, until it is
    paired.

    Args:
        workout_id: The strength workout that carries the recording.

    Returns:
        Dict with `unpaired: True`, `planned_workout_id` (the entry left
        behind, now an untouched plan) and `recorded_workout_id` (the new
        stand-alone entry that carries the recording: pass it to
        tp_pair_strength_workout).
    """
    wid = _numeric_id(workout_id)
    if not wid:
        return _err("VALIDATION_ERROR", "workout_id must be a numeric id.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        doc, err = await _exercise_call(access, "GET", f"workouts/{wid}", noun="strength workout")
        if err:
            return err
        if not doc:
            return _err("NOT_FOUND", "Strength workout not found.")
        if doc.get("eligibleForUnpair") is False:
            return _err(
                "VALIDATION_ERROR",
                f"Strength workout {wid} cannot be un-paired: TrainingPeaks marks it as not eligible "
                "(it carries no device recording).",
            )
        answer, err = await _strength_command(access, f"workouts/{wid}/unpair", None, "un-pair")
    if err:
        return err
    result: dict[str, Any] = {"unpaired": True, "workout_id": wid}
    body = _unwrapped(answer)
    original = _workout_id_of(body.get("originalWorkout"))
    recorded = _workout_id_of(body.get("deviceCompletedWorkout"))
    if original is not None:
        result["planned_workout_id"] = original
    if recorded is not None:
        result["recorded_workout_id"] = recorded
    else:
        result["note"] = (
            "TrainingPeaks did not say which entry now carries the recording; list the day "
            "with tp_get_strength_workouts to find it."
        )
    return result


async def tp_pair_strength_workout(recorded_workout_id: str, planned_workout_id: str) -> dict[str, Any]:
    """Pair a device recording with a strength workout that has none.

    The strength counterpart of tp_pair_workout. Both workouts are read first;
    the call is refused when the recorded one carries no recording or the
    planned one already has one. TrainingPeaks completes the planned entry as
    planned when it pairs: every set is ticked with executed = prescribed,
    and it takes the recording's times, RPE and feel. The stand-alone
    recorded entry is gone afterwards. Anything done differently from the
    plan needs mark_sets afterwards, and a planned start time lost at the
    un-pair needs start_time.

    Args:
        recorded_workout_id: The strength workout that carries the recording
            (after tp_unpair_strength_workout, the entry holding it).
        planned_workout_id: The strength workout that should receive it.

    Returns:
        Dict with `paired: True`, `workout_id` (the workout that now holds
        both, as TrainingPeaks answered it), its `compliance_state` and
        `completion_source`, and `removed_workout_id` (the stand-alone
        recorded entry, which no longer exists).
    """
    recorded = _numeric_id(recorded_workout_id)
    planned = _numeric_id(planned_workout_id)
    if not recorded:
        return _err("VALIDATION_ERROR", "recorded_workout_id must be a numeric id.")
    if not planned:
        return _err("VALIDATION_ERROR", "planned_workout_id must be a numeric id.")
    if recorded == planned:
        return _err("VALIDATION_ERROR", "recorded_workout_id and planned_workout_id are the same workout.")
    async with TPClient() as client:
        _, access, err = await _access(client)
        if err or not access:
            return err or _err("AUTH_INVALID", "No access token available. Re-authenticate.")
        for wid, role in ((recorded, "recorded"), (planned, "planned")):
            doc, err = await _exercise_call(access, "GET", f"workouts/{wid}", noun="strength workout")
            if err:
                return err
            if not doc:
                return _err("NOT_FOUND", f"Strength workout {wid} not found.")
            if role == "recorded" and not _has_recording(doc):
                return _err(
                    "VALIDATION_ERROR",
                    f"Strength workout {wid} carries no device recording, so there is nothing to pair.",
                )
            if role == "planned" and _has_recording(doc):
                return _err(
                    "VALIDATION_ERROR",
                    f"Strength workout {wid} already carries a device recording; un-pair that first.",
                )
        answer, err = await _strength_command(
            access, "workouts/pair",
            {"noFileWorkoutId": int(planned), "fileWorkoutId": int(recorded)}, "pair",
        )
    if err:
        return err
    merged = _unwrapped(answer)
    survivor = _workout_id_of(merged) or planned
    return {
        "paired": True,
        "workout_id": survivor,
        "removed_workout_id": recorded if survivor != recorded else planned,
        "compliance_state": merged.get("complianceState"),
        "completion_source": merged.get("completionSource"),
    }

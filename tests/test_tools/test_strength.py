"""Tests for structured strength workout tools."""

import asyncio
import re
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from tp_mcp.client.http import APIResponse
from tp_mcp.tools.strength import (
    _apply_exercise_edits,
    _apply_set_marks,
    _blocks_as_input,
    _build_payload,
    _normalise_start_time,
    _fmt_set,
    _fmt_workout_detail,
    _input_format,
    _min,
    _parse_completed_at,
    _plan_set_marks,
    _raw_shape,
    _recount,
    _stamp_completion,
    _validate_blocks,
    tp_copy_strength_workout,
    tp_create_strength_workout,
    tp_delete_custom_exercise,
    tp_delete_strength_workout,
    tp_get_custom_exercises,
    tp_get_exercise,
    tp_get_exercise_history,
    tp_get_strength_summary,
    tp_get_strength_workout,
    tp_get_strength_workouts,
    tp_pair_strength_workout,
    tp_save_custom_exercise,
    tp_search_exercises,
    tp_unpair_strength_workout,
    tp_update_strength_workout,
)

TEST_ATHLETE_ID = 123456
TEST_ACCESS_TOKEN = "test_access_token"


def _mock_tp_client(athlete_id=TEST_ATHLETE_ID):
    mock_client = AsyncMock()
    mock_client.ensure_athlete_id = AsyncMock(return_value=athlete_id)
    mock_client._ensure_access_token = AsyncMock(return_value=APIResponse(success=True))
    cache = MagicMock()
    cache.access_token = TEST_ACCESS_TOKEN
    mock_client._token_cache = cache
    return mock_client


def _mock_http(status_code, json_data):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = str(json_data)
    http = AsyncMock()
    http.post.return_value = resp
    http.get.return_value = resp
    http.delete.return_value = resp
    return http


# ── Offline exercise search ──────────────────────────────────────────────────


def _resp(status_code, json_data):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = str(json_data)
    return resp


_LIBRARY = {"data": {"exercises": [
    {"exerciseId": "1", "title": "Air Squat", "canEdit": False, "ownerId": None,
     "searchAttributes": {"primaryMuscleGroups": ["Hamstrings"], "secondaryMuscleGroups": ["Quads"]}},
    {"exerciseId": "655591", "title": "Seated Calf Raise", "canEdit": True, "ownerId": TEST_ATHLETE_ID,
     "searchAttributes": {"primaryMuscleGroups": ["Calves"], "secondaryMuscleGroups": []}},
], "blocks": [], "muscleGroups": []}, "errors": {}}

_CUSTOM = {
    "id": "655591", "ownerId": TEST_ATHLETE_ID, "title": "Seated Calf Raise", "videoUrl": "",
    "instructions": "Sit.", "canEdit": True,
    "parameters": [{"parameter": "Reps", "title": "Reps", "category": "Reps", "range": None, "id": "1159979",
                    "unit": {"title": "Reps", "abbreviation": "", "unit": "Reps"}}],
    "primaryMuscleGroups": ["Calves"], "secondaryMuscleGroups": [],
}

_PARAMETERS = [
    {"parameter": "Reps", "title": "Reps", "category": "Reps", "range": None,
     "unit": {"title": "Reps", "abbreviation": "", "unit": "Reps"}},
    {"parameter": "WeightKg", "title": "Weight kg", "category": "Weight", "range": None,
     "unit": {"title": "Kilograms", "abbreviation": "kg", "unit": "Kilograms"}},
]


async def _with_api(http, tool, *args, **kwargs):
    with patch("tp_mcp.tools.strength.TPClient") as mtp:
        mtp.return_value.__aenter__.return_value = _mock_tp_client()
        with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
            mh.return_value.__aenter__.return_value = http
            return await tool(*args, **kwargs)


def _request_http(*responses):
    http = AsyncMock()
    http.request.side_effect = list(responses)
    return http


class TestSearchExercises:
    @pytest.fixture(autouse=True)
    def _offline(self):
        with patch("tp_mcp.tools.strength.TPClient", side_effect=RuntimeError("offline")):
            yield

    @pytest.mark.asyncio
    async def test_custom_exercises_from_live_library(self):
        http = _request_http(_resp(200, _LIBRARY), _resp(200, {"data": _CUSTOM}))
        r = await _with_api(http, tp_search_exercises, "calf raise", limit=2)
        first, second = r["exercises"]
        assert first["id"] == "655591" and first["custom"] is True
        assert first["parameters"] == ["Reps"]
        assert first["muscle_groups"] == ["Calves"]
        assert "custom" not in second

    @pytest.mark.asyncio
    async def test_include_custom_false_stays_offline(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_search_exercises("air squat", include_custom=False)
        assert r["exercises"][0]["id"] == "1"
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_new_built_in_exercise_is_found_but_not_marked_custom(self):
        library = {"data": {"exercises": [
            {"exerciseId": "999001", "title": "Zercher Carry", "canEdit": False, "searchAttributes": {}}]}}
        http = _request_http(_resp(200, library), _resp(200, {"data": dict(_CUSTOM, id="999001", canEdit=False)}))
        r = await _with_api(http, tp_search_exercises, "zercher carry")
        hit = r["exercises"][0]
        assert hit["id"] == "999001" and "custom" not in hit and hit["parameters"] == ["Reps"]

    @pytest.mark.asyncio
    async def test_slow_live_library_falls_back_to_baked(self):
        async def _never(*args, **kwargs):
            await asyncio.sleep(60)

        http = AsyncMock()
        http.request.side_effect = _never
        with patch("tp_mcp.tools.strength._SEARCH_LIVE_TIMEOUT", 0.05):
            r = await _with_api(http, tp_search_exercises, "air squat")
        assert r["exercises"][0]["id"] == "1"

    @pytest.mark.asyncio
    async def test_live_failure_falls_back_to_baked(self):
        r = await _with_api(_request_http(_resp(500, {})), tp_search_exercises, "air squat")
        assert r["exercises"][0]["id"] == "1"

    @pytest.mark.asyncio
    async def test_name_match_exact_first(self):
        r = await tp_search_exercises("air squat")
        assert r["count"] >= 1
        assert r["exercises"][0]["title"] == "Air Squat"
        assert r["exercises"][0]["id"] == "1"
        assert r["exercises"][0]["video_url"]

    @pytest.mark.asyncio
    async def test_substring(self):
        r = await tp_search_exercises("squat", limit=5)
        assert r["count"] == 5
        assert all("squat" in e["title"].lower() for e in r["exercises"])

    @pytest.mark.asyncio
    async def test_muscle_group_filter(self):
        r = await tp_search_exercises("", muscle_group="glute", limit=3)
        assert r["count"] >= 1

    @pytest.mark.asyncio
    async def test_empty_query_errors(self):
        r = await tp_search_exercises("")
        assert r.get("error_code") == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_limit_capped(self):
        r = await tp_search_exercises("a", limit=1000)
        assert r["count"] <= 100

    @pytest.mark.asyncio
    async def test_exact_match_past_limit_still_surfaces(self):
        """Regression: ranking must happen BEFORE truncation. With the exact
        match last in catalogue order and limit=1, it must still win — not be
        cut by an earlier substring match."""
        def _ex(eid, title):
            return {"id": eid, "title": title, "videoUrl": None,
                    "primaryMuscleGroups": [], "secondaryMuscleGroups": [],
                    "parameters": []}
        catalogue = {
            "1": _ex("1", "Back Squat"),
            "2": _ex("2", "Front Squat"),
            "3": _ex("3", "Squat"),  # exact, but last
        }
        with patch("tp_mcp.tools.strength._catalogue", return_value=catalogue):
            r = await tp_search_exercises("squat", limit=1)
        assert r["count"] == 1
        assert r["exercises"][0]["title"] == "Squat"


# ── Validation (returns before any network call) ─────────────────────────────


class TestValidation:
    def test_empty_blocks(self):
        assert _validate_blocks([]) is not None

    def test_bad_block_type(self):
        err = _validate_blocks([{"type": "Nope", "exercises": [{"id": "1", "sets": [{"Reps": "8"}]}]}])
        assert err and "type" in err

    def test_unknown_exercise(self):
        err = _validate_blocks([{"type": "SingleExercise", "exercises": [{"id": "999999", "sets": [{"Reps": "8"}]}]}])
        assert err and "not in the exercise library" in err

    def test_live_library_id_accepted(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "655591", "sets": [{"Reps": "8"}]}]}]
        assert _validate_blocks(blocks, {"655591": {"id": "655591", "title": "Seated Calf Raise"}}) is None

    def test_unknown_parameter(self):
        err = _validate_blocks([{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Repz": "8"}]}]}])
        assert err and "unknown parameter" in err

    def test_no_sets(self):
        err = _validate_blocks([{"type": "SingleExercise", "exercises": [{"id": "1", "sets": []}]}])
        assert err and "no sets" in err

    def test_superset_unequal_sets(self):
        err = _validate_blocks([{
            "type": "Superset",
            "exercises": [
                {"id": "1", "sets": [{"Reps": "8"}, {"Reps": "8"}]},
                {"id": "6", "sets": [{"Reps": "8"}]},
            ],
        }])
        assert err and "same number of sets" in err

    def test_superset_equal_sets_ok(self):
        err = _validate_blocks([{
            "type": "Superset",
            "exercises": [
                {"id": "1", "sets": [{"Reps": "8"}, {"Reps": "8"}]},
                {"id": "6", "sets": [{"Reps": "12"}, {"Reps": "12"}]},
            ],
        }])
        assert err is None


# ── Payload construction ─────────────────────────────────────────────────────


class TestBuildPayload:
    def test_input_format(self):
        assert _input_format("Reps") == "Integer"
        assert _input_format("RepsPerSide") == "Integer"
        assert _input_format("WeightKg") == "Decimal"
        assert _input_format("Duration") == "Decimal"

    def test_structure_and_counts(self):
        blocks = [
            {"type": "WarmUp", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]},
            {"type": "Superset", "exercises": [
                {"id": "50", "sets": [{"Reps": "8", "WeightKg": "24"}, {"Reps": "6", "WeightKg": "28"}]},
                {"id": "6", "sets": [{"Reps": "12"}, {"Reps": "12"}]},
            ]},
        ]
        p = _build_payload(999, "2027-01-06", "Day", blocks, "instr")
        assert p["workoutType"] == "StructuredStrength"
        assert p["calendarId"] == 999
        assert p["prescribedDate"] == "2027-01-06"
        assert p["snapshot"] == {"totalBlocks": 2, "completedBlocks": 0, "totalSets": 5, "completedSets": 0}
        assert [b["blockType"] for b in p["blocks"]] == ["WarmUp", "Superset"]
        # exercise.parameters is sent empty (server enriches from its library)
        assert p["blocks"][0]["prescriptions"][0]["exercise"]["parameters"] == []

    def test_prescription_columns_and_format(self):
        blocks = [{"type": "SingleExercise", "exercises": [
            {"id": "50", "sets": [{"Reps": "8", "WeightKg": "24"}]}]}]
        presc = _build_payload(1, "2027-01-06", "x", blocks, None)["blocks"][0]["prescriptions"][0]
        cols = {c["parameter"]: c["inputFormat"] for c in presc["parameters"]}
        assert cols == {"Reps": "Integer", "WeightKg": "Decimal"}
        pv = presc["sets"][0]["parameterValues"]
        assert {v["parameter"]: v["prescribedValue"] for v in pv} == {"Reps": "8", "WeightKg": "24"}
        assert all(v["executedValue"] is None for v in pv)


# ── API-calling tools (mocked) ───────────────────────────────────────────────


class TestCreate:
    @pytest.mark.asyncio
    async def test_success(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        http = _mock_http(200, {"data": {"id": "555", "snapshot": {"totalBlocks": 1, "totalSets": 1}}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_create_strength_workout(date="2027-01-06", title="Day", blocks=blocks)
        assert r["workout_id"] == "555"
        assert r["total_sets"] == 1

    @pytest.mark.asyncio
    async def test_unknown_exercise_rejected_after_live_lookup(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "0", "sets": [{"Reps": "8"}]}]}]
        http = _request_http(_resp(200, _LIBRARY))
        r = await _with_api(http, tp_create_strength_workout, date="2027-01-06", title="x", blocks=blocks)
        assert r["error_code"] == "VALIDATION_ERROR"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_custom_exercise_id(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "655591", "sets": [{"Reps": "10"}]}]}]
        http = _request_http(_resp(200, _LIBRARY))
        http.post.return_value = _resp(200, {"data": {"id": "555"}})
        r = await _with_api(http, tp_create_strength_workout, date="2027-01-06", title="Day", blocks=blocks)
        assert r["workout_id"] == "555"
        sent = http.post.call_args.kwargs["json"]["blocks"][0]["prescriptions"][0]["exercise"]
        assert sent == {"id": "655591", "title": "Seated Calf Raise", "parameters": []}

    @pytest.mark.asyncio
    async def test_built_in_ids_skip_live_lookup(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        http = _mock_http(200, {"data": {"id": "555"}})
        await _with_api(http, tp_create_strength_workout, date="2027-01-06", title="Day", blocks=blocks)
        http.request.assert_not_called()

    @pytest.mark.asyncio
    async def test_api_error_surfaces_server_validation(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        http = _mock_http(400, {"errors": {"blocks[0]": ["bad"]}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_create_strength_workout(date="2027-01-06", title="Day", blocks=blocks)
        assert r["error_code"] == "API_ERROR"
        assert "bad" in r["message"]

    @pytest.mark.asyncio
    async def test_auth_failure(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client(athlete_id=None)
            r = await tp_create_strength_workout(date="2027-01-06", title="Day", blocks=blocks)
        assert r["error_code"] == "AUTH_INVALID"


class TestSummaryAndDelete:
    @pytest.mark.asyncio
    async def test_summary(self):
        http = _mock_http(200, {"data": {"complianceState": "NoCompletion", "totalSets": 6, "completedSets": 2}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_summary(workout_id="555")
        assert r["compliance_state"] == "NoCompletion"
        assert r["total_sets"] == 6 and r["completed_sets"] == 2

    @pytest.mark.asyncio
    async def test_delete(self):
        http = _mock_http(200, {"data": 555, "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_delete_strength_workout(workout_id="555")
        assert r["deleted"] is True

    @pytest.mark.asyncio
    async def test_summary_not_found(self):
        http = _mock_http(404, {"message": "nope"})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_summary(workout_id="555")
        assert r["error_code"] == "NOT_FOUND"


# ── Detail projection helpers (pure) ─────────────────────────────────────────


class TestDetailHelpers:
    def test_min_conversion(self):
        assert _min(2400) == 40.0
        assert _min(2612) == 43.5
        assert _min(None) is None
        assert _min("bad") is None

    def test_fmt_set_splits_prescribed_executed(self):
        s = {
            "isComplete": True,
            "parameterValues": [
                {"parameter": "Reps", "prescribedValue": "10", "executedValue": "8"},
                {"parameter": "WeightKg", "prescribedValue": "24", "executedValue": None},
            ],
        }
        out = _fmt_set(s)
        assert out["prescribed"] == {"Reps": "10", "WeightKg": "24"}
        assert out["executed"] == {"Reps": "8"}  # None executed value dropped
        assert out["complete"] is True

    def test_fmt_workout_detail_shape(self):
        data = {
            "id": "22398584",
            "prescribedDate": "2026-07-20",
            "title": "Supersets",
            "workoutType": "StructuredStrength",
            "instructions": None,
            "prescribedDurationInSeconds": 2400,
            "executedDurationInSeconds": 2612,
            "complianceState": "Compliant",
            "compliancePercent": 100.0,
            "rpe": 4,
            "feel": 5,
            "snapshot": {"totalSets": 30, "completedSets": 30},
            "blocks": [
                {
                    "blockType": "Superset",
                    "title": "Superset 1",
                    "coachNotes": None,
                    "compliancePercent": 100.0,
                    "prescriptions": [
                        {
                            "exercise": {"title": "Goblet Squat", "videoUrl": "http://v"},
                            "coachNotes": "go deep",
                            "compliancePercent": 100.0,
                            "sets": [
                                {"isComplete": True, "parameterValues": [
                                    {"parameter": "Reps", "prescribedValue": "10", "executedValue": "10"},
                                    {"parameter": "WeightLb", "prescribedValue": "45", "executedValue": "45"},
                                ]},
                            ],
                        }
                    ],
                }
            ],
        }
        out = _fmt_workout_detail(data)
        assert out["workout_id"] == "22398584"
        assert out["prescribed_duration_min"] == 40.0
        assert out["executed_duration_min"] == 43.5
        assert out["rpe"] == 4 and out["feel"] == 5
        assert out["total_sets"] == 30 and out["completed_sets"] == 30
        block = out["blocks"][0]
        assert block["type"] == "Superset"
        ex = block["exercises"][0]
        assert ex["exercise"] == "Goblet Squat"
        assert ex["video_url"] == "http://v"
        assert ex["sets"][0]["prescribed"] == {"Reps": "10", "WeightLb": "45"}

    def test_fmt_workout_detail_completion_is_all_null_when_only_sets_are_flagged(self):
        # What tp_update_strength_workout(mark_complete=true) leaves behind today.
        out = _fmt_workout_detail({"id": "1", "complianceState": "Compliant", "blocks": []})
        assert out["compliance_state"] == "Compliant"
        assert out["completion"] == {
            "source": None, "structure_source": None, "compliance_source": None,
            "started_at": None, "completed_at": None,
        }

    def test_fmt_workout_detail_completion_passes_trainingpeaks_values_through(self):
        out = _fmt_workout_detail(_ticked_doc())
        assert out["completion"] == {
            "source": "Manual",
            "structure_source": None,
            "compliance_source": None,
            "started_at": "2026-12-23T17:10:00+01:00",
            "completed_at": "2026-12-23T17:21:05Z",
        }

    def test_fmt_workout_detail_adds_only_the_completion_key(self):
        out = _fmt_workout_detail({"id": "1", "blocks": []})
        assert set(out) == {
            "workout_id", "date", "start_time", "title", "workout_type", "instructions",
            "prescribed_duration_min", "executed_duration_min", "compliance_state", "compliance_percent",
            "rpe", "feel", "total_sets", "completed_sets", "blocks", "completion",
        }


class TestListAndDetail:
    @pytest.mark.asyncio
    async def test_list_success(self):
        # Endpoint returns a bare JSON array.
        items = [
            {"id": "2", "prescribedDate": "2026-07-20", "title": "B", "workoutType": "StructuredStrength",
             "prescribedDurationInSeconds": 2400, "complianceState": "Compliant", "compliancePercent": 100.0,
             "totalSets": 30, "completedSets": 30,
             "sequenceSummary": [{"title": "Warm Up"}, {"title": "Pull Up"}]},
            {"id": "1", "prescribedDate": "2026-07-13", "title": "A", "workoutType": "StructuredStrength",
             "prescribedDurationInSeconds": 2100, "complianceState": "Compliant", "compliancePercent": 100.0,
             "totalSets": 20, "completedSets": 20, "sequenceSummary": []},
        ]
        http = _mock_http(200, items)
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workouts(start_date="2026-07-01", end_date="2026-07-22")
        assert r["count"] == 2
        # Sorted ascending by date regardless of API order.
        assert [w["date"] for w in r["workouts"]] == ["2026-07-13", "2026-07-20"]
        assert r["workouts"][1]["exercises"] == ["Warm Up", "Pull Up"]
        assert r["workouts"][1]["prescribed_duration_min"] == 40.0

    @pytest.mark.asyncio
    async def test_list_requires_dates(self):
        r = await tp_get_strength_workouts(start_date="", end_date="2026-07-22")
        assert r["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_list_auth_failure(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client(athlete_id=None)
            r = await tp_get_strength_workouts(start_date="2026-07-01", end_date="2026-07-22")
        assert r["error_code"] == "AUTH_INVALID"

    @pytest.mark.asyncio
    async def test_list_expired_session(self):
        http = _mock_http(401, {})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workouts(start_date="2026-07-01", end_date="2026-07-22")
        assert r["error_code"] == "AUTH_EXPIRED"

    @pytest.mark.asyncio
    async def test_detail_success(self):
        data = {"id": "22398584", "prescribedDate": "2026-07-20", "title": "Supersets",
                "workoutType": "StructuredStrength", "snapshot": {"totalSets": 30, "completedSets": 30},
                "blocks": []}
        http = _mock_http(200, {"data": data, "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="22398584")
        assert r["workout_id"] == "22398584"
        assert r["blocks"] == []

    @pytest.mark.asyncio
    async def test_detail_not_found(self):
        http = _mock_http(404, {"message": "nope"})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="999")
        assert r["error_code"] == "NOT_FOUND"

    @pytest.mark.asyncio
    async def test_detail_auth_failure(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client(athlete_id=None)
            r = await tp_get_strength_workout(workout_id="1")
        assert r["error_code"] == "AUTH_INVALID"

    @pytest.mark.asyncio
    async def test_detail_empty_data_is_not_found(self):
        http = _mock_http(200, {"data": None, "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="999")
        assert r["error_code"] == "NOT_FOUND"


# ── Update (in-place upsert) ─────────────────────────────────────────────────


class TestCustomExercises:
    @pytest.mark.asyncio
    async def test_list_returns_only_own(self):
        r = await _with_api(_request_http(_resp(200, _LIBRARY)), tp_get_custom_exercises)
        assert r == {"count": 1, "exercises": [
            {"id": "655591", "title": "Seated Calf Raise", "muscle_groups": ["Calves"]}]}

    @pytest.mark.asyncio
    async def test_get(self):
        http = _request_http(_resp(200, {"data": _CUSTOM}))
        r = await _with_api(http, tp_get_exercise, "655591")
        assert r["title"] == "Seated Calf Raise"
        assert r["parameters"] == ["Reps"]
        assert r["custom"] is True
        assert http.request.call_args.args[0] == "GET"
        assert http.request.call_args.args[1].endswith("/rx/activity/v1/exercises/655591")

    @pytest.mark.asyncio
    async def test_get_not_found(self):
        r = await _with_api(_request_http(_resp(404, "Could not find exercise")), tp_get_exercise, "9")
        assert r["error_code"] == "NOT_FOUND"

    @pytest.mark.asyncio
    async def test_create_posts_blank_model_then_puts(self):
        blank = {"id": "0af4067d-uuid", "ownerId": TEST_ATHLETE_ID, "title": "", "videoUrl": "",
                 "instructions": "", "parameters": [], "primaryMuscleGroups": None, "canEdit": True}
        saved = dict(blank, id="735115", title="Cable Chop", parameters=_PARAMETERS,
                     primaryMuscleGroups=["LowerBack"])
        http = _request_http(_resp(200, {"data": blank}), _resp(200, _PARAMETERS), _resp(200, {"data": saved}))
        r = await _with_api(
            http, tp_save_custom_exercise, title=" Cable Chop ",
            parameters=["Reps", "WeightKg"], primary_muscle_groups=["Lower Back"])
        assert r["id"] == "735115" and r["created"] is True
        assert [c.args[:2] for c in http.request.call_args_list] == [
            ("POST", "https://api.peakswaresb.com/rx/activity/v1/exercises"),
            ("GET", "https://api.peakswaresb.com/rx/activity/v1/parameters/exercise"),
            ("PUT", "https://api.peakswaresb.com/rx/activity/v1/exercises"),
        ]
        body = http.request.call_args.kwargs["json"]
        assert body["id"] == "0af4067d-uuid"
        assert body["title"] == "Cable Chop"
        assert body["parameters"] == _PARAMETERS
        assert body["primaryMuscleGroups"] == ["LowerBack"]

    @pytest.mark.asyncio
    async def test_update_changes_only_given_fields(self):
        http = _request_http(_resp(200, {"data": dict(_CUSTOM)}), _resp(200, {"data": _CUSTOM}))
        r = await _with_api(http, tp_save_custom_exercise, exercise_id="655591", instructions="New.")
        assert r["created"] is False
        body = http.request.call_args.kwargs["json"]
        assert body == dict(_CUSTOM, instructions="New.")

    @pytest.mark.asyncio
    async def test_update_keeps_existing_parameter_ids(self):
        http = _request_http(
            _resp(200, {"data": dict(_CUSTOM)}), _resp(200, _PARAMETERS), _resp(200, {"data": _CUSTOM}))
        await _with_api(http, tp_save_custom_exercise, exercise_id="655591", parameters=["WeightKg", "Reps"])
        sent = http.request.call_args.kwargs["json"]["parameters"]
        assert [p.get("id") for p in sent] == [None, "1159979"]

    @pytest.mark.asyncio
    async def test_built_in_exercise_not_editable(self):
        http = _request_http(_resp(200, {"data": dict(_CUSTOM, id="1", canEdit=False)}))
        r = await _with_api(http, tp_save_custom_exercise, exercise_id="1", title="Mine")
        assert r["error_code"] == "VALIDATION_ERROR"
        assert http.request.call_count == 1

    @pytest.mark.asyncio
    async def test_unknown_parameter(self):
        http = _request_http(_resp(200, {"data": dict(_CUSTOM)}), _resp(200, _PARAMETERS))
        r = await _with_api(http, tp_save_custom_exercise, exercise_id="655591", parameters=["Repz"])
        assert r["error_code"] == "VALIDATION_ERROR" and "Repz" in r["message"]

    @pytest.mark.asyncio
    async def test_non_premium_account(self):
        http = _request_http(_resp(200, {"data": dict(_CUSTOM)}), _resp(403, "Forbidden"))
        r = await _with_api(http, tp_save_custom_exercise, exercise_id="655591", title="x")
        assert r["error_code"] == "PREMIUM_REQUIRED"

    @pytest.mark.asyncio
    async def test_server_field_errors_surface(self):
        http = _request_http(
            _resp(200, {"data": dict(_CUSTOM)}),
            _resp(400, {"data": {}, "errors": {"videoUrl": ["URL is invalid"]}}))
        r = await _with_api(http, tp_save_custom_exercise, exercise_id="655591", video_url="nope")
        assert r["error_code"] == "API_ERROR" and "URL is invalid" in r["message"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kwargs", [
        {},
        {"exercise_id": "655591", "title": " "},
        {"title": "x" * 129},
        {"title": "x", "parameters": ["Reps", "WeightKg", "RPE", "Duration"]},
        {"title": "x", "primary_muscle_groups": ["Neck"]},
    ])
    async def test_validation_before_network(self, kwargs):
        r = await tp_save_custom_exercise(**kwargs)
        assert r["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_delete(self):
        http = _request_http(_resp(200, {"data": 735115, "errors": {}}))
        r = await _with_api(http, tp_delete_custom_exercise, "735115")
        assert r == {"deleted": True, "exercise_id": "735115"}
        assert http.request.call_args.args[0] == "DELETE"

    @pytest.mark.asyncio
    async def test_delete_not_found(self):
        r = await _with_api(_request_http(_resp(404, "Could not find exercise")), tp_delete_custom_exercise, "9")
        assert r["error_code"] == "NOT_FOUND"


class TestIdsStayOutOfThePath:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["../workouts/123", "12/34", "1?x=1", "abc", "", " "])
    @pytest.mark.parametrize("call", [
        lambda bad: tp_get_exercise(bad),
        lambda bad: tp_delete_custom_exercise(bad),
        lambda bad: tp_get_exercise_history(bad),
        lambda bad: tp_copy_strength_workout(bad, "2026-12-28"),
    ])
    async def test_non_numeric_id_makes_no_call(self, call, bad):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await call(bad)
        assert r["error_code"] == "VALIDATION_ERROR"
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_save_rejects_a_non_numeric_id(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_save_custom_exercise(exercise_id="../workouts/123", title="x")
        assert r["error_code"] == "VALIDATION_ERROR"
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_history_limit_must_be_a_number(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_get_exercise_history("1", limit="ten")
        assert r["error_code"] == "VALIDATION_ERROR" and "limit" in r["message"]
        mtp.assert_not_called()


class TestExerciseHistory:
    @pytest.mark.asyncio
    async def test_history(self):
        http = _request_http(_resp(200, [{
            "workoutId": 42807992, "title": "Gym B", "prescribedDateTime": "2026-12-19T00:00:00",
            "completedDateTime": "2026-12-19T10:38:54",
            "prescriptions": [{
                "exercise": {"id": "655591", "title": "Seated Calf Raise", "videoUrl": ""},
                "coachNotes": "Pause at the top.", "compliancePercent": 100.0,
                "sets": [{"isComplete": True, "parameterValues": [
                    {"parameter": "Reps", "prescribedValue": "10", "executedValue": "12"}]}],
            }],
        }]))
        r = await _with_api(http, tp_get_exercise_history, "655591", limit=500)
        assert http.request.call_args.args[1].endswith(
            f"/rx/activity/v1/analytics/{TEST_ATHLETE_ID}/exercise/655591?limit=50")
        assert r["count"] == 1
        session = r["sessions"][0]
        assert session["workout_id"] == "42807992" and session["date"] == "2026-12-19T00:00:00"
        assert session["prescriptions"][0]["sets"] == [
            {"prescribed": {"Reps": "10"}, "executed": {"Reps": "12"}, "complete": True}]

    @pytest.mark.asyncio
    async def test_unused_exercise_is_empty(self):
        r = await _with_api(_request_http(_resp(200, [])), tp_get_exercise_history, "1")
        assert r == {"exercise_id": "1", "count": 0, "sessions": []}


def _garmin_doc():
    """A device-synced workout as the live API returns it: telemetry, no blocks.

    Mirrors the real shape observed on a Garmin-synced session — the case the
    update tool exists for.
    """
    return {
        "id": "24373159",
        "calendarId": TEST_ATHLETE_ID,
        "workoutType": "StructuredStrength",
        "title": "Strength",
        "prescribedDate": "2026-08-02",
        "instructions": None,
        "blocks": [],
        "snapshot": {"totalBlocks": 0, "completedBlocks": 0, "totalSets": 0,
                     "completedSets": 0, "totalPrescriptions": 0,
                     "completedPrescriptions": 0},
        "completedTss": 27.0,
        "completedTssSource": "HeartRateTss",
        "completedIntensityFactor": 0.53,
        "completionSource": "DeviceFile",
        "executedDurationInSeconds": 3144,
        "startDateTime": "2026-08-02T18:48:10",
        "completedDateTime": "2026-08-02T19:40:34",
        "files": [{"fileName": "garmin.FIT.gz", "isGarmin": True}],
    }


def _mock_get_then_post(doc, post_status=200, post_json=None):
    """Mock the GET detail → POST save sequence, capturing the posted body."""
    get_resp = MagicMock()
    get_resp.status_code = 200
    get_resp.json.return_value = {"data": doc}
    get_resp.text = "{}"

    post_resp = MagicMock()
    post_resp.status_code = post_status
    post_resp.json.return_value = post_json if post_json is not None else {
        "data": {"id": doc["id"], "snapshot": {"totalBlocks": 1, "totalSets": 2,
                                               "completedSets": 0}}}
    post_resp.text = "{}"

    http = AsyncMock()
    http.get.return_value = get_resp
    http.post.return_value = post_resp
    return http


def _posted(http):
    return http.post.call_args.kwargs["json"]


_BLOCKS = [{"type": "SingleExercise", "title": "Chest",
            "exercises": [{"id": "1", "sets": [{"Reps": "10", "WeightKg": "40"},
                                               {"Reps": "10", "WeightKg": "40"}]}]}]


class TestUpdateStrength:
    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    @pytest.mark.asyncio
    async def test_replace_blocks_keeps_id(self):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS)
        assert r["workout_id"] == "24373159"
        assert "warning" not in r
        body = _posted(http)
        assert body["id"] == "24373159"
        assert len(body["blocks"]) == 1
        assert body["snapshot"]["totalSets"] == 2

    @pytest.mark.asyncio
    async def test_preserves_garmin_telemetry(self):
        """The whole point: an update must not strip device-derived data."""
        http = _mock_get_then_post(_garmin_doc())
        await self._run(http, workout_id="24373159", blocks=_BLOCKS)
        body = _posted(http)
        assert body["completedTss"] == 27.0
        assert body["completedTssSource"] == "HeartRateTss"
        assert body["completedIntensityFactor"] == 0.53
        assert body["completionSource"] == "DeviceFile"
        assert body["executedDurationInSeconds"] == 3144
        assert body["files"] == [{"fileName": "garmin.FIT.gz", "isGarmin": True}]
        # Required-by-server fields the 400 probe identified must be present.
        assert body["calendarId"] == TEST_ATHLETE_ID
        assert body["workoutType"] == "StructuredStrength"
        assert body["prescribedDate"] == "2026-08-02"

    @pytest.mark.asyncio
    async def test_append_adds_to_existing(self):
        doc = _garmin_doc()
        doc["blocks"] = [{"id": "existing", "blockType": "WarmUp", "prescriptions": []}]
        http = _mock_get_then_post(doc)
        await self._run(http, workout_id="24373159", blocks=_BLOCKS, mode="append")
        body = _posted(http)
        assert len(body["blocks"]) == 2
        assert body["blocks"][0]["id"] == "existing"

    @pytest.mark.asyncio
    async def test_mark_complete_mirrors_executed_values(self):
        http = _mock_get_then_post(_garmin_doc())
        await self._run(http, workout_id="24373159", blocks=_BLOCKS, mark_complete=True)
        body = _posted(http)
        assert body["snapshot"]["completedSets"] == 2
        assert body["snapshot"]["completedBlocks"] == 1
        for blk in body["blocks"]:
            assert blk["isComplete"] is True
            for p in blk["prescriptions"]:
                for s in p["sets"]:
                    assert s["isComplete"] is True
                    for pv in s["parameterValues"]:
                        assert pv["executedValue"] == pv["prescribedValue"]

    @pytest.mark.asyncio
    async def test_mark_complete_does_not_overwrite_existing_executed(self):
        doc = _garmin_doc()
        doc["blocks"] = [{
            "id": "b", "blockType": "SingleExercise",
            "prescriptions": [{"id": "p", "sets": [{
                "id": "s",
                "parameterValues": [{"parameter": "Reps", "prescribedValue": "10",
                                     "executedValue": "7"}],
            }]}],
        }]
        http = _mock_get_then_post(doc)
        await self._run(http, workout_id="24373159", mark_complete=True)
        pv = _posted(http)["blocks"][0]["prescriptions"][0]["sets"][0]["parameterValues"][0]
        assert pv["executedValue"] == "7"

    @pytest.mark.asyncio
    async def test_dry_run_writes_nothing(self):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS, dry_run=True)
        assert r["dry_run"] is True
        assert r["sets_before"] == 0
        assert r["sets_after"] == 2
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_duplicate_id_warns(self):
        http = _mock_get_then_post(
            _garmin_doc(), post_json={"data": {"id": "99999", "snapshot": {}}})
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS)
        assert "warning" in r
        assert "99999" in r["warning"]

    @pytest.mark.asyncio
    async def test_title_and_instructions_only(self):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", title="Push Day",
                            instructions="easy")
        body = _posted(http)
        assert body["title"] == "Push Day"
        assert body["instructions"] == "easy"
        assert body["blocks"] == []          # structure untouched
        assert set(r["changed"]) == {"title", "instructions"}

    @pytest.mark.asyncio
    async def test_nothing_to_update_rejected(self):
        r = await tp_update_strength_workout(workout_id="1")
        assert r["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_bad_mode_rejected(self):
        r = await tp_update_strength_workout(workout_id="1", blocks=_BLOCKS, mode="merge")
        assert r["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_unknown_exercise_rejected_after_live_lookup(self):
        bad = [{"type": "SingleExercise", "exercises": [{"id": "0", "sets": [{"Reps": "8"}]}]}]
        http = _request_http(_resp(200, _LIBRARY))
        r = await self._run(http, workout_id="1", blocks=bad)
        assert r["error_code"] == "VALIDATION_ERROR"
        http.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_workout_is_not_found(self):
        resp = MagicMock()
        resp.status_code = 404
        resp.json.return_value = {}
        resp.text = "{}"
        http = AsyncMock()
        http.get.return_value = resp
        r = await self._run(http, workout_id="404404", blocks=_BLOCKS)
        assert r["error_code"] == "NOT_FOUND"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_server_rejection_surfaces_field_errors(self):
        http = _mock_get_then_post(_garmin_doc(), post_status=400,
                                   post_json={"errors": {"blocks[0]": ["bad"]}})
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS)
        assert r["error_code"] == "API_ERROR"
        assert "bad" in r["message"]

    @pytest.mark.asyncio
    async def test_custom_exercise_id(self):
        http = _mock_get_then_post(_garmin_doc())
        http.request.return_value = _resp(200, _LIBRARY)
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "655591", "sets": [{"Reps": "10"}]}]}]
        r = await self._run(http, workout_id="24373159", blocks=blocks)
        assert "error_code" not in r
        sent = _posted(http)["blocks"][0]["prescriptions"][0]["exercise"]
        assert sent == {"id": "655591", "title": "Seated Calf Raise", "parameters": []}

# ── Start time (prescribedStartTime) ─────────────────────────────────────────


class TestStartTime:
    def test_normalise(self):
        assert _normalise_start_time(None) is None
        assert _normalise_start_time("") is None
        assert _normalise_start_time("07:15") == "07:15:00"
        assert _normalise_start_time("21:30:00") == "21:30:00"

    def test_normalise_rejects_bad_values(self):
        for bad in ("9:05", "7:15 am", "25:00", "07:60", "2026-08-25T07:15:00", "noon"):
            with pytest.raises(ValueError):
                _normalise_start_time(bad)

    def test_payload_carries_start_time(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        p = _build_payload(1, "2027-01-06", "x", blocks, None, start_time="07:15:00")
        assert p["prescribedDate"] == "2027-01-06"
        assert p["prescribedStartTime"] == "07:15:00"
        assert _build_payload(1, "2027-01-06", "x", blocks, None)["prescribedStartTime"] is None

    @pytest.mark.asyncio
    async def test_create_with_start_time(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        http = _mock_http(200, {"data": {"id": "556", "snapshot": {"totalBlocks": 1, "totalSets": 1}}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_create_strength_workout(
                    date="2027-01-06", title="AM", blocks=blocks, start_time="07:15"
                )
        assert r["start_time"] == "07:15:00"
        assert http.post.call_args.kwargs["json"]["prescribedStartTime"] == "07:15:00"

    @pytest.mark.asyncio
    async def test_create_rejects_bad_start_time_before_network(self):
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "1", "sets": [{"Reps": "10"}]}]}]
        r = await tp_create_strength_workout(
            date="2027-01-06", title="AM", blocks=blocks, start_time="7:15 am"
        )
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "start_time" in r["message"]

    @pytest.mark.asyncio
    async def test_update_start_time_only(self):
        http = _mock_get_then_post(_garmin_doc())
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_update_strength_workout(workout_id="24373159", start_time="21:30")
        assert r["changed"] == ["start_time"]
        body = _posted(http)
        assert body["prescribedStartTime"] == "21:30:00"
        assert body["prescribedDate"] == "2026-08-02"  # date untouched
        assert body["completedTss"] == 27.0  # telemetry preserved

    @pytest.mark.asyncio
    async def test_update_clears_start_time_with_empty_string(self):
        doc = _garmin_doc()
        doc["prescribedStartTime"] = "07:15:00"
        http = _mock_get_then_post(doc)
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_update_strength_workout(workout_id="24373159", start_time="")
        assert r["changed"] == ["start_time"]
        assert _posted(http)["prescribedStartTime"] is None


# ── raw_shape diagnostics ────────────────────────────────────────────────────


def _ticked_doc():
    """A planned entry with every level flagged complete and a completion stamp."""
    return {
        "id": "45547359",
        "calendarId": TEST_ATHLETE_ID,
        "workoutType": "StructuredStrength",
        "title": "Evening calf raises",
        "prescribedDate": "2026-12-23",
        "prescribedStartTime": "17:10:00",
        "instructions": "Slow on the way down.",
        "complianceState": "Compliant",
        "compliancePercent": 100,
        "completionSource": "Manual",
        "completedDateTime": "2026-12-23T17:21:05Z",
        "startDateTime": "2026-12-23T17:10:00+01:00",
        "lastUpdatedAt": "2026-12-23T17:21:06.1234567",
        "executedDurationInSeconds": 660,
        "completedTss": None,
        "snapshot": {"totalBlocks": 1, "completedBlocks": 1, "totalSets": 1, "completedSets": 1},
        "blocks": [
            {
                "id": "b-1",
                "blockType": "SingleExercise",
                "title": "Calves",
                "isComplete": True,
                "prescriptions": [
                    {
                        "id": "p-1",
                        "isComplete": False,
                        "coachNotes": "Full range.",
                        "exercise": {"id": "554", "title": "Elevated Single Leg Calf Raise", "videoUrl": "https://x"},
                        "sets": [
                            {
                                "isComplete": True,
                                "setOrigin": "Prescribed",
                                "parameterValues": [
                                    {"parameter": "RepsPerSide", "prescribedValue": 3, "executedValue": 3},
                                    {"parameter": "WeightKg", "prescribedValue": 74.5, "executedValue": None},
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }


class TestRawShape:
    def test_names_nulls_flags_and_state_fields_are_kept(self):
        shape = _raw_shape(_ticked_doc())
        assert set(shape) == set(_ticked_doc())  # every top-level field name, nothing added
        assert shape["complianceState"] == "Compliant"
        assert shape["completionSource"] == "Manual"
        with_sources = _raw_shape({"complianceSource": "Structure", "structureCompletionSource": "CompletedAsPlanned"})
        assert with_sources == {"complianceSource": "Structure", "structureCompletionSource": "CompletedAsPlanned"}
        assert shape["workoutType"] == "StructuredStrength"
        assert shape["completedTss"] is None
        block = shape["blocks"][0]
        assert block["isComplete"] is True
        assert block["blockType"] == "SingleExercise"
        prescription = block["prescriptions"][0]
        assert prescription["isComplete"] is False  # the level mark_complete has to reach
        a_set = prescription["sets"][0]
        assert a_set["isComplete"] is True
        assert a_set["setOrigin"] == "Prescribed"
        assert a_set["parameterValues"] == [
            {"parameter": "RepsPerSide", "prescribedValue": "number", "executedValue": "number"},
            {"parameter": "WeightKg", "prescribedValue": "number", "executedValue": None},
        ]

    def test_values_are_masked_to_their_kind(self):
        shape = _raw_shape(_ticked_doc())
        assert shape["title"] == "text"
        assert shape["instructions"] == "text"
        assert shape["id"] == "text"
        assert shape["calendarId"] == "number"
        assert shape["compliancePercent"] == "number"
        assert shape["executedDurationInSeconds"] == "number"
        assert shape["prescribedDate"] == "date"
        assert shape["prescribedStartTime"] == "time"
        assert shape["completedDateTime"] == "datetime (Z)"
        assert shape["startDateTime"] == "datetime (offset)"
        assert shape["lastUpdatedAt"] == "datetime (no zone)"
        assert shape["snapshot"] == {
            "totalBlocks": "number", "completedBlocks": "number", "totalSets": "number", "completedSets": "number",
        }

    def test_the_exercise_object_is_reduced_to_its_field_names(self):
        shape = _raw_shape(_ticked_doc())
        assert shape["blocks"][0]["prescriptions"][0]["exercise"] == {"fields": ["id", "title", "videoUrl"]}

    def test_nothing_that_was_trained_survives(self):
        import json

        dumped = json.dumps(_raw_shape(_ticked_doc()))
        for secret in ("calf", "Calves", "Slow on", "Full range", "74.5", "660", "17:10", "17:21", "2026-12",
                       "45547359", "554", "https://x", str(TEST_ATHLETE_ID)):
            assert secret not in dumped, secret

    @pytest.mark.asyncio
    async def test_default_output_is_unchanged(self):
        http = _mock_http(200, {"data": _ticked_doc(), "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                plain = await tp_get_strength_workout(workout_id="45547359")
                explicit_off = await tp_get_strength_workout(workout_id="45547359", raw_shape=False)
        assert "raw_shape" not in plain
        # The read also carries the comment thread and the private note (empty here).
        assert plain == explicit_off == {
            **_fmt_workout_detail(_ticked_doc()), "comments": [], "private_note": None}

    @pytest.mark.asyncio
    async def test_raw_shape_is_added_alongside_the_normal_detail(self):
        http = _mock_http(200, {"data": _ticked_doc(), "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="45547359", raw_shape=True)
        normal = {k: v for k, v in r.items() if k != "raw_shape"}
        assert normal == {**_fmt_workout_detail(_ticked_doc()), "comments": [], "private_note": None}
        assert r["raw_shape"] == _raw_shape(_ticked_doc())
        assert r["raw_shape"]["completedDateTime"] == "datetime (Z)"

    @pytest.mark.asyncio
    async def test_errors_are_unchanged_with_raw_shape(self):
        http = _mock_http(404, {"message": "nope"})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="999", raw_shape=True)
        assert r["error_code"] == "NOT_FOUND"
        assert "raw_shape" not in r


# ── mark_complete stamps the workout as completed ────────────────────────────


def _planned_doc(**extra):
    """A planned entry with no device data and no completion stamp."""
    doc = {
        "id": "46088866",
        "calendarId": TEST_ATHLETE_ID,
        "workoutType": "StructuredStrength",
        "title": "Calves",
        "prescribedDate": "2026-12-23",
        "prescribedStartTime": "17:10:00",
        "prescribedDurationInSeconds": None,
        "instructions": None,
        "complianceSource": "Structure",
        "completionSource": None,
        "structureCompletionSource": None,
        "startDateTime": None,
        "completedDateTime": None,
        "executedDurationInSeconds": None,
        "blocks": [{
            "id": "b", "blockType": "SingleExercise",
            "prescriptions": [{"id": "p", "sets": [{
                "id": "s", "setOrigin": "Prescribed",
                "parameterValues": [{"parameter": "RepsPerSide", "prescribedValue": "3", "executedValue": None}],
            }]}],
        }],
        "snapshot": {"totalBlocks": 1, "completedBlocks": 0, "totalSets": 1, "completedSets": 0},
    }
    doc.update(extra)
    return doc


class TestCompletionStamp:
    NOW = datetime(2026, 12, 23, 17, 21, 5, 987654)  # the day _planned_doc() is dated

    def test_stamp_matches_what_the_app_writes_on_a_tick(self):
        doc = _planned_doc()
        assert _stamp_completion(doc, now=self.NOW) == "written"
        assert doc["completionSource"] == "CompletedAsPlanned"
        assert doc["structureCompletionSource"] == "CompletedAsPlanned"
        assert doc["startDateTime"] == "2026-12-23T17:21:05"  # no zone, no fraction
        assert doc["completedDateTime"] == doc["startDateTime"]
        assert doc["executedDurationInSeconds"] == 0
        assert doc["complianceSource"] == "Structure"  # already right; untouched

    def test_stamp_copies_a_prescribed_duration(self):
        doc = _planned_doc(prescribedDurationInSeconds=1500)
        _stamp_completion(doc, now=self.NOW)
        assert doc["executedDurationInSeconds"] == 1500

    def test_stamp_drops_any_zone_from_the_clock_it_is_given(self):
        from datetime import timedelta, timezone

        doc = _planned_doc()
        _stamp_completion(doc, now=datetime(2026, 12, 23, 17, 21, 5, tzinfo=timezone(timedelta(hours=2))))
        assert doc["completedDateTime"] == "2026-12-23T17:21:05"

    def test_a_device_synced_workout_keeps_its_own_stamp(self):
        doc = _garmin_doc()
        before = dict(doc)
        assert _stamp_completion(doc, now=datetime(2026, 8, 2, 21, 0, 0)) == "already_completed"
        assert doc == before

    @pytest.mark.parametrize("existing", [
        {"completedDateTime": "2026-12-23T09:00:00"},
        {"completedDateTime": "2026-12-23T09:00:00", "completionSource": "CompletedAsPlanned"},
        {"completionSource": "DeviceFile"},  # not a hand-made source: left alone even with no time
    ])
    def test_an_existing_stamp_is_never_overwritten(self, existing):
        doc = _planned_doc(**existing)
        before = dict(doc)
        assert _stamp_completion(doc, now=self.NOW) == "already_completed"
        assert doc == before

    @pytest.mark.parametrize("now", [
        datetime(2026, 12, 24, 6, 45, 0),    # the morning after: the usual retrospective mark
        datetime(2026, 12, 24, 0, 5, 0),     # just after midnight, for the evening before
        datetime(2027, 1, 23, 17, 21, 5),    # same day of the month, a month later
    ])
    def test_a_workout_dated_an_earlier_day_is_stamped_on_its_own_day_at_its_planned_start(self, now):
        """A later-day mark logs a session that happened on the workout's day. The stamp is
        what puts it in the exercise history (checked 2026-12-25)."""
        doc = _planned_doc()
        assert _stamp_completion(doc, now=now) == "written"
        assert doc["completionSource"] == doc["structureCompletionSource"] == "CompletedAsPlanned"
        assert doc["startDateTime"] == doc["completedDateTime"] == "2026-12-23T17:10:00"
        assert doc["prescribedDate"] == "2026-12-23"

    @pytest.mark.parametrize("start_time", [None, "", "soon"])
    def test_an_earlier_day_with_no_planned_start_time_is_stamped_at_noon(self, start_time):
        doc = _planned_doc(prescribedStartTime=start_time)
        assert _stamp_completion(doc, now=datetime(2026, 12, 24, 6, 45, 0)) == "written"
        assert doc["startDateTime"] == doc["completedDateTime"] == "2026-12-23T12:00:00"

    def test_a_given_time_is_written_for_today_and_for_an_earlier_day(self):
        at = datetime(2026, 12, 23, 15, 0, 0)
        for now in (self.NOW, datetime(2026, 12, 24, 6, 45, 0)):
            doc = _planned_doc()
            assert _stamp_completion(doc, now=now, at=at) == "written"
            assert doc["startDateTime"] == doc["completedDateTime"] == "2026-12-23T15:00:00"

    def test_a_given_time_stamps_neither_a_workout_dated_after_today_nor_one_already_stamped(self):
        at = datetime(2026, 12, 22, 15, 0, 0)
        doc = _planned_doc()
        assert _stamp_completion(doc, now=datetime(2026, 12, 22, 23, 55, 0), at=at) == "other_day"
        assert doc["completedDateTime"] is None
        doc = _planned_doc(completedDateTime="2026-12-23T09:00:00")
        assert _stamp_completion(doc, now=self.NOW, at=at) == "already_completed"
        assert doc["completedDateTime"] == "2026-12-23T09:00:00"

    @pytest.mark.parametrize("now", [
        datetime(2026, 12, 22, 23, 55, 0),   # the evening before the workout's date
        datetime(2025, 12, 23, 17, 21, 5),   # same day and month, a year early
    ])
    def test_a_workout_dated_after_today_is_left_exactly_as_it_is(self, now):
        doc = _planned_doc()
        before = dict(doc)
        assert _stamp_completion(doc, now=now) == "other_day"
        assert doc == before

    @pytest.mark.parametrize("prescribed", [None, "", "not-a-date"])
    def test_a_workout_without_a_usable_date_is_not_stamped(self, prescribed):
        doc = _planned_doc(prescribedDate=prescribed)
        assert _stamp_completion(doc, now=self.NOW) == "other_day"
        assert doc["completedDateTime"] is None

    def test_a_date_with_a_time_part_still_counts_as_today(self):
        doc = _planned_doc(prescribedDate="2026-12-23T00:00:00")
        assert _stamp_completion(doc, now=self.NOW) == "written"

    def test_default_clock_gives_the_expected_format(self):
        doc = _planned_doc(prescribedDate=datetime.now().date().isoformat())
        assert _stamp_completion(doc) == "written"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", doc["completedDateTime"])

    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    def _today_doc(self, **extra):
        return _planned_doc(prescribedDate=datetime.now().date().isoformat(), **extra)

    @pytest.mark.asyncio
    async def test_mark_complete_on_an_entry_dated_today_sends_the_stamp(self):
        http = _mock_get_then_post(self._today_doc())
        r = await self._run(http, workout_id="46088866", mark_complete=True)
        body = _posted(http)
        assert body["completionSource"] == "CompletedAsPlanned"
        assert body["structureCompletionSource"] == "CompletedAsPlanned"
        assert body["startDateTime"] == body["completedDateTime"]
        assert body["completedDateTime"].startswith(body["prescribedDate"] + "T")
        assert body["executedDurationInSeconds"] == 0
        # The sets are still flagged as before.
        a_set = body["blocks"][0]["prescriptions"][0]["sets"][0]
        assert a_set["isComplete"] is True
        assert a_set["parameterValues"][0]["executedValue"] == "3"
        assert "isComplete" not in body["blocks"][0]["prescriptions"][0]  # the apps set none there
        assert r["changed"] == ["mark_complete", "completion stamp"]
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_mark_complete_on_a_past_day_entry_stamps_it_on_its_own_day(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(http, workout_id="46088866", mark_complete=True)
        body = _posted(http)
        assert body["prescribedDate"] == "2020-01-01"
        assert body["completionSource"] == body["structureCompletionSource"] == "CompletedAsPlanned"
        assert body["startDateTime"] == body["completedDateTime"] == "2020-01-01T17:10:00"
        assert r["completed_at"] == "2020-01-01T17:10:00"
        assert body["executedDurationInSeconds"] == 0
        assert body["blocks"][0]["prescriptions"][0]["sets"][0]["isComplete"] is True
        assert r["changed"] == ["mark_complete", "completion stamp"]
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_mark_complete_on_an_entry_dated_after_today_sets_flags_but_no_stamp(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2999-01-01"))
        r = await self._run(http, workout_id="46088866", mark_complete=True)
        body = _posted(http)
        for key in ("completionSource", "structureCompletionSource", "startDateTime",
                    "completedDateTime", "executedDurationInSeconds"):
            assert body[key] is None, key
        assert body["blocks"][0]["prescriptions"][0]["sets"][0]["isComplete"] is True
        assert r["changed"] == ["mark_complete"]
        assert r["completion_stamp"] == "other_day"

    @pytest.mark.asyncio
    async def test_mark_complete_on_a_device_synced_workout_sends_no_new_stamp(self):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS, mark_complete=True)
        body = _posted(http)
        assert body["completionSource"] == "DeviceFile"
        assert body["startDateTime"] == "2026-08-02T18:48:10"
        assert body["completedDateTime"] == "2026-08-02T19:40:34"
        assert body["executedDurationInSeconds"] == 3144
        assert "structureCompletionSource" not in body
        assert "completion stamp" not in r["changed"]
        assert r["completion_stamp"] == "already_completed"

    @pytest.mark.asyncio
    async def test_without_mark_complete_nothing_is_stamped_or_reported(self):
        http = _mock_get_then_post(self._today_doc())
        r = await self._run(http, workout_id="46088866", title="Renamed")
        body = _posted(http)
        for key in ("completionSource", "structureCompletionSource", "startDateTime",
                    "completedDateTime", "executedDurationInSeconds"):
            assert body[key] is None, key
        assert r["changed"] == ["title"]
        assert "completion_stamp" not in r

    @pytest.mark.asyncio
    @pytest.mark.parametrize("dated,expected_changed,expected_stamp", [
        ("today", ["mark_complete", "completion stamp"], "written"),
        ("2020-01-01", ["mark_complete", "completion stamp"], "written"),
        ("2999-01-01", ["mark_complete"], "other_day"),
    ])
    async def test_dry_run_says_what_it_would_do_and_writes_nothing(self, dated, expected_changed, expected_stamp):
        doc = self._today_doc() if dated == "today" else _planned_doc(prescribedDate=dated)
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_complete=True, dry_run=True)
        assert r["dry_run"] is True
        assert r["changed"] == expected_changed
        assert r["completion_stamp"] == expected_stamp
        http.post.assert_not_called()


def _set(done=False, **values):
    return {"id": "s", "isComplete": done, "parameterValues": [
        {"parameter": p, "prescribedValue": v, "executedValue": v if done else None}
        for p, v in values.items()]}


def _edits_doc():
    doc = _garmin_doc()
    doc["blocks"] = [
        {"id": "b0", "blockType": "SingleExercise", "title": "Squat", "prescriptions": [
            {"id": "p0", "exercise": {"id": "1", "title": "Air Squat"}, "coachNotes": "deep",
             "sets": [_set(Reps="5", WeightKg="60"), _set(Reps="5", WeightKg="60")]}]},
        {"id": "b1", "blockType": "Superset", "prescriptions": [
            {"id": "p1", "exercise": {"id": "655591", "title": "Seated Calf Raise"},
             "sets": [_set(Reps="12"), _set(Reps="12")]},
            {"id": "p2", "exercise": {"id": "2", "title": "Hamstring Slide"},
             "sets": [_set(Reps="8"), _set(Reps="8")]}]},
    ]
    return doc


class TestExerciseEdits:
    def test_sets_replaced_for_one_exercise_only(self):
        blocks = _edits_doc()["blocks"]
        assert _apply_exercise_edits(blocks, [{"id": "1", "sets": [{"Reps": 5, "WeightKg": 65}]}]) is None
        squat = blocks[0]["prescriptions"][0]
        assert squat["id"] == "p0" and squat["coachNotes"] == "deep"
        assert [pv["prescribedValue"] for pv in squat["sets"][0]["parameterValues"]] == ["5", "65"]
        assert len(squat["sets"]) == 1
        assert blocks[1]["prescriptions"][0]["sets"][0]["id"] == "s"

    def test_remove_drops_exercise_and_emptied_block(self):
        blocks = _edits_doc()["blocks"]
        assert _apply_exercise_edits(blocks, [{"id": "2", "remove": True}, {"id": "1", "remove": True}]) is None
        assert [b["id"] for b in blocks] == ["b1"]
        assert [p["id"] for p in blocks[0]["prescriptions"]] == ["p1"]

    def test_unknown_exercise(self):
        assert "not in this workout" in _apply_exercise_edits(_edits_doc()["blocks"], [{"id": "999", "remove": True}])

    def test_same_exercise_in_two_blocks_needs_block(self):
        blocks = _edits_doc()["blocks"]
        blocks[1]["prescriptions"][1]["exercise"]["id"] = "1"
        err = _apply_exercise_edits(blocks, [{"id": "1", "notes": "x"}])
        assert "is in blocks [1, 2]" in err and "pass `block`" in err
        assert _apply_exercise_edits(blocks, [{"id": "1", "notes": "x", "block": 2}]) is None
        assert blocks[1]["prescriptions"][1]["coachNotes"] == "x"

    def test_superset_must_keep_equal_sets(self):
        err = _apply_exercise_edits(_edits_doc()["blocks"], [{"id": "2", "sets": [{"Reps": 8}]}])
        assert "same number of sets" in err

    def test_completed_sets_are_not_replaced(self):
        blocks = _edits_doc()["blocks"]
        blocks[0]["prescriptions"][0]["sets"][0]["isComplete"] = True
        assert "completed sets" in _apply_exercise_edits(blocks, [{"id": "1", "sets": [{"Reps": 5}]}])

    def test_exercise_with_completed_sets_is_not_removed(self):
        blocks = _edits_doc()["blocks"]
        blocks[0]["prescriptions"][0]["sets"][0]["isComplete"] = True
        assert "cannot be removed" in _apply_exercise_edits(blocks, [{"id": "1", "remove": True}])
        assert [b["id"] for b in blocks] == ["b0", "b1"]

    def test_bad_parameter_and_empty_edit(self):
        blocks = _edits_doc()["blocks"]
        assert "unknown parameter" in _apply_exercise_edits(blocks, [{"id": "1", "sets": [{"Rep": 5}]}])
        assert "needs sets, notes or remove" in _apply_exercise_edits(blocks, [{"id": "1"}])


class TestUpdateDateAndEdits(TestUpdateStrength):
    @pytest.mark.asyncio
    async def test_date_move_keeps_structure(self):
        http = _mock_get_then_post(_edits_doc())
        r = await self._run(http, workout_id="24373159", date="2026-12-26")
        body = _posted(http)
        assert body["prescribedDate"] == "2026-12-26"
        assert [b["id"] for b in body["blocks"]] == ["b0", "b1"]
        assert r["changed"] == ["date"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kwargs", [
        {"date": "26/12/2026"},
        {"blocks": _BLOCKS, "exercise_edits": [{"id": "1", "remove": True}]},
    ])
    async def test_bad_input_rejected_before_network(self, kwargs):
        r = await tp_update_strength_workout(workout_id="1", **kwargs)
        assert r["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_edit_posts_recounted_document(self):
        http = _mock_get_then_post(_edits_doc())
        await self._run(http, workout_id="24373159", exercise_edits=[{"id": "2", "remove": True}])
        assert _posted(http)["snapshot"]["totalSets"] == 4

    @pytest.mark.asyncio
    async def test_dry_run_echoes_resolved_titles(self):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", blocks=_BLOCKS, dry_run=True)
        assert r["exercises"] == [{"block": 1, "id": "1", "title": "Air Squat", "sets": 2}]


class TestCopyStrength:
    def test_blocks_as_input_round_trips_to_create_shape(self):
        doc = _edits_doc()
        doc["blocks"][0]["prescriptions"][0]["sets"].append(
            {"id": "extra", "parameterValues": [
                {"parameter": "Reps", "prescribedValue": None, "executedValue": "4"}]})
        blocks, catalogue, skipped = _blocks_as_input(doc)
        assert skipped == []
        assert _validate_blocks(blocks, catalogue) is None
        assert blocks[0]["exercises"][0] == {
            "id": "1", "notes": "deep",
            "sets": [{"Reps": "5", "WeightKg": "60"}, {"Reps": "5", "WeightKg": "60"}, {"Reps": "4"}]}
        assert catalogue["655591"]["title"] == "Seated Calf Raise"

    @pytest.mark.asyncio
    async def test_copy_posts_fresh_uncompleted_plan(self):
        source = _edits_doc()
        source["blocks"][0]["prescriptions"][0]["sets"][0] = _set(done=True, Reps="5", WeightKg="60")
        http = _request_http(_resp(200, {"data": source}), _resp(200, {"data": {"id": 777}}))
        r = await _with_api(http, tp_copy_strength_workout, "24373159", "2026-12-28")
        body = http.request.call_args.kwargs["json"]
        assert r["workout_id"] == "777" and r["date"] == "2026-12-28"
        assert body["id"] != "24373159" and body["prescribedDate"] == "2026-12-28"
        assert body["title"] == "Strength" and "completedTss" not in body
        first = body["blocks"][0]["prescriptions"][0]["sets"][0]
        assert "isComplete" not in first
        assert all(pv["executedValue"] is None for pv in first["parameterValues"])
        assert [e["title"] for e in r["exercises"]] == ["Air Squat", "Seated Calf Raise", "Hamstring Slide"]

    @pytest.mark.asyncio
    async def test_copy_reports_what_it_left_out(self):
        source = _edits_doc()
        source["blocks"][0]["prescriptions"][0]["sets"] = [_set(Reps="5"), {"id": "blank", "parameterValues": []}]
        source["blocks"][1]["prescriptions"][1]["sets"] = [{"id": "blank", "parameterValues": []}]
        http = _request_http(_resp(200, {"data": source}), _resp(200, {"data": {"id": 777}}))
        r = await _with_api(http, tp_copy_strength_workout, "24373159", "2026-12-28")
        assert r["skipped"] == [
            {"block": 1, "id": "1", "title": "Air Squat", "sets_without_values": 1, "exercise_left_out": False},
            {"block": 2, "id": "2", "title": "Hamstring Slide", "sets_without_values": 1, "exercise_left_out": True},
        ]
        assert [e["title"] for e in r["exercises"]] == ["Air Squat", "Seated Calf Raise"]

    @pytest.mark.asyncio
    async def test_copy_rejects_bad_date_and_missing_source(self):
        assert (await tp_copy_strength_workout("1", "soon"))["error_code"] == "VALIDATION_ERROR"
        r = await _with_api(_request_http(_resp(404, {})), tp_copy_strength_workout, "1", "2026-12-28")
        assert r["error_code"] == "NOT_FOUND" and "workout" in r["message"]


class TestDetailExtras:
    @pytest.mark.asyncio
    async def test_detail_carries_exercise_ids_comments_and_note(self):
        http = AsyncMock()
        http.get.side_effect = [
            _resp(200, {"data": _edits_doc()}),
            _resp(200, {"workoutId": 1, "comments": [{"comment": "felt heavy"}], "people": []}),
            _resp(200, {"workoutId": 1, "note": "12 depth jumps"}),
        ]
        r = await _with_api(http, tp_get_strength_workout, "24373159")
        assert r["blocks"][0]["exercises"][0]["exercise_id"] == "1"
        assert r["comments"] == [{"comment": "felt heavy"}]
        assert r["private_note"] == "12 depth jumps"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")])
    async def test_detail_survives_a_network_error_on_the_extras(self, failure):
        http = AsyncMock()
        http.get.side_effect = [_resp(200, {"data": _edits_doc()}), failure, failure]
        r = await _with_api(http, tp_get_strength_workout, "24373159")
        assert r["blocks"][0]["exercises"][0]["exercise_id"] == "1"
        assert r["comments"] == [] and r["private_note"] is None

    @pytest.mark.asyncio
    async def test_detail_still_fails_when_the_workout_itself_times_out(self):
        http = AsyncMock()
        http.get.side_effect = [httpx.ReadTimeout("slow"), _resp(200, {}), _resp(200, {})]
        r = await _with_api(http, tp_get_strength_workout, "24373159")
        assert r["error_code"] == "NETWORK_ERROR"

    @pytest.mark.asyncio
    async def test_detail_survives_missing_note(self):
        http = AsyncMock()
        http.get.side_effect = [_resp(200, {"data": _edits_doc()}), _resp(500, {}), _resp(404, {})]
        r = await _with_api(http, tp_get_strength_workout, "24373159")
        assert r["comments"] == [] and r["private_note"] is None


# ── mark_sets: mark, un-mark and log single sets ─────────────────────────────


def _a_set(prescribed="3", executed=None, complete=False):
    return {
        "id": "s", "isComplete": complete, "setOrigin": "Prescribed",
        "parameterValues": [{"parameter": "Reps", "prescribedValue": prescribed, "executedValue": executed}],
    }


def _pair_doc(dated=None, **extra):
    """Two single-exercise blocks: one set, then two sets. Nothing done yet."""
    doc = _planned_doc(prescribedDate=dated or datetime.now().date().isoformat())
    doc["blocks"] = [
        {"id": "b1", "blockType": "SingleExercise", "isComplete": False,
         "prescriptions": [{"id": "p1", "sets": [_a_set()]}]},
        {"id": "b2", "blockType": "SingleExercise", "isComplete": False,
         "prescriptions": [{"id": "p2", "sets": [_a_set(), _a_set()]}]},
    ]
    doc["snapshot"] = {"totalBlocks": 2, "completedBlocks": 0, "totalSets": 3, "completedSets": 0}
    doc.update(extra)
    return doc


def _superset_blocks():
    """One block with two exercises of two sets each."""
    return [{"id": "b", "blockType": "Superset", "isComplete": False, "prescriptions": [
        {"id": "pa", "sets": [_a_set(), _a_set()]},
        {"id": "pb", "sets": [_a_set(), _a_set()]},
    ]}]


def _plan(blocks, selection):
    plan, problem = _plan_set_marks(blocks, selection)
    assert problem is None, problem
    return plan


_STAMP_KEYS = ("completionSource", "structureCompletionSource", "startDateTime", "completedDateTime")


class TestPlanSetMarks:
    def test_a_block_alone_means_every_set_in_it(self):
        plan = _plan(_pair_doc()["blocks"], [{"block": 2}])
        assert plan.complete == [(2, 1, 1), (2, 1, 2)]
        assert plan.uncomplete == [] and plan.add == [] and plan.executed == {}

    def test_sets_pick_positions_and_first_picks_the_first_n(self):
        blocks = _pair_doc()["blocks"]
        assert _plan(blocks, [{"block": 2, "sets": [2]}]).complete == [(2, 1, 2)]
        assert _plan(blocks, [{"block": 2, "first": 1}]).complete == [(2, 1, 1)]
        assert _plan(blocks, [{"block": 2, "first": 2}]).complete == [(2, 1, 1), (2, 1, 2)]

    def test_several_items_are_combined_without_repeats(self):
        blocks = _pair_doc()["blocks"]
        plan = _plan(blocks, [{"block": 2, "sets": [1, 1]}, {"block": 1}, {"block": 2, "first": 1}])
        assert plan.complete == [(1, 1, 1), (2, 1, 1)]

    def test_exercise_narrows_a_block_with_several(self):
        blocks = _superset_blocks()
        assert _plan(blocks, [{"block": 1, "exercise": 2, "sets": [1]}]).complete == [(1, 2, 1)]
        # Without exercise, the set numbers apply to every exercise in the block.
        assert _plan(blocks, [{"block": 1, "sets": [1]}]).complete == [(1, 1, 1), (1, 2, 1)]

    def test_complete_false_un_marks_the_chosen_sets(self):
        plan = _plan(_pair_doc()["blocks"], [{"block": 2, "sets": [2], "complete": False}])
        assert plan.uncomplete == [(2, 1, 2)]
        assert plan.complete == []

    def test_executed_values_are_kept_for_each_chosen_set_as_strings(self):
        plan = _plan(_pair_doc()["blocks"], [{"block": 2, "first": 2, "executed": {"Reps": 8}}])
        assert plan.complete == [(2, 1, 1), (2, 1, 2)]
        assert plan.executed == {(2, 1, 1): {"Reps": "8"}, (2, 1, 2): {"Reps": "8"}}

    def test_add_names_one_exercise_and_the_values_done(self):
        assert _plan(_pair_doc()["blocks"], [{"block": 1, "add": {"Reps": 6}}]).add == [(1, 1, {"Reps": "6"})]
        # A block with several exercises needs to be told which one.
        assert "say which one" in _plan_set_marks(_superset_blocks(), [{"block": 1, "add": {"Reps": 6}}])[1]
        plan = _plan(_superset_blocks(), [{"block": 1, "exercise": 2, "add": {"Reps": 6}}])
        assert plan.add == [(1, 2, {"Reps": "6"})]
        assert plan.complete == []

    @pytest.mark.parametrize("selection,fragment", [
        (None, "non-empty list"),
        ([], "non-empty list"),
        ({"block": 1}, "non-empty list"),
        (["block 1"], "must be an object"),
        ([{"blok": 1}], "unknown key"),
        ([{"block": 1, "set": [1]}], "unknown key"),
        ([{}], "block must be a whole number"),
        ([{"block": 0}], "block must be a whole number"),
        ([{"block": True}], "block must be a whole number"),
        ([{"block": "1"}], "block must be a whole number"),
        ([{"block": 3}], "block 3 does not exist; the workout has 2 block(s)"),
        ([{"block": 1, "exercise": 2}], "block 1 has 1 exercise(s); exercise 2 does not exist"),
        ([{"block": 1, "exercise": 0}], "exercise must be a whole number"),
        ([{"block": 2, "sets": []}], "sets must be a list of set numbers"),
        ([{"block": 2, "sets": [0]}], "sets must be a list of set numbers"),
        ([{"block": 2, "sets": "1"}], "sets must be a list of set numbers"),
        ([{"block": 2, "sets": [3]}], "block 2, exercise 1 has 2 set(s); set 3 does not exist"),
        ([{"block": 2, "first": 3}], "has 2 set(s); first 3 is too many"),
        ([{"block": 2, "first": 0}], "first must be a whole number"),
        ([{"block": 2, "sets": [1], "first": 1}], "sets or first, not both"),
        ([{"block": 2, "complete": "no"}], "complete must be true or false"),
        ([{"block": 2, "complete": False, "executed": {"Reps": 8}}], "executed values go with completed sets"),
        ([{"block": 2, "executed": {}}], "executed must be a non-empty map"),
        ([{"block": 2, "executed": [8]}], "executed must be a non-empty map"),
        ([{"block": 2, "executed": {"Repz": 8}}], "unknown parameter(s) ['Repz']"),
        ([{"block": 2, "executed": {"Reps": None}}], "value for Reps must be a number"),
        ([{"block": 2, "executed": {"Reps": True}}], "value for Reps must be a number"),
        ([{"block": 2, "executed": {"Reps": " "}}], "value for Reps must be a number"),
        ([{"block": 2, "executed": {"WeightKg": 50}}], "set 1 has no ['WeightKg']; it has ['Reps']"),
        ([{"block": 2, "add": {"Reps": 6}, "sets": [1]}], "add stands alone"),
        ([{"block": 2, "add": {"Reps": 6}, "complete": True}], "add stands alone"),
        ([{"block": 2, "add": {"WeightKg": 50}}], "does not use ['WeightKg']; it uses ['Reps']"),
        ([{"block": 2, "add": {}}], "add must be a non-empty map"),
        ([{"block": 2, "sets": [1]}, {"block": 2, "first": 1, "complete": False}], "both completed and un-completed"),
    ])
    def test_a_bad_selection_is_explained_and_changes_nothing(self, selection, fragment):
        blocks = _pair_doc()["blocks"]
        before = repr(blocks)
        plan, problem = _plan_set_marks(blocks, selection)
        assert plan is None
        assert fragment in problem
        assert repr(blocks) == before

    def test_a_block_without_sets_is_refused(self):
        blocks = [{"id": "b", "prescriptions": [{"id": "p", "sets": []}]}]
        assert "has no sets" in _plan_set_marks(blocks, [{"block": 1}])[1]
        assert "has no exercises" in _plan_set_marks([{"id": "b", "prescriptions": []}], [{"block": 1}])[1]
        assert "has no planned parameters" in _plan_set_marks(blocks, [{"block": 1, "add": {"Reps": 6}}])[1]


class TestApplySetMarks:
    def _apply(self, blocks, selection):
        return _apply_set_marks(blocks, _plan(blocks, selection))

    def test_only_the_chosen_set_is_flagged_and_the_block_stays_open(self):
        blocks = _pair_doc()["blocks"]
        report = self._apply(blocks, [{"block": 2, "sets": [1]}])
        first, second = blocks[1]["prescriptions"][0]["sets"]
        assert first["isComplete"] is True
        assert first["parameterValues"][0]["executedValue"] == "3"
        assert second["isComplete"] is False
        assert second["parameterValues"][0]["executedValue"] is None
        assert blocks[1]["isComplete"] is False
        assert blocks[0]["isComplete"] is False  # the other block is untouched
        assert blocks[0]["prescriptions"][0]["sets"][0]["isComplete"] is False
        assert report == {"marked_sets": [{"block": 2, "exercise": 1, "sets": [1]}]}

    def test_a_block_closes_when_its_last_set_is_done(self):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 2, "sets": [1]}])
        report = self._apply(blocks, [{"block": 2}])
        assert blocks[1]["isComplete"] is True
        assert report == {"marked_sets": [{"block": 2, "exercise": 1, "sets": [2]}]}  # set 1 was already done

    def test_an_executed_value_already_there_is_kept(self):
        blocks = _pair_doc()["blocks"]
        blocks[0]["prescriptions"][0]["sets"][0] = _a_set(prescribed="10", executed="7")
        self._apply(blocks, [{"block": 1}])
        assert blocks[0]["prescriptions"][0]["sets"][0]["parameterValues"][0]["executedValue"] == "7"
        assert blocks[0]["isComplete"] is True

    def test_given_executed_values_are_recorded_in_place_of_the_prescribed_ones(self):
        blocks = _pair_doc()["blocks"]
        report = self._apply(blocks, [{"block": 2, "sets": [1], "executed": {"Reps": 2}}])
        first, second = blocks[1]["prescriptions"][0]["sets"]
        assert first["isComplete"] is True
        assert first["parameterValues"][0]["executedValue"] == "2"
        assert first["parameterValues"][0]["prescribedValue"] == "3"  # the plan is not rewritten
        assert second["isComplete"] is False
        assert second["parameterValues"][0]["executedValue"] is None
        assert report == {"marked_sets": [{"block": 2, "exercise": 1, "sets": [1]}]}

    def test_a_given_executed_value_replaces_one_already_logged(self):
        blocks = _pair_doc()["blocks"]
        blocks[0]["prescriptions"][0]["sets"][0] = _a_set(prescribed="10", executed="7", complete=True)
        report = self._apply(blocks, [{"block": 1, "executed": {"Reps": 9}}])
        assert blocks[0]["prescriptions"][0]["sets"][0]["parameterValues"][0]["executedValue"] == "9"
        assert report == {"marked_sets": []}  # it was complete already

    def test_un_marking_clears_the_flag_and_keeps_the_executed_value(self):
        """As the mobile app does (observed 2026-12-25)."""
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 2}])
        assert blocks[1]["isComplete"] is True
        report = self._apply(blocks, [{"block": 2, "sets": [2], "complete": False}])
        first, second = blocks[1]["prescriptions"][0]["sets"]
        assert second["isComplete"] is False
        assert second["parameterValues"][0]["executedValue"] == "3"
        assert first["isComplete"] is True
        assert blocks[1]["isComplete"] is False
        assert report == {"marked_sets": [], "unmarked_sets": [{"block": 2, "exercise": 1, "sets": [2]}]}

    def test_un_marking_a_set_that_was_not_done_reports_nothing(self):
        blocks = _pair_doc()["blocks"]
        before = repr(blocks)
        assert self._apply(blocks, [{"block": 2, "complete": False}]) == {"marked_sets": [], "unmarked_sets": []}
        assert repr(blocks) == before

    def test_an_added_set_is_executed_only_and_marked_as_added(self):
        """The shape the mobile app writes for a set added during a session."""
        blocks = _pair_doc()["blocks"]
        report = self._apply(blocks, [{"block": 1, "add": {"Reps": 6}}])
        planned, added = blocks[0]["prescriptions"][0]["sets"]
        assert planned["isComplete"] is False
        assert planned["parameterValues"][0]["executedValue"] is None
        assert added["setOrigin"] == "AddedDuringExecution"
        assert added["isComplete"] is True
        (value,) = added["parameterValues"]
        assert value["parameter"] == "Reps"
        assert value["prescribedValue"] is None
        assert value["executedValue"] == "6"
        assert value["inputFormat"] == "Integer"
        assert added["id"] != planned["id"] and value["id"]
        assert blocks[0]["isComplete"] is False  # the planned set is still open
        assert report == {"marked_sets": [], "added_sets": [{"block": 1, "exercise": 1, "set": 2}]}
        # The read tells an added set from a planned one.
        assert _fmt_set(added) == {"prescribed": {}, "executed": {"Reps": "6"}, "complete": True, "added": True}
        assert "added" not in _fmt_set(planned)

    def test_marks_and_an_added_set_in_one_call_use_the_positions_before_the_call(self):
        blocks = _pair_doc()["blocks"]
        report = self._apply(blocks, [{"block": 2, "add": {"Reps": 1}}, {"block": 2}])
        sets = blocks[1]["prescriptions"][0]["sets"]
        assert len(sets) == 3 and all(s["isComplete"] for s in sets)
        assert report == {
            "marked_sets": [{"block": 2, "exercise": 1, "sets": [1, 2]}],
            "added_sets": [{"block": 2, "exercise": 1, "set": 3}],
        }
        assert blocks[1]["isComplete"] is True


class TestUpdateMarkSets:
    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    @pytest.mark.asyncio
    async def test_one_of_two_rounds_is_marked_and_the_workout_is_stamped(self):
        """The mobile app stamps a part-done session too (observed 2026-12-25)."""
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "first": 1}])
        body = _posted(http)
        first, second = body["blocks"][1]["prescriptions"][0]["sets"]
        assert first["isComplete"] is True and second["isComplete"] is False
        assert body["blocks"][1]["isComplete"] is False
        assert body["blocks"][0]["prescriptions"][0]["sets"][0]["isComplete"] is False
        assert body["snapshot"]["completedSets"] == 1
        assert body["snapshot"]["completedBlocks"] == 0
        assert body["completionSource"] == body["structureCompletionSource"] == "MobileExecution"
        assert body["startDateTime"] == body["completedDateTime"]
        assert body["completedDateTime"][:10] == body["prescribedDate"]
        assert r["changed"] == ["mark_sets", "completion stamp"]
        assert r["marked_sets"] == [{"block": 2, "exercise": 1, "sets": [1]}]
        assert "unmarked_sets" not in r and "added_sets" not in r
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_one_exercise_done_and_the_other_not(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 1}])
        body = _posted(http)
        assert body["blocks"][0]["isComplete"] is True
        assert body["blocks"][1]["isComplete"] is False
        assert body["snapshot"]["completedSets"] == 1
        assert body["snapshot"]["completedBlocks"] == 1
        assert r["marked_sets"] == [{"block": 1, "exercise": 1, "sets": [1]}]
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_a_part_mark_on_a_past_day_is_stamped_on_its_own_day(self):
        http = _mock_get_then_post(_pair_doc(dated="2020-01-01"))
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 1}])
        body = _posted(http)
        assert body["prescribedDate"] == "2020-01-01"
        assert body["completionSource"] == "MobileExecution"
        assert body["completedDateTime"] == "2020-01-01T17:10:00"
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_a_workout_dated_after_today_is_marked_but_not_stamped(self):
        http = _mock_get_then_post(_pair_doc(dated="2999-01-01"))
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 1}, {"block": 2}])
        body = _posted(http)
        for key in _STAMP_KEYS:
            assert body[key] is None, key
        assert body["snapshot"]["completedSets"] == 3
        assert r["changed"] == ["mark_sets"]
        assert r["completion_stamp"] == "other_day"

    @pytest.mark.asyncio
    async def test_an_existing_stamp_is_left_exactly_as_it_is(self):
        stamped = {"completionSource": "CompletedAsPlanned", "structureCompletionSource": "CompletedAsPlanned",
                   "startDateTime": "2026-12-23T09:00:00", "completedDateTime": "2026-12-23T09:00:00"}
        http = _mock_get_then_post(_pair_doc(**stamped))
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "sets": [2]}])
        body = _posted(http)
        for key, value in stamped.items():
            assert body[key] == value, key
        assert r["changed"] == ["mark_sets"]
        assert r["completion_stamp"] == "already_completed"

    @pytest.mark.asyncio
    async def test_un_marking_never_writes_or_removes_a_stamp(self):
        stamped = {"completionSource": "MobileExecution", "structureCompletionSource": "MobileExecution",
                   "startDateTime": "2026-12-23T09:00:00", "completedDateTime": "2026-12-23T09:00:11"}
        doc = _pair_doc(**stamped)
        doc["blocks"][1]["prescriptions"][0]["sets"][0] = _a_set(executed="3", complete=True)
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "sets": [1], "complete": False}])
        body = _posted(http)
        for key, value in stamped.items():
            assert body[key] == value, key
        a_set = body["blocks"][1]["prescriptions"][0]["sets"][0]
        assert a_set["isComplete"] is False
        assert a_set["parameterValues"][0]["executedValue"] == "3"
        assert body["snapshot"]["completedSets"] == 0
        assert r["changed"] == ["mark_sets"]
        assert r["marked_sets"] == []
        assert r["unmarked_sets"] == [{"block": 2, "exercise": 1, "sets": [1]}]
        assert "completion_stamp" not in r

        # And on a workout with no stamp, un-marking writes none.
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "complete": False}])
        for key in _STAMP_KEYS:
            assert _posted(http)[key] is None, key
        assert "completion_stamp" not in r

    @pytest.mark.asyncio
    async def test_values_done_differently_reach_the_saved_workout(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(
            http, workout_id="46088866",
            mark_sets=[{"block": 2, "sets": [1], "executed": {"Reps": 2}}, {"block": 2, "sets": [2]}],
        )
        first, second = _posted(http)["blocks"][1]["prescriptions"][0]["sets"]
        assert [pv["executedValue"] for pv in first["parameterValues"]] == ["2"]
        assert [pv["prescribedValue"] for pv in first["parameterValues"]] == ["3"]
        assert [pv["executedValue"] for pv in second["parameterValues"]] == ["3"]
        assert r["marked_sets"] == [{"block": 2, "exercise": 1, "sets": [1, 2]}]

    @pytest.mark.asyncio
    async def test_an_added_set_reaches_the_saved_workout_and_the_counts(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 1, "add": {"Reps": 6}}])
        body = _posted(http)
        planned, added = body["blocks"][0]["prescriptions"][0]["sets"]
        assert added["setOrigin"] == "AddedDuringExecution" and added["isComplete"] is True
        assert planned["isComplete"] is False
        assert body["snapshot"]["totalSets"] == 3  # TrainingPeaks leaves an added set out of the total
        assert body["snapshot"]["completedSets"] == 1
        assert body["completionSource"] == "MobileExecution"
        assert r["changed"] == ["mark_sets", "completion stamp"]
        assert r["marked_sets"] == []
        assert r["added_sets"] == [{"block": 1, "exercise": 1, "set": 2}]
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_marking_sets_already_done_reports_nothing_new_but_gives_a_missing_stamp(self):
        doc = _pair_doc()
        doc["blocks"][1]["prescriptions"][0]["sets"][0] = _a_set(executed="3", complete=True)
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "first": 1}])
        assert r["marked_sets"] == []
        assert r["completion_stamp"] == "written"
        assert _posted(http)["completionSource"] == "MobileExecution"

    @pytest.mark.asyncio
    async def test_dry_run_lists_the_sets_and_writes_nothing(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(
            http, workout_id="46088866", dry_run=True,
            mark_sets=[{"block": 2, "first": 1}, {"block": 1, "add": {"Reps": 6}}],
        )
        assert r["dry_run"] is True
        assert r["marked_sets"] == [{"block": 2, "exercise": 1, "sets": [1]}]
        assert r["added_sets"] == [{"block": 1, "exercise": 1, "set": 2}]
        assert r["sets_before"] == 3 and r["sets_after"] == 3  # an added set is not in the total
        assert r["completion_stamp"] == "written"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_bad_selection_is_refused_and_nothing_is_written(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 2, "sets": [3]}])
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "set 3 does not exist" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_cannot_be_combined_with_mark_complete(self):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_update_strength_workout(
                workout_id="1", mark_complete=True, mark_sets=[{"block": 1}],
            )
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "not both" in r["message"]
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_positions_refer_to_the_blocks_after_a_replace_in_the_same_call(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", blocks=_BLOCKS, mark_sets=[{"block": 1, "first": 1}])
        body = _posted(http)
        assert len(body["blocks"]) == 1  # replaced by _BLOCKS: one block, two sets
        first, second = body["blocks"][0]["prescriptions"][0]["sets"]
        assert first["isComplete"] is True and not second.get("isComplete")
        assert r["changed"] == ["blocks (replace)", "mark_sets", "completion stamp"]

    @pytest.mark.asyncio
    async def test_mark_complete_still_writes_the_whole_workout_source(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", mark_complete=True)
        assert _posted(http)["completionSource"] == "CompletedAsPlanned"
        assert "marked_sets" not in r

    @pytest.mark.asyncio
    async def test_other_updates_are_unchanged(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(http, workout_id="46088866", title="Renamed")
        assert r["changed"] == ["title"]
        assert "marked_sets" not in r and "completion_stamp" not in r


# ── completed_at: when the session was actually done ─────────────────────────


class TestCompletedAt:
    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    @pytest.mark.parametrize("value,expected", [
        ("2026-12-22T15:00", "2026-12-22T15:00:00"),
        ("2026-12-22T15:00:30", "2026-12-22T15:00:30"),
        ("2026-12-22 15:00", "2026-12-22T15:00:00"),
        ("15:00", "2026-12-23T15:00:00"),                      # a time alone: on the workout's own date
        (" 07:05:09 ", "2026-12-23T07:05:09"),
        ("2026-12-22T15:00:00+02:00", "2026-12-22T15:00:00"),  # any zone is dropped
        ("2026-12-22T15:00:00Z", "2026-12-22T15:00:00"),
    ])
    def test_what_it_reads(self, value, expected):
        moment, problem = _parse_completed_at(value, "2026-12-23")
        assert problem is None
        assert moment.isoformat() == expected

    @pytest.mark.parametrize("value", [
        None, "", " ", "yesterday", "2026-12-22", "25:00", "3pm", 1500, "2026-13-01T10:00",
    ])
    def test_what_it_cannot_read_is_explained(self, value):
        moment, problem = _parse_completed_at(value, "2026-12-23")
        assert moment is None
        assert "completed_at must be" in problem

    def test_a_time_alone_needs_a_dated_workout(self):
        moment, problem = _parse_completed_at("15:00", None)
        assert moment is None and "no date" in problem
        assert _parse_completed_at("2026-12-22T15:00", None)[0] is not None

    @pytest.mark.asyncio
    async def test_the_time_he_trained_is_written_on_a_later_day_mark(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="15:00")
        body = _posted(http)
        assert body["startDateTime"] == body["completedDateTime"] == "2020-01-01T15:00:00"
        assert body["completionSource"] == "CompletedAsPlanned"
        assert body["prescribedDate"] == "2020-01-01"
        assert r["changed"] == ["mark_complete", "completion stamp"]
        assert r["completion_stamp"] == "written"
        assert r["completed_at"] == "2020-01-01T15:00:00"

    @pytest.mark.asyncio
    async def test_a_full_date_and_time_is_written_as_given(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="2020-01-02T07:30")
        assert _posted(http)["completedDateTime"] == "2020-01-02T07:30:00"
        assert r["completed_at"] == "2020-01-02T07:30:00"

    @pytest.mark.asyncio
    async def test_it_is_written_for_a_workout_dated_today_too(self):
        today = datetime.now().date().isoformat()
        http = _mock_get_then_post(_planned_doc(prescribedDate=today))
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="00:01")
        assert _posted(http)["completedDateTime"] == f"{today}T00:01:00"
        assert r["completed_at"] == f"{today}T00:01:00"

    @pytest.mark.asyncio
    async def test_it_works_with_mark_sets(self):
        http = _mock_get_then_post(_pair_doc(dated="2020-01-01"))
        r = await self._run(
            http, workout_id="46088866", mark_sets=[{"block": 1}], completed_at="2020-01-01T15:00",
        )
        body = _posted(http)
        assert body["startDateTime"] == body["completedDateTime"] == "2020-01-01T15:00:00"
        assert body["completionSource"] == "MobileExecution"
        assert r["completed_at"] == "2020-01-01T15:00:00"

    @pytest.mark.asyncio
    async def test_a_time_alone_follows_a_date_move_in_the_same_call(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        await self._run(
            http, workout_id="46088866", date="2020-01-03", mark_complete=True, completed_at="15:00",
        )
        body = _posted(http)
        assert body["prescribedDate"] == "2020-01-03"
        assert body["completedDateTime"] == "2020-01-03T15:00:00"

    @pytest.mark.asyncio
    async def test_an_existing_stamp_keeps_its_own_time(self):
        doc = _planned_doc(
            prescribedDate="2020-01-01", completionSource="CompletedAsPlanned",
            completedDateTime="2020-01-01T09:00:00",
        )
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="15:00")
        assert _posted(http)["completedDateTime"] == "2020-01-01T09:00:00"
        assert r["completion_stamp"] == "already_completed"
        assert "completed_at" not in r

    @pytest.mark.asyncio
    async def test_dry_run_shows_the_time_that_would_be_written(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(
            http, workout_id="46088866", mark_complete=True, completed_at="15:00", dry_run=True,
        )
        assert r["dry_run"] is True
        assert r["completed_at"] == "2020-01-01T15:00:00"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kwargs,fragment", [
        ({"completed_at": "15:00"}, "goes with mark_complete or mark_sets"),
        ({"completed_at": "15:00", "title": "x"}, "goes with mark_complete or mark_sets"),
        ({"completed_at": "teatime", "mark_complete": True}, "completed_at must be"),
        ({"completed_at": "2020-01-01", "mark_complete": True}, "completed_at must be"),
        ({"completed_at": "", "mark_sets": [{"block": 1}]}, "completed_at must be"),
    ])
    async def test_bad_use_is_refused_before_anything_is_asked_of_trainingpeaks(self, kwargs, fragment):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_update_strength_workout(workout_id="1", **kwargs)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert fragment in r["message"]
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_time_in_the_future_is_refused_and_nothing_is_written(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(
            http, workout_id="46088866", mark_complete=True, completed_at="2999-01-01T10:00",
        )
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "in the future" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_is_refused_on_a_call_that_only_un_marks(self):
        http = _mock_get_then_post(_pair_doc())
        r = await self._run(
            http, workout_id="46088866", mark_sets=[{"block": 2, "complete": False}], completed_at="15:00",
        )
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "only un-marks" in r["message"]
        http.post.assert_not_called()


# ── changing and removing what was marked ────────────────────────────────────


_HAND_STAMP = {
    "completionSource": "CompletedAsPlanned", "structureCompletionSource": "CompletedAsPlanned",
    "startDateTime": "2020-01-02T06:45:00", "completedDateTime": "2020-01-02T06:45:00",
    "executedDurationInSeconds": 0,
}
_STAMP_FIELDS_ALL = (*_STAMP_KEYS, "executedDurationInSeconds")


class TestSetMarkRemovals:
    def _apply(self, blocks, selection):
        return _apply_set_marks(blocks, _plan(blocks, selection))

    def test_clear_executed_and_remove_are_planned(self):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 1, "add": {"Reps": 6}}])
        plan = _plan(blocks, [
            {"block": 2, "complete": False, "clear_executed": True},
            {"block": 1, "sets": [2], "remove": True},
        ])
        assert plan.uncomplete == plan.clear == [(2, 1, 1), (2, 1, 2)]
        assert plan.remove == [(1, 1, 2)]
        assert plan.complete == [] and plan.add == []

    @pytest.mark.parametrize("selection,fragment", [
        ([{"block": 2, "remove": "yes", "sets": [1]}], "remove must be true or false"),
        ([{"block": 2, "remove": True}], "remove needs sets"),
        ([{"block": 2, "remove": True, "sets": [1], "complete": False}], "remove goes with block, exercise and sets only"),
        ([{"block": 2, "remove": True, "sets": [1]}], "is a planned set"),
        ([{"block": 2, "clear_executed": True}], "clear_executed goes with complete: false"),
        ([{"block": 2, "clear_executed": "y", "complete": False}], "clear_executed must be true or false"),
        ([{"block": 1, "add": {"Reps": 6}, "remove": True}], "add stands alone"),
        # Block 1 has an added set at position 2 (see the test body).
        ([{"block": 1, "sets": [2], "complete": False, "clear_executed": True}], "take it away with remove"),
        ([{"block": 1, "sets": [2], "remove": True}, {"block": 1, "sets": [2]}], "both removed and marked"),
    ])
    def test_a_bad_removal_is_explained_and_changes_nothing(self, selection, fragment):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 1, "add": {"Reps": 6}}])
        before = repr(blocks)
        plan, problem = _plan_set_marks(blocks, selection)
        assert plan is None
        assert fragment in problem
        assert repr(blocks) == before

    def test_un_marking_with_clear_executed_blanks_the_values(self):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 2}])
        report = self._apply(blocks, [{"block": 2, "sets": [1], "complete": False, "clear_executed": True}])
        first, second = blocks[1]["prescriptions"][0]["sets"]
        assert first["isComplete"] is False
        assert first["parameterValues"][0]["executedValue"] is None
        assert first["parameterValues"][0]["prescribedValue"] == "3"  # the plan stays
        assert second["isComplete"] is True
        assert second["parameterValues"][0]["executedValue"] == "3"
        assert blocks[1]["isComplete"] is False
        assert report == {
            "marked_sets": [],
            "unmarked_sets": [{"block": 2, "exercise": 1, "sets": [1]}],
            "cleared_sets": [{"block": 2, "exercise": 1, "sets": [1]}],
        }

    def test_removing_an_added_set_leaves_the_planned_ones(self):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 1, "add": {"Reps": 6}}, {"block": 1, "add": {"Reps": 7}}])
        assert len(blocks[0]["prescriptions"][0]["sets"]) == 3
        report = self._apply(blocks, [{"block": 1, "sets": [2], "remove": True}])
        sets = blocks[0]["prescriptions"][0]["sets"]
        assert [s.get("setOrigin") for s in sets] == ["Prescribed", "AddedDuringExecution"]
        assert sets[1]["parameterValues"][0]["executedValue"] == "7"
        assert report == {"marked_sets": [], "removed_sets": [{"block": 1, "exercise": 1, "sets": [2]}]}
        # Two at once: the higher number goes first, so both positions hold.
        self._apply(blocks, [{"block": 1, "add": {"Reps": 8}}])
        self._apply(blocks, [{"block": 1, "sets": [2, 3], "remove": True}])
        assert [s.get("setOrigin") for s in blocks[0]["prescriptions"][0]["sets"]] == ["Prescribed"]

    def test_counts_follow_trainingpeaks_an_added_set_is_done_but_not_in_the_total(self):
        blocks = _pair_doc()["blocks"]
        self._apply(blocks, [{"block": 1, "add": {"Reps": 6}}])
        counts = _recount(blocks)
        assert counts["totalSets"] == 3
        assert counts["completedSets"] == 1


class TestCompletionEdits:
    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    @pytest.mark.asyncio
    async def test_a_completion_time_is_changed_when_asked(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01", **_HAND_STAMP))
        r = await self._run(http, workout_id="46088866", completed_at="15:00", replace_completed_at=True)
        body = _posted(http)
        assert body["startDateTime"] == body["completedDateTime"] == "2020-01-01T15:00:00"
        assert body["completionSource"] == body["structureCompletionSource"] == "CompletedAsPlanned"
        assert not body["blocks"][0]["prescriptions"][0]["sets"][0].get("isComplete")  # no mark was asked for
        assert r["changed"] == ["completion time"]
        assert r["completion_stamp"] == "replaced"
        assert r["completed_at"] == "2020-01-01T15:00:00"

    @pytest.mark.asyncio
    async def test_the_length_of_a_session_is_kept_when_its_time_is_changed(self):
        doc = _planned_doc(
            prescribedDate="2020-01-01", completionSource="MobileExecution",
            structureCompletionSource="MobileExecution", startDateTime="2020-01-02T06:45:00",
            completedDateTime="2020-01-02T07:15:30", executedDurationInSeconds=1830,
        )
        http = _mock_get_then_post(doc)
        await self._run(http, workout_id="46088866", completed_at="2020-01-01T18:00", replace_completed_at=True)
        body = _posted(http)
        assert body["completedDateTime"] == "2020-01-01T18:00:00"
        assert body["startDateTime"] == "2020-01-01T17:29:30"
        assert body["executedDurationInSeconds"] == 1830
        assert body["completionSource"] == "MobileExecution"

    @pytest.mark.asyncio
    async def test_it_can_ride_along_with_a_mark(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01", **_HAND_STAMP))
        r = await self._run(
            http, workout_id="46088866", mark_complete=True, completed_at="15:00", replace_completed_at=True,
        )
        assert _posted(http)["completedDateTime"] == "2020-01-01T15:00:00"
        assert r["changed"] == ["mark_complete", "completion time"]
        assert r["completion_stamp"] == "replaced"

    @pytest.mark.asyncio
    async def test_on_a_workout_with_no_stamp_a_mark_simply_writes_one(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(
            http, workout_id="46088866", mark_complete=True, completed_at="15:00", replace_completed_at=True,
        )
        assert _posted(http)["completedDateTime"] == "2020-01-01T15:00:00"
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_nothing_to_change_and_no_mark_is_refused(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(http, workout_id="46088866", completed_at="15:00", replace_completed_at=True)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "no completion to change" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kwargs", [
        {"completed_at": "2026-08-02T10:00", "replace_completed_at": True},
        {"clear_completion": True},
    ])
    async def test_a_device_recording_is_never_retimed_or_cleared(self, kwargs):
        http = _mock_get_then_post(_garmin_doc())
        r = await self._run(http, workout_id="24373159", **kwargs)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "DeviceFile" in r["message"] and "left as it is" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_clearing_removes_the_stamp_and_leaves_the_sets(self):
        doc = _pair_doc(dated="2020-01-01", **_HAND_STAMP)
        doc["blocks"][0]["prescriptions"][0]["sets"][0] = _a_set(executed="3", complete=True)
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", clear_completion=True)
        body = _posted(http)
        for key in _STAMP_FIELDS_ALL:
            assert body[key] is None, key
        a_set = body["blocks"][0]["prescriptions"][0]["sets"][0]
        assert a_set["isComplete"] is True and a_set["parameterValues"][0]["executedValue"] == "3"
        assert r["changed"] == ["completion stamp cleared"]
        assert r["completion_stamp"] == "cleared"
        assert "completed_at" not in r

    @pytest.mark.asyncio
    async def test_clearing_and_un_marking_in_one_call_undoes_a_whole_mark(self):
        doc = _pair_doc(dated="2020-01-01", **_HAND_STAMP)
        _apply_set_marks(doc["blocks"], _plan(doc["blocks"], [{"block": 1}, {"block": 2}]))
        http = _mock_get_then_post(doc)
        r = await self._run(
            http, workout_id="46088866", clear_completion=True,
            mark_sets=[
                {"block": 1, "complete": False, "clear_executed": True},
                {"block": 2, "complete": False, "clear_executed": True},
            ],
        )
        body = _posted(http)
        for key in _STAMP_FIELDS_ALL:
            assert body[key] is None, key
        for block in body["blocks"]:
            assert block["isComplete"] is False
            for a_set in block["prescriptions"][0]["sets"]:
                assert a_set["isComplete"] is False
                assert a_set["parameterValues"][0]["executedValue"] is None
        assert body["snapshot"]["completedSets"] == 0
        assert r["changed"] == ["mark_sets", "completion stamp cleared"]
        assert r["completion_stamp"] == "cleared"

    @pytest.mark.asyncio
    async def test_clearing_a_workout_with_no_stamp_says_so(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
        r = await self._run(http, workout_id="46088866", clear_completion=True)
        assert r["changed"] == []
        assert r["completion_stamp"] == "not_stamped"

    @pytest.mark.asyncio
    async def test_clearing_cannot_go_with_marks_that_complete(self):
        http = _mock_get_then_post(_pair_doc(dated="2020-01-01", **_HAND_STAMP))
        r = await self._run(http, workout_id="46088866", clear_completion=True, mark_sets=[{"block": 1}])
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "complete or add a set" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kwargs,fragment", [
        ({"clear_completion": True, "mark_complete": True}, "cannot go with mark_complete"),
        ({"clear_completion": True, "completed_at": "15:00"}, "cannot go with mark_complete"),
        ({"replace_completed_at": True}, "needs completed_at"),
        ({"replace_completed_at": True, "title": "x"}, "needs completed_at"),
    ])
    async def test_bad_combinations_are_refused_before_anything_is_asked_of_trainingpeaks(self, kwargs, fragment):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_update_strength_workout(workout_id="1", **kwargs)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert fragment in r["message"]
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_dry_run_shows_the_change_and_writes_nothing(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01", **_HAND_STAMP))
        r = await self._run(
            http, workout_id="46088866", completed_at="15:00", replace_completed_at=True, dry_run=True,
        )
        assert r["dry_run"] is True
        assert r["completion_stamp"] == "replaced"
        assert r["completed_at"] == "2020-01-01T15:00:00"
        http.post.assert_not_called()


# ── a cleared stamp: TrainingPeaks keeps the sources, drops the times ────────


def _cleared_doc(source="CompletedAsPlanned", **extra):
    """What a workout looks like after clear_completion (observed 2026-12-25)."""
    return _planned_doc(
        prescribedDate="2020-01-01", completionSource=source, structureCompletionSource=source, **extra)


class TestAfterAClear:
    async def _run(self, http, **kwargs):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                return await tp_update_strength_workout(**kwargs)

    def test_a_source_left_behind_does_not_make_a_workout_completed(self):
        doc = _cleared_doc()
        assert _stamp_completion(doc, now=datetime(2020, 1, 2, 6, 45, 0)) == "written"
        assert doc["completedDateTime"] == "2020-01-01T17:10:00"

    @pytest.mark.asyncio
    async def test_a_mark_after_a_clear_writes_the_time_again(self):
        http = _mock_get_then_post(_cleared_doc())
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="16:00")
        body = _posted(http)
        assert body["startDateTime"] == body["completedDateTime"] == "2020-01-01T16:00:00"
        assert body["completionSource"] == body["structureCompletionSource"] == "CompletedAsPlanned"
        assert r["changed"] == ["mark_complete", "completion stamp"]
        assert r["completion_stamp"] == "written"
        assert r["completed_at"] == "2020-01-01T16:00:00"

    @pytest.mark.asyncio
    async def test_a_set_mark_after_a_clear_replaces_both_sources_left_behind(self):
        doc = _pair_doc(dated="2020-01-01", completionSource="CompletedAsPlanned",
                        structureCompletionSource="CompletedAsPlanned")
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_sets=[{"block": 1}])
        body = _posted(http)
        assert body["completionSource"] == body["structureCompletionSource"] == "MobileExecution"
        assert body["completedDateTime"] == "2020-01-01T17:10:00"
        assert r["completion_stamp"] == "written"

    @pytest.mark.asyncio
    async def test_clearing_twice_says_there_is_nothing_to_clear(self):
        http = _mock_get_then_post(_cleared_doc())
        r = await self._run(http, workout_id="46088866", clear_completion=True)
        assert r["changed"] == []
        assert r["completion_stamp"] == "not_stamped"

    @pytest.mark.asyncio
    async def test_there_is_no_time_to_replace_after_a_clear(self):
        http = _mock_get_then_post(_cleared_doc())
        r = await self._run(http, workout_id="46088866", completed_at="16:00", replace_completed_at=True)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "no completion to change" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_source_that_is_not_hand_made_still_blocks_a_mark(self):
        http = _mock_get_then_post(_cleared_doc(source="DeviceFile"))
        r = await self._run(http, workout_id="46088866", mark_complete=True, completed_at="16:00")
        body = _posted(http)
        assert body["completedDateTime"] is None
        assert body["completionSource"] == "DeviceFile"
        assert r["completion_stamp"] == "already_completed"
        assert "completed_at" not in r


# ── a recording on the wrong strength entry: un-pair and pair ───────────────


_RECORDED = {"id": "111", "eligibleForUnpair": True, "completionSource": "DeviceFile",
             "files": [{"fileName": "a.fit", "isGarmin": True}]}
_NO_RECORDING = {"id": "222", "eligibleForUnpair": False, "files": []}


class TestUnpairStrength:
    @pytest.mark.asyncio
    async def test_it_posts_no_body_to_the_workouts_own_address(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}))
        # The answer as TrainingPeaks gives it (seen 2026-12-25): not wrapped in `data`.
        http.post.return_value = _resp(200, {
            "originalWorkout": {"id": 111, "files": [], "eligibleForUnpair": False},
            "originalWorkoutSummary": {"hasFileData": False},
            "deviceCompletedWorkout": {"id": 999001, "title": "a private title", "blocks": []},
            "deviceCompletedWorkoutSummary": {"hasFileData": True},
        })
        r = await _with_api(http, tp_unpair_strength_workout, "111")
        assert r == {
            "unpaired": True, "workout_id": "111",
            "planned_workout_id": "111", "recorded_workout_id": "999001",
        }
        call = http.post.call_args
        assert call.args[0].endswith("/rx/activity/v1/workouts/111/unpair")
        assert call.kwargs["json"] is None
        assert "Content-Type" not in call.kwargs["headers"]
        assert call.kwargs["headers"]["Authorization"].startswith("Bearer ")
        assert "a private title" not in repr(r)  # ids only, nothing of the workout itself

    @pytest.mark.asyncio
    async def test_it_is_refused_when_trainingpeaks_says_not_eligible(self):
        http = _request_http(_resp(200, {"data": dict(_NO_RECORDING)}))
        r = await _with_api(http, tp_unpair_strength_workout, "222")
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "not eligible" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_goes_ahead_when_the_flag_is_absent(self):
        http = _request_http(_resp(200, {"data": {"id": "111"}}))
        http.post.return_value = _resp(200, {"data": {}})
        r = await _with_api(http, tp_unpair_strength_workout, "111")
        assert r["unpaired"] is True
        http.post.assert_called_once()

    @pytest.mark.asyncio
    async def test_an_answer_with_no_body_is_fine(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}))
        empty = _resp(204, None)
        empty.json.side_effect = ValueError("no body")
        http.post.return_value = empty
        r = await _with_api(http, tp_unpair_strength_workout, "111")
        assert r["unpaired"] is True and r["workout_id"] == "111"
        assert "recorded_workout_id" not in r
        assert "list the day" in r["note"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["../workouts/1", "12/34", "abc", "", " "])
    async def test_a_non_numeric_id_makes_no_call(self, bad):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_unpair_strength_workout(bad)
        assert r["error_code"] == "VALIDATION_ERROR"
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_missing_workout_is_not_found_and_nothing_is_sent(self):
        http = _request_http(_resp(404, {}))
        r = await _with_api(http, tp_unpair_strength_workout, "999")
        assert r["error_code"] == "NOT_FOUND"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_refusal_from_trainingpeaks_is_passed_on(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}))
        http.post.return_value = _resp(400, {"errors": {"workout": ["cannot be unpaired"]}})
        r = await _with_api(http, tp_unpair_strength_workout, "111")
        assert r["error_code"] == "API_ERROR"
        assert "cannot be unpaired" in r["message"]

    @pytest.mark.asyncio
    async def test_a_timeout_says_to_look_before_retrying(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}))
        http.post.side_effect = httpx.ReadTimeout("slow")
        r = await _with_api(http, tp_unpair_strength_workout, "111")
        assert r["error_code"] == "NETWORK_ERROR"
        assert "read the day again" in r["message"]


class TestPairStrength:
    @pytest.mark.asyncio
    async def test_it_sends_both_ids_as_numbers_under_the_apps_field_names(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}), _resp(200, {"data": dict(_NO_RECORDING)}))
        # The answer is the merged workout document itself, not wrapped in `data`.
        http.post.return_value = _resp(200, {
            "id": 222, "complianceState": "Compliant", "completionSource": "DeviceFile",
            "title": "a private title", "files": [{"fileName": "a.fit"}]})
        r = await _with_api(http, tp_pair_strength_workout, "111", "222")
        call = http.post.call_args
        assert call.args[0].endswith("/rx/activity/v1/workouts/pair")
        assert call.kwargs["json"] == {"noFileWorkoutId": 222, "fileWorkoutId": 111}
        assert call.kwargs["headers"]["Content-Type"] == "application/json"
        assert r == {
            "paired": True, "workout_id": "222", "removed_workout_id": "111",
            "compliance_state": "Compliant", "completion_source": "DeviceFile",
        }

    @pytest.mark.asyncio
    async def test_an_answer_wrapped_in_data_or_empty_is_read_the_same_way(self):
        for answer, state in (
            ({"data": {"id": 222, "complianceState": "Compliant", "completionSource": "DeviceFile"}}, "Compliant"),
            (None, None),
        ):
            http = _request_http(
                _resp(200, {"data": dict(_RECORDED)}), _resp(200, {"data": dict(_NO_RECORDING)}))
            http.post.return_value = _resp(200, answer)
            r = await _with_api(http, tp_pair_strength_workout, "111", "222")
            assert r["paired"] is True
            assert r["workout_id"] == "222" and r["removed_workout_id"] == "111"
            assert r["compliance_state"] == state

    @pytest.mark.asyncio
    async def test_it_is_refused_when_the_recorded_workout_has_no_recording(self):
        http = _request_http(_resp(200, {"data": dict(_NO_RECORDING)}))
        r = await _with_api(http, tp_pair_strength_workout, "222", "333")
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "carries no device recording" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_it_is_refused_when_the_planned_workout_already_has_one(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}), _resp(200, {"data": dict(_RECORDED, id="444")}))
        r = await _with_api(http, tp_pair_strength_workout, "111", "444")
        assert r["error_code"] == "VALIDATION_ERROR"
        assert "already carries a device recording" in r["message"]
        http.post.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("recorded,planned,fragment", [
        ("111", "111", "same workout"),
        ("abc", "222", "recorded_workout_id must be a numeric id"),
        ("111", "../2", "planned_workout_id must be a numeric id"),
        ("", "222", "recorded_workout_id must be a numeric id"),
    ])
    async def test_bad_ids_make_no_call(self, recorded, planned, fragment):
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            r = await tp_pair_strength_workout(recorded, planned)
        assert r["error_code"] == "VALIDATION_ERROR"
        assert fragment in r["message"]
        mtp.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_missing_planned_workout_is_not_found_and_nothing_is_sent(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}), _resp(404, {}))
        r = await _with_api(http, tp_pair_strength_workout, "111", "999")
        assert r["error_code"] == "NOT_FOUND"
        http.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_refusal_from_trainingpeaks_is_passed_on(self):
        http = _request_http(_resp(200, {"data": dict(_RECORDED)}), _resp(200, {"data": dict(_NO_RECORDING)}))
        http.post.return_value = _resp(400, {"errors": {"fileWorkoutId": ["not a file workout"]}})
        r = await _with_api(http, tp_pair_strength_workout, "111", "222")
        assert r["error_code"] == "API_ERROR"
        assert "not a file workout" in r["message"]

"""Tests for structured strength workout tools."""

import re
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tp_mcp.client.http import APIResponse
from tp_mcp.tools.strength import (
    _build_payload,
    _normalise_start_time,
    _fmt_set,
    _fmt_workout_detail,
    _input_format,
    _min,
    _raw_shape,
    _stamp_completion,
    _validate_blocks,
    tp_create_strength_workout,
    tp_delete_strength_workout,
    tp_get_strength_summary,
    tp_get_strength_workout,
    tp_get_strength_workouts,
    tp_search_exercises,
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


class TestSearchExercises:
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
    async def test_validation_blocks_before_network(self):
        # Unknown exercise → VALIDATION_ERROR, no client touched.
        blocks = [{"type": "SingleExercise", "exercises": [{"id": "0", "sets": [{"Reps": "8"}]}]}]
        r = await tp_create_strength_workout(date="2027-01-06", title="x", blocks=blocks)
        assert r["error_code"] == "VALIDATION_ERROR"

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
    async def test_invalid_blocks_rejected_before_network(self):
        bad = [{"type": "SingleExercise", "exercises": [{"id": "0", "sets": [{"Reps": "8"}]}]}]
        r = await tp_update_strength_workout(workout_id="1", blocks=bad)
        assert r["error_code"] == "VALIDATION_ERROR"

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
        p = _build_payload(1, "2027-01-06", "x", blocks, None, "07:15:00")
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
        assert plain == explicit_off == _fmt_workout_detail(_ticked_doc())

    @pytest.mark.asyncio
    async def test_raw_shape_is_added_alongside_the_normal_detail(self):
        http = _mock_http(200, {"data": _ticked_doc(), "errors": {}})
        with patch("tp_mcp.tools.strength.TPClient") as mtp:
            mtp.return_value.__aenter__.return_value = _mock_tp_client()
            with patch("tp_mcp.tools.strength.httpx.AsyncClient") as mh:
                mh.return_value.__aenter__.return_value = http
                r = await tp_get_strength_workout(workout_id="45547359", raw_shape=True)
        normal = {k: v for k, v in r.items() if k != "raw_shape"}
        assert normal == _fmt_workout_detail(_ticked_doc())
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
        {"completionSource": "CompletedAsPlanned"},
    ])
    def test_an_existing_stamp_is_never_overwritten(self, existing):
        doc = _planned_doc(**existing)
        before = dict(doc)
        assert _stamp_completion(doc, now=self.NOW) == "already_completed"
        assert doc == before

    @pytest.mark.parametrize("now", [
        datetime(2026, 12, 24, 6, 45, 0),    # the morning after: the usual retrospective mark
        datetime(2026, 12, 24, 0, 5, 0),     # just after midnight, for the evening before
        datetime(2026, 12, 22, 23, 55, 0),   # the day before the workout's date
        datetime(2027, 1, 23, 17, 21, 5),    # same day of the month, another month
    ])
    def test_a_workout_dated_another_day_is_left_exactly_as_it_is(self, now):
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
    async def test_mark_complete_on_a_past_day_entry_sets_flags_but_no_stamp(self):
        http = _mock_get_then_post(_planned_doc(prescribedDate="2020-01-01"))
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
        ("2020-01-01", ["mark_complete"], "other_day"),
    ])
    async def test_dry_run_says_what_it_would_do_and_writes_nothing(self, dated, expected_changed, expected_stamp):
        doc = self._today_doc() if dated == "today" else _planned_doc(prescribedDate=dated)
        http = _mock_get_then_post(doc)
        r = await self._run(http, workout_id="46088866", mark_complete=True, dry_run=True)
        assert r["dry_run"] is True
        assert r["changed"] == expected_changed
        assert r["completion_stamp"] == expected_stamp
        http.post.assert_not_called()

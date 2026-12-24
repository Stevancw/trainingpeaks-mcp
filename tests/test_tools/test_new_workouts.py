"""Tests for new workout tools: create with structure, update, delete, copy, comments."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from tp_mcp.client.http import APIResponse, ErrorCode
from tp_mcp.tools.workouts import (
    tp_add_workout_comment,
    tp_copy_workout,
    tp_create_workout,
    tp_delete_workout,
    tp_get_workout_comments,
    tp_get_workout_note,
    tp_set_workout_note,
    tp_update_workout,
)


class TestCreateWorkoutWithStructure:
    """Tests for tp_create_workout with structure support."""

    @pytest.mark.asyncio
    async def test_create_with_structure_auto_computes_duration(self):
        """Structure should auto-compute duration and TSS."""
        structure = {
            "primaryIntensityMetric": "percentOfFtp",
            "steps": [
                {
                    "name": "WU",
                    "duration_seconds": 600,
                    "intensity_min": 40,
                    "intensity_max": 55,
                    "intensityClass": "warmUp",
                },
                {
                    "name": "Main",
                    "duration_seconds": 1200,
                    "intensity_min": 85,
                    "intensity_max": 95,
                    "intensityClass": "active",
                },
                {
                    "name": "CD",
                    "duration_seconds": 600,
                    "intensity_min": 40,
                    "intensity_max": 55,
                    "intensityClass": "coolDown",
                },
            ],
        }
        create_response = APIResponse(
            success=True,
            data={"workoutId": 7001, "title": "Structured", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01", sport="Bike", title="Structured",
                structure=structure,
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        # Duration auto-computed from structure: 2400s = 40min = 0.667 hours
        assert "totalTimePlanned" in payload
        assert abs(payload["totalTimePlanned"] - 40.0 / 60.0) < 0.01
        # TSS and IF auto-computed with correct semantic mapping (issue #41)
        assert payload["tssPlanned"] == pytest.approx(39.6, abs=0.1)
        assert payload["ifPlanned"] == pytest.approx(0.771, abs=0.001)
        # Guard against IF/TSS swap: IF must be < 1, TSS must be >> 1
        assert payload["ifPlanned"] < 1
        assert payload["tssPlanned"] > 1
        # Structure serialised to JSON string
        assert isinstance(payload["structure"], str)
        parsed = json.loads(payload["structure"])
        assert "structure" in parsed
        assert "polyline" in parsed

    @pytest.mark.asyncio
    async def test_create_with_explicit_duration_overrides_structure(self):
        """Explicit duration should override structure-computed duration."""
        structure = {
            "steps": [
                {
                    "name": "WU",
                    "duration_seconds": 600,
                    "intensity_min": 50,
                    "intensity_max": 60,
                    "intensityClass": "warmUp",
                },
            ],
        }
        create_response = APIResponse(
            success=True,
            data={"workoutId": 7002, "title": "Override", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01", sport="Bike", title="Override",
                duration_minutes=90,  # Override the 10min structure
                structure=structure,
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["totalTimePlanned"] == 90 / 60.0  # 1.5 hours

    @pytest.mark.asyncio
    async def test_create_with_tags(self):
        """Tags should be passed in payload."""
        create_response = APIResponse(
            success=True, data={"workoutId": 7003, "title": "Tagged", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01", sport="Run", title="Tagged",
                duration_minutes=60, tags="intervals,hard",
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["userTags"] == "intervals,hard"
        assert "tags" not in payload

    @pytest.mark.asyncio
    async def test_create_with_feeling_and_rpe(self):
        """Feeling and RPE should be validated and passed."""
        create_response = APIResponse(
            success=True, data={"workoutId": 7004, "title": "Rated", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01", sport="Run", title="Rated",
                duration_minutes=45, feeling=7, rpe=6,
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["feeling"] == 7
        assert payload["rpe"] == 6

    @pytest.mark.asyncio
    async def test_create_feeling_out_of_bounds(self):
        """Feeling > 10 should be rejected."""
        result = await tp_create_workout(
            date_str="2026-03-01", sport="Run", title="Bad",
            duration_minutes=30, feeling=11,
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_create_allows_zero_rpe(self):
        """RPE 0 should be accepted as the low end of the /10 scale."""
        create_response = APIResponse(
            success=True, data={"workoutId": 7006, "title": "Recovery", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01", sport="Run", title="Recovery",
                duration_minutes=30, rpe=0,
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["rpe"] == 0

    @pytest.mark.asyncio
    async def test_create_rpe_out_of_bounds(self):
        """RPE < 0 should be rejected; 0 is a valid low-end /10 value."""
        result = await tp_create_workout(
            date_str="2026-03-01", sport="Run", title="Bad",
            duration_minutes=30, rpe=-1,
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_create_without_duration_or_structure(self):
        """Should fail if no duration, simplified structure, or raw structure provided."""
        result = await tp_create_workout(
            date_str="2026-03-01", sport="Run", title="No Duration",
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_create_with_structured_workout_serialises(self):
        """Raw structured_workout should be serialized unchanged for POST."""
        structured_workout = {
            "structure": [],
            "polyline": [],
            "primaryLengthMetric": "duration",
            "primaryIntensityMetric": "percentOfFtp",
            "primaryIntensityTargetOrRange": "range",
        }
        create_response = APIResponse(
            success=True,
            data={"workoutId": 7005, "title": "Structured Raw", "workoutDay": "2026-03-01T00:00:00"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=create_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_create_workout(
                date_str="2026-03-01",
                sport="Bike",
                title="Structured Raw",
                structured_workout=structured_workout,
            )

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert json.loads(payload["structure"]) == structured_workout

    @pytest.mark.asyncio
    async def test_create_rejects_both_structure_inputs(self):
        """Simplified structure and raw structured_workout cannot be combined."""
        result = await tp_create_workout(
            date_str="2026-03-01",
            sport="Bike",
            title="Conflict",
            structure={"steps": [{"name": "WU", "duration_seconds": 60, "intensity_min": 50, "intensity_max": 60}]},
            structured_workout={"structure": []},
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "Provide only one of structure or structured_workout" in result["message"]

    @pytest.mark.asyncio
    async def test_create_rejects_invalid_structured_workout(self):
        """Raw structured_workout should be validated before POST."""
        result = await tp_create_workout(
            date_str="2026-03-01",
            sport="Bike",
            title="Bad Structured Raw",
            structured_workout={"structure": []},
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "structured_workout" in result["message"]


class TestUpdateWorkout:
    """Tests for tp_update_workout."""

    @pytest.mark.asyncio
    async def test_update_merges_with_existing(self):
        """Update should GET existing, merge updates, then PUT."""
        existing = {
            "workoutId": 1001,
            "title": "Original",
            "workoutDay": "2026-03-01T00:00:00",
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", title="Updated Title")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["title"] == "Updated Title"
        # Original fields preserved
        assert put_payload["workoutTypeFamilyId"] == 3

    @pytest.mark.asyncio
    async def test_update_keeps_hidden(self):
        """The TrainingPeaks isHidden field should be preserved if not explicitly updated."""
        existing = {
            "workoutId": 1001,
            "title": "Original",
            "workoutDay": "2026-03-01T00:00:00",
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
            "isHidden": False,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", sport="Bike")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutTypeFamilyId"] == 2
        assert put_payload["workoutTypeValueId"] == 2
        assert put_payload["isHidden"] is False

    @pytest.mark.asyncio
    async def test_update_hidden(self):
        """is_hidden should update the TrainingPeaks isHidden field."""
        existing = {
            "workoutId": 1001,
            "title": "Original",
            "workoutDay": "2026-03-01T00:00:00",
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
            "isHidden": False,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", is_hidden=True)

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["isHidden"] is True

    @pytest.mark.asyncio
    async def test_update_sport_changes_ids(self):
        """Changing sport should update family and type IDs."""
        existing = {
            "workoutId": 1001,
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", sport="Bike")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutTypeFamilyId"] == 2
        assert put_payload["workoutTypeValueId"] == 2

    @pytest.mark.asyncio
    async def test_update_subtype_sets_subtype_field_only(self):
        """subtype_id should set workoutSubTypeId and leave workoutTypeValueId untouched (#81)."""
        existing = {
            "workoutId": 1001,
            "workoutTypeFamilyId": 1,
            "workoutTypeValueId": 1,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", subtype_id=2)

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutSubTypeId"] == 2
        # Main sport type must not be overwritten by the subtype
        assert put_payload["workoutTypeValueId"] == 1
        assert put_payload["workoutTypeFamilyId"] == 1

    @pytest.mark.asyncio
    async def test_update_sport_and_subtype_together(self):
        """Passing both sport and subtype_id should set all three type fields correctly (#81)."""
        existing = {
            "workoutId": 1001,
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", sport="Swim", subtype_id=2)

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutTypeFamilyId"] == 1
        assert put_payload["workoutTypeValueId"] == 1
        assert put_payload["workoutSubTypeId"] == 2

    @pytest.mark.asyncio
    async def test_update_allows_zero_rpe(self):
        """RPE 0 should be accepted when updating workouts."""
        existing = {"workoutId": 1001, "title": "Recovery"}
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", rpe=0)

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["rpe"] == 0

    @pytest.mark.asyncio
    async def test_update_date_only_sets_midnight(self):
        """Date-only updates should keep the existing midnight behavior."""
        existing = {"workoutId": 1001, "workoutDay": "2026-03-01T00:00:00"}
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", date="2026-04-14")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutDay"] == "2026-04-14T00:00:00"

    @pytest.mark.asyncio
    async def test_update_date_only_preserves_existing_planned_start_time(self):
        """Date-only updates should move an existing planned start to the new day."""
        existing = {
            "workoutId": 1001,
            "workoutDay": "2026-03-01T00:00:00",
            "startTimePlanned": "2026-03-01T16:45:00",
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", date="2026-04-14")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutDay"] == "2026-04-14T00:00:00"
        assert put_payload["startTimePlanned"] == "2026-04-14T16:45:00"

    @pytest.mark.asyncio
    async def test_update_datetime_preserves_time(self):
        """Datetime updates should forward the scheduled time to TrainingPeaks."""
        existing = {
            "workoutId": 1001,
            "workoutDay": "2026-03-01T00:00:00",
            "startTimePlanned": "2026-03-01T09:30:00",
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(workout_id="1001", date="2026-04-14T16:45:00")

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["workoutDay"] == "2026-04-14T00:00:00"
        assert put_payload["startTimePlanned"] == "2026-04-14T16:45:00"

    @pytest.mark.asyncio
    async def test_update_with_structure_serialises(self):
        """Simplified structure should be converted to TP wire format for PUT."""
        existing = {"workoutId": 1001}
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)
        structure = {
            "primaryIntensityMetric": "percentOfFtp",
            "steps": [
                {
                    "name": "WU",
                    "duration_seconds": 600,
                    "intensity_min": 40,
                    "intensity_max": 55,
                    "intensityClass": "warmUp",
                },
                {
                    "name": "Main",
                    "duration_seconds": 1200,
                    "intensity_min": 85,
                    "intensity_max": 95,
                    "intensityClass": "active",
                },
                {
                    "name": "CD",
                    "duration_seconds": 600,
                    "intensity_min": 40,
                    "intensity_max": 55,
                    "intensityClass": "coolDown",
                },
            ],
        }

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(
                workout_id="1001",
                structure=structure,
            )

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert isinstance(put_payload["structure"], str)
        parsed = json.loads(put_payload["structure"])
        assert "structure" in parsed
        assert "polyline" in parsed
        assert abs(put_payload["totalTimePlanned"] - 40.0 / 60.0) < 0.01
        # Exact IF/TSS values with swap guard (issue #41)
        assert put_payload["tssPlanned"] == pytest.approx(39.6, abs=0.1)
        assert put_payload["ifPlanned"] == pytest.approx(0.771, abs=0.001)
        assert put_payload["ifPlanned"] < 1
        assert put_payload["tssPlanned"] > 1

    @pytest.mark.asyncio
    async def test_update_with_structure_explicit_duration_and_tss_override(self):
        """Explicit duration and TSS should win over derived structure values."""
        existing = {
            "workoutId": 1001,
            "ifPlanned": 0.91,
        }
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)
        structure = {
            "steps": [
                {
                    "name": "WU",
                    "duration_seconds": 600,
                    "intensity_min": 50,
                    "intensity_max": 60,
                    "intensityClass": "warmUp",
                },
            ],
        }

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(
                workout_id="1001",
                duration_minutes=90,
                tss_planned=77,
                structure=structure,
            )

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert put_payload["totalTimePlanned"] == 90 / 60.0
        assert put_payload["tssPlanned"] == 77
        assert "ifPlanned" not in put_payload

    @pytest.mark.asyncio
    async def test_update_with_invalid_structure_returns_validation_error(self):
        """Invalid simplified structure should fail before PUT."""
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock()
            mock_instance.put = AsyncMock()
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(
                workout_id="1001",
                structure={"structure": [{"type": "step"}]},
            )

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        mock_instance.get.assert_not_called()
        mock_instance.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_with_structured_workout_serialises(self):
        """Raw structured_workout should be serialized unchanged for PUT."""
        existing = {"workoutId": 1001}
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)
        structured_workout = {
            "structure": [],
            "polyline": [],
            "primaryLengthMetric": "duration",
            "primaryIntensityMetric": "percentOfFtp",
            "primaryIntensityTargetOrRange": "range",
        }

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_update_workout(
                workout_id="1001",
                structured_workout=structured_workout,
            )

        assert result["success"] is True
        put_payload = mock_instance.put.call_args[1]["json"]
        assert json.loads(put_payload["structure"]) == structured_workout

    @pytest.mark.asyncio
    async def test_update_rejects_both_structure_inputs(self):
        """Simplified structure and raw structured_workout cannot be combined."""
        result = await tp_update_workout(
            workout_id="1001",
            structure={"steps": [{"name": "WU", "duration_seconds": 60, "intensity_min": 50, "intensity_max": 60}]},
            structured_workout={"structure": []},
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "Provide only one of structure or structured_workout" in result["message"]

    @pytest.mark.asyncio
    async def test_update_rejects_invalid_structured_workout(self):
        """Raw structured_workout should be validated before PUT."""
        result = await tp_update_workout(
            workout_id="1001",
            structured_workout={"structure": []},
        )
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "structured_workout" in result["message"]


class TestDeleteWorkout:
    """Tests for tp_delete_workout."""

    @pytest.mark.asyncio
    async def test_delete_success(self):
        delete_response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.delete = AsyncMock(return_value=delete_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_delete_workout("1001")

        assert result["success"] is True
        mock_instance.delete.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_invalid_id(self):
        result = await tp_delete_workout("abc")
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"


class TestCopyWorkout:
    """Tests for tp_copy_workout."""

    @pytest.mark.asyncio
    async def test_copy_preserves_structure(self):
        """Copy should preserve structure, description, sport type."""
        source = {
            "workoutId": 1001,
            "title": "Source Workout",
            "workoutTypeFamilyId": 2,
            "workoutTypeValueId": 2,
            "totalTimePlanned": 1.5,
            "tssPlanned": 80,
            "description": "Test desc",
            "coachComments": "Coach says...",
            "structure": '{"structure": []}',
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2001, "title": "Source Workout"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        assert result["copied_from"] == 1001
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["workoutDay"] == "2026-04-01T00:00:00"
        assert payload["workoutTypeFamilyId"] == 2
        assert payload["totalTimePlanned"] == 1.5
        assert payload["tssPlanned"] == 80
        assert payload["description"] == "Test desc"
        assert payload["coachComments"] == "Coach says..."
        assert "structure" in payload

    @pytest.mark.asyncio
    async def test_copy_does_not_copy_actual_data(self):
        """Copy should not include actual/completed data."""
        source = {
            "workoutId": 1001,
            "title": "Done",
            "workoutTypeFamilyId": 3,
            "workoutTypeValueId": 3,
            "totalTimePlanned": 1.0,
            "totalTime": 0.95,
            "tssActual": 75,
            "completed": True,
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2002})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert "totalTime" not in payload
        assert "tssActual" not in payload
        assert "completed" not in payload

    @pytest.mark.asyncio
    async def test_copy_shifts_start_time_planned_to_target_date(self):
        """Copy should shift startTimePlanned to the target date, preserving time-of-day."""
        source = {
            "workoutId": 1001,
            "title": "Morning Ride",
            "workoutTypeFamilyId": 2,
            "workoutTypeValueId": 2,
            "startTimePlanned": "2026-03-15T07:30:00",
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2004, "title": "Morning Ride"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["startTimePlanned"] == "2026-04-01T07:30:00"

    @pytest.mark.asyncio
    async def test_copy_without_start_time_planned_omits_field(self):
        """Copy should not set startTimePlanned when source has none."""
        source = {
            "workoutId": 1001,
            "title": "No Time Workout",
            "workoutTypeFamilyId": 2,
            "workoutTypeValueId": 2,
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2005, "title": "No Time Workout"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        assert "startTimePlanned" not in payload

    @pytest.mark.asyncio
    async def test_copy_preserves_raw_start_time_planned_on_parse_failure(self):
        """When startTimePlanned cannot be parsed, raw value is preserved rather than silently dropped."""
        source = {
            "workoutId": 1001,
            "title": "Weird Time Workout",
            "workoutTypeFamilyId": 2,
            "workoutTypeValueId": 2,
            "startTimePlanned": "not-a-datetime",
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2006, "title": "Weird Time Workout"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        # Raw value preserved, not silently dropped
        assert payload["startTimePlanned"] == "not-a-datetime"

    @pytest.mark.asyncio
    async def test_copy_preserves_utc_offset_in_start_time_planned(self):
        """When startTimePlanned carries a UTC offset, the offset is preserved on the new date.

        The TP API returns naive datetimes in practice, so DST re-localisation is not
        performed. This test documents the intended fixed-offset behaviour.
        """
        source = {
            "workoutId": 1001,
            "title": "Offset Workout",
            "workoutTypeFamilyId": 2,
            "workoutTypeValueId": 2,
            "startTimePlanned": "2026-03-15T07:30:00+02:00",
        }
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2007, "title": "Offset Workout"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_copy_workout("1001", "2026-04-01")

        assert result["success"] is True
        payload = mock_instance.post.call_args[1]["json"]
        # Date shifted; fixed offset carried over (TP API uses naive times so no DST risk)
        assert payload["startTimePlanned"] == "2026-04-01T07:30:00+02:00"

    @pytest.mark.asyncio
    async def test_copy_with_title_override(self):
        source = {"workoutId": 1001, "title": "Old", "workoutTypeFamilyId": 3, "workoutTypeValueId": 3}
        get_response = APIResponse(success=True, data=source)
        post_response = APIResponse(success=True, data={"workoutId": 2003, "title": "New Title"})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            await tp_copy_workout("1001", "2026-04-01", title="New Title")

        payload = mock_instance.post.call_args[1]["json"]
        assert payload["title"] == "New Title"


class TestWorkoutComments:
    """Tests for workout comment tools."""

    @pytest.mark.asyncio
    async def test_get_comments_success(self):
        comments_data = [
            {"id": 1, "comment": "Great workout!", "isCoach": True},
            {"id": 2, "comment": "Thanks coach", "isCoach": False},
        ]
        response = APIResponse(success=True, data={"workoutId": 1001, "workoutComments": comments_data})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_comments("1001")

        assert result["count"] == 2
        assert len(result["comments"]) == 2
        mock_instance.get.assert_called_once_with("/fitness/v6/athletes/123/workouts/1001")

    @pytest.mark.asyncio
    async def test_get_comments_empty(self):
        response = APIResponse(success=True, data={"workoutId": 1001, "workoutComments": []})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_comments("1001")

        assert result["count"] == 0
        assert "No comments" in result.get("message", "")

    @pytest.mark.asyncio
    async def test_add_comment_success(self):
        post_response = APIResponse(success=True, data=None)
        comments_data = [{"id": 1, "comment": "Nice ride!", "isCoach": False}]
        get_response = APIResponse(
            success=True, data={"workoutId": 1001, "workoutComments": comments_data}
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_add_workout_comment("1001", "Nice ride!")

        assert result["success"] is True
        assert result["count"] == 1
        assert result["comments"] == comments_data
        payload = mock_instance.post.call_args[1]["json"]
        assert payload["value"] == "Nice ride!"
        mock_instance.get.assert_called_once_with("/fitness/v6/athletes/123/workouts/1001")

    @pytest.mark.asyncio
    async def test_add_comment_get_fails_gracefully(self):
        post_response = APIResponse(success=True, data=None)
        get_response = APIResponse(success=False, error_code=ErrorCode.API_ERROR, message="timeout")

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.post = AsyncMock(return_value=post_response)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_add_workout_comment("1001", "Nice ride!")

        assert result["success"] is True
        assert result["comments"] == []
        assert result["count"] == 0
        assert result["comments_fetch_failed"] is True

    @pytest.mark.asyncio
    async def test_add_empty_comment_rejected(self):
        result = await tp_add_workout_comment("1001", "")
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"


class TestWorkoutNote:
    """Tests for tp_get_workout_note and tp_set_workout_note."""

    @pytest.mark.asyncio
    async def test_get_note_success(self):
        response = APIResponse(
            success=True,
            data={"note": "Felt strong today", "dateTimeUpdatedUtc": "2026-03-01T10:00:00Z"},
        )

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_note("1001")

        assert result["note"] == "Felt strong today"
        assert result["workout_id"] == "1001"
        assert result["updated_at"] == "2026-03-01T10:00:00Z"
        mock_instance.get.assert_called_once_with("/fitness/v6/workouts/1001/privateWorkoutNote")

    @pytest.mark.asyncio
    async def test_get_note_empty(self):
        response = APIResponse(success=True, data={})

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_note("1001")

        assert result["note"] == ""
        assert result["updated_at"] is None

    @pytest.mark.asyncio
    async def test_get_note_auth_failure(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=None)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_note("1001")

        assert result["isError"] is True
        assert result["error_code"] == "AUTH_INVALID"

    @pytest.mark.asyncio
    async def test_get_note_api_error(self):
        response = APIResponse(success=False, error_code=ErrorCode.API_ERROR, message="Server error")

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_get_workout_note("1001")

        assert result["isError"] is True
        assert result["error_code"] == "API_ERROR"

    @pytest.mark.asyncio
    async def test_get_note_invalid_id(self):
        result = await tp_get_workout_note("abc")
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"

    @pytest.mark.asyncio
    async def test_set_note_success(self):
        response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.put = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_set_workout_note("1001", "Hard session, legs heavy")

        assert result["success"] is True
        assert result["note"] == "Hard session, legs heavy"
        assert result["workout_id"] == "1001"
        mock_instance.put.assert_called_once_with(
            "/fitness/v6/workouts/1001/privateWorkoutNote",
            json={"note": "Hard session, legs heavy"},
        )

    @pytest.mark.asyncio
    async def test_set_note_clear(self):
        response = APIResponse(success=True, data=None)

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.put = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_set_workout_note("1001", "")

        assert result["success"] is True
        assert result["note"] == ""
        payload = mock_instance.put.call_args[1]["json"]
        assert payload["note"] == ""

    @pytest.mark.asyncio
    async def test_set_note_auth_failure(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=None)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_set_workout_note("1001", "some note")

        assert result["isError"] is True
        assert result["error_code"] == "AUTH_INVALID"

    @pytest.mark.asyncio
    async def test_set_note_api_error(self):
        response = APIResponse(success=False, error_code=ErrorCode.API_ERROR, message="Server error")

        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.put = AsyncMock(return_value=response)
            mock_client.return_value.__aenter__.return_value = mock_instance

            result = await tp_set_workout_note("1001", "some note")

        assert result["isError"] is True
        assert result["error_code"] == "API_ERROR"

    @pytest.mark.asyncio
    async def test_set_note_invalid_id(self):
        result = await tp_set_workout_note("abc", "note")
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"


class TestStructureShapeErrorsOnWritePath:
    """Wire-format / malformed `structure` must fail validation before any API call."""

    WIRE_LIST = [
        {
            "type": "step",
            "length": {"value": 1, "unit": "repetition"},
            "steps": [
                {
                    "name": "Warm up",
                    "type": "step",
                    "length": {"value": 600, "unit": "second"},
                    "targets": [{"minValue": 40, "maxValue": 55}],
                    "intensityClass": "warmUp",
                }
            ],
            "begin": 0,
            "end": 600,
        }
    ]

    @pytest.mark.asyncio
    async def test_create_with_wire_list_returns_validation_error(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_create_workout(
                date_str="2026-03-01",
                sport="Bike",
                title="Wire",
                structure=self.WIRE_LIST,
            )

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "wire format" in result["message"]
        assert "structured_workout" in result["message"]
        assert "duration_seconds" in result["message"]
        mock_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_with_wire_list_as_json_string_returns_validation_error(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_create_workout(
                date_str="2026-03-01",
                sport="Bike",
                title="Wire",
                structure=json.dumps(self.WIRE_LIST),
            )

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "wire format" in result["message"]
        mock_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_with_object_missing_steps_returns_validation_error(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_create_workout(
                date_str="2026-03-01",
                sport="Bike",
                title="No steps",
                structure={"primaryIntensityMetric": "percentOfFtp"},
            )

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "'steps'" in result["message"]
        mock_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_with_wire_list_returns_validation_error(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_update_workout(workout_id="1001", structure=self.WIRE_LIST)

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "wire format" in result["message"]
        assert "structured_workout" in result["message"]
        mock_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_with_object_missing_steps_returns_validation_error(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_update_workout(workout_id="1001", structure={"steps_": []})

        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "'steps'" in result["message"]


class TestUpdateDescriptionMode:
    """description_mode='append' adds to the existing description; default replaces."""

    async def _update(self, existing_description, **kwargs):
        existing = {"workoutId": 1001, "title": "Easy run"}
        if existing_description is not None:
            existing["description"] = existing_description
        get_response = APIResponse(success=True, data=existing)
        put_response = APIResponse(success=True, data=None)
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance
            result = await tp_update_workout(workout_id="1001", **kwargs)
        assert result["success"] is True
        return mock_instance.put.call_args[1]["json"]

    @pytest.mark.asyncio
    async def test_default_replaces(self):
        payload = await self._update("Old text.", description="New text.")
        assert payload["description"] == "New text."

    @pytest.mark.asyncio
    async def test_explicit_replace(self):
        payload = await self._update("Old text.", description="New text.", description_mode="replace")
        assert payload["description"] == "New text."

    @pytest.mark.asyncio
    async def test_append_separates_with_blank_line(self):
        payload = await self._update("Old text.", description="Debrief: felt good.", description_mode="append")
        assert payload["description"] == "Old text.\n\nDebrief: felt good."

    @pytest.mark.asyncio
    async def test_append_strips_trailing_whitespace_before_separator(self):
        payload = await self._update("Old text.\n\n", description="More.", description_mode="append")
        assert payload["description"] == "Old text.\n\nMore."

    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [None, "", "   \n"])
    async def test_append_to_empty_is_just_the_new_text(self, existing):
        payload = await self._update(existing, description="Fresh.", description_mode="append")
        assert payload["description"] == "Fresh."

    @pytest.mark.asyncio
    async def test_append_without_description_leaves_it_alone(self):
        payload = await self._update("Old text.", title="Renamed", description_mode="append")
        assert payload["description"] == "Old text."
        assert payload["title"] == "Renamed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("nothing", ["", "   ", "\n\n", " \t\n "])
    async def test_appending_nothing_leaves_the_description_untouched(self, nothing):
        payload = await self._update("Old text.", description=nothing, description_mode="append")
        assert payload["description"] == "Old text."

    @pytest.mark.asyncio
    async def test_appending_nothing_does_not_create_a_description(self):
        payload = await self._update(None, description="  ", description_mode="append")
        assert "description" not in payload

    @pytest.mark.asyncio
    async def test_replace_with_empty_text_still_clears_the_description(self):
        # Default mode is unchanged: an empty description replaces the text.
        payload = await self._update("Old text.", description="")
        assert payload["description"] == ""

    @pytest.mark.asyncio
    async def test_an_immediately_repeated_append_changes_nothing(self):
        first = await self._update("Old text.", description="New.", description_mode="append")
        second = await self._update(first["description"], description="New.", description_mode="append")
        assert second["description"] == "Old text.\n\nNew."

    @pytest.mark.asyncio
    async def test_a_late_repeat_still_adds_the_text_again(self):
        # Documents why the tool is still not marked idempotent.
        payload = await self._update("Old.\n\nNew.\n\nLater.", description="New.", description_mode="append")
        assert payload["description"] == "Old.\n\nNew.\n\nLater.\n\nNew."

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", [
        "Old text.\n\nLine 1\nLine 2",
        "Old text.\r\n\r\nLine 1\r\nLine 2\r\n",
        "Line 1\nLine 2",
    ])
    async def test_repeating_the_closing_paragraph_changes_nothing(self, saved):
        payload = await self._update(saved, description="Line 1\nLine 2\n", description_mode="append")
        assert payload["description"] == saved

    @pytest.mark.asyncio
    async def test_repeating_several_closing_paragraphs_changes_nothing(self):
        payload = await self._update("Old.\n\nA\n\nB", description="A\n\nB", description_mode="append")
        assert payload["description"] == "Old.\n\nA\n\nB"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("quoted", ["Warm up.\n\n5x1 km\nEasy", "Warm up. 5x1 km Easy"])
    async def test_quoted_old_text_is_not_added_twice(self, quoted):
        # Seen from a live LLM client: append with the old text plus the addition.
        payload = await self._update(
            "Warm up.\r\n\r\n5x1 km\r\nEasy\r\n",
            description=f"{quoted}\n\nOn a track.",
            description_mode="append",
        )
        assert payload["description"] == "Warm up.\r\n\r\n5x1 km\r\nEasy\n\nOn a track."

    @pytest.mark.asyncio
    async def test_appending_only_the_quoted_old_text_changes_nothing(self):
        payload = await self._update("Warm up.\n\nEasy\n", description="Warm up. Easy\n", description_mode="append")
        assert payload["description"] == "Warm up.\n\nEasy\n"

    @pytest.mark.asyncio
    async def test_a_partial_word_is_not_a_quote(self):
        payload = await self._update("Run", description="Running shoes", description_mode="append")
        assert payload["description"] == "Run\n\nRunning shoes"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", ["Run 15 km", "Warm up\n5 km", "5 km\n\nCool down"])
    async def test_text_that_only_looks_repeated_is_added(self, existing):
        payload = await self._update(existing, description="5 km", description_mode="append")
        assert payload["description"] == f"{existing}\n\n5 km"

    @pytest.mark.asyncio
    async def test_invalid_mode_is_rejected_before_any_api_call(self):
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            result = await tp_update_workout(workout_id="1001", description="x", description_mode="prepend")
        assert result["isError"] is True
        assert result["error_code"] == "VALIDATION_ERROR"
        assert "description_mode" in result["message"]
        mock_client.assert_not_called()


class TestUpdateChangeReport:
    """tp_update_workout reports what the save wrote and what TrainingPeaks stored."""

    STRUCTURE = {
        "steps": [
            {"name": "Warm Up", "duration_seconds": 600, "intensity_min": 40, "intensity_max": 55},
            {"name": "Tempo", "duration_seconds": 1200, "intensity_min": 80, "intensity_max": 90},
        ]
    }

    async def _update(self, existing, put_data=None, **kwargs):
        get_response = APIResponse(success=True, data=dict(existing))
        put_response = APIResponse(success=True, data=put_data)
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance
            result = await tp_update_workout(workout_id="1001", **kwargs)
        return result, mock_instance.put.call_args[1]["json"]

    def _planned_run(self, **extra):
        """A planned (not completed) run with a structure and explicit planned values."""
        base = {
            "workoutId": 1001,
            "title": "Tempo run",
            "description": "10 min easy, 20 min tempo.",
            "workoutDay": "2026-03-01T00:00:00",
            "structure": '{"structure": [{"type": "step"}], "polyline": []}',
            "totalTimePlanned": 1.7041666667,  # 102.25 min
            "distancePlanned": 20600.0,
            "tssPlanned": 108.0,
        }
        base.update(extra)
        return base

    # --- existing keys are untouched -------------------------------------------------

    @pytest.mark.asyncio
    async def test_existing_result_keys_are_unchanged(self):
        result, _ = await self._update({"workoutId": 1001, "title": "Old"}, title="New")
        assert result["success"] is True
        assert result["workout_id"] == 1001
        assert result["message"] == "Workout updated successfully."

    # --- changed ----------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_title_only_update_reports_just_the_title(self):
        result, _ = await self._update(self._planned_run(), title="Renamed")
        assert result["changed"] == ["title"]
        assert result["structure_changed"] is False
        assert result["has_structure"] is True
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_every_plain_field_written_is_listed_by_parameter_name(self):
        result, _ = await self._update(
            {"workoutId": 1001, "title": "Old"},
            sport="Run", subtype_id=5, title="New", description="Text", duration_minutes=60,
            distance_km=10, tss_planned=50, tags="a,b", athlete_comment="ok", coach_comment="go",
            feeling=3, rpe=4, is_hidden=True,
        )
        assert result["changed"] == [
            "sport", "subtype_id", "title", "description", "duration_minutes", "distance_km",
            "tss_planned", "tags", "athlete_comment", "coach_comment", "feeling", "rpe", "is_hidden",
        ]
        assert result["structure_changed"] is False
        assert result["has_structure"] is False

    @pytest.mark.asyncio
    async def test_no_fields_given_reports_nothing_changed(self):
        result, _ = await self._update({"workoutId": 1001, "title": "Old"})
        assert result["success"] is True
        assert result["changed"] == []

    @pytest.mark.asyncio
    async def test_append_is_marked(self):
        result, _ = await self._update(
            {"workoutId": 1001, "description": "Old."}, description="More.", description_mode="append",
        )
        assert result["changed"] == ["description (append)"]

    @pytest.mark.asyncio
    async def test_datetime_date_reports_the_start_time_too(self):
        result, payload = await self._update({"workoutId": 1001}, date="2026-04-14T16:45:00")
        assert result["changed"] == ["date", "start_time_planned"]
        assert payload["startTimePlanned"] == "2026-04-14T16:45:00"

    @pytest.mark.asyncio
    async def test_date_only_move_reports_the_start_time_it_carried_along(self):
        result, payload = await self._update(
            {"workoutId": 1001, "startTimePlanned": "2026-03-01T07:15:00"}, date="2026-03-03",
        )
        assert result["changed"] == ["date", "start_time_planned (moved with date)"]
        assert payload["startTimePlanned"] == "2026-03-03T07:15:00"

    @pytest.mark.asyncio
    async def test_date_only_without_a_start_time_reports_only_the_date(self):
        result, payload = await self._update({"workoutId": 1001}, date="2026-03-03")
        assert result["changed"] == ["date"]
        assert "startTimePlanned" not in payload

    @pytest.mark.asyncio
    async def test_appending_nothing_is_not_reported_as_a_change_and_does_not_warn(self):
        result, payload = await self._update(self._planned_run(), description="  ", description_mode="append")
        assert result["changed"] == []
        assert "warnings" not in result
        assert payload["description"] == self._planned_run()["description"]

    @pytest.mark.asyncio
    async def test_an_append_of_text_already_at_the_end_is_not_reported(self):
        existing = self._planned_run(description="Plan.\n\nDebrief: felt good.")
        result, payload = await self._update(existing, description="Debrief: felt good.", description_mode="append")
        assert payload["description"] == "Plan.\n\nDebrief: felt good."
        assert result["changed"] == []
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_an_append_that_quotes_the_old_text_reports_only_the_addition_once(self):
        existing = self._planned_run(description="Plan.")
        result, payload = await self._update(
            existing, description="Plan.\n\nOn a track.", description_mode="append",
        )
        assert payload["description"] == "Plan.\n\nOn a track."
        assert result["changed"] == ["description (append)"]

    # --- structure --------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_structure_alone_reports_the_values_it_derived(self):
        result, payload = await self._update(self._planned_run(ifPlanned=0.9), structure=self.STRUCTURE)
        assert result["changed"] == [
            "duration_minutes (from structure)", "tss_planned (from structure)", "structure",
            "if_planned (from structure)",
        ]
        assert result["structure_changed"] is True
        assert result["has_structure"] is True
        # Planned values the caller did not send were overwritten from the structure
        # (600 s + 1200 s = 30 min) ...
        assert payload["totalTimePlanned"] == pytest.approx(0.5)
        assert payload["tssPlanned"] == pytest.approx(30.2, abs=0.1)
        # ... while distance, which is never derived, is left alone and not listed.
        assert payload["distancePlanned"] == 20600.0

    @pytest.mark.asyncio
    async def test_structure_with_explicit_values_reports_them_as_given(self):
        result, payload = await self._update(
            self._planned_run(ifPlanned=0.9),
            structure=self.STRUCTURE, duration_minutes=102.25, distance_km=20.6, tss_planned=108,
        )
        assert result["changed"] == [
            "duration_minutes", "distance_km", "tss_planned", "structure", "if_planned (cleared)",
        ]
        assert "ifPlanned" not in payload
        assert payload["tssPlanned"] == 108

    @pytest.mark.asyncio
    async def test_native_structured_workout_counts_as_a_structure_change(self):
        native = {
            "structure": [], "polyline": [], "primaryLengthMetric": "duration",
            "primaryIntensityMetric": "percentOfFtp", "primaryIntensityTargetOrRange": "range",
        }
        result, payload = await self._update({"workoutId": 1001, "title": "Old"}, structured_workout=native)
        assert result["structure_changed"] is True
        assert result["has_structure"] is True
        assert result["changed"] == ["structure"]
        assert json.loads(payload["structure"]) == native

    # --- description without structure ------------------------------------------------

    @pytest.mark.asyncio
    async def test_description_change_on_a_planned_structured_workout_warns(self):
        result, payload = await self._update(self._planned_run(), description="15 min easy, 20 min tempo.")
        assert result["success"] is True
        assert result["changed"] == ["description"]
        assert result["structure_changed"] is False
        assert result["has_structure"] is True
        assert len(result["warnings"]) == 1
        assert "no structure was sent" in result["warnings"][0]
        # The save itself is unchanged: the old structure is sent back as it was.
        assert payload["structure"] == self._planned_run()["structure"]

    @pytest.mark.asyncio
    async def test_appending_to_a_planned_structured_workout_warns_too(self):
        result, _ = await self._update(self._planned_run(), description="Note.", description_mode="append")
        assert "no structure was sent" in result["warnings"][0]

    @pytest.mark.asyncio
    async def test_no_warning_when_the_structure_is_sent_with_the_description(self):
        result, _ = await self._update(
            self._planned_run(), description="10 min easy, 20 min tempo.", structure=self.STRUCTURE,
        )
        assert result["structure_changed"] is True
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_no_warning_without_a_structure_on_the_workout(self):
        existing = self._planned_run()
        del existing["structure"]
        result, _ = await self._update(existing, description="New text.")
        assert result["has_structure"] is False
        assert "warnings" not in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize("done", [{"completed": True}, {"totalTime": 1.65}])
    async def test_no_warning_on_a_completed_workout(self, done):
        result, _ = await self._update(self._planned_run(**done), description="Debrief: felt good.")
        assert result["has_structure"] is True
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_no_warning_for_a_title_only_change(self):
        result, _ = await self._update(self._planned_run(), title="Renamed")
        assert "warnings" not in result

    # --- planned values TrainingPeaks stored ------------------------------------------

    @pytest.mark.asyncio
    async def test_planned_check_unavailable_when_the_save_returns_nothing(self):
        result, _ = await self._update(self._planned_run(), put_data=None, title="Renamed")
        assert result["planned_check"] == "unavailable"
        assert "planned_values_changed" not in result
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_planned_check_unavailable_when_the_response_has_no_planned_fields(self):
        result, _ = await self._update(self._planned_run(), put_data={"workoutId": 1001}, title="Renamed")
        assert result["planned_check"] == "unavailable"

    @pytest.mark.asyncio
    async def test_planned_check_unchanged_when_values_come_back_as_sent(self):
        stored = self._planned_run(title="Renamed", totalTimePlanned=1.70417)  # rounding only
        result, _ = await self._update(self._planned_run(), put_data=stored, title="Renamed")
        assert result["planned_check"] == "unchanged"
        assert "planned_values_changed" not in result
        assert "warnings" not in result

    @pytest.mark.asyncio
    async def test_planned_check_reports_values_trainingpeaks_recomputed(self):
        # A title-only save after which TrainingPeaks holds recomputed distance and TSS.
        stored = self._planned_run(title="Renamed", distancePlanned=21784.0, tssPlanned=111.59)
        result, payload = await self._update(self._planned_run(), put_data=stored, title="Renamed")

        assert payload["distancePlanned"] == 20600.0  # what was sent: the values as they were
        assert result["success"] is True
        assert result["changed"] == ["title"]
        assert result["planned_check"] == "changed"
        assert result["planned_values_changed"] == {
            "distance_km": {"sent": 20.6, "stored": 21.784},
            "tss_planned": {"sent": 108.0, "stored": 111.59},
        }
        assert len(result["warnings"]) == 1
        assert "distance_km 20.6 -> 21.784" in result["warnings"][0]
        assert "tss_planned 108.0 -> 111.59" in result["warnings"][0]

    @pytest.mark.asyncio
    async def test_planned_check_reports_a_value_that_appeared_or_vanished(self):
        existing = self._planned_run()
        del existing["distancePlanned"]
        stored = self._planned_run(tssPlanned=None)  # distance appeared, TSS cleared
        result, _ = await self._update(existing, put_data=stored, title="Renamed")
        assert result["planned_values_changed"] == {
            "distance_km": {"sent": None, "stored": 20.6},
            "tss_planned": {"sent": 108.0, "stored": None},
        }

    @pytest.mark.asyncio
    async def test_explicit_values_overridden_by_trainingpeaks_are_reported(self):
        stored = self._planned_run(distancePlanned=21000.0)
        result, _ = await self._update(self._planned_run(), put_data=stored, distance_km=20.6)
        assert result["changed"] == ["distance_km"]
        assert result["planned_values_changed"] == {"distance_km": {"sent": 20.6, "stored": 21.0}}

    @pytest.mark.asyncio
    async def test_both_warnings_can_appear_together(self):
        stored = self._planned_run(tssPlanned=120.0)
        result, _ = await self._update(self._planned_run(), put_data=stored, description="Changed text.")
        assert len(result["warnings"]) == 2

    # --- errors are untouched ---------------------------------------------------------

    @pytest.mark.asyncio
    async def test_failed_save_returns_the_error_without_a_report(self):
        get_response = APIResponse(success=True, data=self._planned_run())
        put_response = APIResponse(success=False, error_code=ErrorCode.API_ERROR, message="API error: 500")
        with patch("tp_mcp.tools.workouts.TPClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.ensure_athlete_id = AsyncMock(return_value=123)
            mock_instance.get = AsyncMock(return_value=get_response)
            mock_instance.put = AsyncMock(return_value=put_response)
            mock_client.return_value.__aenter__.return_value = mock_instance
            result = await tp_update_workout(workout_id="1001", title="Renamed")
        assert result == {"isError": True, "error_code": "API_ERROR", "message": "API error: 500"}

    @pytest.mark.asyncio
    async def test_a_fault_in_the_report_never_makes_a_saved_update_look_failed(self):
        with patch("tp_mcp.tools.workouts._update_report", side_effect=RuntimeError("boom")):
            result, payload = await self._update(self._planned_run(), title="Renamed")
        assert payload["title"] == "Renamed"  # the save went out
        assert result == {
            "success": True,
            "workout_id": 1001,
            "message": "Workout updated successfully.",
        }

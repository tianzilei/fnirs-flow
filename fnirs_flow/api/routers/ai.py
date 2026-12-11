"""AI-assisted draft Flow endpoints."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from fnirs_flow.ai.provider_config import AIProviderConfigError, read_provider_file, save_provider_file
from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.models import (
    AIAtomParameterAdvice,
    AIAtomParameterRequest,
    AIDraftEnvelope,
    AIDraftFlow,
    AIDraftValidation,
    AIEndpointTestRequest,
    AIEndpointTestResult,
    AIParticipantAdvice,
    AIParticipantMappingRequest,
    AIProviderCatalog,
    AITaskEventCoverage,
    ConfirmAIDraftRequest,
    GenerateAIDraftRequest,
)
from fnirs_flow.api.router_dependencies import bind_router_context, current_store
from fnirs_flow.application.data_use_cases import resolve_project_data_path

router = APIRouter(dependencies=[Depends(bind_router_context)])


def _store() -> Any:
    return current_store()


def _sanitize_ai_settings(body: dict[str, Any]) -> dict[str, Any]:
    settings = body.get("ai_settings")
    if not isinstance(settings, dict):
        return {}
    sanitized: dict[str, Any] = {}
    for key in ("provider_id", "provider", "base_url", "model", "organization", "project"):
        value = str(settings.get(key, "")).strip()
        if value:
            sanitized[key] = value
    for key in ("temperature", "max_tokens", "timeout_seconds"):
        numeric_value = settings.get(key)
        if isinstance(numeric_value, int | float):
            sanitized[key] = numeric_value
    sanitized["api_key_present"] = bool(settings.get("api_key_present")) or bool(
        str(settings.get("api_key", "")).strip()
    )
    sanitized["mode"] = str(settings.get("mode", "template")).strip() or "template"
    return sanitized


def _draft_generation_inputs(body: dict[str, Any], ai_settings: dict[str, Any]) -> dict[str, Any]:
    assumptions = list(body.get("assumptions") or [])
    user_confirmations = list(body.get("user_confirmations") or [])
    model_name = str(ai_settings.get("model") or body.get("model", "api_template"))
    external_flow: dict[str, Any] | None = None
    if ai_settings.get("mode") == "openai-compatible":
        if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("FNIRS_FLOW_ALLOW_EXTERNAL_AI_IN_TESTS"):
            ai_settings["provider_status"] = "disabled_in_tests"
            return {"assumptions": assumptions, "user_confirmations": user_confirmations,
                    "model_name": model_name, "ai_settings": ai_settings, "external_flow": external_flow}
        from fnirs_flow.ai.openai_compatible import (
            AIProviderError,
            AIProviderNotConfigured,
            generate_openai_compatible_flow,
        )
        try:
            generated = generate_openai_compatible_flow(
                scenario=str(body.get("scenario", "task")), study_name=str(body.get("study_name", "")),
                data_format=str(body.get("data_format", "snirf")),
                conditions=[str(item) for item in body.get("conditions") or []], settings=ai_settings,
                **({"model_conditions": body["model_conditions"]} if "model_conditions" in body else {}),
                research_intent=str(body.get("research_intent", "")),
                assumptions=assumptions, user_confirmations=user_confirmations,
            )
        except ValueError as exc:
            raise api_error(422, "AI_FLOW_TEMPLATE_UNSUPPORTED", str(exc), "ai_draft", recoverable=True,
                            suggested_action="Choose a supported data format and analysis scenario.") from exc
        except AIProviderNotConfigured as exc:
            raise api_error(422, "AI_PROVIDER_NOT_CONFIGURED", str(exc), "ai_draft", recoverable=True,
                            suggested_action="Import a provider JSON and select a model in AI Settings.") from exc
        except AIProviderError as exc:
            raise api_error(502, "AI_PROVIDER_REQUEST_FAILED", str(exc), "ai_draft", recoverable=True,
                            suggested_action="Test the selected endpoint and model in AI Settings.") from exc
        else:
            external_flow = generated.get("flow") if isinstance(generated.get("flow"), dict) else None
            ai_settings.update(generated.get("settings") or {})
            ai_settings.pop("direct_import", None)
            if generated.get("usage"):
                ai_settings["usage"] = generated["usage"]
            model_name = str(ai_settings.get("model") or model_name)
            if external_flow is not None:
                external_flow.setdefault("metadata", {}).setdefault("ai_generation", {})["settings"] = ai_settings
    return {"assumptions": assumptions, "user_confirmations": user_confirmations, "model_name": model_name,
            "ai_settings": ai_settings, "external_flow": external_flow}


def _generate_template_flow(body: dict[str, Any], draft_inputs: dict[str, Any]) -> dict[str, Any]:
    from fnirs_flow.ai.draft_generator import generate_draft_flow
    try:
        flow = generate_draft_flow(
            body.get("scenario", "task"), study_name=body.get("study_name", ""),
            data_format=body.get("data_format", "snirf"), conditions=body.get("conditions"),
            model_conditions=body.get("model_conditions"),
            model_name=draft_inputs["model_name"], assumptions=draft_inputs["assumptions"],
            user_confirmations=draft_inputs["user_confirmations"],
        )
    except ValueError as exc:
        raise api_error(422, "INVALID_SCENARIO", str(exc), "ai_draft", recoverable=True,
                        suggested_action=("Use task or resting_state, or add the missing MethodAtom templates "
                                          "and input bindings.")) from exc
    if draft_inputs["ai_settings"]:
        flow.setdefault("metadata", {}).setdefault("ai_generation", {})["settings"] = draft_inputs["ai_settings"]
    return cast(dict[str, Any], flow)


@router.get("/api/ai/provider", response_model=AIProviderCatalog)
async def get_ai_provider_configuration() -> AIProviderCatalog:
    try:
        config = await run_in_threadpool(read_provider_file)
        return config.catalog()
    except AIProviderConfigError as exc:
        raise api_error(422, "AI_PROVIDER_NOT_CONFIGURED", str(exc), "ai_settings", recoverable=True,
                        suggested_action="Import a valid provider JSON in AI Settings.") from exc


@router.post(
    "/api/ai/provider",
    response_model=AIProviderCatalog,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object", "required": ["providers"]}}},
        },
    },
)
async def import_ai_provider_configuration(request: Request) -> AIProviderCatalog:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Send the provider file as application/json")
    try:
        return await run_in_threadpool(save_provider_file, await request.body())
    except AIProviderConfigError as exc:
        raise api_error(422, "INVALID_AI_PROVIDER_FILE", str(exc), "ai_settings", recoverable=True,
                        suggested_action="Check the JSON format and try importing again.") from exc


@router.post("/api/ai/test-endpoint", response_model=AIEndpointTestResult)
async def test_ai_endpoint(body: AIEndpointTestRequest) -> dict[str, Any]:
    from fnirs_flow.ai.openai_compatible import (
        AIProviderError,
        AIProviderNotConfigured,
        test_openai_compatible_endpoint,
    )

    try:
        return await run_in_threadpool(test_openai_compatible_endpoint, body.model_dump())
    except AIProviderNotConfigured as exc:
        raise api_error(422, "AI_PROVIDER_NOT_CONFIGURED", str(exc), "ai_endpoint_test", recoverable=True,
                        suggested_action="Choose a provider and model from the imported JSON.") from exc
    except AIProviderError as exc:
        raise api_error(502, "AI_ENDPOINT_TEST_FAILED", str(exc), "ai_endpoint_test", recoverable=True,
                        suggested_action="Retry after correcting the provider issue.") from exc


@router.post("/api/ai/draft-flow", response_model=AIDraftFlow)
async def generate_ai_draft_endpoint(body: GenerateAIDraftRequest) -> dict[str, Any]:
    payload = body.model_dump(exclude_none=True)
    ai_settings = _sanitize_ai_settings(payload)
    draft_inputs = await run_in_threadpool(_draft_generation_inputs, payload, ai_settings)
    return draft_inputs["external_flow"] or _generate_template_flow(payload, draft_inputs)


@router.get("/api/projects/{project_id}/ai/task-events", response_model=AITaskEventCoverage)
async def read_ai_task_events(project_id: str) -> AITaskEventCoverage:
    from fnirs_flow.application.task_events import read_task_event_coverage

    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return await run_in_threadpool(read_task_event_coverage, store, project_id)


def _bind_draft_task_events(store: Any, project_id: str, payload: dict[str, Any]) -> None:
    from fnirs_flow.application.task_events import read_task_event_coverage

    coverage = read_task_event_coverage(store, project_id)
    if not coverage.recordings:
        return
    labels = {item.name: item.recordings for item in coverage.labels}
    planned = list(dict.fromkeys(label.strip() for label in payload["conditions"] if label.strip()))
    inconsistent = [name for name, count in labels.items() if count != coverage.recordings]
    unknown = [name for name in planned if name not in labels]
    if coverage.unreadable_recordings or inconsistent or unknown or len(planned) < 2 or len(labels) > 64:
        raise api_error(
            422, "TASK_DRAFT_EVENTS_INCOMPATIBLE",
            "The task draft needs two planned conditions and matching event labels across the recordings.",
            "ai_draft", recoverable=True,
            suggested_action="Review the recorded labels and event tables before generating the draft.",
        )
    payload["conditions"] = planned
    payload["model_conditions"] = [*planned, *(name for name in labels if name not in planned)]


def _draft_task_event_errors(store: Any, project_id: str, draft: dict[str, Any]) -> list[str]:
    from fnirs_flow.application.task_events import read_task_event_coverage

    if (draft.get("data_semantics") or {}).get("branch") == "vendor_processed_hb":
        return []
    atoms = draft.get("flow_atoms") or []
    design = next((atom.get("config") or {} for atom in atoms if atom.get("operation") == "study_design"), None)
    if design is None or not any(atom.get("operation") == "build_design_matrix" for atom in atoms):
        return []
    coverage = read_task_event_coverage(store, project_id)
    if not coverage.recordings:
        return []
    design = {**design, **(draft.get("study_design") or {})}
    excluded = {label for label in (design.get("excluded_event_conditions") or []) if isinstance(label, str)}
    modeled = {
        label for item in (design.get("conditions") or [])
        if isinstance(label := item.get("name") if isinstance(item, dict) else item, str)
    }
    observed = {label.name: label.recordings for label in coverage.labels if label.name not in excluded}
    unexpected = sorted(set(observed) - modeled)
    missing = sorted(name for name in modeled if observed.get(name) != coverage.recordings)
    errors = []
    if coverage.unreadable_recordings:
        errors.append(f"Read the event tables for {coverage.unreadable_recordings} recordings before applying.")
    if unexpected:
        errors.append(f"Recorded labels absent from the draft model: {', '.join(unexpected)}. Regenerate the draft.")
    if missing:
        errors.append(f"Draft labels absent from some recordings: {', '.join(missing)}. Check the planned conditions.")
    return errors


@router.post("/api/projects/{project_id}/ai/draft-flow")
async def generate_ai_draft_for_project_endpoint(project_id: str, body: GenerateAIDraftRequest) -> dict[str, Any]:
    store = _store()
    initial = store.get_flow_state(project_id)
    if initial is None:
        raise HTTPException(status_code=404, detail="Project not found")
    current_flow, starting_version = initial
    semantics = current_flow.get("data_semantics") or {}
    payload = body.model_dump(exclude_none=True)
    if (semantics.get("branch") == "vendor_processed_hb"
            or store.get_project_state(project_id).get("dataset_id") == "vendor-processed-hb"):
        payload["data_format"] = "vendor_processed_hb"
    else:
        payload["data_format"] = body.data_format.strip().casefold()
    if body.scenario == "task" and payload["data_format"] in {"snirf", "bids-snirf"}:
        await run_in_threadpool(_bind_draft_task_events, store, project_id, payload)
    ai_settings = _sanitize_ai_settings(payload)
    draft_inputs = await run_in_threadpool(_draft_generation_inputs, payload, ai_settings)
    flow = draft_inputs["external_flow"] or _generate_template_flow(payload, draft_inputs)
    flow["metadata"]["ai_generation"]["base_flow_version"] = starting_version
    if not store.save_draft(project_id, flow):
        raise HTTPException(status_code=404, detail="Project not found")
    return {"status": "draft_pending", "flow_id": flow.get("flow_id"),
            "ai_generation": flow.get("metadata", {}).get("ai_generation"), "imported_to_flow": False,
            "message": "Draft saved. Validate and review it before applying."}


@router.get("/api/projects/{project_id}/ai/draft", response_model=AIDraftEnvelope)
async def get_ai_draft_endpoint(project_id: str) -> dict[str, Any]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    draft = store.get_draft(project_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="No pending draft")
    return {"status": "draft_exists", "draft": draft}


@router.post("/api/projects/{project_id}/ai/validate-draft", response_model=AIDraftValidation)
async def validate_ai_draft_endpoint(project_id: str) -> dict[str, Any]:
    from fnirs_flow.validation.api import validate_flow
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    draft = store.get_draft(project_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="No pending draft to validate")
    report = validate_flow(draft)
    if not report.errors:
        report.errors.extend(await run_in_threadpool(_draft_task_event_errors, store, project_id, draft))
        report.readiness = report.derive_readiness()
    return {"status": "draft_validated", "flow_id": draft.get("flow_id"), "valid": len(report.errors) == 0,
            "errors": report.errors, "warnings": report.warnings,
            "risks": [{"risk_id": r.risk_id, "code": r.code, "severity": r.severity, "domain": r.domain,
                       "message": r.message, "suggested_action": r.suggested_action} for r in report.risks],
            "readiness": report.readiness}


@router.post("/api/projects/{project_id}/ai/confirm-draft")
async def confirm_ai_draft_endpoint(
    project_id: str, body: ConfirmAIDraftRequest | None = None,
) -> dict[str, Any]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")

    def review(draft: dict[str, Any]) -> None:
        ai_generation = draft.get("metadata", {}).get("ai_generation", {})
        base_version = ai_generation.get("base_flow_version")
        current = store.get_flow_state(project_id)
        if (body and body.draft_id and body.draft_id != draft.get("flow_id")) or (
            base_version is not None and (current is None or current[1] != base_version)
        ):
            raise api_error(
                409, "AI_DRAFT_STALE", "The pending draft or saved Flow changed during review.",
                "ai_draft_review", recoverable=True, suggested_action="Reload the pending draft or generate a new one.",
            )
        required = set(ai_generation.get("requires_user_confirmation", []))
        reviewed = list(dict.fromkeys(body.confirmed_parameters)) if body else []
        confirmed_by = body.confirmed_by.strip() if body else ""
        missing = sorted(required.difference(reviewed))
        if missing or not confirmed_by:
            detail = "All AI confirmation items and a human reviewer are required"
            if missing:
                detail += f". Missing: {', '.join(missing)}"
            raise api_error(422, "AI_CONFIRMATIONS_INCOMPLETE", detail, "ai_draft_review", recoverable=True,
                            suggested_action="Review every listed item and identify the human reviewer.")
        from fnirs_flow.validation.api import validate_flow

        errors = validate_flow(draft).errors or _draft_task_event_errors(store, project_id, draft)
        if errors:
            raise api_error(
                422, "AI_DRAFT_INVALID", f"The draft has Flow validation errors. {errors[0]}",
                "ai_draft_review", recoverable=True, suggested_action="Inspect the validation report.",
            )
        ai_generation.update({"confirmed_parameters": reviewed, "confirmed_by": confirmed_by,
                              "confirmed_at": datetime.now(timezone.utc).isoformat(), "not_used_for_execution": False})
    confirmed = store.confirm_draft(project_id, review=review)
    if confirmed is None:
        raise HTTPException(status_code=404, detail="No pending draft to confirm")
    ai_generation = confirmed.get("metadata", {}).get("ai_generation", {})
    return {"status": "draft_confirmed", "flow_id": confirmed.get("flow_id"),
            "confirmed_by": ai_generation.get("confirmed_by", ""),
            "confirmed_count": len(ai_generation.get("confirmed_parameters", []))}


@router.delete("/api/projects/{project_id}/ai/draft")
async def discard_ai_draft_endpoint(project_id: str) -> dict[str, str]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if not store.discard_draft(project_id):
        raise HTTPException(status_code=404, detail="No pending draft to discard")
    return {"status": "draft_discarded"}


_Advice = TypeVar("_Advice")


async def _request_advice(operation: Callable[..., _Advice], *args: Any, stage: str) -> _Advice:
    from csv import Error as CsvError

    from fnirs_flow.ai.openai_compatible import AIProviderError, AIProviderNotConfigured

    try:
        return await run_in_threadpool(operation, *args)
    except AIProviderNotConfigured as exc:
        raise api_error(422, "AI_PROVIDER_NOT_CONFIGURED", str(exc), stage, recoverable=True,
                        suggested_action="Select a model from the imported JSON in AI Settings.") from exc
    except AIProviderError as exc:
        raise api_error(502, "AI_SUGGESTION_FAILED", str(exc), stage, recoverable=True,
                        suggested_action="Refine the request or check the model in AI Settings.") from exc
    except (OSError, ValueError, CsvError) as exc:
        raise api_error(422, "AI_CONTEXT_INVALID", str(exc), stage, recoverable=True,
                        suggested_action="Check the selected inputs and try again.") from exc


@router.post("/api/projects/{project_id}/ai/participant-mapping", response_model=AIParticipantAdvice)
async def suggest_participant_mapping_endpoint(
    project_id: str, body: AIParticipantMappingRequest,
) -> AIParticipantAdvice:
    from fnirs_flow.application.ai_assistance import suggest_participant_mapping

    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")

    def advise() -> AIParticipantAdvice:
        path, _ = resolve_project_data_path(
            store, project_id, body.path, label="Participant table path", must_be_file=True,
        )
        return suggest_participant_mapping(path, body)

    return await _request_advice(advise, stage="ai_participant_mapping")


@router.post("/api/projects/{project_id}/ai/atom-parameters", response_model=AIAtomParameterAdvice)
async def suggest_atom_parameters_endpoint(project_id: str, body: AIAtomParameterRequest) -> AIAtomParameterAdvice:
    from fnirs_flow.application.ai_assistance import suggest_atom_parameters

    if _store().get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return await _request_advice(suggest_atom_parameters, body, stage="ai_atom_parameters")

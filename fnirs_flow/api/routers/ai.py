"""AI-assisted draft Flow endpoints."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import BoundedSemaphore
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from fnirs_flow.ai.parameter_contract import populate_parameter_reviews
from fnirs_flow.ai.provider_config import (
    AIProviderConfigError,
    provider_import_schema,
    read_provider_file,
    save_provider_file,
    validate_provider_import,
)
from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.models import (
    AIAtomParameterAdvice,
    AIAtomParameterRequest,
    AIDraftConfirmed,
    AIDraftEnvelope,
    AIDraftFlow,
    AIDraftPending,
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
from fnirs_flow.application.errors import ProjectRevisionConflictError
from fnirs_flow.flow.empty_markers import normalize_empty_markers
from fnirs_flow.flow.operation_parameters import canonical_operation, resolve_operation
from fnirs_flow.flow.serialization import load_canonical_flow
from fnirs_flow.validation.api import validate_flow

router = APIRouter(dependencies=[Depends(bind_router_context)])
_Advice = TypeVar("_Advice")
_AI_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="fnirs-ai")
_AI_SLOTS = BoundedSemaphore(4)
_AI_REQUEST_DEADLINE_SECONDS = 125
_PROVIDER_BODY = {
    "requestBody": {"required": True, "content": {"application/json": {"schema": provider_import_schema()}}},
}


async def _run_ai(operation: Callable[..., _Advice], *args: Any) -> _Advice:
    if not _AI_SLOTS.acquire(blocking=False):
        raise api_error(429, "AI_BUSY", "All AI request slots are busy.", "ai_provider", recoverable=True,
                        suggested_action="Retry after another AI request finishes.")
    try:
        queued = _AI_WORKERS.submit(operation, *args)
    except Exception:
        _AI_SLOTS.release()
        raise
    queued.add_done_callback(lambda _: _AI_SLOTS.release())
    try:
        return await asyncio.wait_for(asyncio.wrap_future(queued), timeout=_AI_REQUEST_DEADLINE_SECONDS)
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise api_error(504, "AI_PROVIDER_TIMEOUT", "The AI request deadline expired.", "ai_provider",
                        recoverable=True, suggested_action="Retry with a shorter request or a faster model.") from exc


def _store() -> Any:
    return current_store()


def _sanitize_ai_settings(body: dict[str, Any]) -> dict[str, Any]:
    settings = body.get("ai_settings")
    if not isinstance(settings, dict):
        return {}
    return {key: str(settings.get(key, "")).strip() for key in ("mode", "provider_id", "model")}


def _draft_generation_inputs(body: dict[str, Any], ai_settings: dict[str, Any]) -> dict[str, Any]:
    assumptions = list(body.get("assumptions") or [])
    user_confirmations = list(body.get("user_confirmations") or [])
    external_flow: dict[str, Any] | None = None
    if ai_settings.get("mode") == "openai-compatible":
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
            settings = dict(generated.get("settings") or {})
            settings.pop("direct_import", None)
            if generated.get("usage"):
                settings["usage"] = generated["usage"]
            if not external_flow:
                raise api_error(502, "AI_PROVIDER_REQUEST_FAILED", "The provider supplied no usable draft.",
                                "ai_draft", recoverable=True, suggested_action="Check the model response.")
            external_flow.setdefault("metadata", {}).setdefault("ai_generation", {})["settings"] = settings
    return {"assumptions": assumptions, "user_confirmations": user_confirmations, "external_flow": external_flow}


def _generate_template_flow(body: dict[str, Any], draft_inputs: dict[str, Any]) -> dict[str, Any]:
    from fnirs_flow.ai.draft_generator import generate_draft_flow
    try:
        flow = generate_draft_flow(
            body.get("scenario", "task"), study_name=body.get("study_name", ""),
            data_format=body.get("data_format", "snirf"), conditions=body.get("conditions"),
            model_conditions=body.get("model_conditions"),
            assumptions=draft_inputs["assumptions"],
            user_confirmations=draft_inputs["user_confirmations"],
        )
    except ValueError as exc:
        raise api_error(422, "INVALID_SCENARIO", str(exc), "ai_draft", recoverable=True,
                        suggested_action=("Use task or resting_state, or add the missing MethodAtom templates "
                                          "and input bindings.")) from exc
    return flow


@router.get("/api/ai/provider", response_model=AIProviderCatalog)
async def get_ai_provider_configuration() -> AIProviderCatalog:
    try:
        config = await run_in_threadpool(read_provider_file)
        return config.catalog()
    except AIProviderConfigError as exc:
        raise api_error(422, "AI_PROVIDER_NOT_CONFIGURED", str(exc), "ai_settings", recoverable=True,
                        suggested_action="Import a valid provider JSON in AI Settings.") from exc


async def _read_provider_import(
    request: Request, operation: Callable[[bytes], AIProviderCatalog],
) -> AIProviderCatalog:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Send the provider file as application/json")
    try:
        return await run_in_threadpool(operation, await request.body())
    except AIProviderConfigError as exc:
        raise api_error(422, "INVALID_AI_PROVIDER_FILE", str(exc), "ai_settings", recoverable=True,
                        suggested_action="Check the JSON format and try importing again.") from exc


@router.post("/api/ai/provider", response_model=AIProviderCatalog, openapi_extra=_PROVIDER_BODY)
async def import_ai_provider_configuration(request: Request) -> AIProviderCatalog:
    return await _read_provider_import(request, save_provider_file)


@router.post("/api/ai/provider/preview", response_model=AIProviderCatalog, openapi_extra=_PROVIDER_BODY)
async def preview_ai_provider_configuration(request: Request) -> AIProviderCatalog:
    return await _read_provider_import(request, lambda raw: validate_provider_import(raw).catalog())


@router.post("/api/ai/test-endpoint", response_model=AIEndpointTestResult)
async def test_ai_endpoint(body: AIEndpointTestRequest) -> dict[str, Any]:
    from fnirs_flow.ai.openai_compatible import (
        AIProviderError,
        AIProviderNotConfigured,
        test_openai_compatible_endpoint,
    )

    try:
        return await _run_ai(test_openai_compatible_endpoint, body.model_dump())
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
    draft_inputs = await _run_ai(_draft_generation_inputs, payload, ai_settings)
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
    # Apply the compiler's project > study-design Atom > matrix precedence.
    declaration = next((
        atom.get("config") or {} for atom in atoms
        if (atom.get("operation") or atom.get("atom_type")) == "study_design"
    ), {})
    design = {**declaration, **(draft.get("study_design") or {})}
    models = []
    for atom in atoms:
        config = atom.get("config") or {}
        operation = resolve_operation(atom.get("operation"), config, atom.get("atom_type"))
        if canonical_operation(operation) != "build_design_matrix":
            continue
        declared = design.get("conditions") or []
        names = [item.get("name", "") if isinstance(item, dict) else item for item in declared]
        conditions = names or config.get("conditions") or []
        if not conditions:
            continue
        excluded = design.get("excluded_event_conditions", config.get("excluded_event_conditions")) or []
        models.append(({str(name).strip() for name in conditions}, {str(name).strip() for name in excluded}))
    if not models:
        return []
    coverage = read_task_event_coverage(store, project_id)
    if not coverage.recordings:
        return []
    errors = []
    if coverage.unreadable_recordings:
        errors.append(f"Read the event tables for {coverage.unreadable_recordings} recordings before applying.")
    for modeled, excluded_labels in models:
        observed = {label.name: label.recordings for label in coverage.labels if label.name not in excluded_labels}
        unexpected = sorted(set(observed) - modeled)
        missing = sorted(name for name in modeled if observed.get(name) != coverage.recordings)
        if unexpected:
            errors.append(
                f"Recorded labels absent from the draft model: {', '.join(unexpected)}. Regenerate the draft."
            )
        if missing:
            errors.append(
                f"Draft labels absent from some recordings: {', '.join(missing)}. Check the planned conditions."
            )
    return errors


@router.post(
    "/api/projects/{project_id}/ai/draft-flow",
    response_model=AIDraftPending,
    responses={409: {"description": "The project changed while the candidate was being prepared."}},
)
async def generate_ai_draft_for_project_endpoint(project_id: str, body: GenerateAIDraftRequest) -> dict[str, Any]:
    store = _store()
    initial = store.get_draft_source(project_id)
    if initial is None:
        raise HTTPException(status_code=404, detail="Project not found")
    current_flow, starting_version, starting_revision, dataset_id = initial
    semantics = current_flow.get("data_semantics") or {}
    payload = body.model_dump(exclude_none=True)
    if semantics.get("branch") == "vendor_processed_hb" or dataset_id == "vendor-processed-hb":
        payload["data_format"] = "vendor_processed_hb"
    else:
        payload["data_format"] = body.data_format.strip().casefold()
    if body.scenario == "task" and payload["data_format"] in {"snirf", "bids-snirf"}:
        await run_in_threadpool(_bind_draft_task_events, store, project_id, payload)
    ai_settings = _sanitize_ai_settings(payload)
    draft_inputs = await _run_ai(_draft_generation_inputs, payload, ai_settings)
    flow = draft_inputs["external_flow"] or _generate_template_flow(payload, draft_inputs)
    return await run_in_threadpool(_save_pending_draft, store, project_id, flow, starting_version, starting_revision)


def _save_pending_draft(
    store: Any, project_id: str, flow: dict[str, Any], starting_version: str, starting_revision: int,
) -> dict[str, Any]:
    _prepare_draft_review(flow)
    generation = flow["metadata"]["ai_generation"]
    generation["base_flow_version"] = starting_version
    try:
        if not store.save_draft(project_id, flow, base_revision=starting_revision):
            raise HTTPException(status_code=404, detail="Project not found")
    except ProjectRevisionConflictError as exc:
        raise api_error(
            409, "AI_DRAFT_STALE", "The project changed while the candidate was being prepared.",
            "ai_draft", recoverable=True, suggested_action="Reopen AI Assist to review the pending draft or try again.",
        ) from exc
    return {"status": "draft_pending", "flow_id": flow.get("flow_id"),
            "ai_generation": flow.get("metadata", {}).get("ai_generation"), "imported_to_flow": False,
            "message": "Draft saved. Validate and review it before applying."}


def _prepare_draft_review(draft: dict[str, Any], *, refresh: bool = False) -> None:
    try:
        populate_parameter_reviews(draft, refresh=refresh)
    except ValueError as exc:
        raise api_error(
            422, "AI_DRAFT_INVALID", str(exc), "ai_draft_review", recoverable=True,
            suggested_action="Review a draft with a shorter confirmation list or fewer parameter changes.",
        ) from exc


@router.post(
    "/api/projects/{project_id}/ai/review-saved-flow",
    response_model=AIDraftPending,
    responses={409: {"description": "The supplied ETag or project revision is stale."}},
)
async def review_saved_ai_flow_endpoint(project_id: str, if_match: str = Header()) -> dict[str, Any]:
    store = _store()
    initial = store.get_draft_source(project_id)
    if initial is None:
        raise HTTPException(status_code=404, detail="Project not found")
    flow, version, revision, _ = initial
    if if_match != f'"{version}"':
        raise api_error(
            409, "AI_DRAFT_STALE", "The saved Flow changed in another editor.",
            "ai_draft_review", recoverable=True, suggested_action="Reload the saved Flow and review it again.",
        )
    generation = (flow.get("metadata") or {}).get("ai_generation")
    if not isinstance(generation, dict) or not any(
        generation.get(key) is not None for key in ("base_flow_version", "confirmed_flow_sha256")
    ):
        raise api_error(
            422, "AI_REVIEW_UNAVAILABLE", "The saved Flow has no project AI draft review to renew.",
            "ai_draft_review", recoverable=True, suggested_action="Generate a new candidate in AI Assist.",
        )
    flow["flow_id"] = f"draft-review-{uuid.uuid4().hex[:8]}"
    generation.pop("confirmed_flow_sha256", None)
    generation.update(confirmed_parameters=[], confirmed_by="", confirmed_at="", not_used_for_execution=True)
    _prepare_draft_review(flow, refresh=True)
    return await run_in_threadpool(_save_pending_draft, store, project_id, flow, version, revision)


@router.get("/api/projects/{project_id}/ai/draft", response_model=AIDraftEnvelope)
async def get_ai_draft_endpoint(project_id: str) -> dict[str, Any]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    draft = store.get_draft(project_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="No pending draft")
    _prepare_draft_review(draft)
    return {"status": "draft_exists", "draft": draft}


@router.post("/api/projects/{project_id}/ai/validate-draft", response_model=AIDraftValidation)
async def validate_ai_draft_endpoint(project_id: str) -> dict[str, Any]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    draft = store.get_draft(project_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="No pending draft to validate")
    _prepare_draft_review(draft)
    report = validate_flow(draft)
    if not report.errors:
        report.errors.extend(await run_in_threadpool(_draft_task_event_errors, store, project_id, draft))
        report.readiness = report.derive_readiness()
    valid = report.is_valid and not any(
        risk.severity == "fatal" and risk.code != "AI_CONFIRMATION_REQUIRED" for risk in report.risks
    )
    return {"status": "draft_validated", "flow_id": draft.get("flow_id"), "valid": valid,
            "errors": report.errors, "warnings": report.warnings,
            "risks": [{"risk_id": r.risk_id, "code": r.code, "severity": r.severity, "domain": r.domain,
                       "message": r.message, "suggested_action": r.suggested_action} for r in report.risks],
            "readiness": report.readiness}


@router.post(
    "/api/projects/{project_id}/ai/confirm-draft",
    response_model=AIDraftConfirmed,
    responses={409: {"description": "The draft or its saved base Flow changed during review."}},
)
async def confirm_ai_draft_endpoint(
    project_id: str, body: ConfirmAIDraftRequest,
) -> dict[str, Any]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")

    def review(draft: dict[str, Any]) -> None:
        ai_generation = (draft.get("metadata") or {}).get("ai_generation")
        if not isinstance(ai_generation, dict):
            raise api_error(
                422, "AI_DRAFT_INVALID", "The draft has no AI review metadata.",
                "ai_draft_review", recoverable=True, suggested_action="Generate a new candidate in AI Assist.",
            )
        base_version = ai_generation.get("base_flow_version")
        current = store.get_flow_state(project_id)
        if body.draft_id != draft.get("flow_id") or (
            base_version is not None and (current is None or current[1] != base_version)
        ):
            raise api_error(
                409, "AI_DRAFT_STALE", "The pending draft or saved Flow changed during review.",
                "ai_draft_review", recoverable=True, suggested_action="Reload the pending draft or generate a new one.",
            )
        _prepare_draft_review(draft)
        required = set(ai_generation.get("requires_user_confirmation", []))
        reviewed = list(dict.fromkeys(body.confirmed_parameters))
        confirmed_by = body.confirmed_by.strip()
        if set(reviewed) - required:
            raise api_error(
                422, "AI_CONFIRMATIONS_UNEXPECTED", "The review contains items outside this draft's confirmation list.",
                "ai_draft_review", recoverable=True, suggested_action="Reload the draft and review its listed items.",
            )
        missing = sorted(required.difference(reviewed))
        if missing or not confirmed_by:
            detail = "All AI confirmation items and a human reviewer are required"
            if missing:
                detail += f". Missing: {', '.join(missing)}"
            raise api_error(422, "AI_CONFIRMATIONS_INCOMPLETE", detail, "ai_draft_review", recoverable=True,
                            suggested_action="Review every listed item and identify the human reviewer.")
        ai_generation.update({"confirmed_parameters": reviewed, "confirmed_by": confirmed_by,
                              "confirmed_at": datetime.now(timezone.utc).isoformat()})
        errors = []
        try:
            ai_generation["confirmed_flow_sha256"] = load_canonical_flow(
                normalize_empty_markers(draft)
            ).ai_confirmation_digest()
        except ValueError as exc:
            errors.append(str(exc))
        report = validate_flow(draft)
        errors = report.errors or errors or [risk.message for risk in report.risks if risk.severity == "fatal"]
        if not errors:
            errors = _draft_task_event_errors(store, project_id, draft)
        if errors:
            raise api_error(
                422, "AI_DRAFT_INVALID", f"The draft has Flow validation errors. {errors[0]}",
                "ai_draft_review", recoverable=True, suggested_action="Inspect the validation report.",
            )

    confirmed = await run_in_threadpool(store.confirm_draft, project_id, review=review)
    if confirmed is None:
        raise HTTPException(status_code=404, detail="No pending draft to confirm")
    flow, version = confirmed
    ai_generation = flow.get("metadata", {}).get("ai_generation", {})
    return {"status": "draft_confirmed", "flow_id": flow.get("flow_id"), "flow": flow, "flow_version": version,
            "confirmed_by": ai_generation.get("confirmed_by", ""),
            "confirmed_count": len(ai_generation.get("confirmed_parameters", []))}


@router.delete(
    "/api/projects/{project_id}/ai/draft",
    responses={409: {"description": "The pending draft changed during review."}},
)
async def discard_ai_draft_endpoint(project_id: str, draft_id: str = Query(min_length=1)) -> dict[str, str]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")

    def check(draft: dict[str, Any]) -> None:
        if draft.get("flow_id") != draft_id:
            raise api_error(
                409, "AI_DRAFT_STALE", "The pending draft changed during review.",
                "ai_draft_review", recoverable=True, suggested_action="Reopen AI Assist to review the current draft.",
            )

    if not store.discard_draft(project_id, check=check):
        raise HTTPException(status_code=404, detail="No pending draft to discard")
    return {"status": "draft_discarded"}


async def _request_advice(operation: Callable[..., _Advice], *args: Any, stage: str) -> _Advice:
    from csv import Error as CsvError

    from fnirs_flow.ai.openai_compatible import AIProviderError, AIProviderNotConfigured

    try:
        return await _run_ai(operation, *args)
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

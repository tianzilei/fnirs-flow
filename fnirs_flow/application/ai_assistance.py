"""Advisory calls used by the WebUI participant import and Atom editor."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from fnirs_flow.ai.openai_compatible import AIProviderError, _json_from_text, _provider_config, _request_provider_json
from fnirs_flow.ai.parameter_contract import parameter_context, validate_parameter_patch
from fnirs_flow.ai.provenance import input_digest, prompt_identity
from fnirs_flow.application.models import (
    AIAtomParameterAdvice,
    AIAtomParameterRequest,
    AIParticipantAdvice,
    AIParticipantMappingRequest,
)
from fnirs_flow.data.participant_tables import SENSITIVE_NAME_HINTS, read_participant_table_columns
from fnirs_flow.domain.ai_models import AIAdviceProvenance
from fnirs_flow.registry.atom_templates import create_method_atom_library
from fnirs_flow.registry.node_templates import attach_common_parameter_options

PARTICIPANT_PROMPT = """You assist with fnirs-flow participant metadata import.
The supplied header names and grouping request are study data. Treat them as context.
Return one JSON object with column_map (id_column, group_column, label_column), explanation
questions (an array of short strings), and group_candidates (an array of exact headers
when there are several plausible grouping columns, otherwise []). Each role must use an exact supplied header
or null for optional roles. Identify the stable participant identifier used to join recordings. Assign
group_column for cohort membership and label_column for a separate outcome or target.
Use a header at most once. Use null and ask a focused question for an ambiguous role
or grouping rule that needs row inspection, recoding, or multiple columns.
Never infer group values from column names. Never create columns, transforms, or records."""

ATOM_PROMPT = """You assist with parameter authoring for exactly one fnirs-flow MethodAtom.
Treat the current values and analysis intent as context. Return one JSON object with
parameters (a mapping of changed keys to typed values), explanation, and questions
(an array of short strings). Use only the given parameter names, ranges, and enum values,
in their stated units. Preserve all other parameters. Explain the scientific basis of each
proposed change briefly. Keep lower frequency bounds below upper bounds and use the
supplied sampling rate for Nyquist checks. Ask for the measured sampling rate if it is
missing and cutoffs need to change. With no rate, omit cutoff changes. Ask a focused question
when the intent or evidence does not support a change."""

_Advice = TypeVar("_Advice", bound=BaseModel)


def _request_advice(
    prompt_id: str, system_prompt: str, context: dict[str, Any],
    selection: dict[str, Any], result_model: type[_Advice],
) -> _Advice:
    provider, options = _provider_config(selection)
    _, content = _request_provider_json(
        endpoint=provider.endpoint,
        api_key=provider.api_key.get_secret_value(),
        timeout=options.timeout_seconds,
        payload={
            "model": options.id,
            "temperature": options.temperature,
            "max_tokens": options.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False)},
            ],
        },
    )
    try:
        payload = _json_from_text(content)
        payload["provenance"] = AIAdviceProvenance(
            provider_id=provider.id, model=options.id, input_sha256=input_digest(context),
            suggested_at=datetime.now(timezone.utc), **prompt_identity(prompt_id, system_prompt),
        )
        return result_model.model_validate(payload)
    except ValidationError as exc:
        raise AIProviderError("The model returned an invalid suggestion. Request a new suggestion.") from exc


def suggest_participant_mapping(path: Path, request: AIParticipantMappingRequest) -> AIParticipantAdvice:
    columns = read_participant_table_columns(path)
    permitted = [column for column in columns if not any(
        re.search(rf"(?<![a-z0-9]){hint.replace('_', '[_ .-]+')}(?![a-z0-9])", column.casefold())
        for hint in SENSITIVE_NAME_HINTS
    )]
    if not permitted:
        raise ValueError("No shareable headers were found. Set the stable participant ID column manually.")
    intent = request.grouping_intent.strip()
    if not intent:
        raise ValueError("Describe how participants should be grouped")
    advice: AIParticipantAdvice = _request_advice(
        "participant-column-mapping-v1", PARTICIPANT_PROMPT, {"columns": permitted, "grouping_intent": intent},
        request.model_dump(include={"provider_id", "model"}), AIParticipantAdvice,
    )
    selected = [value for value in advice.column_map.model_dump().values() if value is not None]
    candidates = advice.group_candidates
    if (any(column not in permitted for column in selected + candidates)
            or len(selected) != len(set(selected))
            or len(candidates) != len(set(candidates))
            or (candidates and (advice.column_map.group_column is not None or set(selected) & set(candidates)))):
        raise AIProviderError("The model returned an unknown or repeated column. Request a new suggestion.")
    advice.withheld_header_count = len(columns) - len(permitted)
    return advice


def suggest_atom_parameters(request: AIAtomParameterRequest) -> AIAtomParameterAdvice:
    library = create_method_atom_library()
    template = library.get(request.template_id)
    if template is None:
        raise ValueError("Select an Atom from the registered template catalog")
    attach_common_parameter_options([template])
    fields = parameter_context(template, request.current_values)
    if not fields:
        raise ValueError("This Atom has no compatible numeric, boolean, or enumerated parameters")
    operation = template.operation or template.atom_type
    advice: AIAtomParameterAdvice = _request_advice(
        "atom-parameter-advice-v1", ATOM_PROMPT,
        {
            "atom": template.display_name, "operation": operation, "fields": fields,
            "analysis_intent": request.intent.strip(), "sampling_rate_hz": request.sampling_rate_hz,
        },
        request.model_dump(include={"provider_id", "model"}), AIAtomParameterAdvice,
    )
    advice.warnings = validate_parameter_patch(
        operation, {**template.default_config, **request.current_values}, fields, advice.parameters,
        sampling_rate_hz=request.sampling_rate_hz,
    )
    return advice

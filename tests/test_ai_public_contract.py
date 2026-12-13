"""Keep the public AI links, example and live HTTP schema aligned."""

import json
import re
from pathlib import Path

from fnirs_flow.api.app import app
from fnirs_flow.flow.serialization import load_canonical_flow

_ROOT = Path(__file__).resolve().parents[1]


def test_public_ai_guide_links_and_examples():
    documents = (
        "README.md",
        "ai_flow_generation_guide.md",
    )
    if (_ROOT / "docs/implementation").is_dir():
        documents += (
            "docs/specs/generative_ai_analysis_script_builder.md",
            "docs/implementation/generative_ai_prerelease_support_plan.md",
            "docs/implementation/IMPLEMENTATION_HANDOFF.md",
            "docs/implementation/current_progress_and_next_plan.md",
        )
    for name in documents:
        path = _ROOT / name
        content = path.read_text(encoding="utf-8")
        assert "docs/specs/ai_flow_generation_guide.md" not in content
        for url in re.findall(r"\]\(([^)]+(?:ai_flow_generation_guide\.md|task_glm_real\.json))\)", content):
            assert (path.parent / url).is_file(), (name, url)
    example = _ROOT / "configs/demo_task_glm_real.json"
    flow = json.loads(example.read_text(encoding="utf-8"))
    assert flow["schema_version"] == "0.2.0"
    assert load_canonical_flow(flow).flow_atoms
    canonical = _ROOT / "configs/vendor_processed_hb_flow.json"
    assert json.loads(canonical.read_text(encoding="utf-8"))["schema_version"] == "0.4.0"


def test_provider_json_and_draft_receipts_are_typed_in_openapi():
    schema = app.openapi()
    paths = schema["paths"]
    for method in ("/api/ai/provider", "/api/ai/provider/preview"):
        body = paths[method]["post"]["requestBody"]["content"]["application/json"]["schema"]
        provider = body["properties"]["providers"]["items"]
        assert {"endpoint", "api_key", "models"} <= set(provider["required"])
        assert provider["properties"]["api_key"]["writeOnly"] is True
        assert len(provider["properties"]["models"]["items"]["anyOf"]) == 2
    for method, name in (("draft-flow", "AIDraftPending"), ("confirm-draft", "AIDraftConfirmed")):
        response = paths[f"/api/projects/{{project_id}}/ai/{method}"]["post"]["responses"]["200"]
        assert response["content"]["application/json"]["schema"]["$ref"].endswith("/" + name)

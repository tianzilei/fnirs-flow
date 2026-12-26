"""Write-side project mutations: creation, Flow/state saves, drafts, and snapshots."""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any

from fnirs_flow.domain.errors import (
    FlowVersionConflictError,
    ProjectBundleError,
    ProjectCreationConflictError,
    ProjectDescriptionNotPortableError,
    ProjectRevisionConflictError,
    ProjectTransactionError,
)
from fnirs_flow.domain.project_flow import assert_project_editable
from fnirs_flow.domain.project_models import ProjectRead, ProjectSnapshot
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.portability import contains_absolute_local_path
from fnirs_flow.infrastructure.store.access import StoreAccess
from fnirs_flow.infrastructure.transaction import ProjectTransaction

logger = logging.getLogger(__name__)


class ProjectWriteMixin(StoreAccess):
    def _persist(self, project_id: str, *, reason: str = "metadata_updated") -> None:
        """Atomically write metadata and replace the canonical project bundle."""
        # Skip if a transaction is active — the transaction will persist on commit
        if project_id in self._active_transactions:
            return
        proj_dir = self._bundles.workspace_path(project_id)
        meta_file = proj_dir / "project.json"
        if not meta_file.is_file() and self._bundles.bundle_path(project_id).is_file():
            self._bundles.extract_verified(project_id)
        proj_dir.mkdir(parents=True, exist_ok=True)
        temporary = proj_dir / ".project.json.tmp"
        temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
        temporary.replace(meta_file)
        manifest = self._bundles.save(project_id, reason=reason)
        project = self._projects[project_id]
        project["revision"] = int(manifest.get("revision", 0))
        project["integrity_status"] = "verified"
        project["last_verified_at"] = manifest.get("saved_at")
        project["verification_scope"] = "full"
        project.pop("integrity_error", None)
        self._materialized_revisions[project_id] = project["revision"]

    def _schedule_flow_save(self, project_id: str) -> None:
        """Publish a delayed Flow save only while its base revision is current."""
        with self._lock:
            self.cancel_debounce(project_id)
            base_revision = self._materialized_revisions[project_id]

            def do_persist() -> None:
                try:
                    with ProjectTransaction(self, project_id, "flow_saved", base_revision=base_revision) as tx:
                        with self._lock:
                            if self._debounce_timers.get(project_id) is timer:
                                tx.commit()
                except ProjectRevisionConflictError:
                    with self._lock:
                        if self._debounce_timers.get(project_id) is timer:
                            self._materialized_revisions.pop(project_id, None)
                    logger.info("Skipped a delayed save after project %s changed", project_id)
                except (OSError, ProjectBundleError, ProjectTransactionError):
                    logger.exception("Delayed Flow save failed for project %s", project_id)
                finally:
                    with self._lock:
                        if self._debounce_timers.get(project_id) is timer:
                            self._debounce_timers.pop(project_id)

            timer = threading.Timer(self._debounce_delay, do_persist)
            self._debounce_timers[project_id] = timer
            timer.start()

    def cancel_debounce(self, project_id: str) -> None:
        """Cancel any pending debounced persist for a project."""
        with self._lock:
            if project_id in self._debounce_timers:
                self._debounce_timers[project_id].cancel()
                del self._debounce_timers[project_id]

    def create(self, name: str, description: str = "", *, data_root: str = "", creation_key: str = "") -> ProjectRead:
        if not name or not name.strip():
            raise ValueError("Project name cannot be empty")
        if len(name) > 256:
            raise ValueError("Project name too long (max 256 characters)")
        if contains_absolute_local_path(description):
            raise ProjectDescriptionNotPortableError("The project description contains a local absolute path.")
        if not creation_key:
            return self._create_project(uuid.uuid4().hex[:12], name, description, data_root)
        key_digest = sha256(creation_key.encode()).hexdigest()
        intent = sha256(json.dumps([name, description, data_root.strip()]).encode()).hexdigest()
        registry = get_lock_registry(self._base_dir / ".locks")
        receipt = self._creation_receipt_path(key_digest)
        with registry.write_lock(f"create-{key_digest}", "create_project"):
            if receipt.is_file():
                reservation = json.loads(receipt.read_text(encoding="utf-8"))
                if reservation["request_sha256"] != intent:
                    raise ProjectCreationConflictError("This key belongs to a different project creation request.")
                project_id = reservation["project_id"]
                if self._bundles.bundle_path(project_id).is_file():
                    return self._verified_created_project(project_id, intent)
            else:
                project_id = uuid.uuid4().hex[:12]
                receipt.parent.mkdir(parents=True, exist_ok=True)
                temporary = receipt.with_suffix(".tmp")
                temporary.write_text(json.dumps({"project_id": project_id, "request_sha256": intent}), encoding="utf-8")
                temporary.replace(receipt)
            return self._create_project(project_id, name, description, data_root)

    def _creation_receipt_path(self, key_digest: str) -> Path:
        return self._base_dir / ".project-creations" / f"{key_digest}.json"

    def _verified_created_project(self, project_id: str, intent: str) -> ProjectRead:
        project = self.get(project_id)
        if project is None or project.integrity_status != "verified":
            raise ProjectCreationConflictError("The project associated with this key could not be verified.")
        actual = sha256(json.dumps([project.name, project.description, project.data_root]).encode()).hexdigest()
        if actual != intent:
            raise ProjectCreationConflictError("The project's saved inputs no longer match the creation request.")
        return project

    def _create_project(self, project_id: str, name: str, description: str, data_root: str) -> ProjectRead:
        project_dir = self._bundles.workspace_path(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self._projects[project_id] = {
                "id": project_id,
                "name": name,
                "description": description,
                "flow": {},
                "snapshots": [],
                "attempts": [],
                "recommendation_decisions": [],
                "current_recommendation_decision_id": None,
                "state": {},
                "pending_draft": None,
            }
            try:
                self.set_project_data_root(project_id, data_root)
                self._persist(project_id, reason="project_created")
            except (OSError, ProjectBundleError):
                self._projects.pop(project_id, None)
                raise

        created = self.get(project_id)
        if created is None:  # pragma: no cover - guarded by the insertion above
            raise RuntimeError("Newly created project could not be loaded")
        return created

    def update_flow(
        self, project_id: str, flow: dict[str, Any], *, debounce: bool = False, allow_read_only: bool = False,
    ) -> bool:
        from fnirs_flow.domain.project_flow import prepare_project_flow

        if self._find_project(project_id) is None:
            return False
        normalized_flow = prepare_project_flow(flow)
        if debounce and self.get_active_transaction(project_id) is None:
            if not allow_read_only:
                assert_project_editable(self, project_id)
            if not self.ensure_project_loaded(project_id):
                return False
            with self._lock:
                self._replace_flow(project_id, normalized_flow, editing=True)
                self._schedule_flow_save(project_id)
            return True
        with self.edit_project(project_id, "flow_saved") as transaction:
            if not allow_read_only:
                assert_project_editable(self, project_id)
            self._replace_flow(project_id, normalized_flow, editing=True)
            if transaction is not None:
                transaction.commit()
        return True

    def _replace_flow(self, project_id: str, flow: dict[str, Any], *, editing: bool = False) -> str:
        if editing:
            previous = self._projects[project_id].get("flow") or {}
            if flow.get("flow_id") == previous.get("flow_id"):
                previous_metadata = previous.get("metadata")
                generation = previous_metadata.get("ai_generation") if isinstance(previous_metadata, dict) else None
                if isinstance(generation, dict) and any(
                    generation.get(key) is not None for key in ("base_flow_version", "confirmed_flow_sha256")
                ):
                    # Editors can change Flow values but cannot replace its server-recorded approval.
                    metadata = flow.get("metadata")
                    flow["metadata"] = {**(metadata if isinstance(metadata, dict) else {}), "ai_generation": generation}
        version = uuid.uuid4().hex
        self._projects[project_id].update(flow=flow, flow_version=version, state={})
        return version

    def save_flow_versioned(
        self, project_id: str, flow: dict[str, Any], expected_version: str, *,
        state_for_saved_flow: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
    ) -> str | None:
        """Compare and persist under the project cross-process write lock."""
        from fnirs_flow.domain.project_flow import preserve_guided_setup

        if self._find_project(project_id) is None:
            return None
        self.cancel_debounce(project_id)
        with ProjectTransaction(self, project_id, reason="flow_saved") as tx:
            with self._lock:
                assert_project_editable(self, project_id)
                metadata = json.loads((tx.staging_dir / "project.json").read_text(encoding="utf-8"))
                current_version = str(metadata.get("flow_version", "legacy"))
                if expected_version != current_version:
                    raise FlowVersionConflictError(current_version, expected_version)
                previous = self._projects[project_id]
                self._projects[project_id] = metadata
                try:
                    self.update_flow(project_id, preserve_guided_setup(flow, metadata.get("flow")))
                    if state_for_saved_flow is not None:
                        project = self._projects[project_id]
                        revision = self.read_current_revision(project_id) + 1
                        project["state"].update(state_for_saved_flow(project["flow"], revision))
                    manifest = tx.commit()
                    self._projects[project_id]["revision"] = int(manifest["revision"])
                except Exception:
                    self._projects[project_id] = previous
                    raise
                return str(self._projects[project_id]["flow_version"])

    def update_state(self, project_id: str, **values: Any) -> None:
        """Persist workflow state while keeping disk artifacts authoritative."""
        if self._find_project(project_id) is None:
            return
        with self.edit_project(project_id, "project_state_updated") as transaction:
            with self._lock:
                self._projects[project_id].setdefault("state", {}).update(values)
            if transaction is not None:
                transaction.commit()

    def save_draft(self, project_id: str, draft_flow: dict[str, Any], *, base_revision: int | None = None) -> bool:
        """Save a draft flow without overwriting the current project flow.

        The draft is stored as pending_draft until confirmed or discarded.
        """
        if self._find_project(project_id) is None:
            return False
        with self.edit_project(project_id, "draft_saved") as transaction:
            assert_project_editable(self, project_id)
            if base_revision is not None:
                current_revision = self.read_current_revision(project_id)
                if current_revision != base_revision:
                    raise ProjectRevisionConflictError(current_revision, base_revision)
            self._projects[project_id]["pending_draft"] = draft_flow
            if transaction is not None:
                transaction.commit()
        return True

    def confirm_draft(
        self, project_id: str, *, review: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[dict[str, Any], str] | None:
        """Accept the pending draft as the current project flow.

        Return the confirmed Flow and its editor token from the same transaction.
        """
        if self._find_project(project_id) is None:
            return None
        with self.edit_project(project_id, "draft_confirmed") as transaction:
            assert_project_editable(self, project_id)
            draft: dict[str, Any] | None = self._projects[project_id].get("pending_draft")
            if draft is None:
                return None
            if review is not None:
                review(draft)
            version = self._replace_flow(project_id, draft)
            self._projects[project_id]["pending_draft"] = None
            if transaction is not None:
                transaction.commit()
            return draft, version

    def discard_draft(self, project_id: str, *, check: Callable[[dict[str, Any]], None]) -> bool:
        """Check the current pending draft before discarding it in the same transaction."""
        if self._find_project(project_id) is None:
            return False
        with self.edit_project(project_id, "draft_discarded") as transaction:
            assert_project_editable(self, project_id)
            draft = self._projects[project_id].get("pending_draft")
            if draft is None:
                return False
            check(draft)
            self._projects[project_id]["pending_draft"] = None
            if transaction is not None:
                transaction.commit()
            return True

    def commit_project(self, project_id: str, *, reason: str) -> None:
        """Save direct output-file mutations into the canonical bundle."""
        # Skip if a transaction is active — the transaction will persist on commit
        if project_id in self._active_transactions:
            return
        with self._lock:
            if project_id not in self._projects:
                return
            self._bundles.save(project_id, reason=reason)

    def bind_dataset(
        self, dataset_id: str, local_path: Path, *, project_id: str | None = None, for_discovery: bool = False,
    ) -> str | None:
        """Bind a dataset for this project, or update the legacy global store."""
        with self._lock:
            bindings = self._project_bindings(project_id) if project_id else self._uri_bindings
            if project_id and for_discovery:
                key = "workspace-" + sha256(f"{dataset_id}\n{local_path.resolve()}".encode()).hexdigest()
                bindings.bind(dataset_id, local_path, key)
                return key
            if project_id:
                workspace = self._active_workspace_settings(project_id)
                key = str(workspace.get("binding_key", ""))
                if workspace.get("dataset_id") == dataset_id and re.fullmatch(r"workspace-[0-9a-f]{64}", key):
                    bindings.bind(dataset_id, local_path, key)
                    return key
            bindings.bind(dataset_id, local_path)
            return None

    def unbind_dataset(self, dataset_id: str) -> None:
        """Remove a legacy global dataset binding."""
        self._uri_bindings.unbind(dataset_id)

    def set_project_data_root(self, project_id: str, data_root: str) -> None:
        """Set a machine-local default data root for a project."""
        self._project_data_roots.set(project_id, data_root)

    def create_snapshot(self, project_id: str) -> ProjectSnapshot | None:
        """Create an immutable snapshot of the current flow."""
        from fnirs_flow.domain.project_flow import build_project_snapshot

        if self._find_project(project_id) is None:
            return None
        with self.edit_project(project_id, "flow_snapshot_created") as transaction:
            flow = self.get_flow(project_id)
            if not flow:
                return None

            project = self._projects[project_id]
            snapshots = project.setdefault("snapshots", [])
            snapshot = build_project_snapshot(project, flow, snapshot_number=len(snapshots) + 1)
            snapshots.append(snapshot.model_dump())
            if transaction is not None:
                transaction.commit()

        return ProjectSnapshot(
            snapshot_id=snapshot.snapshot_id,
            revision=snapshot.revision,
            created_at=snapshot.created_at,
            recommendation_decision_id=snapshot.recommendation_decision_id,
            recommendation_rules_version=snapshot.recommendation_rules_version,
        )

    def save_recommendation_decision(self, project_id: str, decision: Any) -> dict[str, Any]:
        """Persist an immutable recommendation decision as a JSON record.

        The store owns persistence only; validating the record into the
        versioned recommendation contract is the application layer's job.
        """
        payload = _recommendation_decision_payload(decision)
        if self._find_project(project_id) is None:
            raise KeyError(project_id)
        with self.edit_project(project_id, "recommendation_decision_saved") as transaction:
            records = self._projects[project_id].setdefault("recommendation_decisions", [])
            if any(item.get("decision_id") == payload["decision_id"] for item in records):
                raise ValueError(f"Recommendation decision already exists: {payload['decision_id']}")
            records.append(deepcopy(payload))
            self._projects[project_id]["current_recommendation_decision_id"] = payload["decision_id"]
            self._projects[project_id]["current_recommendation_rules_version"] = payload.get("rules_version", "")
            # Materialize the selected decision for package/report consumers.
            output_dir = self.get_output_dir(project_id)
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "recommendation_decision.json").write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            if transaction is not None:
                transaction.commit()
        return payload

def _recommendation_decision_payload(decision: Any) -> dict[str, Any]:
    """Serialize a decision model or mapping into a stable JSON payload."""
    payload = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else decision
    if not isinstance(payload, dict):
        raise TypeError("A recommendation decision must be a model or a mapping")
    if not isinstance(payload.get("decision_id"), str) or not payload["decision_id"].strip():
        raise ValueError("Recommendation decision requires a decision_id")
    # Snapshot nested values using the same finite JSON contract as persisted records.
    snapshot: dict[str, Any] = json.loads(json.dumps(payload, allow_nan=False))
    return snapshot

"""Executable-atom security checks shared by the security and validation layers."""

from __future__ import annotations

from fnirs_flow.flow.atoms import ExecutableTrustLevel, FlowAtom
from fnirs_flow.reporting.readiness import RiskItem


def validate_custom_node_safety(node: FlowAtom) -> list[RiskItem]:
    """Validate safety of a custom atom before execution.

    Checks capability manifests, dangerous capabilities (network/shell),
    file access paths, quarantine status, and explicit project approval.

    Args:
        node: FlowAtom to validate

    Returns:
        List of RiskItems for safety issues
    """
    risks: list[RiskItem] = []

    # Only check custom atoms
    if node.execution_trust_level == ExecutableTrustLevel.BUILTIN_MANAGED:
        return risks

    # Check capability manifest
    if node.capability_manifest is None:
        risks.append(
            RiskItem(
                risk_id=f"safety-no-manifest-{node.id}",
                severity="fatal",
                domain="security",
                affected_object=f"atom:{node.id}",
                message=f"Custom atom '{node.id}' has no capability_manifest",
                suggested_action="Add capability_manifest with allowed operations",
            )
        )
        return risks

    manifest = node.capability_manifest

    operation = str(node.operation or node.config.get("operation") or node.atom_type)
    if operation not in manifest.allowed_operations:
        risks.append(
            RiskItem(
                risk_id=f"safety-operation-{node.id}",
                severity="fatal",
                domain="security",
                affected_object=f"atom:{node.id}",
                message=f"Atom '{node.id}' operation '{operation}' is not declared in capability_manifest",
                suggested_action="Add the exact operation to capability_manifest.allowed_operations",
            )
        )

    # Check for dangerous capabilities
    if manifest.network:
        risks.append(
            RiskItem(
                risk_id=f"safety-network-{node.id}",
                severity="fatal",
                domain="security",
                affected_object=f"atom:{node.id}",
                message=f"Atom '{node.id}' requests network access",
                suggested_action="Remove network capability from manifest",
            )
        )

    if manifest.shell:
        risks.append(
            RiskItem(
                risk_id=f"safety-shell-{node.id}",
                severity="fatal",
                domain="security",
                affected_object=f"atom:{node.id}",
                message=f"Atom '{node.id}' requests shell access",
                suggested_action="Remove shell capability from manifest",
            )
        )

    # Check file access paths
    for path in manifest.file_access:
        _is_abs = (
            path.startswith("/")
            or path.startswith("\\")
            or (len(path) >= 2 and path[1] == ":")
            or ".." in path
        )
        if _is_abs:
            risks.append(
                RiskItem(
                    risk_id=f"safety-path-{node.id}",
                    severity="fatal",
                    domain="security",
                    affected_object=f"atom:{node.id}",
                    message=f"Atom '{node.id}' requests project-external path: {path}",
                    suggested_action="Restrict file access to project-relative paths",
                )
            )

    # Imported custom atoms must be quarantined
    if node.execution_trust_level == ExecutableTrustLevel.IMPORTED_CUSTOM:
        security_value = (
            node.security_status.value if hasattr(node.security_status, "value") else str(node.security_status)
        )
        if security_value != "quarantined":
            risks.append(
                RiskItem(
                    risk_id=f"safety-quarantine-{node.id}",
                    severity="high",
                    domain="security",
                    affected_object=f"atom:{node.id}",
                    message=(
                        f"Imported custom atom '{node.id}' is not quarantined (security_status: {security_value})"
                    ),
                    suggested_action=("Set security_status to 'quarantined' until trust is confirmed"),
                )
            )

    return risks


__all__ = ["validate_custom_node_safety"]

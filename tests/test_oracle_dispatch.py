"""Check actual compiled reader paths and native ICA against the public fixtures."""

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.operations import create_default_registry
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_native import assert_native_reference
from tests.test_atom_agi_partial import assert_generic_reference


def test_compiled_ica_projection(tmp_path, monkeypatch):
    catalogue = create_method_atom_library(), create_default_registry()
    probe = CompiledProbe("ica_motion_correction", catalogue, tmp_path, monkeypatch)
    assert_native_reference(probe, "ica", tmp_path)
    assert probe.count >= 1


def test_compiled_bids_import(tmp_path, monkeypatch):
    catalogue = create_method_atom_library(), create_default_registry()
    probe = CompiledProbe("bids_import", catalogue, tmp_path, monkeypatch)

    def execute(operation, value=None, **parameters):
        return probe.execute(operation, OperationContext(None, value, parameters))

    assert_generic_reference(execute, "bids_import", tmp_path)
    assert probe.count >= 1

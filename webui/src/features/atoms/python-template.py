"""Example MNE optical density Atom. Choose a baseline appropriate for your recording."""

import math

# Choose a unique template_id and operation. Define the entry function below.
METHOD_ATOM = {
    "template_id": "demo_od_center",
    "name": "Demo OD baseline centering",
    "category": "preprocessing",
    "atom_type": "demo_od_center",
    "operation": "demo_od_center",
    "description": "Subtract each optical-density channel's mean over the first N seconds.",
    "implementation": "demo_od_center:execute",
    "ports": [
        {"name": "input_data", "direction": "in", "schema": "OpticalDensityData"},
        {"name": "centered_data", "direction": "out", "schema": "OpticalDensityData"},
    ],
    "default_config": {"baseline_seconds": 5.0},
    "default_execution_scope": "run",
    "default_readiness_status": "configured",
    "capability_manifest": {
        "allowed_operations": ["demo_od_center"],
        "network": False,
        "shell": False,
    },
}


def execute(context):
    """Return a new MNE Raw object for the downstream Atom."""
    source = context.parameters["_inputs"]["input_data"]
    seconds = float(context.parameters["baseline_seconds"])
    if not math.isfinite(seconds) or not 0 < seconds <= source.n_times / source.info["sfreq"]:
        raise ValueError("baseline_seconds must be positive and within the recording.")

    # Copy the input so other branches keep their original samples.
    raw = source.copy().load_data()
    picks = [i for i, kind in enumerate(raw.get_channel_types()) if kind == "fnirs_od"]
    if not picks:
        raise ValueError("Connect an MNE optical-density signal to input_data.")
    stop = int(raw.times.searchsorted(seconds))

    # Replace this function with your own per-channel algorithm.
    def center(channel):
        return channel - channel[:stop].mean()

    raw.apply_function(center, picks=picks, channel_wise=True)
    return raw

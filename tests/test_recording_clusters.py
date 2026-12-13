from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.execution import recording_clusters


def test_clusters_keep_wavelengths_and_chromophores_separate():
    positions = np.arange(200)
    signal = np.sin(positions / 5)
    data = np.stack([signal, 2 * signal + 4, signal, signal, -signal, -signal, -signal, signal])
    signals = ["760 nm", "760 nm", "850 nm", "850 nm", "HbR", "HbR", "HbO", "760 nm"]
    clusters, unclustered, insufficient = recording_clusters._cluster_samples(data, positions, signals)
    assert [(group.signal, group.channels) for group in clusters] == [
        ("760 nm", [0, 1, 7]), ("850 nm", [2, 3]), ("HbR", [4, 5]),
    ]
    assert unclustered == [6]
    assert insufficient == []


def test_detrending_keeps_shared_transients_and_removes_common_linear_drift():
    rng = np.random.default_rng(82)
    positions = np.arange(500)
    drift = np.linspace(0, 30, len(positions))
    transient = np.zeros(len(positions))
    transient[257] = 40
    sparse = np.full(len(positions), np.nan)
    sparse[:10] = positions[:10]
    data = np.vstack((
        rng.normal(0, 0.01, (4, len(positions))) + drift,
        rng.normal(0, 0.01, (2, len(positions))) + transient,
        np.zeros(len(positions)), np.ones(len(positions)), sparse,
    ))
    clusters, unclustered, insufficient = recording_clusters._cluster_samples(data, positions, ["760 nm"] * len(data))
    assert [group.channels for group in clusters] == [[4, 5]]
    assert unclustered == [0, 1, 2, 3]
    assert insufficient == [6, 7, 8]


def test_complete_link_does_not_cluster_disjoint_channels_through_a_third():
    positions = np.arange(240)
    signal = np.sin(positions / 3)
    first = np.where(positions < 120, signal, np.nan)
    second = np.where(positions >= 120, signal, np.nan)
    clusters, unclustered, insufficient = recording_clusters._cluster_samples(
        np.stack([first, second, signal]), positions, ["HbO"] * 3,
    )
    assert len(clusters) == 1
    assert len(clusters[0].channels) == 2
    assert 2 in clusters[0].channels
    assert len(unclustered) == 1
    assert insufficient == []


def test_short_range_separates_insufficient_channels_without_sampling(monkeypatch):
    class Recording:
        info = {"sfreq": 8.0}
        n_times = 240
        ch_names = ["a", "b"]

    monkeypatch.setattr(recording_clusters, "read_raw_snirf", lambda *_args, **_kwargs: Recording())
    result = recording_clusters.cluster_recording_channels(Path("recording.snirf"), "recording", 0, 1)
    assert result.sampled_times == 8
    assert result.insufficient == [0, 1]
    assert result.clusters == []
    with pytest.raises(ValueError, match="at least 20 samples"):
        recording_clusters.cluster_recording_channels(Path("recording.snirf"), "recording", 0, 1, k=1)


def test_fixed_k_allocates_exact_total_within_signal_groups_even_for_identical_traces():
    positions = np.arange(200)
    signal = np.sin(positions / 5)
    data = np.stack([signal] * 6)
    types = ["760 nm"] * 3 + ["850 nm"] * 3
    clusters, unclustered, insufficient = recording_clusters._cluster_samples(data, positions, types, k=4)
    assert len(clusters) == 4
    assert sorted(channel for cluster in clusters for channel in cluster.channels) == list(range(6))
    assert all(all(types[index] == cluster.signal for index in cluster.channels) for cluster in clusters)
    assert unclustered == insufficient == []
    for invalid_k in (1, 7):
        with pytest.raises(ValueError, match="Use k between 2 and 6"):
            recording_clusters._cluster_samples(data, positions, types, k=invalid_k)


def test_fixed_k_keeps_channels_without_overlap_with_a_medoid_unclustered():
    positions = np.arange(240)
    signal = np.sin(positions / 3)
    data = np.stack([np.where(positions < 120, signal, np.nan), np.where(positions >= 120, signal, np.nan)])
    clusters, unclustered, insufficient = recording_clusters._cluster_samples(data, positions, ["HbO"] * 2, k=1)
    assert len(clusters) == 1
    assert clusters[0].channels == [0]
    assert unclustered == [1]
    assert insufficient == []

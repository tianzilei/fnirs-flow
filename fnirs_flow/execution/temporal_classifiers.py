"""Spatial and temporal convolutional architectures adapted to fNIRS time series."""

from __future__ import annotations

from typing import Any

from fnirs_flow.execution.scientific_inference import positive_count


def spatial_temporal_classifier(
    operation: str,
    nn: Any,
    channels: int,
    samples: int,
    classes: int,
    parameters: dict[str, Any],
) -> Any:
    class AddSignalAxis(nn.Module):
        def forward(self, batch: Any) -> Any:
            return batch.unsqueeze(1)

    class Square(nn.Module):
        def forward(self, batch: Any) -> Any:
            return batch.square()

    class LogPower(nn.Module):
        def forward(self, batch: Any) -> Any:
            return batch.clamp_min(1e-6).log()

    dropout = float(parameters.get("dropout", 0.5))
    if not 0 <= dropout < 1:
        raise ValueError("dropout must be at least zero and below one.")

    if operation == "shallow_convnet_classification":
        filters = positive_count(parameters.get("n_filters", 40), name="n_filters")
        width = positive_count(parameters.get("filter_time", 25), name="filter_time")
        pool = positive_count(parameters.get("pool_time", 75), name="pool_time")
        if width + pool - 1 > samples:
            raise ValueError("ShallowConvNet requires enough samples for the temporal filter and power pooling.")
        return nn.Sequential(
            AddSignalAxis(),
            nn.Conv2d(1, filters, (1, width)),
            nn.Conv2d(filters, filters, (channels, 1), bias=False),
            nn.BatchNorm2d(filters),
            Square(),
            nn.AvgPool2d((1, pool)),
            LogPower(),
            nn.Dropout(dropout),
            nn.AdaptiveAvgPool2d(1),
            nn.Flatten(),
            nn.Linear(filters, classes),
        )

    f1 = positive_count(parameters.get("F1", 8), name="F1")
    multiplier = positive_count(parameters.get("D", 2), name="D")
    f2 = positive_count(parameters.get("F2", f1 * multiplier), name="F2")
    width = positive_count(parameters.get("kernel_size", 64), name="kernel_size")
    pool_first = positive_count(parameters.get("pool_first", 4), name="pool_first")
    pool_second = positive_count(parameters.get("pool_second", 8), name="pool_second")
    if samples < pool_first * pool_second:
        raise ValueError("EEGNet requires enough samples for both temporal pooling stages.")
    depth = f1 * multiplier
    return nn.Sequential(
        AddSignalAxis(),
        nn.ZeroPad2d(((width - 1) // 2, width // 2, 0, 0)),
        nn.Conv2d(1, f1, (1, width), bias=False),
        nn.BatchNorm2d(f1),
        nn.Conv2d(f1, depth, (channels, 1), groups=f1, bias=False),
        nn.BatchNorm2d(depth),
        nn.ELU(),
        nn.AvgPool2d((1, pool_first)),
        nn.Dropout(dropout),
        nn.ZeroPad2d((7, 8, 0, 0)),
        nn.Conv2d(depth, depth, (1, 16), groups=depth, bias=False),
        nn.Conv2d(depth, f2, 1, bias=False),
        nn.BatchNorm2d(f2),
        nn.ELU(),
        nn.AvgPool2d((1, pool_second)),
        nn.Dropout(dropout),
        nn.AdaptiveAvgPool2d(1),
        nn.Flatten(),
        nn.Linear(f2, classes),
    )

"""Gaussian variational encoder with train-only scaling for fNIRS observations."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.execution.scientific_inference import positive_count, positive_float32_parameter, random_seed


def fit_variational_encoder(x: np.ndarray, holdout: np.ndarray | None, parameters: dict[str, Any]) -> dict[str, Any]:
    beta = positive_float32_parameter(parameters.get("beta", 1.0), name="beta")
    rate = positive_float32_parameter(parameters.get("learning_rate", 1e-3), name="learning_rate")
    latent = positive_count(parameters.get("latent_dim", 4), name="latent_dim")
    hidden = positive_count(parameters.get("hidden_size", 32), name="hidden_size")
    epochs = positive_count(parameters.get("epochs", 1), name="epochs")
    batch_size = positive_count(parameters.get("batch_size", 16), name="batch_size")
    seed = random_seed(parameters.get("random_state", 0))
    feature_count = int(np.prod(x.shape[1:]))
    if latent >= feature_count:
        raise ValueError("VAE latent_dim must be smaller than the input feature dimension.")

    try:
        import torch
        from torch import nn
    except ImportError:
        raise ImportError("Deep-learning MethodAtoms require fnirs-flow[deep-learning]") from None

    # Fit moments and restore units in float64. Only the normalized
    # tensors passed through the network require its float32 dtype.
    training = x.reshape(len(x), feature_count).astype(float)
    mean = training.mean(axis=0)
    scale = training.std(axis=0)
    scale[scale == 0] = 1
    test = x if holdout is None else holdout
    training_tensor = torch.tensor((training - mean) / scale, dtype=torch.float32)
    test_tensor = torch.tensor((test.reshape(len(test), feature_count) - mean) / scale, dtype=torch.float32)

    def kl_divergence(mu, log_variance):
        return 0.5 * (mu.square() + log_variance.exp() - 1 - log_variance).sum(dim=1).mean()

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        encoder = nn.Sequential(nn.Linear(feature_count, hidden), nn.ReLU(), nn.Linear(hidden, 2 * latent))
        decoder = nn.Sequential(nn.Linear(latent, hidden), nn.ReLU(), nn.Linear(hidden, feature_count))
        optimizer = torch.optim.Adam([*encoder.parameters(), *decoder.parameters()], lr=rate)
        for _ in range(epochs):
            for indices in torch.randperm(len(training_tensor)).split(batch_size):
                observations = training_tensor[indices]
                mu, log_variance = encoder(observations).chunk(2, dim=1)
                log_variance = log_variance.clamp(-12, 12)
                z = mu + torch.randn_like(mu) * (0.5 * log_variance).exp()
                reconstruction = decoder(z)
                loss = 0.5 * (reconstruction - observations).square().sum(dim=1).mean() + beta * kl_divergence(
                    mu, log_variance
                )
                optimizer.zero_grad()
                loss.backward()
                optimizer.step()
        with torch.no_grad():
            mu, log_variance = encoder(test_tensor).chunk(2, dim=1)
            log_variance = log_variance.clamp(-12, 12)
            reconstruction = decoder(mu).numpy() * scale + mean
            kl = float(kl_divergence(mu, log_variance))
    reconstructed = reconstruction.reshape(test.shape)
    if not np.isfinite(reconstructed).all() or not np.isfinite(kl):
        raise ValueError("VAE fitting yielded a non-finite posterior or reconstruction.")
    return {
        "latent_codes": mu.numpy(),
        "log_variance": log_variance.numpy(),
        "reconstructed_data": reconstructed,
        "reconstruction_loss": float(np.mean((reconstructed - test) ** 2)),
        "kl_divergence": kl,
        "prediction_scope": "subject_disjoint_holdout" if holdout is not None else "training",
        "beta": beta,
        "random_state": seed,
        "epochs": epochs,
    }

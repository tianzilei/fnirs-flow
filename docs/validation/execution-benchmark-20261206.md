# Synthetic execution benchmark (2026-12-06)

This note records a small, reproducible execution-kernel benchmark run after the
audit changes. It is a smoke benchmark, not a full performance study.

## Environment

- Python 3.12.14
- NumPy 1.26.4
- SciPy 1.17.1
- MNE 1.12.1 / mne-nirs 0.7.3
- Backend: serial, one worker, one BLAS thread

## Command

```bash
python tools/benchmark/run_execution_benchmark.py \
  --backend serial --runs 2 --channels 8 --samples 64 \
  --permutations 20 --seed 1 \
  --output execution-benchmark-20261206.json
```

## Workload and result

| Field | Value |
|---|---|
| Runs | 2 |
| Channels | 8 |
| Samples per run | 64 |
| Permutations | 20 |
| Status | `completed` |
| Compute time | 0.561 s |
| CPU time | 3.971 s |
| I/O time | 0.004 s |
| Summary export | 2.253 s |

The benchmark exercises synthetic read, preprocessing, first-level GLM,
group GLM, and permutation paths and writes an auditable JSON record. The
run validates that the serial execution kernel and benchmark harness still
work after the audit changes. Peak-memory reporting in the benchmark uses
platform-specific units and should be calibrated before it is used for
capacity planning.

## Bounded fuzz checks

`tests/test_fuzz_smoke.py` adds seeded randomized checks for project URIs,
project-relative paths, channel identities, SVG sanitization, and zip manifest
parsing. These are bounded smoke checks (hundreds of inputs per parser), not a
substitute for a dedicated fuzzing campaign.

# Stable Test Fixtures

`validation_gold/` contains small example Flow graphs and their expected
validation records. The cases cover a valid graph, adapter mismatch,
incorrect execution order, missing metadata, and machine-learning leakage.

Keep fixture inputs deterministic and update expected records when their
documented validation behavior changes. This directory is for small public
inputs. Browser and real-data tests use synthetic data or separately supplied
reference recordings. The [validation commands](../../docs/README.md#validation-baseline)
describe how to run the public suite.

"""Neutral domain contracts shared by application and infrastructure layers.

Modules in this package must not import ``fnirs_flow.application`` or
``fnirs_flow.infrastructure``; they define project errors, project-facing
models, path policy, and Flow persistence policy that both layers need.
"""

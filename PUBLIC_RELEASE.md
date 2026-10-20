# Public Release Tree

This directory was generated from the private working repository by
`scripts/sync_public_release.py`.

It contains only the code-oriented public release whitelist for the
submission/public repository:

- Python packages and CLI
- JSON schemas and demo configs
- tests
- WebUI source and package metadata
- local Playwright runner and browser test specifications
- prebuilt WebUI runtime assets used by the Python package
- selected public docs/specs
- CI and release validation tools
- license and third-party notice files

It intentionally excludes manuscript drafts, literature extraction materials,
sample data, generated outputs, reference repositories, caches, and local
platform metadata. The submission manuscript package is handled separately and
is not copied by this script.

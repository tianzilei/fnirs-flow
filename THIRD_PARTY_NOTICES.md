# Third-Party Notices

This file records third-party dependency and reference boundaries for the
public `fnirs-flow` release.

## Project License

`fnirs-flow` is released under the [MIT License](LICENSE).

Copyright holder:

- Zilei Tian

## Runtime and Development Dependencies

Direct dependencies are declared in [pyproject.toml](pyproject.toml),
[environment.yml](environment.yml), and [webui/package.json](webui/package.json).
Those packages remain governed by their own licenses.

Dependency license checks were generated from the 2026-07-14 release-candidate
environment. The direct runtime and optional dependencies declared by
the project include Pydantic, packaging (Apache-2.0 OR BSD-2-Clause),
JSON Schema, FastAPI, opentelemetry-api, Uvicorn, HTTPX2,
MNE, MNE-NIRS, MNE-BIDS,
NumPy, SciPy, h5py (BSD-3-Clause), scikit-learn, PyWavelets, PyTorch, NetworkX, statsmodels,
pandas (BSD-3-Clause), neuroCombat (MIT), csaps (MIT),
setuptools, pytest, pytest-cov, mypy, Ruff, pip-audit, pip-licenses, React, React DOM,
React Router, React Flow, Zustand, Axios, DOMPurify, Lucide React, TypeScript,
Vite, the Vite React plugin, Playwright, and the axe-core Playwright integration.
Cedalion is an optional, independently installed scientific backend pinned by
the `cedalion` extra and remains under its upstream license. Python packages
are installed separately. The prebuilt WebUI contains bundled frontend runtime
dependencies governed by the licenses recorded in `webui/package-lock.json`.

The optional `nimare` extra installs [NiMARE 0.22.1](https://github.com/neurostuff/NiMARE/tree/0.22.1)
(MIT, copyright 2018 NiMARE developers) with its Parquet dependencies
and [Nilearn](https://github.com/nilearn/nilearn) >=0.12,<0.14
(BSD-3-Clause, copyright The Nilearn developers). The installed distributions
include their license texts. Reference studysets and annotations must be
obtained separately under the terms of their respective providers.

The 2026-10-20 source sync pins Cedalion 26.5.1 to upstream commit
`c463978a799e843dfde0631500336948cbdd63ee`. Its MNE 1.9.x dependency requires an
environment separate from the current MNE >=1.12.1,<1.13 profile. NumPy requirements
are selected by Python version in `pyproject.toml`.

The release candidate was checked with Python and npm dependency-license and
vulnerability audits on 2026-07-14. Those detailed audit reports are not part
of the code-oriented public tree; rerun the checks in the target environment
before publishing a new release.

For the 2026-10-20 source sync, declared direct dependency license/notice checks
passed, and the installed Python environment plus locked WebUI dependencies
reported no known vulnerabilities. Uninstalled optional Cedalion and PyTorch
packages were outside this environment audit.

For the 2026-12-06 source sync, the direct dependency check passed using the
installed Python license metadata and the locked WebUI license declarations.
The optional `harmonization` and `motion-splines` extras declare neuroCombat
(MIT), pandas (BSD-3-Clause), SciPy (BSD-3-Clause), and csaps (MIT).

No GPL, AGPL, commercial, or proprietary dependency license was found in these
release environments. The WebUI inventory reports the private root package as
`UNLICENSED`; this is the project itself, not a third-party dependency. The
public release remains governed by the repository `LICENSE`.

The 2026-12-07 public merge rechecked direct Python dependency licenses and
the locked WebUI license declarations. See the
[validation record](CHANGELOG.md#validation-on-public-main) for the checks run
on that snapshot.

The 2026-12-26 v1.3.4 reissue bundles Axios 1.23.0 (MIT). The updated
lockfile addresses the Axios advisories for
[fetch cleanup](https://github.com/advisories/GHSA-6746-99mh-37fc) and
[URL handling](https://github.com/advisories/GHSA-26pv-57r2-4g6r).
The Python build environment audit also reported a
[Pillow ImageMath advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
Pillow came from Matplotlib in that environment. Neither the wheel nor the
source distribution bundles Pillow.

## Referenced External Toolboxes and Repositories

The development repository may contain local reference repositories,
literature extraction materials, manuscript drafts, sample data, generated
outputs, or other non-release artifacts. These are not redistributed in the
public `fnirs-flow` release.

Reference-only materials include:

| Reference project | License identified from reference files | Public-release treatment |
| --- | --- | --- |
| Langflow | MIT License (`LICENSE`) | Engineering reference only; not vendored or redistributed. |
| LangChain | MIT License (`LICENSE`) | Engineering reference only; not vendored or redistributed. |
| MNE-Python | BSD 3-Clause style license (`LICENSE.txt`) | Runtime/adapter ecosystem reference; dependency is installed from upstream packages, not vendored. |
| neuroCombat | MIT License (`LICENSE`) | Optional `harmonization` dependency installed from the upstream package. |
| fMRIPrep | Apache License 2.0 (`LICENSE`) with `NOTICE` file | Architecture/reproducibility reference only; not vendored or redistributed. |
| ComBatHarmonization | MIT License in `Matlab/LICENSE` | Methodological reference only; not vendored or redistributed. |
| Homer3 | BSD-style Homer3 license (`LICENSE.txt`) | Interoperability/method comparison reference only; not vendored or redistributed. |
| SPM | GNU GPL version 2 (`LICENCE`) | GPL reference only; not copied into, linked into, or redistributed with `fnirs-flow`. |
| NIRS-KIT | GPL version 3 indicated by `LICENSE` and README; additional academic-use terms appear in `LICENCE` | GPL/academic-use reference only; not copied into, linked into, or redistributed with `fnirs-flow`. |
| NIRS-SPM v4 r1 | No standalone top-level license file found in the reviewed reference; source files include SPM-dependent/modified SPM routines | SPM-dependent reference only; reference data must be supplied separately and are not redistributed with `fnirs-flow`. |

## Adapted NIRS-SPM Utilities

`fnirs_flow/adapters/nirs_spm_tools.py` adapts small NIRS-SPM parsing and
probe-layout utilities from `tianzilei/MainCodeRepo` at commit
`3d904b444c7965c3aad5dfde82dbbe91dfa4f647`:

- `fnirs_processing/fnirs_sorter.py`
- `fnirs_processing/nirs_to_snirf.py`

The source repository is licensed under Apache License 2.0. The adaptations
remove GUI automation, destructive file moves, hard-coded paths and participant
attributes, and unvalidated SNIRF writing. They add managed parameters,
deterministic artifacts, privacy-safe defaults, validation, and provenance.

GPL-licensed, academic-use restricted, Apache-2.0 notice-bearing, or
SPM-dependent reference projects are used only for methodological comparison,
compatibility checking, or interoperability review. They are not copied into,
linked into, or redistributed as part of the `fnirs-flow` source release by
`scripts/sync_public_release.py`.

## Optical Acquisition and Spatial Registration

The OMM readers implement the verified format-11 interoperability profile.
Their schemas describe field layouts and numerical constants; vendor software,
manuals, recordings, and recovered executables remain external references.
Brainstorm POS and MAT readers implement its documented export conventions;
the Brainstorm repository is not bundled.

The NFRI numerical implementation follows the affine registration,
ProjectionBS and representative-surface procedures described in the local
NIRS-SPM v4 r1 reference. The 17 reference brains and surface MAT files must
be supplied separately. Numerical validation uses the original sample output;
those sample and reference files remain excluded from distribution.

The MRI coordinate route follows the Horn similarity and existing affine
normalization chain in NIRS-SPM `get_channelpos.m`. Direct MNI input follows
`NIRS_Registration_Standalone.m` and `optd2ch.m`. These calculations run in
Python; an MRI image-normalization estimator and SPM rendered-pixel maps are
not included. Original normalization/sample files remain external references.

The anatomical labeling implementation computes spherical point overlap using
separately supplied `XYZABLT.mat` and the AAL, MRIcro Brodmann, LPBA40 and
Talairach Brodmann label tables from the NIRS-SPM reference. It preserves the
reference's one-based label IDs and inclusive sphere boundary. These atlas
tables, dictionaries and sample coordinates are not redistributed.

Explicit-distance MBLL uses the OMLC extinction table provided by the installed
MNE-Python package, under its upstream BSD-3-Clause license. The frontal DPF
candidate model is attributed to Scholkmann and Wolf (2013),
DOI: 10.1117/1.JBO.18.10.105004. This model does not supply a global default.

## Public Release Exclusions

The public release sync intentionally excludes:

- `References/`
- `docs/manuscript/`
- `docs/literature/`
- `outputs/`
- `Sample/`
- `audit/`
- `.tmp/`
- `.agents/`
- `.mimocode/`
- `legacy/`

The manuscript/submission upload package is maintained separately from the
code-oriented public release repository.

## Optional research operations

MtReNIRS alignment and pretrained inference use the optional
[Microsoft MtReNIRS](https://github.com/microsoft/MtReNIRS) packages
`mtrenirs-alignment` and `mtrenirs-models` (MIT). They are installed separately. No model weights ship with this tree.
Persistent homology uses the optional [GUDHI](https://gudhi.inria.fr/) Python distribution `gudhi`.
DirectLiNGAM uses the separately installed [lingam](https://github.com/cdt15/lingam)
package. PCA shape fitting implements the published nearest-vertex objective
independently. It includes no external mesh database or PCAwarp code.

The numerical preconditioning path follows the
[CausalMorph reference implementation](https://github.com/MarSH-Up/CausalMorph/tree/e0bf3b9e5072ad9eaff48203dd8140f691054972).

MIT License

Copyright (c) 2025 Mario De Los Santos-Hernández

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

# Network and optical imaging MethodAtoms

The registry adds 24 operations and extends two SPM operations. The new template IDs use `atom_` followed by the operation name below. Search for the `research` tag. Review the montage, sampling, units and study-specific choices before marking a configured node ready. The 51 candidate parameters have no promoted scientific defaults. Arrays and objects may be supplied as native Flow values or JSON in the editor. Choose exactly one primary edge or configured `observations` for `normative_connectome`, `causal_morph`, `direct_lingam`, `dot_adjoint_sensitivity`, `cortical_reachability` and `scalp_pointcloud_registration`.

### Project arrays and provenance

To keep a large matrix outside the Flow, save it under the project root. Replace a structured field or a nested matrix such as `observations.sensitivity_mm` with `{"array_file":"models/sensitivity.npy","sha256":"<64 hex digits>"}`. Obtain the digest with `shasum -a 256 models/sensitivity.npy`. Use finite numeric or Boolean NumPy arrays without pickle, or a self-contained JSON array or object. The loader checks the project boundary and digest at execution and limits referenced data to 512 MiB per operation. Include the referenced files when moving a project. The normal Flow size limit still applies.

The methods text records scalar settings and summaries of structured parameters. Keep the original configuration and input files for reproduction. In the inverse model, `lambda1` must be positive. Both regional penalties allow zero and `lambda2_scalp` is required whenever a column is marked as scalp. Sampling frequency and voxel volume must be positive.

A graph with configured root observations can run once as `analysis` without an optical recording. This includes point-cloud registration followed by PCA head-model warping and CausalMorph followed by DirectLiNGAM. A fixed matrix runs once even if the project also contains multiple recordings. Participant and recording filters are rejected for these graphs. A mixed graph that reads optical data still requires the recordings.

The library reports availability for each default configuration. The compiled plan checks the actual options. DirectLiNGAM and automatic CausalMorph require the `causal` extra. An explicit parent graph with its causal order removes this dependency for CausalMorph. The `mtrenirs` extra supplies the pinned alignment and model packages. The encoder also needs PyTorch and the matching checkpoint. Availability describes installed dependencies. Verify recording geometry, sample independence and other study requirements separately.

The initial search covered 12 December 2023 through 12 December 2026. The eight motivating records date from 2026. Later reviews can link earlier methodological sources. Check the confirmed references and the excluded links for each template. Several primitives, including Pearson correlation, Tikhonov regularization and DirectLiNGAM, predate the window. The date refers to the motivating study. Supporting operations and project choices are identified below.

## Higher-order networks

[Luo et al., Biomedical Optics Express, §2.1](https://pmc.ncbi.nlm.nih.gov/articles/PMC13178594/) describes signed co-fluctuations, violating triangles and frequency scaffolds. Start with a finite, varying node-by-time array or an MNE haemoglobin recording. Choose `chromophore` as `hbo` or `hbr` on mixed recordings. Bad MNE channels are excluded. Analyze one aligned channel set per comparison.

| Operation | Calculation and output |
| --- | --- |
| `edge_centric_connectivity` | Standardize each node, form each pair's product, then correlate the product series. Rows of `connectivity_matrix` refer to pairs in `edge_index`. |
| `higher_order_connectivity` | Average positive triangle weights exceeding the weakest boundary edge. Other frames contribute zero. The denominator includes all selected frames. Output is a vector aligned to `triples`. |
| `triplet_cofluctuation` | Standardize each triple product over the whole recording. Assign positive magnitude to sign-concordant triples and negative magnitude otherwise. Retain framewise edge and triangle weights. |
| `simplicial_complex` | Include triangles only when their weight is at most the weakest incident edge. |
| `persistent_homology` | Reduce the boundary matrix over F₂ in descending order. Keep H₁ intervals with signed endpoints and representative edge indices. An essential interval has null death. Omit zero-length intervals. |
| `homological_scaffold` | Count edge participation across representative cycles and frames. The symmetric count matrix can feed the existing graph metrics. Representatives depend on tie handling and need not be unique. |
| `persistence_summary` | Project extension. Report Betti-1 at supplied `thresholds`, the number of essential intervals and entropy in nats over normalized finite lengths. Entropy is null when there are no finite intervals. |

For framewise topology connect `triplet_cofluctuation → simplicial_complex → persistent_homology`, then branch to the scaffold and summary. Use increasing zero-based `frame_indices` to bound output. The time-resolved representation grows as the number of frames times the number of triples. The JSON guard rejects large primary arrays above four million elements. For an aggregate over long recordings, `higher_order_connectivity` processes blocks of triples directly. Edge correlation accumulates centered cross-products in time blocks.

## Optical reconstruction and localization

[Harmening et al., Imaging Neuroscience, §§2.4–2.8](https://pmc.ncbi.nlm.nih.gov/articles/PMC13765530/) provides the forward and inverse equations and simulated localization metrics. This implementation consumes precomputed fluences or a labelled sensitivity matrix. A transport solver and an anatomical model remain external inputs.

1. Run `dot_adjoint_sensitivity` separately at each wavelength. Supply matching measurement-by-location `source_fluence` and `detector_fluence`, two reciprocal readings per measurement in `reciprocal_fluence`, and `voxel_volume_mm3`. Use unique `channel_names`, a scalar `wavelength_nm`, locations in `mni_mm` and a Boolean `brain_mask` with false reserved for scalp.
2. With an existing forward matrix, start at `cortical_reachability` and supply the same metadata plus `sensitivity_mm` in `observations`. Retain brain locations whose summed sensitivity exceeds `minimum_sensitivity_mm`.
3. Feed the coverage result to `dot_spatial_inverse`. Supply `lambda1`, `lambda2_brain` and, when present, `lambda2_scalp`. The regularized solve works in measurement space. Retain the scalp contribution in the forward model.
4. Connect the operator to `inverse` on `dot_absorption_reconstruction`. Use natural-log optical density as the primary input. Measurements are matched by name and MNE wavelength. For arrays, specify `channel_names` and a unique `alignment_id` identifying both the recording and exact retained samples. Use the same ID only on matched branches. MNE inputs bind the subject, run and sample grid plus a digest of the complete OD data and file identity. For separately derived files, a shared explicit ID attests the sample correspondence and replaces the file and signal digest. It cannot override a known subject or grid mismatch.
5. Connect the two images to `input_data` and `second_image` on `dot_spectral_unmixing`. Supply matching `wavelengths_nm` and a two-by-two `extinction_per_mm_molar` in Napierian units, with columns HbO and HbR. The project conversion returns molar changes where both images have matching source IDs and MNI coordinates. MNE time grids must match.
6. For regional connectivity, use `cortical_parcellation` with `parcel_labels` in original source order, a chromophore and `weighting` of `uniform` or `sensitivity`. Empty strings exclude sources. Uncovered parcels are reported separately. Connect `haemoglobin` to `connectivity_analysis` and then `graph_theory`. The [Fischer et al. study](https://pubmed.ncbi.nlm.nih.gov/42246084/) motivates the parcel representation. The two pooling rules are project choices.
7. For spatial maps, use `dot_activation_map` with a prespecified nonzero `sample_contrast` and one chromophore. This linear contrast does not estimate statistical significance. With a known `true_peak_mm`, `source_localization_error` returns Euclidean peak error and twice the largest distance from truth to a location at or above half the reconstructed peak. This containment diameter differs from width at half maximum.

### DOT-informed SPM models

[Chu et al., NeuroImage](https://pubmed.ncbi.nlm.nih.gov/41791687/) motivates spatial priors. The project selector `dot_spatial_priors` accepts `region_sources` mapping prespecified region names to original zero-based source indices. It returns the covered positive peak per region. Use independent localization data or a prespecified contrast to manage circularity.

Connect `spatial_priors` to `atom_sensitivity_analysis` or `atom_dcm_fnirs`. Region names must match SPM `DCM.xY` after trimming whitespace. The probe requires `xyzH` as 3 × detectors and `ch_sd` as channels × 3. Verify the orientation separately for square arrays. Single-region inputs and posteriors retain a 1 × 1 endogenous matrix. The external single-region estimator still needs validation. The runtime reorders coordinates, checks distinct locations and fingerprints them. For re-estimation select `spm_deterministic`, configure a trusted SPM host, supply the model, probe positions, Green functions and a `nirs_paths` object keyed by the original model run names. This requires MATLAB or Octave. A prepared Fisher inversion rejects new spatial coordinates because its stored sensitivities are fixed. Without the new input the original path remains available.

### Geometry

[Harmening et al., Imaging Neuroscience, §2.3](https://pmc.ncbi.nlm.nih.gov/articles/PMC12784219/) describes PCA-based geometry fitting for M/EEG. `scalp_pointcloud_registration` aligns corresponding measured and atlas fiducials in mm by a proper rigid rotation. Supply `measured_fiducials_mm`, `atlas_fiducials_mm` and `scalp_mm`. Then `pca_head_model_warping` fits supplied `mean_vertices_mm` and joint `modes_mm` using nearest-vertex distance and Powell optimization. Provide `tissues` and `min_separation_mm`. The separation penalty counts short vertex pairs between adjacent supplied surfaces in scalp, skull, CSF and cortex order. The result needs independent mesh and tissue checks before photon propagation. The package includes no atlas, segmentation or transport simulation.

## Reference and exploratory models

- [Bergonzi et al., Neurophotonics](https://pmc.ncbi.nlm.nih.gov/articles/PMC13341923/) motivates seed-map similarity. `normative_connectome` accepts a subject-by-node-by-node stack of Pearson matrices, unique `reference_ids` and ordered `node_names`. It averages Fisher-transformed off-diagonal maps. `functional_connectivity_similarity` takes an individual Pearson matrix and the fitted `reference`, checks subject exclusion and node order, and returns one spatial correlation per seed. Each reference and target may carry its own `connectivity_matrix`, `node_names` and optional `subject_id`. MNE inputs retain their actual channel names through Pearson correlation. Both matrix axes are reordered to the declared node order. When matrices declare a chromophore, the reference retains it and conflicting HbO and HbR labels stop the comparison. Plain numeric stacks assert that every matrix already follows that order. A batch uses the run subject and rejects conflicting IDs. Identifiers are trimmed before duplicate and exclusion checks. Use at least four nodes. A small reference group does not establish population norms.
- [CausalMorph](https://doi.org/10.1016/j.knosys.2026.115773) and its [reference implementation](https://github.com/MarSH-Up/CausalMorph/tree/e0bf3b9e5072ad9eaff48203dd8140f691054972) inform `causal_morph`. Supply an independent sample-by-variable matrix, `node_names`, explicit `independent_samples` and an integer `random_state`. Either supply `parent_graph` in target-by-source order with `causal_order` or estimate an initial graph using DirectLiNGAM. The scalar path replaces residuals with synthetic noise. `direct_lingam` fits the final exploratory graph. Check acyclicity, non-Gaussian errors and confounding assumptions independently. Raw autocorrelated fNIRS frames are unsuitable. Directed coefficients cannot feed the symmetric network statistic.
- [MtReNIRS preprint](https://arxiv.org/abs/2610.36159) and [official implementation](https://github.com/microsoft/MtReNIRS/tree/16c3082747b689233f123519d2590b88631afb2d) support `montage_harmonization` and `mtrenirs_embedding`. Align positions in head coordinates in metres. Connect the alignment to `montage` and supply the same ordered, filtered HbO/HbR channels at 10 Hz in complete 10-second windows. The frozen 10-second encoder runs on CPU after the official float32 run standardization and clipping at ±6. Both MNE and array inputs with `positions_m` must match the original geometry digest. Without array coordinates the caller must verify the montage independently. It checks the packaged checkpoint digest and emits window-by-channel-by-feature data. Training and weight redistribution are outside the integration.

## Overlap audit

The baseline had 231 templates. Seven pairs shared an operation name. Retaining their identifiers preserves existing graphs, backend selection and evidence. These are the baseline pairs.

| Primary template | Related template |
| --- | --- |
| `snirf_reader` | `cedalion_snirf_reader` |
| `optical_density` | `atom_optical_density` |
| `short_channel_regression` | `atom_short_channel_regression` |
| `first_level_glm` | `atom_first_level_glm` |
| `multiple_comparison_correction` | `atom_multiple_comparison_correction` |
| `feature_extraction` | `atom_ml_feature_extraction` |
| `combat_harmonization` | `atom_combat_harmonization` |

Two more pairs share numerical code across differently named operations. The catalog associates `graph_theory` with `atom_graph_theory_metrics` and `connectivity_analysis` with `atom_resting_connectivity`. The graph defaults retain absolute weights at or above 0.15 and 0 respectively. Specify the same `threshold` when comparing templates. Self-loops are removed. Signed clustering averages signed cube roots of triangle products after dividing all weights by the maximum absolute retained edge weight. Negative values are meaningful. Degree and density count both signs. Generic `atom_correlation_analysis` also dispatches to Pearson correlation today but has a broader declared interface. It stays separate. The new edge, triangle, source and cohort operations each have a distinct registered operation ID.

## Validation and evidence

Install the scientific and MNE extras for optical workflows. The optional `causal` and `mtrenirs` extras provide their respective runtimes. GUDHI is an independent test dependency. The examples in [network tests](../../tests/test_research_atoms.py) and [joined workflow tests](../../tests/test_research_flow.py) exercise compilation, numerical checks, artifacts and upstream checksums.

```sh
python -m pip install -e '.[research-test]'
python -m pytest -q tests/test_research*.py
```

For an optional end-to-end data check, set `FNIRS_RESEARCH_TAPPING_DIR` to the BIDS-NIRS tapping example root. The test uses five different subjects, verifies optical-density recovery from the converted concentrations, computes full-run triangle means and edge correlations, and checks topology on eight frames per recording. The held-out subject is excluded from the four-subject reference.

The official SPM example is optional. Set `FNIRS_SPM_DCM_REFERENCE_DIR` to its extracted directory and `FNIRS_SPM_ROOT` to a trusted SPM installation to check region selection and staged inputs. This test intercepts the external call before inversion.

The [method table](../../fnirs_flow/registry/methodatom_lib/method_atoms.csv), [source records](../../fnirs_flow/registry/methodatom_lib/sources.csv) and [links](../../fnirs_flow/registry/methodatom_lib/atom_evidence_links.csv) preserve implementation scope. The four full-text sources support specific sections. Fischer and Chu were assessed at abstract level. The CausalMorph and MtReNIRS adapters also use public code. Review study-specific validity separately from numerical agreement.

### Registry QA on 13 December 2026

The structural validator reported zero errors and zero warnings in both source trees. The v1.3.3 library contained 1,635 sources, 141 method records, 475 parameter candidates, 63 slot contracts and 3,251 evidence links. It also contains one adapter definition, seven risk rules, eight reporting requirements and five scenario templates. Method records cover the literature-derived part of the 255 registered templates.

All 24 additions and the two SPM extensions have source links. The 51 new parameters remain candidates. The external SPM inversion, subject-specific photon transport, atlas choice, regional weighting and cohort validity need separate review. The five-recording test checks execution and numerical consistency only.

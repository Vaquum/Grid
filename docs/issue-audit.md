# Issue audit — 16 October 2026

The initial 37 issues were reviewed against main (`023df44`) and merged PRs.
The 24 closed issues already have merged implementations; none needs reopening.
This audit covers the initial 13 open issues and eleven requests filed during
implementation (#78, #80, #81, #82, #83, #84, #85, #87, #89, #90, #92). Remaining
changes share this PR; merged work and existing PRs are recorded below.

| Issue | Disposition |
| --- | --- |
| [#73](https://github.com/Vaquum/Grid/issues/73) | Include Node 24, the analysis worker and ES-module metadata in the final image; exercise the agent against recorded data in that image. |
| [#74](https://github.com/Vaquum/Grid/issues/74) | Derive parameter roles exclusively from the Limen manifest, recognize native rule metrics and map supported test metrics to recorded halves. |
| [#75](https://github.com/Vaquum/Grid/issues/75) | Expose execution preflight separately from schema validation and reject unsupported worker combinations before creating a run. Advertise the restrictions. |
| [#76](https://github.com/Vaquum/Grid/issues/76) | Use affinity and cgroup quotas for capacity, shard admission and native thread allocation, including manifest workers. |
| [#78](https://github.com/Vaquum/Grid/issues/78) | Automatically discover all project runs across shared services and restart; enable a private agent connection on the production service and identify the UI origin/instance. |
| [#80](https://github.com/Vaquum/Grid/issues/80) | Preserve sparse/all-null half arrays, fail closed on unavailable first-half gates, and report mixed-scope selection without certifying isolation. |
| [#81](https://github.com/Vaquum/Grid/issues/81) | Prefer recorded timestamps; otherwise recover exact test bars through the original manifest in Limen, supporting native Parquet/Arrow sources and rejecting missing or inconsistent timestamps. |
| [#82](https://github.com/Vaquum/Grid/issues/82) | Remains open: native factorized random traversal requires [Limen #924](https://github.com/Vaquum/Limen/issues/924). Advertise the missing capability and reject random/shuffled factorized manifests. This PR does not claim randomized factorial levels satisfy random candidate sampling. |
| [#83](https://github.com/Vaquum/Grid/issues/83) | Reject unresolved `recency_n`/`persistence_n` references and invalid constants before starting a run. Constant positive integers remain supported; native reference resolution is tracked in [Limen #925](https://github.com/Vaquum/Limen/issues/925). |
| [#84](https://github.com/Vaquum/Grid/issues/84) | Merged in [PR #86](https://github.com/Vaquum/Grid/pull/86). Integrate its deferred run loading with shared-project discovery: enumerate unopened histories without counting CSV rows, resolve selected project IDs, and preserve its retry/reconnect behavior. |
| [#85](https://github.com/Vaquum/Grid/issues/85) | Rank cohorts exclusively on finite first-half evidence, regardless of second-half values or availability; preserve unavailable held-out results. |
| [#87](https://github.com/Vaquum/Grid/issues/87) | Already implemented in [PR #88](https://github.com/Vaquum/Grid/pull/88), with passing local and CI checks. Omit duplicate Trials changes from this PR. |
| [#89](https://github.com/Vaquum/Grid/issues/89) | Capture only the selected run for agent analysis and pinned snapshots; avoid a full-pack parse/serialize pass, defer Board effects for schema/gates/cohort/manifest queries, and report capture/envelope/worker times and retained bytes. Compare identical evidence with an unrelated 5,000-row telemetry run. |
| [#90](https://github.com/Vaquum/Grid/issues/90) | Already has [PR #91](https://github.com/Vaquum/Grid/pull/91): a bounded 199 GB filesystem, dedicated Docker engine, migration and fail-closed deployment checks. Its production migration and validation remain owned by that PR; do not duplicate or claim its deployment here. |
| [#92](https://github.com/Vaquum/Grid/issues/92) | Already implemented in [PR #93](https://github.com/Vaquum/Grid/pull/93), covering non-root storage checks while preserving the kernel boundary. Omit duplicate deployment changes. |
| [#54](https://github.com/Vaquum/Grid/issues/54), v5.24.1 | Upstream documentation update. Grid already invokes the documented CLI/Python routes. No feature change. |
| [#57](https://github.com/Vaquum/Grid/issues/57), v5.25.0 | Already installed in the image. Native workers remain distinct from Grid shards; admission and CPU budgeting are covered by #75/#76. |
| [#66](https://github.com/Vaquum/Grid/issues/66), v5.25.1 | Captured aggregates and nullable CSV fixes are upstream. Grid already reads CSV aggregates and preserves nulls. Included in the new image pin. |
| [#67](https://github.com/Vaquum/Grid/issues/67), v5.25.2 | Preparation reuse is upstream execution behavior. Included in the new image pin; no Grid analysis contract change. |
| [#68](https://github.com/Vaquum/Grid/issues/68), v5.25.3 | Polars/sklearn conversions belong to upstream fitting. Included in the new image pin. |
| [#69](https://github.com/Vaquum/Grid/issues/69), v5.25.4 | Calibration decision preservation is upstream. Included in the new image pin. |
| [#70](https://github.com/Vaquum/Grid/issues/70), v5.26.0 | Target source exclusions are applied by Limen during preparation/inference. Grid preserves the manifest and delegates both routes. Included in the new image pin. |
| [#71](https://github.com/Vaquum/Grid/issues/71), v5.26.1 | Fixed trade-source reuse is upstream. Included in the new image pin. |
| [#72](https://github.com/Vaquum/Grid/issues/72), v5.27.0 | Declared column shims are prepared by Limen. Grid preserves their declarations; no separate transform implementation is needed. Pin the image to this release. |

Release dispositions use the linked upstream PRs and the corresponding
[Limen releases](https://github.com/Vaquum/Limen/releases). They do not imply
new upstream support for combining factorization and parallel rounds.

## 17 October 2026: compressed artifacts

- [#97](https://github.com/Vaquum/Grid/issues/97): support Limen 5.29's
  `gzip-jsonl-v1` metadata, concatenated gzip round members and shared
  `round_market/<sha256>.json.gz` blobs. Local and SSH followers wait for
  complete members; cohort reads retain compressed offsets. Market reads
  validate gzip integrity, content hashes and array lengths. Training
  exports hydrate selected records into legacy JSONL with matching metadata.
- [#96](https://github.com/Vaquum/Grid/issues/96): install Limen 5.29.0,
  including 5.28's XGBoost manifest controls and Python SFD extensions.
  Grid already preserves model parameters and delegates execution to Limen.
- #82 remains open while Limen #924 is open; this upgrade adds no native
  factorized random traversal.

## 18 October 2026: Limen 5.29.1–5.30.2

All eleven open release notices are processed together. The previous batch
was merged in PR #98 through Limen 5.29.0; no closed release is reopened.
The image now installs 5.30.2. Historical fixtures retain their original
recorded versions.

| Issue / release | Upstream change and Grid disposition |
| --- | --- |
| [#103](https://github.com/Vaquum/Grid/issues/103), 5.29.1 | [Limen #932](https://github.com/Vaquum/Limen/pull/932) resolves temporal rule parameters. Advertise support from the actual runtime; delegate modern validation to Limen and preserve rejection on older runtimes. |
| [#104](https://github.com/Vaquum/Grid/issues/104), 5.29.2 | [Limen #931](https://github.com/Vaquum/Limen/pull/931) accelerates indicators without changing their output contract. Adopt via the image pin. |
| [#109](https://github.com/Vaquum/Grid/issues/109), 5.29.3 | [Limen #935](https://github.com/Vaquum/Limen/pull/935) accelerates composite price lines. Adopt upstream implementation; no Grid calculation changes. |
| [#112](https://github.com/Vaquum/Grid/issues/112), 5.29.4 | [Limen #939](https://github.com/Vaquum/Limen/pull/939) accelerates remaining candlestick indicators. Adopt via the image pin. |
| [#113](https://github.com/Vaquum/Grid/issues/113), 5.29.5 | [Limen #956](https://github.com/Vaquum/Limen/pull/956) changes upstream coverage instrumentation only. No Grid CI or interpreter changes required. |
| [#114](https://github.com/Vaquum/Grid/issues/114), 5.29.6 | [Limen #954](https://github.com/Vaquum/Limen/pull/954) accelerates parameter materialization and repairs upstream worker tests. Adopt native parameter construction; preserve Grid CPU admission. |
| [#115](https://github.com/Vaquum/Grid/issues/115), 5.29.7 | [Limen #958](https://github.com/Vaquum/Limen/pull/958) corrects upstream coverage/governance contracts. No downstream CI change. |
| [#116](https://github.com/Vaquum/Grid/issues/116), 5.29.8 | [Limen #940](https://github.com/Vaquum/Limen/pull/940) accelerates extrema and ultimate oscillator calculations. Adopt via the image pin. |
| [#117](https://github.com/Vaquum/Grid/issues/117), 5.30.0 | [Limen #943](https://github.com/Vaquum/Limen/pull/943) adds native recording policies. Preserve manifest declarations/defaults, verify omitted-prediction market alignment, and document unavailable cohort evidence and native resume restrictions. |
| [#118](https://github.com/Vaquum/Grid/issues/118), 5.30.1 | [Limen #941](https://github.com/Vaquum/Limen/pull/941) accelerates SMA and reuses MAMA. Adopt via the image pin; no alternate indicator implementation. |
| [#119](https://github.com/Vaquum/Grid/issues/119), 5.30.2 | [Limen #960](https://github.com/Vaquum/Limen/pull/960) strengthens upstream coverage regression tests. No Grid CI change. |

The batch does not resolve #82, #99–#102, #105, #110 or #111. Exact retained
evidence in #106/#107 remains the separate PR #108. Configurable omission
is not lossless analytical retention and does not enable lighter-run resume.

## 19 December 2026: Limen 5.31.0–6.0.1

All 62 open release notices are processed together. The previous batch was
merged in PR #120 through Limen 5.30.2; no closed release is reopened. The
image now installs 6.0.1 and caps scikit-learn below 1.10: 1.10 removes
`LogisticRegression(penalty=...)`, which Limen's `logreg_binary` still passes,
and Limen itself allows any scikit-learn below 2. Retention and native replay
admit 6.0.1. Historical fixtures retain their original recorded versions.

| Issue / release | Upstream change and Grid disposition |
| --- | --- |
| [#121](https://github.com/Vaquum/Grid/issues/121), 5.31.0 | [Limen #961](https://github.com/Vaquum/Limen/pull/961). Seeded shuffled grid traversal for factorized runs. Grid's preflight still rejects random and shuffled factorized manifests; adopting this is [#82](https://github.com/Vaquum/Grid/issues/82)'s work. |
| [#122](https://github.com/Vaquum/Grid/issues/122), 5.31.1 | [Limen #962](https://github.com/Vaquum/Limen/pull/962). New compact runs write `gzip-jsonl-v2`, which moves predictions and probabilities to `round_signals/<sha256>.json.gz`. Grid reads v2 for runs, cohorts, follow, packs and training exports, verifying each blob's digest, count and alignment; retention keeps, prunes and restores `round_signals/` with `round_market/`. |
| [#123](https://github.com/Vaquum/Grid/issues/123), 5.31.2 | [Limen #965](https://github.com/Vaquum/Limen/pull/965). Unset recording groups now default to omitted, and `metadata.json` always records the policy. A legacy launch (`execution`/`outputs` flags) writes each unset `uel.recording` group as `true`, so it keeps the complete recording it always had. |
| [#124](https://github.com/Vaquum/Grid/issues/124), 5.32.0 | [Limen #963](https://github.com/Vaquum/Limen/pull/963). Advisory report that Grid does not read. Adopt via the image pin; no Grid change. |
| [#125](https://github.com/Vaquum/Grid/issues/125), 5.32.1 | [Limen #967](https://github.com/Vaquum/Limen/pull/967). Precision changes in Limen's computed values and versioned sampling checkpoints. Adopt via the image pin; no Grid change. |
| [#126](https://github.com/Vaquum/Grid/issues/126), 5.33.0 | [Limen #968](https://github.com/Vaquum/Limen/pull/968). New Sobol search strategy. Named launches and shards still require `random` or `grid`; Grid adds no Sobol support. |
| [#127](https://github.com/Vaquum/Grid/issues/127), 5.34.0 | [Limen #970](https://github.com/Vaquum/Limen/pull/970). New common-strategy SFD and template; Grid lists Limen's templates from the runtime. Adopt via the image pin; no Grid change. |
| [#128](https://github.com/Vaquum/Grid/issues/128), 5.34.1 | [Limen #974](https://github.com/Vaquum/Limen/pull/974). Adopt via the image pin; no Grid change. |
| [#129](https://github.com/Vaquum/Grid/issues/129), 5.34.2 | [Limen #986](https://github.com/Vaquum/Limen/pull/986). Upstream CI, governance or documentation only. No Grid change. |
| [#130](https://github.com/Vaquum/Grid/issues/130), 5.34.3 | [Limen #977](https://github.com/Vaquum/Limen/pull/977). Adopt via the image pin; no Grid change. |
| [#131](https://github.com/Vaquum/Grid/issues/131), 5.35.0 | [Limen #987](https://github.com/Vaquum/Limen/pull/987). Family acceptance reports that Grid does not read. Adopt via the image pin; no Grid change. |
| [#132](https://github.com/Vaquum/Grid/issues/132), 5.35.1 | [Limen #988](https://github.com/Vaquum/Limen/pull/988). Adopt via the image pin; no Grid change. |
| [#135](https://github.com/Vaquum/Grid/issues/135), 5.35.2 | [Limen #996](https://github.com/Vaquum/Limen/pull/996). Limen's Cohort refuses walk-forward sources; Make predictor reports the worker's refusal. Adopt via the image pin; no Grid change. |
| [#136](https://github.com/Vaquum/Grid/issues/136), 5.36.0 | [Limen #997](https://github.com/Vaquum/Limen/pull/997). Adopt via the image pin; no Grid change. |
| [#137](https://github.com/Vaquum/Grid/issues/137), 5.37.0 | [Limen #998](https://github.com/Vaquum/Limen/pull/998). Final-window reservations are Limen research controls carried in the manifest. Adopt via the image pin; no Grid change. |
| [#139](https://github.com/Vaquum/Grid/issues/139), 5.38.0 | [Limen #1003](https://github.com/Vaquum/Limen/pull/1003). Python-origin Sensors; Grid's predictor uses the compiled Trainer path. Adopt via the image pin; no Grid change. |
| [#140](https://github.com/Vaquum/Grid/issues/140), 5.39.0 | [Limen #1002](https://github.com/Vaquum/Limen/pull/1002). Adopt via the image pin; no Grid change. |
| [#141](https://github.com/Vaquum/Grid/issues/141), 5.39.1 | [Limen #1012](https://github.com/Vaquum/Limen/pull/1012). Upstream CI, governance or documentation only. No Grid change. |
| [#142](https://github.com/Vaquum/Grid/issues/142), 5.40.0 | [Limen #1010](https://github.com/Vaquum/Limen/pull/1010). `Sensor.from_model` and `Cohort.from_python` are new Python routes; Grid's predictor keeps `Trainer` and `Cohort(rounds=...)`, whose signatures are unchanged. Adopt via the image pin; no Grid change. |
| [#143](https://github.com/Vaquum/Grid/issues/143), 5.40.1 | [Limen #1023](https://github.com/Vaquum/Limen/pull/1023). Upstream CI, governance or documentation only. No Grid change. |
| [#144](https://github.com/Vaquum/Grid/issues/144), 5.41.0 | [Limen #1024](https://github.com/Vaquum/Limen/pull/1024). Adopt via the image pin; no Grid change. |
| [#145](https://github.com/Vaquum/Grid/issues/145), 5.42.0 | [Limen #1040](https://github.com/Vaquum/Limen/pull/1040). Adopt via the image pin; no Grid change. |
| [#146](https://github.com/Vaquum/Grid/issues/146), 5.42.1 | [Limen #1044](https://github.com/Vaquum/Limen/pull/1044). Adopt via the image pin; no Grid change. |
| [#147](https://github.com/Vaquum/Grid/issues/147), 5.43.0 | [Limen #1042](https://github.com/Vaquum/Limen/pull/1042). Adopt via the image pin; no Grid change. |
| [#148](https://github.com/Vaquum/Grid/issues/148), 5.43.1 | [Limen #1050](https://github.com/Vaquum/Limen/pull/1050). Adopt via the image pin; no Grid change. |
| [#150](https://github.com/Vaquum/Grid/issues/150), 5.44.0 | [Limen #1041](https://github.com/Vaquum/Limen/pull/1041). Adopt via the image pin; no Grid change. |
| [#151](https://github.com/Vaquum/Grid/issues/151), 5.44.1 | [Limen #1053](https://github.com/Vaquum/Limen/pull/1053). Adopt via the image pin; no Grid change. |
| [#152](https://github.com/Vaquum/Grid/issues/152), 5.44.2 | [Limen #1055](https://github.com/Vaquum/Limen/pull/1055). Upstream CI, governance or documentation only. No Grid change. |
| [#153](https://github.com/Vaquum/Grid/issues/153), 5.44.3 | [Limen #1064](https://github.com/Vaquum/Limen/pull/1064). Adopt via the image pin; no Grid change. |
| [#154](https://github.com/Vaquum/Grid/issues/154), 5.44.4 | [Limen #1074](https://github.com/Vaquum/Limen/pull/1074). Upstream CI, governance or documentation only. No Grid change. |
| [#155](https://github.com/Vaquum/Grid/issues/155), 5.45.0 | [Limen #1072](https://github.com/Vaquum/Limen/pull/1072). Adopt via the image pin; no Grid change. |
| [#156](https://github.com/Vaquum/Grid/issues/156), 5.45.1 | [Limen #1076](https://github.com/Vaquum/Limen/pull/1076). Adopt via the image pin; no Grid change. |
| [#157](https://github.com/Vaquum/Grid/issues/157), 5.45.2 | [Limen #1067](https://github.com/Vaquum/Limen/pull/1067). Adopt via the image pin; no Grid change. |
| [#158](https://github.com/Vaquum/Grid/issues/158), 5.45.3 | [Limen #1068](https://github.com/Vaquum/Limen/pull/1068). Upstream CI, governance or documentation only. No Grid change. |
| [#159](https://github.com/Vaquum/Grid/issues/159), 5.45.4 | [Limen #1086](https://github.com/Vaquum/Limen/pull/1086). Upstream CI, governance or documentation only. No Grid change. |
| [#160](https://github.com/Vaquum/Grid/issues/160), 5.45.5 | [Limen #1088](https://github.com/Vaquum/Limen/pull/1088). Ridge cohort ids change because the aggregation mode is part of their identity. A predictor made before this keeps its recorded id; making it again gives a new one. |
| [#161](https://github.com/Vaquum/Grid/issues/161), 5.45.6 | [Limen #1087](https://github.com/Vaquum/Limen/pull/1087). Adopt via the image pin; no Grid change. |
| [#162](https://github.com/Vaquum/Grid/issues/162), 5.45.7 | [Limen #1095](https://github.com/Vaquum/Limen/pull/1095). Adopt via the image pin; no Grid change. |
| [#163](https://github.com/Vaquum/Grid/issues/163), 5.45.8 | [Limen #1085](https://github.com/Vaquum/Limen/pull/1085). Upstream CI, governance or documentation only. No Grid change. |
| [#164](https://github.com/Vaquum/Grid/issues/164), 5.45.9 | [Limen #1115](https://github.com/Vaquum/Limen/pull/1115). Upstream CI, governance or documentation only. No Grid change. |
| [#165](https://github.com/Vaquum/Grid/issues/165), 5.45.10 | [Limen #1117](https://github.com/Vaquum/Limen/pull/1117). Adopt via the image pin; no Grid change. |
| [#166](https://github.com/Vaquum/Grid/issues/166), 5.45.12 | [Limen #1083](https://github.com/Vaquum/Limen/pull/1083). Adopt via the image pin; no Grid change. |
| [#167](https://github.com/Vaquum/Grid/issues/167), 5.45.13 | [Limen #1075](https://github.com/Vaquum/Limen/pull/1075). Adopt via the image pin; no Grid change. |
| [#168](https://github.com/Vaquum/Grid/issues/168), 5.45.15 | [Limen #1114](https://github.com/Vaquum/Limen/pull/1114). Adopt via the image pin; no Grid change. |
| [#169](https://github.com/Vaquum/Grid/issues/169), 5.45.16 | [Limen #1122](https://github.com/Vaquum/Limen/pull/1122). Upstream CI, governance or documentation only. No Grid change. |
| [#170](https://github.com/Vaquum/Grid/issues/170), 5.45.17 | [Limen #1119](https://github.com/Vaquum/Limen/pull/1119). Adopt via the image pin; no Grid change. |
| [#171](https://github.com/Vaquum/Grid/issues/171), 5.45.18 | [Limen #1126](https://github.com/Vaquum/Limen/pull/1126). Upstream CI, governance or documentation only. No Grid change. |
| [#172](https://github.com/Vaquum/Grid/issues/172), 5.45.19 | [Limen #1127](https://github.com/Vaquum/Limen/pull/1127). Adopt via the image pin; no Grid change. |
| [#173](https://github.com/Vaquum/Grid/issues/173), 5.45.20 | [Limen #1112](https://github.com/Vaquum/Limen/pull/1112). Adopt via the image pin; no Grid change. |
| [#174](https://github.com/Vaquum/Grid/issues/174), 5.45.21 | [Limen #1130](https://github.com/Vaquum/Limen/pull/1130). Upstream CI, governance or documentation only. No Grid change. |
| [#175](https://github.com/Vaquum/Grid/issues/175), 5.45.22 | [Limen #1135](https://github.com/Vaquum/Limen/pull/1135). Upstream CI, governance or documentation only. No Grid change. |
| [#176](https://github.com/Vaquum/Grid/issues/176), 5.45.23 | [Limen #1133](https://github.com/Vaquum/Limen/pull/1133). Adopt via the image pin; no Grid change. |
| [#177](https://github.com/Vaquum/Grid/issues/177), 5.45.24 | [Limen #1124](https://github.com/Vaquum/Limen/pull/1124). Upstream CI, governance or documentation only. No Grid change. |
| [#178](https://github.com/Vaquum/Grid/issues/178), 5.45.25 | [Limen #1138](https://github.com/Vaquum/Limen/pull/1138). Upstream CI, governance or documentation only. No Grid change. |
| [#179](https://github.com/Vaquum/Grid/issues/179), 5.45.26 | [Limen #1143](https://github.com/Vaquum/Limen/pull/1143). Upstream CI, governance or documentation only. No Grid change. |
| [#180](https://github.com/Vaquum/Grid/issues/180), 5.45.27 | [Limen #1140](https://github.com/Vaquum/Limen/pull/1140). Upstream CI, governance or documentation only. No Grid change. |
| [#181](https://github.com/Vaquum/Grid/issues/181), 5.45.29 | [Limen #1147](https://github.com/Vaquum/Limen/pull/1147). Adopt via the image pin; no Grid change. |
| [#182](https://github.com/Vaquum/Grid/issues/182), 5.46.0 | [Limen #1136](https://github.com/Vaquum/Limen/pull/1136). Adopt via the image pin; no Grid change. |
| [#183](https://github.com/Vaquum/Grid/issues/183), 5.46.1 | [5.46.1 release](https://github.com/Vaquum/Limen/releases/tag/v5.46.1), 14 PRs. YAML, resume, recording-evidence, parallel-architecture and preparation fixes. Adopt via the image pin; no Grid change. |
| [#184](https://github.com/Vaquum/Grid/issues/184), 5.46.2 | [5.46.2 release](https://github.com/Vaquum/Limen/releases/tag/v5.46.2), 18 PRs. Refuses an occupied CLI result directory and requires date-window ends on the source bar grid; Grid's launches pass both on the image's native proof. Adopt via the image pin; no Grid change. |
| [#185](https://github.com/Vaquum/Grid/issues/185), 6.0.0 | [6.0.0 release](https://github.com/Vaquum/Limen/releases/tag/v6.0.0), 78 PRs. Log and UEL tables move from pandas to Polars; Grid reads Limen only through files, the CLI and its predictor worker, none of which use those tables. Execution preflight now refuses a declared parameter nothing consumes; the native release proof binds `hold_bars` in its recording runs. The manifest schema no longer has `uel.post_processing`, which already defaulted to off; the retention proof stops setting it. Factorized admission moved from `_factorize._check_manifest` into `FactorizedRounds`; native replay applies the same checks before planning a model replay. New architectures and templates arrive through the runtime. |
| [#186](https://github.com/Vaquum/Grid/issues/186), 6.0.1 | [Limen #1354](https://github.com/Vaquum/Limen/pull/1354). Republishes 6.0.0 under an unused version. Pin the image to this release. |

The batch does not resolve #82. Serving cohort predictions to Nexus (#187)
builds on this release separately.

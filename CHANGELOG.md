# Changelog

## v0.2.0 on 29th of December, 2026

- Add per-series predictor activation in the Cohort view and through `grid_predictor_activate`.
- Add `grid.limen_serve` to publish binary predictions and `serving_manifest.json` for Nexus.

## v0.3.0 on 31st of December, 2026

- Add single-member `target_exposure` predictors and publish their fractional targets and `trade_contract.json` for Nexus.
- Keep a series offline after an invalid signed target until a later usable target arrives. Mark the invalid row as a sensor error when serving resumes.
- Reject mixed and multi-member target-exposure selections at activation and during serving.

## v0.4.0 on 2nd of January, 2027

- Add the optional serving scheduler with a read-only bar store and a separate output directory under `/srv/grid`.
- Report an unhealthy scheduler after 120 seconds without publication.

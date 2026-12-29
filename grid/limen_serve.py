"""Refresh active binary predictors in Limen's Python every minute."""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import pickle
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .limen_cohort import keep, version, write
from .serving import active, component, members, series_for

__all__ = ['bind', 'main', 'tick']

LOG = logging.getLogger(__name__)
WARMUP = 2000
INTERVAL = 60
REASONS = {None: 0, 'warm-up': 1, 'inside-training-window': 2,
           'null-features': 3, 'sensor-error': 4}
pl: Any = importlib.import_module('polars')
limen: Any = importlib.import_module('limen')


def bars(root: Path, series: str) -> Any:

    '''
    Compute the closed bars by excluding the forming bar.

    Args:
        root (Path): Read-only directory of bar series
        series (str): Bar series name

    Returns:
        Any: Klines dataset with the closed bars in timestamp order
    '''

    data: Any = importlib.import_module('limen.data')
    frame = data.HistoricalData().get_arrow_file(
        str(root / series / 'latest.arrow'))
    return frame.filter(pl.col('datetime') < pl.col('datetime').max())


def load_sensor(directory: Path, pid: str, release: str | None,
                sklearn: str | None) -> Any:

    '''
    Compute the reusable sensor from a versioned store.

    Args:
        directory (Path): Training result directory
        pid (str): Selected permutation identifier
        release (str | None): Installed Limen version
        sklearn (str | None): Installed scikit-learn version

    Returns:
        Any: Matching sensor or None when retraining is required
    '''

    store = directory / 'sensors'
    try:
        meta = json.loads((store / (pid + '.json')).read_bytes())
        if (isinstance(meta, dict) and meta['limen_version'] == release and
                meta['sklearn_version'] == sklearn and
                meta['permutation_id'] == pid):
            with (store / (pid + '.pkl')).open('rb') as stream:
                sensor = pickle.load(stream)
            if (sensor.manifest_id == meta['manifest_id'] and
                    sensor.permutation_id == pid):
                return sensor
    except (FileNotFoundError, KeyError, json.JSONDecodeError,
            EOFError, pickle.UnpicklingError):
        return None
    return None


def bind(folder: Path, spec: dict[str, Any]) -> Any:

    '''
    Create a verified cohort and retrain missing or stale members.

    Args:
        folder (Path): Saved predictor directory
        spec (dict[str, Any]): Saved cohort definition

    Returns:
        Any: Bound Limen cohort with its original identity
    '''

    release = version('vaquum-limen', 'limen')
    sklearn = version('scikit-learn')
    trainers: dict[Path, Any] = {}
    sensors: list[Any] = []
    rounds = members(folder, spec)
    for directory, pid in rounds:
        sensor = load_sensor(directory, pid, release, sklearn)
        if sensor is None:
            if directory not in trainers:
                trainers[directory] = limen.Trainer(str(directory))
            sensor, = trainers[directory].train([pid])
            keep(str(directory), sensor, release, sklearn)
        sensors.append(sensor)
    if spec.get('rounds'):
        cohort = limen.Cohort(rounds=[(str(d), p) for d, p in rounds])
    else:
        cohort = limen.Cohort(experiment_log_path=str(folder / 'experiment'),
                              permutation_ids=spec['permutation_ids'])
    cohort.set_members(sensors)
    if cohort.cohort_id != spec['cohort_id']:
        raise ValueError('The bound cohort no longer matches its saved id')
    return cohort


def predictions(rows: list[Any]) -> Any:

    '''
    Compute the binary prediction frame in timestamp order.

    Args:
        rows (list[Any]): Limen bar predictions

    Returns:
        Any: Frame with 'ts', 'prediction', 'probability' and 'reason_code'
    '''

    values = [row for row in rows if row.datetime is not None]
    if any(row.prediction not in (None, 0, 1) for row in values):
        raise ValueError('Expected binary predictions')
    dates = pl.Series([row.datetime for row in values])
    return pl.DataFrame({
        'ts': dates.dt.epoch('ns') if values else [],
        'prediction': [row.prediction for row in values],
        'probability': [row.probability for row in values],
        'reason_code': [REASONS[row.reason] for row in values],
    }, schema={'ts': pl.Int64, 'prediction': pl.Float64,
               'probability': pl.Float64, 'reason_code': pl.Int8}).sort('ts')


def valid_frame(frame: Any) -> bool:

    '''
    Check the serving schema and binary row constraints.

    Args:
        frame (Any): Published or newly scored predictions

    Returns:
        bool: Whether all rows can be served
    '''

    if frame.schema != predictions([]).schema:
        return False
    ts = frame['ts']
    probability = frame['probability'].drop_nulls()
    return bool(ts.null_count() == 0 and ts.is_sorted()
                and ts.n_unique() == frame.height
                and frame['prediction'].drop_nulls().is_in([0, 1]).all()
                and probability.is_finite().all()
                and probability.is_between(0, 1).all()
                and frame['reason_code'].null_count() == 0
                and frame['reason_code'].is_in(list(REASONS.values())).all())


def _withdraw(output: Path, series: str) -> None:
    manifest = output / 'serving_manifest.json'
    if manifest.exists():
        saved = json.loads(manifest.read_bytes())
        if series in saved['series']:
            del saved['series'][series]
            write(str(manifest), saved)


def refresh(folder: Path, series: str, arrow: Path, output: Path
            ) -> dict[str, Any]:

    '''
    Compute the backfill or append new rows with warm-up history.

    Args:
        folder (Path): Saved predictor directory
        series (str): Bar series name
        arrow (Path): Read-only directory of bar series
        output (Path): Serving directory for this scheduler

    Returns:
        dict[str, Any]: Manifest entry for the published series
    '''

    spec = json.loads((folder / 'cohort.json').read_bytes())
    if spec['state'] != 'made' or series_for(folder, spec) != series:
        raise ValueError('Active predictor does not match the series')
    identity = spec['cohort_id']
    directory = output / series
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'latest.arrow'
    marker = directory / 'cohort_id'
    pending = marker.with_suffix('.tmp')
    same = (not pending.exists() and marker.is_file() and path.is_file()
            and marker.read_text().strip() == identity)
    previous = pl.read_ipc(path) if same else predictions([])
    closed = bars(arrow, series)
    dates = closed['datetime'].dt.epoch('ns')
    if same and (not valid_frame(previous) or not previous['ts'].equals(
            dates.head(previous.height))):
        previous = predictions([])
        same = False
    last = previous['ts'].max()
    count = (closed.height if last is None else
             closed.filter(pl.col('datetime').dt.epoch('ns') > last).height)
    frame = previous
    if count or not same:
        tail = closed.tail(WARMUP + count)
        frame = predictions(bind(folder, spec).predict_all(tail)) if count \
            else predictions([])
        if last is not None:
            frame = pl.concat([previous, frame.filter(pl.col('ts') > last)])
        if not valid_frame(frame) or not frame['ts'].equals(dates):
            raise ValueError('Invalid predictions for closed bars')
        tmp = path.with_suffix('.tmp')
        frame.rechunk().write_ipc(tmp, compression='uncompressed')
        if not same:
            _withdraw(output, series)
            pending.write_text(identity)
        tmp.replace(path)
        if not same:
            pending.replace(marker)
    return {'cohort_id': identity, 'name': folder.name,
            'path': f"{series}/latest.arrow", 'rows': frame.height,
            'max_ts': frame['ts'].max(), 'prediction_mode': 'binary',
            'trade_contract_digest': None}


def tick(project: Path, arrow: Path, output: Path) -> None:

    '''
    Create a manifest of successful refreshes for this tick.

    Args:
        project (Path): Grid project directory
        arrow (Path): Read-only directory of bar series
        output (Path): Serving directory for this scheduler
    '''

    output.mkdir(parents=True, exist_ok=True)
    entries: dict[str, Any] = {}
    for series, name in active(project).items():
        try:
            folder = project / 'cohorts' / component(name)
            entries[series] = refresh(folder, series, arrow, output)
        except Exception:
            LOG.exception('Cannot refresh %s for %s', name, series)
    write(str(output / 'serving_manifest.json'), {
        'version': 1, 'generated_at': datetime.now(UTC).isoformat(
            timespec='seconds'), 'series': entries})


def main() -> None:

    '''
    Create a single scheduler for a trusted Grid project.
    '''

    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('project', 'arrow', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    args = parser.parse_args()
    while True:
        start = time.monotonic()
        tick(args.project, args.arrow, args.output)
        time.sleep(max(0, INTERVAL - (time.monotonic() - start)))


if __name__ == '__main__':
    main()

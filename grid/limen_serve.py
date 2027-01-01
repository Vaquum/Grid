"""Refresh active predictors in Limen's Python every minute."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import logging
import pickle
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .limen_cohort import keep, signed_identity, version, write
from .serving import active, component, members, series_for

__all__ = ['bind', 'main', 'tick']

LOG = logging.getLogger(__name__)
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
    Bind a verified predictor and retrain missing or stale members.

    Args:
        folder (Path): Saved predictor directory
        spec (dict[str, Any]): Saved cohort definition

    Returns:
        Any: Bound binary cohort or single signed sensor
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
    if spec.get('prediction_mode') == 'target_exposure':
        sensor, = sensors
        if (sensor.prediction_mode != 'target_exposure'
                or signed_identity(sensor) != (spec['cohort_id'],
                                               spec['trade_contract_digest'])):
            raise ValueError('The signed sensor or contract changed')
        return sensor
    if spec.get('rounds'):
        cohort = limen.Cohort(rounds=[(str(d), p) for d, p in rounds])
    else:
        cohort = limen.Cohort(experiment_log_path=str(folder / 'experiment'),
                              permutation_ids=spec['permutation_ids'])
    cohort.set_members(sensors)
    if cohort.cohort_id != spec['cohort_id']:
        raise ValueError('The bound cohort no longer matches its saved id')
    return cohort


def predictions(rows: list[Any], timestamps: Any,
                digest: str | None = None) -> Any:

    '''
    Compute the prediction frame in timestamp order.

    Args:
        rows (list[Any]): Limen bar predictions
        timestamps (Any): Original UTC nanoseconds in scoring order
        digest (str | None): Expected signed contract digest

    Returns:
        Any: Frame with 'ts', 'prediction', 'probability' and 'reason_code'
    '''

    values = [row for row in rows if row.datetime is not None]
    for row in values:
        if digest is None:
            if row.prediction not in (None, 0, 1):
                raise ValueError('Expected binary predictions')
        elif (row.reason is None or row.prediction is not None
              or row.trade_contract_digest is not None):
            if row.trade_contract_digest != digest:
                raise ValueError('Prediction contract digest mismatch')
    dates = pl.Series([row.datetime for row in values])
    if len(values) != len(rows) or len(rows) != len(timestamps):
        raise ValueError('Mismatched prediction count')
    if rows and not dates.dt.epoch('us').equals(timestamps // 1000):
        raise ValueError('Mismatched prediction timestamps')
    return pl.DataFrame({
        'ts': timestamps,
        'prediction': [row.prediction for row in values],
        'probability': [row.probability for row in values],
        'reason_code': [REASONS[row.reason] for row in values],
    }, schema={'ts': pl.Int64, 'prediction': pl.Float64,
               'probability': pl.Float64, 'reason_code': pl.Int8}).sort('ts')


def _historical_errors(frame: Any, cash_spot: bool, series: str) -> Any:

    '''
    Mark invalid targets as errors only after a later usable target arrives.

    Args:
        frame (DataFrame): Signed predictions sorted by 'ts'
        cash_spot (bool): Whether short positions are prohibited
        series (str): Series name for diagnostics

    Returns:
        DataFrame: Predictions with invalid historical targets marked as errors

    Raises:
        ValueError: No usable target follows the last invalid target
    '''


    target = frame['prediction']
    allowed = target.is_between(0 if cash_spot else -1, 1)
    usable = frame['reason_code'] == REASONS[None]
    invalid = usable & (~allowed).fill_null(False)
    if not invalid.any():
        return frame
    times = frame['ts']
    last = times.filter(allowed & usable).max()
    errors = times.filter(invalid)
    if last is None or last <= errors.max():
        raise ValueError(f"Invalid target for {series} at {errors.max()}")
    LOG.warning('Marked %s invalid targets for %s as errors, latest at %s',
                len(errors), series, errors.max())
    return frame.with_columns(
        pl.when(invalid).then(None).otherwise(pl.col(name)).alias(name)
        for name in ('prediction', 'probability')
    ).with_columns(
        pl.when(invalid).then(pl.lit(REASONS['sensor-error'], dtype=pl.Int8))
        .otherwise(pl.col('reason_code')).alias('reason_code'))


def valid_frame(frame: Any, signed: bool = False, *,
                cash_spot: bool = False) -> bool:

    '''
    Check the serving schema and prediction constraints.

    Args:
        frame (Any): Published or newly scored predictions
        signed (bool): Whether to allow fractional target exposures
        cash_spot (bool): Whether the product forbids short positions

    Returns:
        bool: Whether all rows can be served
    '''

    if frame.schema != predictions([], []).schema:
        return False
    ts = frame['ts']
    probability = frame['probability'].drop_nulls()
    targets = frame['prediction'].drop_nulls()
    lower = 0 if cash_spot else -1
    allowed = (targets.is_between(lower, 1) if signed
               else targets.is_in([0, 1]))
    return bool(ts.null_count() == 0 and ts.is_sorted()
                and ts.n_unique() == frame.height
                and allowed.all()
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


def _replace_contract(contract: Path, predictor: Any,
                      expected: str | None) -> None:
    if expected is not None:
        payload = json.dumps(predictor.trade_contract, sort_keys=True,
                             separators=(',', ':'), allow_nan=False)
        if hashlib.sha256(payload.encode()).hexdigest() != expected:
            raise ValueError('Trade contract digest mismatch')
        staged = contract.with_suffix('.tmp')
        staged.write_text(payload, encoding='utf-8')
        staged.replace(contract)
    else:
        contract.unlink(missing_ok=True)


def refresh(folder: Path, series: str, arrow: Path, output: Path
            ) -> dict[str, Any]:

    '''
    Score all closed bars when the input or output changes.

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
    mode = spec.get('prediction_mode', 'binary')
    signed = mode == 'target_exposure'
    expected = spec.get('trade_contract_digest')
    directory = output / series
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'latest.arrow'
    contract = directory / 'trade_contract.json'
    marker = directory / 'cohort_id'
    pending = marker.with_suffix('.tmp')
    same = (not pending.exists() and marker.is_file() and path.is_file()
            and marker.read_text().strip() == identity)
    closed = bars(arrow, series).rechunk()
    dates = closed['datetime'].dt.epoch('ns')
    stamp = directory / '.serving-cache'
    inputs = hashlib.sha256(closed.write_ipc(None).getbuffer())
    if signed:
        inputs.update(identity.encode())
    source = inputs.hexdigest()
    if signed:
        same = (same and contract.is_file()
                and hashlib.sha256(contract.read_bytes()).hexdigest()
                == expected)
    else:
        same = same and not contract.exists()
    if same and stamp.is_file():
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        unchanged = stamp.read_bytes() == f"{source} {digest}".encode()
    else:
        unchanged = False
    if not unchanged:
        predictor = bind(folder, spec)
        rows: list[Any] = (predictor.predict_all(closed)
                           if closed.height else [])
        frame = predictions(rows, dates, expected)
        cash = False
        if signed:
            product = predictor.trade_contract['policy']['product']
            cash = product['kind'] == 'cash_spot'
            frame = _historical_errors(frame, cash, series)
        if not (valid_frame(frame, signed, cash_spot=cash)
                and frame['ts'].equals(dates)):
            raise ValueError('Invalid predictions for closed bars')
        tmp = path.with_suffix('.tmp')
        frame.rechunk().write_ipc(tmp, compression='uncompressed')
        with tmp.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if not same:
            _withdraw(output, series)
            pending.write_text(identity)
            _replace_contract(contract, predictor, expected)
        tmp.replace(path)
        if not same:
            pending.replace(marker)
        cache = stamp.with_suffix('.tmp')
        cache.write_text(f"{source} {digest}")
        cache.replace(stamp)
    return {'cohort_id': identity, 'name': folder.name,
            'path': f"{series}/latest.arrow", 'rows': closed.height,
            'max_ts': dates.max(), 'prediction_mode': mode,
            'trade_contract_digest': expected}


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
    try:
        selection = active(project)
    except (OSError, ValueError):
        LOG.exception('Cannot read active cohorts')
        return
    for series, name in selection.items():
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
        try:
            tick(args.project, args.arrow, args.output)
        except Exception:
            LOG.exception('Serving tick failed, retrying next interval')
        time.sleep(max(0, INTERVAL - (time.monotonic() - start)))


if __name__ == '__main__':
    main()

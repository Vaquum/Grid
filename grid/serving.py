"""Resolve a predictor's training sources without importing Limen."""

import json
from pathlib import Path
from typing import Any, cast

__all__ = ['ACTIVE', 'active', 'component', 'members', 'series_for']

ACTIVE = 'active-cohorts.json'


def component(value: object) -> str:

    '''
    Check a single directory or file name from a saved selection.

    Args:
        value (object): Stored path component

    Returns:
        str: Checked name
    '''

    if not isinstance(value, str) or value == '..' or not Path(value).name \
            or Path(value).name != value:
        raise ValueError('Invalid predictor path component')
    return value


def members(folder: Path, spec: dict[str, Any]) -> list[tuple[Path, str]]:

    '''
    Compute the training directory for each cohort member.

    Args:
        folder (Path): Saved predictor directory
        spec (dict[str, Any]): Saved cohort definition

    Returns:
        list[tuple[Path, str]]: Ordered directories and round identifiers
    '''

    if spec.get('rounds'):
        return [(folder / 'experiments' / component(label),
                 component(pid))
                for label, pid in spec['rounds']]
    return [(folder / 'experiment', component(pid))
            for pid in spec['permutation_ids']]


def series_for(folder: Path, spec: dict[str, Any]) -> str:

    '''
    Compute the common Arrow series across all training shards.

    Args:
        folder (Path): Saved predictor directory
        spec (dict[str, Any]): Saved cohort definition

    Returns:
        str: Series name shared by all members
    '''

    series: set[str] = set()
    signed = spec.get('prediction_mode') == 'target_exposure'
    try:
        rounds = members(folder, spec)
        for directory in {d for d, _ in rounds}:
            meta = json.loads((directory / 'metadata.json').read_bytes())
            manifest = meta['yaml_reference']['sfd']['manifest']
            policy: dict[str, Any] = manifest.get('backtest') or {}
            if policy.get('prediction_mode') == 'target_exposure':
                signed = True
            source = manifest['data_source']
            if source['method'] != 'limen.data.HistoricalData.get_arrow_file':
                raise ValueError
            path = Path(source['params']['file_path'])
            if (path.name != 'latest.arrow' or not path.parent.name
                    or '..' in path.parts):
                raise ValueError
            series.add(path.parent.name)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError('Serving requires an Arrow data source at '
                         '<series>/latest.arrow for every member.') from exc
    if signed and len(rounds) != 1:
        raise ValueError('Target exposure requires exactly one member')
    if signed and (spec.get('prediction_mode') != 'target_exposure'
                   or not spec.get('trade_contract_digest')):
        raise ValueError('Rebuild the predictor with its trade contract')
    if len(series) != 1:
        raise ValueError('All members must use the same Arrow series.')
    return series.pop()


def active(root: Path) -> dict[str, str]:

    '''
    Compute the active predictors from the last saved selection.

    Args:
        root (Path): Project directory

    Returns:
        dict[str, str]: Mapping from each series to its active predictor
    '''

    try:
        selection: Any = json.loads((root / ACTIVE).read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(selection, dict):
        raise ValueError('Invalid active cohort selection')
    return {component(key): component(value)
            for key, value in cast(dict[str, str], selection).items()}

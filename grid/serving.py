"""Resolve a predictor's training sources without importing Limen."""

import hashlib
import json
from pathlib import Path
from typing import Any, cast

__all__ = ['ACTIVE', 'active', 'component', 'members', 'series_for',
           'signed_id']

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


def signed_id(manifest: str, permutation: str, digest: str) -> str:

    '''
    Compute the identity of a single signed predictor.

    Args:
        manifest (str): Training manifest id
        permutation (str): Selected round id
        digest (str): Limen trade contract digest

    Returns:
        str: Cohort id shared by training, activation and serving
    '''

    key = json.dumps([manifest, permutation, digest])
    return 'sha256:' + hashlib.sha256(key.encode()).hexdigest()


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
    mode = spec.get('prediction_mode', 'binary')
    signed = False
    manifest_id = None
    try:
        rounds = members(folder, spec)
        for directory in {d for d, _ in rounds}:
            meta = json.loads((directory / 'metadata.json').read_bytes())
            manifest = meta['yaml_reference']['sfd']['manifest']
            policy: Any = manifest.get('backtest')
            if policy is not None and not isinstance(policy, dict):
                raise ValueError
            settings = cast(dict[str, Any], policy or {})
            if settings.get('prediction_mode') == 'target_exposure':
                signed = True
                manifest_id = meta.get('manifest_id')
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
    if (signed or mode == 'target_exposure') and len(rounds) != 1:
        raise ValueError('Target exposure requires exactly one member')
    digest = spec.get('trade_contract_digest')
    if signed:
        if (mode != 'target_exposure' or not isinstance(digest, str)
                or not digest or not isinstance(manifest_id, str)
                or manifest_id != spec.get('manifest_id')
                or signed_id(manifest_id, rounds[0][1], digest)
                != spec.get('cohort_id')):
            raise ValueError('Signed predictor identity mismatch')
    elif mode != 'binary' or digest is not None:
        raise ValueError('Unexpected contract for binary predictor')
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

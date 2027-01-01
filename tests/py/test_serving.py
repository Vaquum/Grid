"""Run the serving checks in the Limen environment on Grid's real BTC bars."""

from __future__ import annotations

import gzip
import importlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'


def _train(root: Path, name: str, fixture: str) -> tuple[Path, list[str], Any]:
    pl: Any = importlib.import_module('polars')
    run: Any = importlib.import_module('limen.cli.commands.run')
    folder = root / 'cohorts' / name
    arrow = root / 'arrow'
    source = arrow / 'hour/latest.arrow'
    folder.mkdir(parents=True)
    source.parent.mkdir(parents=True, exist_ok=True)
    data = pl.read_parquet(
        FIXTURES / 'retention/btc_spot_hourly.parquet')
    data = data.filter(pl.col('datetime').dt.year() == 2025).head(
        4000).with_columns(
            pl.col('datetime').dt.epoch('ns').alias('ts')
        ).drop('datetime').rechunk()
    data.write_ipc(source)
    yaml = root / 'manifest.yaml'
    yaml.write_text((FIXTURES / fixture).read_text().replace(
        'ARROW_PATH', str(source)))
    run.run_experiment(yaml, results_base=folder, progress_bar=False)
    exp = folder / 'experiment'
    (folder / 'results/dev/experiment').rename(exp)
    with gzip.open(exp / 'round_data.jsonl.gz') as stream:
        ids = [json.loads(line)['round_id'] for line in stream]
    return folder, ids, data


@unittest.skipUnless(importlib.util.find_spec('limen'), 'needs Limen')
class TestServing(unittest.TestCase):
    def test_scheduler_retries_failed_tick(self) -> None:
        from grid import limen_serve as serve

        args = ['serve', '--project', '.', '--arrow', '.', '--output', '.']
        with patch('sys.argv', args), \
                patch.object(serve, 'tick',
                         side_effect=[OSError, KeyboardInterrupt]) as run, \
                patch.object(serve.time, 'sleep') as sleep, \
                self.assertLogs(serve.LOG, 'ERROR'), \
                self.assertRaises(KeyboardInterrupt):
            serve.main()
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once()

    def test_publish(self) -> None:
        from grid import limen_cohort
        from grid import limen_serve as serve

        pl: Any = importlib.import_module('polars')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, ids, data = _train(root, 'btc', 'serving.yaml')
            arrow = root / 'arrow'
            source = arrow / 'hour/latest.arrow'
            exp = folder / 'experiment'
            spec = folder / 'cohort.json'
            spec.write_text(json.dumps({'permutation_ids': ids}))
            limen_cohort.main(str(folder))
            active = root / 'active-cohorts.json'
            active.write_text(json.dumps({'hour': 'btc', 'day': 'missing'}))
            with self.assertLogs(serve.LOG, 'ERROR'):
                serve.tick(root, arrow, root / 'full')
            manifest = root / 'full/serving_manifest.json'
            entries = json.loads(manifest.read_bytes())['series']
            self.assertEqual(list(entries), ['hour'])
            self.assertEqual(entries['hour']['rows'], 3999)
            self.assertEqual(entries['hour']['max_ts'], data['ts'][-2])
            self.assertEqual(entries['hour']['prediction_mode'], 'binary')
            self.assertIsNone(entries['hour']['trade_contract_digest'])
            active.write_text(json.dumps({'hour': 'btc'}))
            payload = Path('hour/latest.arrow')
            full = (root / 'full' / payload).read_bytes()
            active.write_text('{')
            with self.assertLogs(serve.LOG, 'ERROR'):
                serve.tick(root, arrow, root / 'full')
            active.write_text(json.dumps({'hour': 'btc'}))
            data.with_columns(pl.col('ts') + 7).write_ipc(source)
            serve.tick(root, arrow, root / 'ns')
            ns = pl.read_ipc(root / 'ns' / payload)
            self.assertEqual(ns['ts'].to_list(),
                             (data['ts'].head(3999) + 7).to_list())
            output = root / 'incremental'
            path = output / payload
            data.head(3600).write_ipc(source)
            serve.tick(root, arrow, output)
            before = path.read_bytes()
            data.write_ipc(source)
            with patch.object(Path, 'replace', side_effect=OSError), \
                    self.assertLogs(serve.LOG, 'ERROR'):
                serve.tick(root, arrow, output)
            self.assertEqual(path.read_bytes(), before)
            for count in (3700, 3850):
                data.head(count).write_ipc(source)
                serve.tick(root, arrow, output)
            data.write_ipc(source)
            cohort = serve.bind(folder, json.loads(spec.read_bytes()))
            with patch.object(serve, 'bind', return_value=cohort), \
                    patch.object(cohort, 'predict_all',
                                 wraps=cohort.predict_all) as score:
                serve.tick(root, arrow, output)
                self.assertEqual(score.call_args.args[0].height, 3999)
                serve.tick(root, arrow, output)
                score.assert_called_once()
            self.assertEqual(path.read_bytes(), full)
            frame = pl.read_ipc(path)
            self.assertEqual(frame.dtypes, [pl.Int64, pl.Float64,
                                            pl.Float64, pl.Int8])
            self.assertTrue(frame['ts'].is_sorted())
            values = set(frame['prediction'].drop_nulls())
            self.assertTrue(values and values <= {0, 1})
            compressed = output / 'compressed.arrow'
            pl.concat([frame.head(100), frame.slice(100)]).write_ipc(
                compressed, compression='zstd')
            compressed.replace(path)
            serve.tick(root, arrow, output)
            self.assertEqual(path.read_bytes(), full)
            revised = data.with_columns(
                pl.when(pl.int_range(pl.len()) == 3500)
                .then(pl.col('close') * 1.05)
                .otherwise(pl.col('close')).alias('close'))
            revised.write_ipc(source)
            serve.tick(root, arrow, output)
            serve.tick(root, arrow, root / 'corrected')
            self.assertEqual(path.read_bytes(),
                             (root / 'corrected' / payload).read_bytes())
            self.assertNotEqual(path.read_bytes(), full)
            data.write_ipc(source)
            old = frame.with_columns(pl.col('prediction').cast(pl.Int8))
            old.write_ipc(output / 'old.arrow')
            (output / 'old.arrow').replace(path)
            serve.tick(root, arrow, output)
            self.assertEqual(path.read_bytes(), full)
            data.head(3800).write_ipc(source)
            serve.tick(root, arrow, output)
            self.assertEqual(pl.read_ipc(path).height, 3799)
            first = json.loads(spec.read_bytes())['cohort_id']
            spec.write_text(json.dumps({'permutation_ids': ids[:1]}))
            limen_cohort.main(str(folder))
            second = json.loads(spec.read_bytes())['cohort_id']
            self.assertNotEqual(first, second)
            store = exp / 'sensors'
            data.head(3800).write_ipc(source)
            (store / (ids[0] + '.pkl')).unlink()
            replace = Path.replace

            def interrupt(src: Path, dest: Path) -> Path:
                if dest.name == 'cohort_id':
                    raise KeyboardInterrupt
                return replace(src, dest)

            with patch.object(Path, 'replace', interrupt), \
                    self.assertRaises(KeyboardInterrupt):
                serve.tick(root, arrow, output)
            saved = json.loads((output / manifest.name).read_bytes())
            self.assertNotIn('hour', saved['series'])
            serve.tick(root, arrow, output)
            self.assertEqual((output / 'hour/cohort_id').read_text(), second)
            self.assertEqual(pl.read_ipc(path).height, 3799)
            self.assertTrue((store / (ids[0] + '.pkl')).is_file())
            sidecar = store / (ids[0] + '.json')
            sidecar.write_text(json.dumps({'limen_version': 'old'}))
            serve.tick(root, arrow, root / 'rebuilt')
            self.assertNotEqual(json.loads(sidecar.read_bytes())[
                'limen_version'], 'old')
            self.assertEqual(path.read_bytes(),
                             (root / 'rebuilt' / payload).read_bytes())

    def test_signed_target_recovery(self) -> None:
        from grid import limen_cohort
        from grid import limen_serve as serve

        pl: Any = importlib.import_module('polars')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, ids, _ = _train(root, 'btc', 'serving_signed.yaml')
            spec = folder / 'cohort.json'
            spec.write_text(json.dumps({'permutation_ids': ids[:1]}))
            limen_cohort.main(str(folder))
            (root / 'active-cohorts.json').write_text('{"hour":"btc"}')
            out = root / 'out'
            manifest = out / 'serving_manifest.json'
            sensor = serve.bind(folder, json.loads(spec.read_bytes()))
            bars = serve.bars(root / 'arrow', 'hour')
            rows = sensor.predict_all(bars)
            expected = rows[-1].prediction
            self.assertIsNotNone(expected)
            rows[-2].prediction = 1.1
            with (
                patch.object(serve, 'bind', return_value=sensor),
                patch.object(sensor, 'predict_all') as score,
                patch.object(serve, 'bars') as source,
            ):
                score.return_value = rows[:-1]
                source.return_value = bars[:-1]
                with self.assertLogs(serve.LOG, 'ERROR'):
                    serve.tick(root, root / 'arrow', out)
                self.assertFalse(json.loads(manifest.read_bytes())['series'])
                source.return_value = bars
                score.return_value = rows
                rows[-1].prediction = None
                with self.assertLogs(serve.LOG, 'ERROR'):
                    serve.tick(root, root / 'arrow', out)
                self.assertFalse(json.loads(manifest.read_bytes())['series'])
                rows[-1].prediction = expected
                with self.assertLogs(serve.LOG, 'WARNING'):
                    serve.tick(root, root / 'arrow', out)
                entries = json.loads(manifest.read_bytes())['series']
                self.assertIn('hour', entries)
                frame = pl.read_ipc(out / 'hour/latest.arrow')
                self.assertEqual(frame.row(-2)[1:], (None, None, 4))
                self.assertEqual(frame['prediction'][-1], expected)
                rows[-2].trade_contract_digest = 'wrong'
                with self.assertRaisesRegex(ValueError, 'digest'):
                    serve.predictions(rows, frame['ts'],
                                      rows[-1].trade_contract_digest)

    def test_signed_switch(self) -> None:
        from grid import limen_cohort
        from grid import limen_serve as serve

        pl: Any = importlib.import_module('polars')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, ids, _ = _train(root, 'btc', 'serving_signed.yaml')
            arrow = root / 'arrow'
            spec = folder / 'cohort.json'
            active = root / 'active-cohorts.json'
            active.write_text(json.dumps({'hour': 'btc'}))
            output = root / 'out'
            contract = output / 'hour/trade_contract.json'
            path = output / 'hour/latest.arrow'
            manifest = output / 'serving_manifest.json'
            module: Any = importlib.import_module(
                'limen.backtest.trade_contract')
            digests: list[str] = []
            replace = Path.replace
            self.assertEqual(len(ids), 2)
            saved: dict[str, Any] = {}
            entry: dict[str, Any] = {}
            for pid in ids:
                spec.write_text(json.dumps({'permutation_ids': [pid]}))
                limen_cohort.main(str(folder))
                saved = json.loads(spec.read_bytes())
                if digests:

                    def interrupt(src: Path, dest: Path) -> Path:
                        if dest == path:
                            raise KeyboardInterrupt
                        return replace(src, dest)

                    with patch.object(Path, 'replace', interrupt), \
                            self.assertRaises(KeyboardInterrupt):
                        serve.tick(root, arrow, output)
                    prior = json.loads(manifest.read_bytes())
                    self.assertNotIn('hour', prior['series'])
                with patch.object(serve.limen, 'Cohort',
                                  side_effect=AssertionError):
                    serve.tick(root, arrow, output)
                entry = json.loads(manifest.read_bytes())['series']['hour']
                self.assertEqual(entry['prediction_mode'], 'target_exposure')
                digest = module.contract_digest(json.loads(
                    contract.read_bytes()))
                digests.append(digest)
                self.assertEqual(entry['trade_contract_digest'], digest)
                self.assertEqual(entry['cohort_id'], saved['cohort_id'])
                sensor = serve.bind(folder, saved)
                self.assertEqual(sensor.trade_contract,
                                 json.loads(contract.read_bytes()))
                closed = serve.bars(arrow, 'hour')
                rows = sensor.predict_all(closed)
                frame = pl.read_ipc(path)
                self.assertEqual(frame['prediction'].to_list(),
                                 [row.prediction for row in rows])
                self.assertTrue(any(row.prediction is not None and
                                    0 < abs(row.prediction) < 1
                                    for row in rows))
                self.assertTrue(all(row.trade_contract_digest == digest
                                    for row in rows if row.reason is None))
                rows[-1].prediction = -abs(rows[-1].prediction)
                negative = serve.predictions(rows, frame['ts'], digest)
                self.assertTrue(serve.valid_frame(negative, signed=True))
                self.assertFalse(serve.valid_frame(
                    negative, signed=True, cash_spot=True))
                self.assertEqual(negative['prediction'][-1],
                                 rows[-1].prediction)
                rows[-1].trade_contract_digest = 'wrong'
                with self.assertRaisesRegex(ValueError, 'digest'):
                    serve.predictions(rows, frame['ts'], digest)
                contract.write_text('{}')
                serve.tick(root, arrow, output)
                self.assertEqual(json.loads(contract.read_bytes()),
                                 sensor.trade_contract)
            self.assertEqual(len(set(digests)), 2)
            for field, changed in (
                ('manifest_id', 'invalid'), ('permutation_ids', ids[:1]),
                ('cohort_id', 'invalid'), ('trade_contract_digest', 'invalid'),
                ('prediction_mode', 'binary'),
            ):
                invalid = {**saved, field: changed}
                spec.write_text(json.dumps(invalid))
                with self.assertRaisesRegex(ValueError, 'identity'):
                    serve.series_for(folder, invalid)
                with self.assertLogs(serve.LOG, 'ERROR'):
                    serve.tick(root, arrow, output)
                self.assertFalse(json.loads(manifest.read_bytes())['series'])
                spec.write_text(json.dumps(saved))
                serve.tick(root, arrow, output)
                restored = json.loads(manifest.read_bytes())['series']
                self.assertEqual(restored['hour'], entry)
            spec.write_text(json.dumps({'permutation_ids': ids}))
            with self.assertRaisesRegex(ValueError, 'exactly one'):
                limen_cohort.main(str(folder))
            invalid = dict(json.loads(spec.read_bytes()), state='made')
            spec.write_text(json.dumps(invalid))
            with self.assertLogs(serve.LOG, 'ERROR'):
                serve.tick(root, arrow, output)
            self.assertFalse(json.loads(manifest.read_bytes())['series'])

            binary, other, _ = _train(root, 'binary', 'serving.yaml')
            (binary / 'cohort.json').write_text(json.dumps({
                'permutation_ids': other}))
            limen_cohort.main(str(binary))
            active.write_text(json.dumps({'hour': 'binary'}))
            serve.tick(root, arrow, output)
            entry = json.loads(manifest.read_bytes())['series']['hour']
            self.assertEqual(entry['prediction_mode'], 'binary')
            self.assertIsNone(entry['trade_contract_digest'])
            self.assertFalse(contract.exists())
            mixed = root / 'cohorts/mixed'
            shards = mixed / 'experiments'
            shards.mkdir(parents=True)
            (folder / 'experiment').rename(shards / 'a')
            (binary / 'experiment').rename(shards / 'b')
            (mixed / 'cohort.json').write_text(json.dumps({
                'state': 'made', 'rounds': [['a', ids[0]], ['b', other[0]]]}))
            active.write_text(json.dumps({'hour': 'mixed'}))
            with self.assertLogs(serve.LOG, 'ERROR') as logs:
                serve.tick(root, arrow, output)
            self.assertIn('exactly one', logs.output[0])
            self.assertFalse(json.loads(manifest.read_bytes())['series'])

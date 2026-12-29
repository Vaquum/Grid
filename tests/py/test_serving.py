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
        run: Any = importlib.import_module('limen.cli.commands.run')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'cohorts/btc'
            arrow = root / 'arrow'
            source = arrow / 'hour/latest.arrow'
            folder.mkdir(parents=True)
            source.parent.mkdir(parents=True)
            data = pl.read_parquet(
                FIXTURES / 'retention/btc_spot_hourly.parquet')
            data = data.filter(pl.col('datetime').dt.year() == 2025).head(
                4000).with_columns(
                    pl.col('datetime').dt.epoch('ns').alias('ts')
                ).drop('datetime').rechunk()
            data.write_ipc(source)
            yaml = root / 'manifest.yaml'
            yaml.write_text((FIXTURES / 'serving.yaml').read_text().replace(
                'ARROW_PATH', str(source)))
            run.run_experiment(yaml, results_base=folder, progress_bar=False)
            exp = folder / 'experiment'
            (folder / 'results/dev/experiment').rename(exp)
            with gzip.open(exp / 'round_data.jsonl.gz') as stream:
                ids = [json.loads(line)['round_id'] for line in stream]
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

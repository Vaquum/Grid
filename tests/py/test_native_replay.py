"""Factorized admission follows the runtime's own Limen release."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from grid.native_replay import admit


def references(value: Any, name: str) -> bool:
    return value == "{" + name + "}"


class Manifest:
    def __init__(self, **fields: Any) -> None:
        self.backtest_config = {"hold": "{hold}"}
        self.architecture_function = None
        self.data_source_config = SimpleNamespace(params={})
        self.__dict__.update(fields)


class Admission(unittest.TestCase):
    def test_older_limen_uses_its_own_check(self) -> None:
        calls: list[Any] = []
        factorize = SimpleNamespace(
            _check_manifest=lambda *args: calls.append(args))
        manifest, domain = Manifest(), {"hold": [1, 2]}
        with patch("grid.native_replay.importlib.import_module",
                   side_effect=ModuleNotFoundError("no admission")):
            admit(factorize, None, manifest, domain, frozenset({"hold"}))
        self.assertEqual(calls, [(manifest, domain, frozenset({"hold"}))])

        def refuse(*_: Any) -> None:
            raise ValueError("unsupported ML architecture")

        with self.assertRaisesRegex(ValueError, "architecture"):
            admit(SimpleNamespace(_check_manifest=refuse), None, manifest,
                  domain, frozenset({"hold"}))

    def test_limen_6_runs_the_factorized_rounds_checks(self) -> None:
        validated: list[Any] = []
        admission = SimpleNamespace(
            validate_domain=lambda *args: validated.append(args))
        factorize = SimpleNamespace(_RESERVED=frozenset({"use_threshold"}),
                                    _references=references)
        supported = SimpleNamespace(supports_preparation=lambda _: True)
        domain = {"hold": [1, 2]}
        with patch("grid.native_replay.importlib.import_module",
                   return_value=admission) as load:
            manifest = Manifest()
            admit(factorize, supported, manifest, domain, frozenset({"hold"}))
            load.assert_called_once_with(
                "limen.experiment._factorized_admission")
            self.assertEqual(validated,
                             [(manifest, domain, frozenset({"hold"}))])
            for axis, bad in (
                ("use_threshold", Manifest()),
                ("hold", Manifest(feature_transforms="{hold}")),
                ("hold", Manifest(data_source_config=SimpleNamespace(
                    params="{hold}"))),
            ):
                with self.subTest(axis=axis), \
                        self.assertRaisesRegex(ValueError, "backtest"):
                    admit(factorize, supported, bad, domain,
                          frozenset({axis}))
            with self.assertRaisesRegex(ValueError, "preparation"):
                admit(factorize,
                      SimpleNamespace(supports_preparation=lambda _: False),
                      Manifest(), domain, frozenset({"hold"}))
        self.assertEqual(len(validated), 2)


if __name__ == "__main__":
    unittest.main()

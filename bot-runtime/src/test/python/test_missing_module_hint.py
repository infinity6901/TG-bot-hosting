"""Tests for the plain-language hint shown when a bot imports a module the runtime lacks."""
import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "src", "main", "python")
    ),
)

import bot_host  # noqa: E402


class MissingModuleHintTest(unittest.TestCase):
    def test_hint_names_top_level_module(self):
        try:
            import definitely_not_a_module.sub  # noqa: F401
        except ModuleNotFoundError as exc:
            hint = bot_host.missing_module_hint(exc)
        self.assertIn("'definitely_not_a_module'", hint)
        self.assertIn("standard library", hint)

    def test_other_errors_have_no_hint(self):
        self.assertIsNone(bot_host.missing_module_hint(ValueError("x")))
        self.assertIsNone(bot_host.missing_module_hint(ImportError("cannot import name")))

    def test_nameless_module_error_has_no_hint(self):
        self.assertIsNone(bot_host.missing_module_hint(ModuleNotFoundError("boom")))


if __name__ == "__main__":
    unittest.main()

"""Settings that depend on the environment, loaded in a fresh process."""

import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase


def load(expression: str, **env: str) -> subprocess.CompletedProcess:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "PYTHONPATH")}
    return subprocess.run(
        [sys.executable, "-c", f"from core import settings; print({expression})"],
        cwd=settings.BASE_DIR,
        env={**keep, **env},
        capture_output=True,
        text=True,
    )


class EnvironmentTests(SimpleTestCase):
    def test_needs_a_secret_key_unless_debug_is_on(self):
        for env in ({}, {"SECRET_KEY": ""}, {"SECRET_KEY": "secret"}):
            with self.subTest(env):
                self.assertIn("ImproperlyConfigured", load("1", **env).stderr)
        self.assertEqual(load("settings.DEBUG", DEBUG="on").stdout, "True\n")

    def test_debug_is_off_by_default_and_when_told_so(self):
        for env in ({}, {"DEBUG": "off"}, {"DEBUG": "False"}):
            with self.subTest(env):
                result = load(
                    "settings.DEBUG, settings.CORS_ALLOW_ALL_ORIGINS", SECRET_KEY="k", **env
                )
                self.assertEqual(result.stdout, "False False\n")

"""Release gate for the roleplay model. Set GRIT_BASE_URL, e.g. http://127.0.0.1:8791, to run it."""
import os

import pytest

from tests import grit_probe as grit

BASE = os.getenv("GRIT_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE, reason="set GRIT_BASE_URL to a model server")


def test_model_is_gritty_when_gritty_is_the_only_sensible_answer():
    rows = grit.run(BASE, seeds=int(os.getenv("GRIT_SEEDS", "3")))
    failed = grit.failures(grit.summary(rows))
    assert not failed, "\n".join(failed)

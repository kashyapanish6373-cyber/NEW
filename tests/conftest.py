import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.update(MUNSHI_SCRIPTED="1", MUNSHI_NO_ENCODER="1", PYTHONUTF8="1")

import pytest  # noqa: E402

from munshi.desk import Desk, load_people  # noqa: E402
from munshi.story import create, fixtures  # noqa: E402


@pytest.fixture
def store(tmp_path):
    s = create(tmp_path / "w.sqlite")
    yield s
    s.close()


@pytest.fixture
def desk(store):
    people = load_people()
    return lambda who: Desk(store, people[who])


@pytest.fixture
def deliver_doc(store):
    docs = fixtures()["documents"]
    return lambda i, v: store.add_doc(docs[(i, v)])

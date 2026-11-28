from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def sample_csv() -> Path:
    return FIXTURES / "register_sample.csv"


@pytest.fixture
def engine(tmp_path):
    from sponsorlens.db import ensure_schema, make_engine

    eng = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    ensure_schema(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    from sponsorlens.db import make_session_factory

    return make_session_factory(engine)

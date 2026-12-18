import pytest
from sqlalchemy import create_engine, text

from dockitchen.server import pg as pgmod


@pytest.fixture(scope="module")
def _pg_server(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("pgstate") / "pgdata"
    uri = pgmod.start(data_dir)
    yield uri
    pgmod.stop(data_dir)


@pytest.fixture
def pg(_pg_server):
    """URI of an embedded Postgres whose public schema is empty."""
    eng = create_engine(_pg_server, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    eng.dispose()
    return _pg_server

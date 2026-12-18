"""One pgserver instance in its own process. argv: pgdata. Stdin lines: `sql <stmt>` -> prints `ok <rows>` or `err <msg>`;
`quit` stops the server (explicitly) and exits. Prints `uri <uri>` once up."""
import sys
from pathlib import Path

import pixeltable_pgserver as pgserver
from sqlalchemy import create_engine, text

pgdata = Path(sys.argv[1])
pgdata.mkdir(parents=True, exist_ok=True)
srv = pgserver.get_server(pgdata, postgres_version=16)
eng = create_engine(srv.get_uri())
print("uri", srv.get_uri(), flush=True)
for line in sys.stdin:
    line = line.strip()
    if line == "quit":
        break
    if line.startswith("sql "):
        try:
            with eng.begin() as c:
                r = c.execute(text(line[4:]))
                rows = [list(x) for x in r.fetchall()] if r.returns_rows else []
            print("ok", rows, flush=True)
        except Exception as e:
            print("err", type(e).__name__, str(e).splitlines()[0], flush=True)
eng.dispose()
srv.cleanup()
print("stopped", flush=True)

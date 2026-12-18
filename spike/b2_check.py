"""Check B2: two pgserver instances from two processes at once. Usage: python spike/b2_check.py <base-dir>"""
import shutil
import subprocess
import sys
from pathlib import Path

base = Path(sys.argv[1])
shutil.rmtree(base, ignore_errors=True)


def spawn(pgdata):
    return subprocess.Popen([sys.executable, str(Path(__file__).parent / "b2_node.py"), str(pgdata)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)


def say(p, line):
    p.stdin.write(line + "\n"); p.stdin.flush()
    return p.stdout.readline().strip()


d1, d2 = base / "one" / "pgdata", base / "two" / "pgdata"
print("pgdata lengths", len(str(d1)), len(str(d2)))
p1, p2 = spawn(d1), spawn(d2)
try:
    u1, u2 = p1.stdout.readline().strip(), p2.stdout.readline().strip()
    print(u1); print(u2)
    differ = u1 != u2
    print("sockets differ:", differ)
    print("one: create table:", say(p1, "sql CREATE TABLE t(x int)"))
    print("one: insert:", say(p1, "sql INSERT INTO t VALUES (1)"))
    r2 = say(p2, "sql SELECT x FROM t")
    print("two: select from t:", r2)
    isolated = r2.startswith("err") and "does not exist" in r2
    print("two: create its own t:", say(p2, "sql CREATE TABLE t(x int)"))
    print("two: t is empty:", say(p2, "sql SELECT count(*) FROM t"))
    print("one: quit:", say(p1, "quit"))
    p1.wait(timeout=30)
    s2 = say(p2, "sql SELECT 1")
    print("two after one stopped: SELECT 1 ->", s2)
    survives = s2 == "ok [[1]]"
    print("B2", "PASS" if (differ and isolated and survives) else "FAIL")
finally:
    for p in (p1, p2):
        if p.poll() is None:
            say(p, "quit")
            p.wait(timeout=30)

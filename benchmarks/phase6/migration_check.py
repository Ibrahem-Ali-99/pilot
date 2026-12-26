"""Upgrade and roll back 0006 on a COPY of the development database; the development database itself is only read."""
import os
import subprocess
import sys

sys.path[:0] = ['scripts', 'benchmarks']
import artifacts as A  # noqa: E402
import pilot_deploy as D  # noqa: E402
PG, DB = 'pilot_p1-postgres-1', 'pilot_migcheck'
def sh(cmd): return subprocess.run(["docker", "exec", PG, "sh", "-c", cmd], capture_output=True, text=True, check=True).stdout.strip()
def q(db, sql): return subprocess.run(["docker", "exec", PG, "psql", "-U", "postgres", "-d", db, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True, check=True).stdout.strip()
def snapshot(db):
    out = {}
    for t in q(db, "select tablename from pg_tables where schemaname='public' and tablename not in ('alembic_version','identity_claims') order by 1").split():
        out[t] = q(db, f"select count(*) || ':' || coalesce(md5(string_agg(md5(x::text), '' order by md5(x::text))), '-') from {t} x")
    return out
def alembic(*a):
    env = {**os.environ, "DATABASE_URL": D.database_url("owner.env", DB)}
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(D.ROOT / "infra" / "alembic.ini"), *a], env=env, check=True, capture_output=True)
exists = q("postgres", f"select 1 from pg_database where datname='{DB}'")
if exists: raise SystemExit(f"{DB} already exists; not touching it")
q("postgres", f"create database {DB}")
try:
    sh(f"pg_dump -U postgres pilot | psql -q -U postgres -d {DB} -v ON_ERROR_STOP=1 >/dev/null")
    steps = {"copied": {"revision": q(DB, "select version_num from alembic_version"), "tables": snapshot(DB)}}
    for label, args in (("upgraded", ("upgrade", "head")), ("rolled_back", ("downgrade", "0005")), ("upgraded_again", ("upgrade", "head"))):
        alembic(*args)
        steps[label] = {"revision": q(DB, "select version_num from alembic_version"), "tables": snapshot(DB), "claims_table": q(DB, "select to_regclass('identity_claims') is not null")}
    same = all(s["tables"] == steps["copied"]["tables"] for s in steps.values())
    run = A.Run.create("phase6", "migration-0006-check", meta={"on": "a copy of the development database", "history_unchanged": same})
    run.write_json("steps.json", steps); run.finalize()
    print(run.run_id, "unchanged:", same, {k: (v["revision"], v.get("claims_table")) for k, v in steps.items()}, "tables:", len(steps["copied"]["tables"]),
          "rows:", sum(int(v.split(':')[0]) for v in steps["copied"]["tables"].values()))
finally:
    q("postgres", f"drop database {DB}")

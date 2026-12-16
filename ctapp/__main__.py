"""Command line: python -m ctapp market | orders | all  [--sets N] [--from-dir DIR]"""
import argparse
import datetime as dt
import json

from . import db, market, orders


def main():
    ap = argparse.ArgumentParser(prog="ctapp")
    ap.add_argument("job", choices=["market", "orders", "all"])
    ap.add_argument("--sets", type=int, default=None, help="only the N newest sets (for testing)")
    ap.add_argument("--from-dir", default=None, help="replay raw files instead of downloading")
    a = ap.parse_args()
    started = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    info, status = {}, "ok"
    try:
        if a.job in ("orders", "all"):
            info["orders"] = orders.sync()
        if a.job in ("market", "all"):
            info["market"] = {k: str(v) for k, v in market.run(limit_sets=a.sets, from_dir=a.from_dir).items()}
    except Exception as ex:
        status, info["error"] = "failed", str(ex)[:500]
        raise
    finally:
        with db.engine().begin() as conn:
            conn.execute(db.runs.insert(), [{"kind": a.job, "started_at": started,
                                             "finished_at": dt.datetime.now(dt.UTC).replace(tzinfo=None), "status": status,
                                             "info": json.dumps(info)}])


if __name__ == "__main__":
    main()

"""Command line:
  python -m ctapp market [--sets N]          daily market scan (CardTrader API)
  python -m ctapp orders                     sync your orders as seller and buyer
  python -m ctapp all                        both
  python -m ctapp digest                     build the morning digest and send it to Telegram if set up
  python -m ctapp market --from-dir DIR --catalog FILE [--inventory FILE] [--day YYYY-MM-DD]
                                             replay saved files instead of downloading (tests)"""
import argparse
import datetime as dt
import json

from . import db, digest, orders


def main():
    ap = argparse.ArgumentParser(prog="ctapp")
    ap.add_argument("job", choices=["market", "orders", "all", "digest"])
    ap.add_argument("--sets", type=int, default=None, help="only the N newest sets (for testing)")
    ap.add_argument("--from-dir", default=None, help="replay raw files instead of downloading")
    ap.add_argument("--catalog", default=None, help="with --from-dir: saved games/categories/expansions JSON")
    ap.add_argument("--inventory", default=None, help="with --from-dir: saved inventory .json.gz")
    ap.add_argument("--blueprints-from", default=None, help="with --from-dir: folder with missing blueprint files")
    ap.add_argument("--me", type=int, default=0, help="with --from-dir: your CardTrader user id")
    ap.add_argument("--day", default=None, help="date to record the scan under (default today)")
    ap.add_argument("--dry-run", action="store_true", help="compute but do not write market results")
    ap.add_argument("--workers", type=int, default=4, help="sets processed in parallel")
    a = ap.parse_args()
    started = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    info, status = {}, "ok"
    try:
        if a.job in ("orders", "all"):
            info["orders"] = orders.sync()
        if a.job in ("market", "all"):
            from . import market          # needs numpy: only the market scan installs it
            src = None
            if a.from_dir:
                src = market.ReplaySource(a.from_dir, a.catalog, a.inventory, a.me, a.blueprints_from)
            day = dt.date.fromisoformat(a.day) if a.day else None
            info["market"] = {k: str(v) for k, v in market.run(limit_sets=a.sets, source=src, day=day,
                                                               dry_run=a.dry_run, workers=a.workers).items()}
        if a.job == "digest":
            info["digest"] = digest.run()
    except Exception as ex:
        status, info["error"] = "failed", str(ex)[:500]
        raise
    finally:
        with db.engine().begin() as conn:
            conn.execute(db.runs.insert(), [{"kind": a.job, "started_at": started,
                                             "finished_at": dt.datetime.now(dt.UTC).replace(tzinfo=None), "status": status,
                                             "info": json.dumps(info, default=str)}])


if __name__ == "__main__":
    main()

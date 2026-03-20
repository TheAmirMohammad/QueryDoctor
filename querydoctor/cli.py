import argparse
import sys

from .config import get_settings
from .core import QueryDoctor
from .logging import setup_logging


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="querydoctor", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scan", help="collect and rank slow queries")
    sc.add_argument("--dsn", help="target DSN (read-only role); default TARGET_DSN")
    sc.add_argument("--sort", choices=["total", "mean", "calls"], default="total")
    sc.add_argument("--top", type=int)
    sc.add_argument("--examples", help="file of literal example queries (one per line)")
    for name, h in (("analyze", "ask the model for proposals"), ("verify", "test proposals in the sandbox")):
        p = sub.add_parser(name, help=h)
        p.add_argument("id", help="rank number or fingerprint prefix from the latest scan")
    rp = sub.add_parser("report", help="render the Markdown report")
    rp.add_argument("--out", help="write to file instead of stdout")
    sv = sub.add_parser("serve", help="run the HTTP service")
    sv.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)

    s = get_settings()
    if getattr(a, "dsn", None):
        s = s.model_copy(update={"target_dsn": a.dsn})
    setup_logging(s.log_level)
    if a.cmd == "serve":
        import uvicorn
        uvicorn.run("querydoctor.api:app", host="0.0.0.0", port=a.port)  # noqa: S104
        return 0
    qd = QueryDoctor(s)
    try:
        if a.cmd == "scan":
            sid = qd.scan(a.sort, a.top, a.examples)
            print(f"scan {sid}")
            for q in qd.history.queries(sid):
                print(f"{q['rank']:>2}  {q['fingerprint']}  calls={q['calls']:<6} total={q['total_ms']:>9.1f}ms "
                      f"mean={q['mean_ms']:.3f}ms  {q['query'][:70]!r}")
        elif a.cmd in ("analyze", "verify"):
            rows = getattr(qd, a.cmd)(a.id)
            for r in rows:
                v = r["verdict"]
                print(f"[{r['status']}] {r['proposal']['problem']}")
                for st in r["proposal"].get("statements", []):
                    print(f"    {st}")
                if v:
                    print("    " + "; ".join(v["reasons"]))
            if not rows:
                print("no proposals")
        elif a.cmd == "report":
            md = qd.report()
            if a.out:
                open(a.out, "w").write(md)
            else:
                print(md)
    except LookupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

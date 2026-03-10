from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

_env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), trim_blocks=True,
                   lstrip_blocks=False, autoescape=False)  # noqa: S701 - Markdown output


def render(scan_id: int, queries: list[dict[str, Any]], proposals: list[dict[str, Any]]) -> str:
    by_fp = {q["fingerprint"]: q for q in queries}
    group = {k: [(by_fp[p["fingerprint"]], p) for p in proposals
                 if p["status"] == k and p["fingerprint"] in by_fp] for k in ("verified", "rejected", "advisory")}
    outcomes: dict[str, str] = {}
    for q in queries:
        st = [p["status"] for p in proposals if p["fingerprint"] == q["fingerprint"]]
        outcomes[q["fingerprint"]] = ("verified fix" if "verified" in st else "rejected" if "rejected" in st
                                      else "advisory" if "advisory" in st else "proposed" if st else "no action")
    return _env.get_template("report.md.j2").render(scan_id=scan_id, queries=queries, outcomes=outcomes, **group)

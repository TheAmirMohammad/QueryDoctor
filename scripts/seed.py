"""Seed the target (full scale) and the sandbox template (sample scale), then run the planted workload."""

import argparse

from querydoctor import demo

ap = argparse.ArgumentParser()
ap.add_argument("--target-admin-dsn", required=True)
ap.add_argument("--sandbox-admin-dsn", required=True)
ap.add_argument("--template-db", default="sample")
ap.add_argument("--scale", type=float, default=1.0)
ap.add_argument("--sample-scale", type=float, default=0.5)
ap.add_argument("--examples-out", default="data/examples.sql")
a = ap.parse_args()

demo.seed(a.target_admin_dsn, a.scale)
demo.grant_read_only(a.target_admin_dsn)
demo.make_sandbox_template(a.sandbox_admin_dsn, a.template_db, a.sample_scale)
demo.run_workload(a.target_admin_dsn, a.scale, examples_out=a.examples_out)
print("seeded target, sandbox template and workload")

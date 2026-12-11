#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

workspace = Path.cwd().resolve()


def workspace_path(argument: str) -> Path:
    path = (workspace / argument).resolve()
    try:
        path.relative_to(workspace)
    except ValueError as error:
        raise SystemExit(f"Path must stay inside the workspace: {argument}") from error
    return path


if len(sys.argv) != 3:
    raise SystemExit("Usage: qa_report.py <artifacts_dir> <output_dir>")

artifacts_dir = workspace_path(sys.argv[1])
out_dir = workspace_path(sys.argv[2])
if not artifacts_dir.is_dir():
    raise SystemExit(f"Artifacts directory does not exist: {artifacts_dir}")
out_dir.mkdir(parents=True, exist_ok=True)

version_name = os.environ.get("VERSION_NAME", "unknown")
strict_lint = os.environ.get("STRICT_LINT", "false")
job_results = json.loads(os.environ.get("JOB_RESULTS", "{}"))

rows = []
for tsv in sorted(artifacts_dir.rglob("*.tsv")):
    for line in tsv.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) >= 4:
            rows.append((parts[0], parts[1], parts[2], parts[3]))

lines = [
    f"# QA Report — Daily Group Messenger v{version_name}",
    "",
    "## Job Summary",
    "| Job | Result |",
    "| --- | --- |",
]
for job_name, info in job_results.items():
    res = info.get("result", "unknown") if isinstance(info, dict) else str(info)
    lines.append(f"| `{job_name}` | **{res.upper()}** |")

lines += [
    "",
    "## Release-readiness gates",
    "| Check | Status | Exit | Details |",
    "| --- | --- | --- | --- |",
]
failures = []
for cid, status, rc, desc in rows:
    lines.append(f"| `{cid}` | **{status}** | `{rc}` | {desc} |")
    if status == "FAIL":
        failures.append((cid, rc, desc))

lines += [
    "",
    f"Release rule: `strict_lint={strict_lint}`.",
]

(out_dir / "qa-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

fail_lines = [f"# Failure Report — Daily Group Messenger v{version_name}", ""]
if not failures:
    fail_lines.append("No failed checks recorded.")
else:
    for cid, rc, desc in failures:
        fail_lines.append(f"- **{cid}** (exit `{rc}`): {desc}")
(out_dir / "failure-report.md").write_text("\n".join(fail_lines) + "\n", encoding="utf-8")

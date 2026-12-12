"""Compact terminal output formatter for a C2 Finding (before narrator)."""

from __future__ import annotations

from pitwall.model import Finding


def format_finding(finding: Finding) -> str:
    """Format a Finding as a compact multi-line terminal block."""
    sev = finding.severity.upper()
    target = finding.comm or f"pid {finding.pid}"
    lines = [
        f"[{sev}] {finding.kind} on {target} (pid {finding.pid})",
        f"  {finding.summary}" if finding.summary else f"  detected {finding.kind}",
    ]
    if finding.culprit is not None:
        lines.append(
            f"  culprit: {finding.culprit.comm} (pid {finding.culprit.pid})"
        )
    if finding.evidence:
        ev_parts = [
            f"{e.metric}={e.value} (baseline {e.baseline} {e.unit})".strip()
            for e in finding.evidence
        ]
        lines.append("  evidence: " + ", ".join(ev_parts))
    lines.append(
        f"  suggested fix ({finding.fix.action}): {finding.fix.description}"
    )
    return "\n".join(lines)

"""Unit tests for pitwall/narrator (task I4.1, no root)."""

from __future__ import annotations

import builtins
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pitwall.contracts import VALID_AUDIENCES, VALID_FINDING_KINDS, validate_message
from pitwall.model import Culprit, Evidence, Finding, Fix, Impact

BANNED_JARGON = ("syscall", "futex", "runnable", "tgid", "ebpf", "histogram", "sched", "page fault")


def _sample_finding(
    kind: str = "cpu_contention",
    *,
    with_impact: bool = True,
    with_culprit: bool = True,
    confidence: float = 0.9,
    fix_action: str = "pin_cpu",
) -> Finding:
    culprit = Culprit(pid=4411, comm="backup-job") if with_culprit else None
    impact = (
        Impact(
            delay_ms_per_s=0.0412 if kind == "latency_regression" else 310.0,
            stale_ratio=0.04,
            est_cost_per_hour=1263.4,
            currency="USD",
            assumption="40.0 stale ms/s * 3600 * $0.10",
        )
        if with_impact
        else None
    )
    return Finding(
        kind=kind,
        severity="warn",
        ts_ms=1765300021000,
        pid=4242,
        comm="md-net-consumer",
        summary=f"{kind} summary",
        culprit=culprit,
        evidence=[
            Evidence("runnable_delay_ms", 310.0, 0.5, "ms/s"),
            Evidence("msg.p99_us", 3100.0, 40.0, "us"),
        ],
        impact=impact,
        fix=Fix(
            action=fix_action,
            target_pid=4242,
            params={"cpu": 7} if fix_action == "pin_cpu" else {},
            reversible=True,
            description="move feed handler to idle CPU 7" if fix_action == "pin_cpu" else "batch small writes",
        ),
        confidence=confidence,
    )


class _FakeMessages:
    def __init__(self, response_text: str | None = None, exc: Exception | None = None) -> None:
        self._text = response_text
        self._exc = exc
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._exc is not None:
            raise self._exc
        return SimpleNamespace(content=[SimpleNamespace(text=self._text)])


class _FakeAnthropicClient:
    def __init__(self, response_text: str | None = None, exc: Exception | None = None) -> None:
        self.messages = _FakeMessages(response_text=response_text, exc=exc)


class NarratorTest(unittest.TestCase):
    def test_every_kind_and_audience_renders_valid_c3_without_jargon(self):
        from pitwall.narrator.templates import narrate_finding

        for kind in sorted(VALID_FINDING_KINDS):
            finding = _sample_finding(kind)
            for audience in sorted(VALID_AUDIENCES):
                msg = narrate_finding(finding, audience=audience)
                errs = validate_message(msg)
                self.assertEqual(errs, [], f"C3 errors for {kind}/{audience}: {errs}")
                self.assertLessEqual(len(msg["title"]), 60, f"title too long for {kind}/{audience}")
                self.assertLessEqual(len(msg["body"]), 240, f"body too long for {kind}/{audience}")
                self.assertNotIn("!", msg["title"] + msg["body"])

                if audience in ("trader", "ops"):
                    combined = (msg["title"] + " " + msg["body"]).lower()
                    for word in BANNED_JARGON:
                        self.assertNotIn(
                            word,
                            combined,
                            f"banned jargon {word!r} in {kind}/{audience}: {combined}",
                        )

    def test_numbers_formatted_with_impact_helpers(self):
        from pitwall.narrator.templates import narrate_finding

        f_trader = _sample_finding("cpu_contention", with_impact=True)
        msg_trader = narrate_finding(f_trader, audience="trader")
        self.assertIn("$1,263", msg_trader["body"])

        f_delay = _sample_finding("latency_regression", with_impact=True)
        msg_ops = narrate_finding(f_delay, audience="ops")
        combined = msg_ops["title"] + " " + msg_ops["body"]
        self.assertIn("0.04 ms", combined)

    def test_finding_without_impact_renders_without_none_or_zero_dollars(self):
        from pitwall.narrator.templates import narrate_finding

        for kind in sorted(VALID_FINDING_KINDS):
            finding = _sample_finding(kind, with_impact=False)
            for audience in sorted(VALID_AUDIENCES):
                msg = narrate_finding(finding, audience=audience)
                self.assertEqual(validate_message(msg), [])
                combined = msg["title"] + " " + msg["body"]
                self.assertNotIn("None", combined)
                self.assertNotIn("$0", combined)

    def test_low_confidence_uses_probably_and_omits_fix_button(self):
        from pitwall.narrator.templates import narrate_finding

        finding = _sample_finding("cpu_contention", confidence=0.55)
        msg = narrate_finding(finding, audience="trader")
        self.assertEqual(validate_message(msg), [])
        self.assertIn("probably", msg["body"].lower())
        action_names = [a["action"] for a in msg["actions"]]
        self.assertNotIn("apply", action_names)
        self.assertIn("why", action_names)

    def test_why_answer_lists_plain_evidence(self):
        from pitwall.narrator.templates import explain_why

        text = explain_why(_sample_finding("cpu_contention"))
        self.assertIn("310", text)
        self.assertIn("0.5", text)
        self.assertIn("backup-job", text)

    def test_c4_action_messages_all_statuses_and_verdicts(self):
        from pitwall.narrator.templates import narrate_action

        cases = [
            (
                {
                    "v": 1,
                    "finding_id": "cpu_contention:4242:1000",
                    "action": "pin_cpu",
                    "status": "applied",
                    "undo_token": "pin_cpu:4242:0-23",
                    "dry_run": False,
                    "detail": "pid 4242 -> CPU 7",
                    "before": {"msg.p99_us": 3100},
                    "after": {"msg.p99_us": 40},
                    "verdict": "improved",
                },
                ("fixed", "0.04 ms"),
            ),
            (
                {
                    "v": 1,
                    "finding_id": "cpu_contention:4242:1000",
                    "action": "pin_cpu",
                    "status": "applied",
                    "undo_token": "pin_cpu:4242:0-23",
                    "dry_run": False,
                    "detail": "pid 4242 -> CPU 7",
                    "before": {"runnable_delay_ms": 300.0},
                    "after": {"runnable_delay_ms": 295.0},
                    "verdict": "no_change",
                },
                ("no", "change"),
            ),
            (
                {
                    "v": 1,
                    "finding_id": "cpu_contention:4242:1000",
                    "action": "pin_cpu",
                    "status": "undone",
                    "undo_token": "pin_cpu:4242:0-23",
                    "dry_run": False,
                    "detail": "restored affinity",
                    "before": {"msg.p99_us": 3100},
                    "after": {"msg.p99_us": 4900},
                    "verdict": "worse",
                },
                ("undone", "worse"),
            ),
            (
                {
                    "v": 1,
                    "finding_id": "cpu_contention:4242:1000",
                    "action": "pin_cpu",
                    "status": "failed",
                    "undo_token": "",
                    "dry_run": False,
                    "detail": "permission denied (needs sudo)",
                    "before": None,
                    "after": None,
                    "verdict": "",
                },
                ("couldn't",),
            ),
            (
                {
                    "v": 1,
                    "finding_id": "cpu_contention:4242:1000",
                    "action": "pin_cpu",
                    "status": "refused",
                    "undo_token": "",
                    "dry_run": False,
                    "detail": "refused: PID 1 is protected",
                    "before": None,
                    "after": None,
                    "verdict": "",
                },
                ("refused", "protected"),
            ),
        ]

        for action, expected_tokens in cases:
            for audience in ("trader", "ops", "dev"):
                msg = narrate_action(action, audience=audience)
                self.assertEqual(validate_message(msg), [], f"invalid C3 for {action['status']}/{action['verdict']}")
                combined = (msg["title"] + " " + msg["body"]).lower()
                for tok in expected_tokens:
                    self.assertIn(tok, combined, f"missing {tok!r} in {combined}")
                if audience in ("trader", "ops"):
                    for word in BANNED_JARGON:
                        self.assertNotIn(word, combined)

    def test_claude_rewrite_safety_net_with_fake_client(self):
        from pitwall.narrator.claude import rewrite_message
        from pitwall.narrator.templates import narrate_finding

        finding = _sample_finding("cpu_contention")
        tmpl = narrate_finding(finding, audience="trader")

        # Valid rewrite (numbers and culprit match finding) -> accepted
        valid_payload = json.dumps(
            {
                "title": "Price feed delayed by backup-job",
                "body": "`backup-job` is competing for CPU time. Prices ran stale 4% of the time ($1,263/hr).",
            }
        )
        msg_ok = rewrite_message(finding, tmpl, client=_FakeAnthropicClient(valid_payload))
        self.assertEqual(msg_ok["title"], "Price feed delayed by backup-job")
        self.assertEqual(validate_message(msg_ok), [])

        # Invented number -> falls back to template
        bad_num = json.dumps(
            {
                "title": "Price feed 99 ms behind",
                "body": "`backup-job` is slowing things down ($1,263/hr).",
            }
        )
        self.assertEqual(rewrite_message(finding, tmpl, client=_FakeAnthropicClient(bad_num)), tmpl)

        # Invented culprit name -> falls back to template
        bad_culprit = json.dumps(
            {
                "title": "Price feed delayed",
                "body": "`rogue-worker` is using the CPU ($1,263/hr).",
            }
        )
        self.assertEqual(rewrite_message(finding, tmpl, client=_FakeAnthropicClient(bad_culprit)), tmpl)

        # Over length limit (title > 60) -> falls back to template
        too_long = json.dumps(
            {
                "title": "A" * 61,
                "body": "`backup-job` is sharing its CPU ($1,263/hr).",
            }
        )
        self.assertEqual(rewrite_message(finding, tmpl, client=_FakeAnthropicClient(too_long)), tmpl)

        # Client exception -> falls back to template
        self.assertEqual(
            rewrite_message(finding, tmpl, client=_FakeAnthropicClient(exc=RuntimeError("API down"))),
            tmpl,
        )

    def test_missing_anthropic_sdk_falls_back_to_template(self):
        from pitwall.narrator.claude import rewrite_message
        from pitwall.narrator.templates import narrate_finding

        finding = _sample_finding("cpu_contention")
        tmpl = narrate_finding(finding, audience="trader")
        real_import = builtins.__import__

        def blocking_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "anthropic" or name.startswith("anthropic."):
                raise ImportError("simulated missing anthropic package")
            return real_import(name, globals, locals, fromlist, level)

        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test-fake"}), patch.dict(
            sys.modules, {"anthropic": None}
        ), patch("builtins.__import__", side_effect=blocking_import):
            out = rewrite_message(finding, tmpl)
        self.assertEqual(out, tmpl)


if __name__ == "__main__":
    unittest.main()

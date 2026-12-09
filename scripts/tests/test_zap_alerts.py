"""The ZAP baseline alerts are judged against .zap/rules.tsv (CHB-25).

ZAP reports every alert of a rule missing from its config file as a WARN, and has no option to fail
on those. scripts/zap_alerts.py closes the gap: an alert of an unlisted rule, or of a FAIL rule,
fails the job; IGNORE and WARN rules pass, and each needs a reason in the rules file.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import zap_alerts  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

RULES = (
    "# a comment\n"
    "10015\tWARN\t(Re-examine Cache-control Directives)\tInformational, reviewed.\n"
    "10109\tIGNORE\t(Modern Web Application)\tSingle-page app by design.\n"
    "10020\tFAIL\t(X-Frame-Options Header)\n"
)


def alert(pluginid: str, name: str, risk: str = "Low (Medium)", count: str = "1") -> dict:
    return {"pluginid": pluginid, "name": name, "riskdesc": risk, "count": count, "instances": []}


def report(*alerts: dict) -> dict:
    return {"@version": "2.17.0", "site": [{"@name": "https://app.example", "alerts": list(alerts)}]}


class ZapAlertsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rules = self.dir / "rules.tsv"
        self.rules.write_text(RULES, encoding="utf-8")

    def judge(self, data) -> tuple[int, str, str]:
        path = self.dir / "report.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        summary = self.dir / "summary.md"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = zap_alerts.main([str(path), str(self.rules), "--summary", str(summary)])
        return code, summary.read_text(encoding="utf-8") if summary.exists() else "", stderr.getvalue()

    def test_warn_and_ignore_rules_pass_and_show_in_the_summary(self):
        code, summary, _ = self.judge(report(alert("10015", "Re-examine Cache-control Directives"), alert("10109", "Modern Web Application")))
        self.assertEqual(code, 0)
        self.assertIn("| 10015 | Re-examine Cache-control Directives | Low (Medium) | 1 | WARN |", summary)
        self.assertIn("| 10109 | Modern Web Application | Low (Medium) | 1 | IGNORE |", summary)

    def test_an_alert_of_an_unlisted_rule_fails(self):
        code, summary, err = self.judge(report(alert("10015", "Cache"), alert("40012", "Cross Site Scripting")))
        self.assertEqual(code, 1)
        self.assertIn("| 40012 | Cross Site Scripting | Low (Medium) | 1 | FAIL (not in .zap/rules.tsv) |", summary)
        self.assertIn("40012", err)

    def test_an_alert_of_a_fail_rule_fails(self):
        code, _, _ = self.judge(report(alert("10020", "X-Frame-Options Header Not Set")))
        self.assertEqual(code, 1)

    def test_no_alert_passes(self):
        code, summary, _ = self.judge(report())
        self.assertEqual(code, 0)
        self.assertIn("No alerts", summary)

    def test_a_missing_or_broken_report_fails(self):
        self.assertEqual(self.judge("not json")[0], 1)
        missing = self.dir / "none.json"
        with redirect_stderr(io.StringIO()):
            self.assertEqual(zap_alerts.main([str(missing), str(self.rules)]), 1)

    def test_a_warn_or_ignore_rule_without_a_reason_is_refused(self):
        self.rules.write_text("10015\tWARN\t(Cache)\n", encoding="utf-8")
        code, _, err = self.judge(report())
        self.assertEqual(code, 1)
        self.assertIn("10015", err)

    def test_the_repository_rules_file_is_valid(self):
        rules = zap_alerts.read_rules((ROOT / ".zap" / "rules.tsv").read_text(encoding="utf-8"))
        self.assertTrue(rules)
        self.assertTrue(all(action in {"IGNORE", "WARN", "FAIL"} for action, _ in rules.values()))

    def test_an_unknown_action_info_or_a_default_line_is_refused_with_its_line(self):
        for text in ("# c\n10015\tMAYBE\t(Cache)\tr\n", "# c\n10015\tINFO\t(Cache)\tr\n", "# c\n*\tWARN\t(all)\tr\n"):
            with self.subTest(text=text):
                self.rules.write_text(text, encoding="utf-8")
                code, _, err = self.judge(report())
                self.assertEqual(code, 1)
                self.assertIn("line 2", err)

    def test_a_rule_listed_twice_is_refused_with_its_line(self):
        self.rules.write_text("10015\tFAIL\t(Cache)\n10015\tWARN\t(Cache)\tr\n", encoding="utf-8")
        code, _, err = self.judge(report(alert("10015", "Cache")))
        self.assertEqual(code, 1)
        self.assertIn("line 2", err)
        self.assertIn("listed twice", err)

    def test_a_pipe_in_an_alert_keeps_the_summary_table_intact(self):
        _, summary, _ = self.judge(report(alert("10015", "Cache | Control")))
        self.assertIn("| 10015 | Cache \\| Control | Low (Medium) | 1 | WARN |", summary)

    def test_an_out_of_scope_line_is_accepted_and_judges_nothing(self):
        self.rules.write_text("*\tOUTOFSCOPE\t.*\\.js\n10015\tWARN\t(Cache)\treviewed\n", encoding="utf-8")
        self.assertEqual(self.judge(report(alert("10015", "Cache")))[0], 0)


if __name__ == "__main__":
    unittest.main()

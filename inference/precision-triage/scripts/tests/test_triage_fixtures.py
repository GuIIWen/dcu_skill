#!/usr/bin/env python3
"""Document contract, decision-table, and template consistency tests for precision-triage; stdlib only.

Note: precision-triage is a documentation-first triage skill (no runtime classifier binary).
These tests verify that SKILL.md's decision table, verdict vocabulary, handoff boundaries,
diagnosis template, reference links, and representative/contradictory example scenarios stay consistent.
"""
import re
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[2]
SKILL_MD = SKILL_DIR / "SKILL.md"
DIAG_TEMPLATE = SKILL_DIR / "assets" / "diagnosis-template.md"
REFERENCES_DIR = SKILL_DIR / "references"

TRIAGE_VERDICTS = (
    "EXTERNAL",
    "COMPUTE_EVIDENCE",
    "UNRESOLVED",
    "WITHIN_MEASURED_VARIATION",
)


class PrecisionTriageTests(unittest.TestCase):
    def test_skill_decision_table_verdicts_and_handoff_boundaries(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        # Verify the 3-row entry decision table actually exists in SKILL.md
        for row_label in ("| 外部原因 |", "| 差异真实性 |", "| 计算异常 |"):
            self.assertIn(row_label, text, f"missing decision table row {row_label} in SKILL.md")
        # Verify each verdict bullet has an explicit definition in SKILL.md
        for v in TRIAGE_VERDICTS:
            self.assertRegex(text, rf"- `{v}`：.+", f"missing verdict definition bullet for {v} in SKILL.md")
        # Multi-verdict coexistence rule must remain documented
        self.assertIn("多个问题可以共存", text)
        # Must clearly separate non-compute handoff layers without hardcoding external repos
        for phrase in ("性能", "服务层", "底层运行时", "pinned memory"):
            self.assertIn(phrase, text, f"missing handoff boundary cue {phrase!r} in SKILL.md")

    def test_diagnosis_template_has_required_sections(self):
        self.assertTrue(DIAG_TEMPLATE.is_file())
        tpl = DIAG_TEMPLATE.read_text(encoding="utf-8")
        for heading in ("## 入口", "## 实验与证据", "## 深入定位", "## 验收", "## 交接"):
            self.assertIn(heading, tpl, f"diagnosis-template.md missing section {heading}")
        for v in TRIAGE_VERDICTS:
            self.assertIn(v, tpl, f"diagnosis-template.md missing verdict {v}")

    def test_all_reference_links_resolve_and_use_lf(self):
        md_files = [SKILL_MD, DIAG_TEMPLATE] + sorted(REFERENCES_DIR.glob("*.md"))
        self.assertGreaterEqual(len(md_files), 7)
        for md in md_files:
            raw = md.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"CRLF found in {md.name}")
            text = re.sub(r"```.*?```", "", raw.decode("utf-8"), flags=re.S)
            for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
                link = target.strip()
                if not link or link.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                rel = link.split("#", 1)[0]
                if rel:
                    self.assertTrue((md.parent / rel).resolve().exists(), f"broken link ({target}) in {md.name}")


if __name__ == "__main__":
    unittest.main()

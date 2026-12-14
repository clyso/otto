# Copyright (C) 2025 Clyso
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import unittest
from pathlib import Path

import clyso.ceph.ai as ai_module
from clyso.ceph.ai.data import CephData
from clyso.ceph.api.schemas import CephReport


class TestClassResult(unittest.TestCase):
    def test_result_foo(self) -> None:
        from clyso.ceph.ai.result import AIResult

        r = AIResult()
        r.add_section("Foo")
        res = r.dump()
        expected = (
            '{"summary": {"score": 0, "grade": "-", "max_score": 0}, '
            + '"sections": [{"id": "Foo", "score": 0, "max_score": 0, "summary": "", '
            + '"info": [], "checks": [], "grade": "-"}]}'.replace("", "")
        )
        self.assertTrue(res == expected, f"{res}not equal to expected{expected}")

    def test_result_section_twice(self) -> None:
        from clyso.ceph.ai.result import AIResult

        r = AIResult()
        r.add_section("Foo")
        self.assertRaises(
            AssertionError,
            r.add_section,
            "Foo",
        )  # Cannot add a section twice

    def test_check_result(self) -> None:
        from clyso.ceph.ai.result import AIResult

        r = AIResult()
        r.add_section("Health")
        r.add_check_result(
            "Health",
            "CEPH_HEALTH",
            "PASS",
            "HEALTH_OK",
            "HEALTH_OK",
            [],
        )
        res = r.dump()
        expected = (
            '{"summary": {"score": 1.0, "grade": "A+", "max_score": 1}, '
            + '"sections": [{"id": "Health", "score": 1.0, "max_score": 1, '
            + '"summary": "", "info": [], "checks": [{"id": "CEPH_HEALTH", '
            + '"result": "PASS", "summary": "HEALTH_OK", "detail": "HEALTH_OK", '
            + '"recommend": []}], "grade": "A+"}]}'.replace("", "")
        )
        self.assertTrue(res == expected, f"{res}not equal to expected{expected}")


class TestClysoCephAI(unittest.TestCase):
    def setUp(self) -> None:
        test_path = Path(__file__).parent
        _report = test_path / "report.pacific.json"
        self.report_json = json.loads(_report.read_text())

    def test_check_report(self) -> None:
        data = CephData()
        data.ceph_report = CephReport.model_validate(self.report_json)
        result = ai_module.generate_result(ceph_data=data)
        out = json.loads(result.dump())

        # Write the new JSON output to a temp file
        Path("tests/temp_otto.json").write_text(
            json.dumps(out, indent=2, ensure_ascii=False)
        )

        expected = json.loads(Path("tests/otto.json").read_text())

        failures = []

        def assert_equal(actual, expected, message) -> None:
            try:
                assert actual == expected, message
            except AssertionError as e:
                failures.append(str(e))

        assert_equal(out["summary"], expected["summary"], "Summary mismatch")
        assert_equal(
            len(out["sections"]),
            len(expected["sections"]),
            "Number of sections mismatch",
        )

        for out_section, expected_section in zip(
            out["sections"],
            expected["sections"],
            strict=False,
        ):
            assert_equal(
                out_section["id"],
                expected_section["id"],
                f"Section ID mismatch for {out_section['id']}",
            )
            assert_equal(
                out_section["score"],
                expected_section["score"],
                f"Score mismatch for section {out_section['id']}",
            )
            assert_equal(
                out_section["max_score"],
                expected_section["max_score"],
                f"Max score mismatch for section {out_section['id']}",
            )
            assert_equal(
                out_section["summary"],
                expected_section["summary"],
                f"Summary mismatch for section {out_section['id']}",
            )
            assert_equal(
                out_section["grade"],
                expected_section["grade"],
                f"Grade mismatch for section {out_section['id']}",
            )

            assert_equal(
                len(out_section["info"]),
                len(expected_section["info"]),
                f"Number of info items mismatch for section {out_section['id']}",
            )
            for out_info, expected_info in zip(
                out_section["info"],
                expected_section["info"],
                strict=False,
            ):
                assert_equal(
                    out_info["id"],
                    expected_info["id"],
                    f"Info ID mismatch for section {out_section['id']}",
                )
                assert_equal(
                    out_info["summary"],
                    expected_info["summary"],
                    f"Info summary mismatch for section {out_section['id']},"
                    + f"info {out_info['id']}",
                )
                assert_equal(
                    out_info["detail"],
                    expected_info["detail"],
                    f"Info detail mismatch for section {out_section['id']}, "
                    + f"info {out_info['id']}",
                )

            assert_equal(
                len(out_section["checks"]),
                len(expected_section["checks"]),
                f"Number of checks mismatch for section {out_section['id']}",
            )
            for out_check, expected_check in zip(
                out_section["checks"],
                expected_section["checks"],
                strict=False,
            ):
                assert_equal(
                    out_check["id"],
                    expected_check["id"],
                    f"Check ID mismatch for section {out_section['id']}",
                )
                assert_equal(
                    out_check["result"],
                    expected_check["result"],
                    f"Check result mismatch for section {out_section['id']}, "
                    + f"check {out_check['id']}",
                )
                assert_equal(
                    out_check["summary"],
                    expected_check["summary"],
                    f"Check summary mismatch for section {out_section['id']}, "
                    + f"check {out_check['id']}",
                )
                assert_equal(
                    out_check["detail"],
                    expected_check["detail"],
                    f"Check detail mismatch for section {out_section['id']}, "
                    + f"check {out_check['id']}",
                )
                assert_equal(
                    out_check["recommend"],
                    expected_check["recommend"],
                    f"Check recommendations mismatch for section {out_section['id']},"
                    + f"check {out_check['id']}",
                )

        if failures:
            print("The following checks failed:")
            for failure in failures:
                print(f"- {failure}")
            print(
                "Otto output with new changes saved to tests/temp_otto.json. "
                + "Replace otto.json to pass the tests if you are sure of the new "
                + "otto changes"
                + "cp tests/temp_otto.json tests/otto.json",
            )
            self.fail(f"{len(failures)} checks failed. See above for details.")
        else:
            print("test_check_report passed")

    def test_check_version_releases(self) -> None:
        test_path = Path(__file__).parent

        test_cases = [
            ("report-reef.json", "reef", "18.2.0"),
            ("report.quincy.json", "quincy", "17.2.6"),
            ("report.pacific.json", "pacific", "16.2.9"),
            ("report.squid.json", "squid", "19.3.0"),
        ]

        for report_file, release_name, current_version in test_cases:
            with self.subTest(
                report_file=report_file,
                release_name=release_name,
                current_version=current_version,
            ):
                self._check_version_release(
                    test_path,
                    report_file,
                    release_name,
                    current_version,
                )

    def test_newer_than_curated_release_is_not_flagged_old(self) -> None:
        # A release newer than anything curated in versions.yaml (e.g. a freshly
        # shipped Ceph release) must NOT be reported as "very old". It should
        # WARN, not force a critical FAIL. Regression test for tentacle/future
        # releases being mislabeled "CRITICAL: Running very old release".
        test_path = Path(__file__).parent
        report_json = json.loads((test_path / "report-reef.json").read_text())

        for newer_version in ["21.0.0", "26.9.9"]:
            with self.subTest(version=newer_version):
                report_json["version"] = newer_version
                data = CephData()
                data.ceph_report = CephReport.model_validate(report_json)
                result = ai_module.generate_result(ceph_data=data)
                result_json = json.loads(result.dump())

                version_section = next(
                    s for s in result_json["sections"] if s["id"] == "Version"
                )
                release_check = next(
                    c for c in version_section["checks"] if c["id"] == "Release"
                )

                assert release_check["result"] == "WARN", (
                    f"{newer_version} should WARN, not "
                    f"{release_check['result']}: {release_check['summary']}"
                )
                assert "very old" not in release_check["summary"].lower(), (
                    f"{newer_version} must not be labeled 'very old': "
                    f"{release_check['summary']}"
                )

    def test_require_osd_release_not_flagged_for_unknown_name(self) -> None:
        test_path = Path(__file__).parent
        report_json = json.loads((test_path / "report-reef.json").read_text())
        report_json["version"] = "24.1.0"  # v24 -> placeholder name "x"
        report_json["osdmap"]["require_osd_release"] = "wombat"

        data = CephData()
        data.ceph_report = CephReport.model_validate(report_json)
        result_json = json.loads(ai_module.generate_result(ceph_data=data).dump())

        osd_check = next(
            c
            for section in result_json["sections"]
            for c in section.get("checks", [])
            if c["id"] == "Check require_osd_release flag"
        )
        assert osd_check["result"] == "WARN", (
            f"placeholder release name should WARN, not {osd_check['result']}: "
            f"{osd_check['summary']}"
        )
        assert "CRITICAL" not in osd_check["summary"], osd_check["summary"]
        assert not any("require-osd-release x" in r for r in osd_check["recommend"]), (
            f"must not recommend a placeholder name: {osd_check['recommend']}"
        )

    def _check_version_release(
        self,
        test_path,
        report_file,
        release_name,
        current_version,
    ) -> None:
        _report = test_path / report_file
        report_json = json.loads(_report.read_text())

        data = CephData()
        data.ceph_report = CephReport.model_validate(report_json)
        result = ai_module.generate_result(ceph_data=data)
        result_json = json.loads(result.dump())

        version_section = next(
            (
                section
                for section in result_json["sections"]
                if section["id"] == "Version"
            ),
            None,
        )
        assert version_section is not None, (
            f"Version section not found in the result for {report_file}"
        )

        release_check = next(
            (check for check in version_section["checks"] if check["id"] == "Release"),
            None,
        )
        assert release_check is not None, f"Release check not found for {report_file}"

        # Common assertions for all cases
        assert release_check["result"] in ["WARN", "PASS", "FAIL"], (
            f"Release check result should be WARN, PASS, or FAIL for {report_file}"
        )
        assert current_version in release_check["summary"] or any(
            current_version in detail for detail in release_check["detail"]
        ), (
            f"Current version {current_version} should be mentioned in summary or "
            + f"details for {report_file}"
        )

        if release_check["result"] == "PASS":
            assert "recommended stable release" in release_check["summary"].lower(), (
                "Summary should mention recommended stable release for PASS "
                + f"result in {report_file}"
            )
            assert len(release_check["recommend"]) == 0, (
                f"No recommendations expected for PASS result in {report_file}"
            )

        elif release_check["result"] == "WARN":
            assert (
                "Not running a recommended stable release" in release_check["summary"]
                or "newer than our recommended versions" in release_check["summary"]
            ), (
                "Summary should mention not running a recommended stable release or "
                + f"being newer for WARN result in {report_file}"
            )

        elif release_check["result"] == "FAIL":
            assert "CRITICAL" in release_check["summary"], (
                f"Summary should include CRITICAL for FAIL result in {report_file}"
            )
            assert any(
                "upgrade" in recommend.lower()
                for recommend in release_check["recommend"]
            ), (
                "Recommendations should include upgrade advice for FAIL result "
                + f"in {report_file}"
            )


class TestPoolCrushDomainBuckets(unittest.TestCase):
    """The pools of report.pacific.json are size 3 / min_size 2 over 3 hosts."""

    def check(self, **pool_changes) -> dict:
        report = json.loads((Path(__file__).parent / "report.pacific.json").read_text())
        for pool in report["osdmap"]["pools"]:
            pool.update(pool_changes)
        data = CephData()
        data.ceph_report = CephReport.model_validate(report)
        out = json.loads(ai_module.generate_result(ceph_data=data).dump())
        return next(
            c
            for s in out["sections"]
            for c in s["checks"]
            if c["id"] == "Pool CRUSH Failure Domain Buckets"
        )

    def test_exactly_size_items_with_min_size_met(self) -> None:
        check = self.check()
        self.assertEqual(check["result"], "WARN")
        self.assertIn("stays degraded until that host is back", check["recommend"][0])

    def test_exactly_size_items_below_min_size_stop_io(self) -> None:
        # size 3 / min_size 3 over 3 hosts: 2 copies left after a host failure
        check = self.check(min_size=3)
        self.assertEqual(check["result"], "FAIL")
        rec = check["recommend"][0]
        self.assertIn("min_size 3", rec)
        self.assertIn("only 2 remain", rec)
        self.assertIn("stop serving I/O until that host is back", rec)
        self.assertNotIn("stays degraded", rec)

    def test_fewer_items_than_size(self) -> None:
        check = self.check(size=4, min_size=2)
        self.assertEqual(check["result"], "FAIL")
        self.assertIn("needs at least 4 host items", check["recommend"][0])


if __name__ == "__main__":
    unittest.main()


class TestKnownBugsDB(unittest.TestCase):
    def names(self, version, severity):
        from clyso.ceph.ai.helpers import known_bugs

        return {b["name"] for b in known_bugs(version, severity)[1]}

    def test_key_rotation(self) -> None:
        rot = "Cephadm OSD Key Rotation Bug Causes Unnecessary OSD Restarts"
        for v in ("19.2.6", "20.2.4"):
            self.assertIn(rot, self.names(v, "critical"), v)
        for v in ("19.2.5", "20.2.3"):
            self.assertNotIn(rot, self.names(v, "critical"), v)

    def test_bypass_gc_ranges(self) -> None:
        gc = "RadosGW --bypass-gc Data Loss Bug"
        for v in ("17.2.7", "18.2.0", "18.2.7", "19.2.3", "20.2.0"):
            self.assertIn(gc, self.names(v, "critical"), v)
        for v in ("18.2.8", "19.2.4", "20.2.1"):
            self.assertNotIn(gc, self.names(v, "critical"), v)

    def test_entries_complete(self) -> None:
        from clyso.ceph.ai.helpers import bugdb, osdb

        for bug in bugdb["bugs"]:
            self.assertIn(bug["severity"], ("critical", "high", "medium", "low"))
            for key in ("name", "description", "recommendation", "affected_versions"):
                self.assertTrue(bug.get(key), f"{bug['name']}: {key}")
        for name, entry in osdb["operating_systems"].items():
            self.assertIn(
                entry["status"], ("Supported", "Out of Date", "End of Life"), name
            )
            if entry["status"] != "Supported":
                self.assertTrue(entry.get("detail") and entry.get("recommend"), name)


class TestKnownBugsSummary(unittest.TestCase):
    """The summary of the known-issues check names the most severe class."""

    def setUp(self) -> None:
        test_path = Path(__file__).parent
        _report = test_path / "report.pacific.json"
        self.report_json = json.loads(_report.read_text())

    def _check(self, bugs_by_severity: dict) -> dict:
        from unittest import mock

        from clyso.ceph.ai import report as report_module
        from clyso.ceph.ai.result import AIResult

        def bug(name: str, severity: str) -> dict:
            return {
                "name": name,
                "severity": severity,
                "description": f"{name} description",
                "recommendation": f"{name} recommendation",
            }

        def fake_known_bugs(version, severity="high"):
            names = bugs_by_severity.get(severity, [])
            return ("2026-01-01", [bug(n, severity) for n in names])

        data = CephData()
        data.ceph_report = CephReport.model_validate(self.report_json)
        result = AIResult()
        result.add_section("Version")
        with mock.patch.object(report_module, "known_bugs", fake_known_bugs):
            report_module.check_report_known_bugs(result, data)
        out = json.loads(result.dump())
        (check,) = out["sections"][0]["checks"]
        return check

    def test_critical_summary_survives_lower_severity_bugs(self) -> None:
        check = self._check(
            {"critical": ["c1", "c2"], "high": ["h1"], "medium": ["m1", "m2", "m3"]}
        )
        self.assertEqual(check["result"], "FAIL")
        self.assertTrue(check["summary"].startswith("CRITICAL: Found 3 critical"))
        self.assertIn("3 lower severity issue(s)", check["summary"])
        self.assertNotIn("Found 3 medium", check["summary"])
        self.assertEqual(len(check["detail"]), 6)

    def test_medium_summary_survives_low_severity_bugs(self) -> None:
        check = self._check({"medium": ["m1", "m2"], "low": ["l1"]})
        self.assertEqual(check["result"], "WARN")
        self.assertTrue(check["summary"].startswith("Warning: Found 2 medium"))

    def test_only_critical(self) -> None:
        check = self._check({"critical": ["c1"]})
        self.assertEqual(check["result"], "FAIL")
        self.assertTrue(
            check["summary"].startswith(
                "CRITICAL: Found 1 critical or high severity bug(s) in running version"
            )
        )

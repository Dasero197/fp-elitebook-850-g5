# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Do not turn timeouts, retries or a tiny sample into an accuracy claim."""

import importlib.util
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    "benchmark_fprintd", Path(__file__).resolve().parents[1] / "tools/benchmark_fprintd.py"
)
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


class SummaryTests(unittest.TestCase):
    def row(self, status, group="genuine", profile="warm", presence=None):
        return {
            "profile": profile,
            "group": group,
            "status": status,
            "first_status_ms": None if status == "timeout" else 2000.0,
            "presence_to_status_ms": presence,
        }

    def test_retries_and_timeouts_do_not_disappear_from_denominator(self):
        rows = [
            self.row(s)
            for s in (
                "verify-match",
                "verify-no-match",
                "verify-retry-scan",
                "timeout",
                "verify-unknown-error",
            )
        ]
        result = bench.summarize(rows)["warm"]["genuine"]
        self.assertEqual(result["attempts"], 5)
        self.assertEqual(result["first_attempt_match_rate"], 0.2)
        self.assertEqual(
            (result["no_matches"], result["quality_retries"], result["timeouts"], result["errors"]),
            (1, 1, 1, 1),
        )
        self.assertEqual(result["reported_presence_to_first_status"]["samples"], 0)
        self.assertEqual(result["start_to_first_status_including_human"]["samples"], 4)

    def test_negative_acceptance_and_profiles_kept_separate(self):
        rows = [
            self.row("verify-match", "unenrolled"),
            self.row("verify-no-match", "unenrolled", "reopened"),
        ]
        result = bench.summarize(rows)
        self.assertEqual(result["warm"]["unenrolled"]["matches"], 1)
        self.assertEqual(result["reopened"]["unenrolled"]["matches"], 0)
        self.assertIsNone(result["warm"]["genuine"]["first_attempt_match_rate"])

    def test_quantiles_and_absent_contact_event(self):
        self.assertEqual(
            bench.timing_summary([]), {"samples": 0, "median_ms": None, "p95_ms": None}
        )
        values = list(range(1, 21))
        self.assertEqual(bench.timing_summary(values)["p95_ms"], 19)
        self.assertEqual(bench.timing_summary(values)["median_ms"], 10.5)

    def test_unprompted_rows_are_not_counted_as_outcomes(self):
        prompted = self.row("verify-match")
        unprompted = {**self.row("verify-no-match"), "operator_prompted": False}
        legacy = self.row("verify-no-match")  # reports predating the field were all prompted
        result = bench.summarize([prompted, unprompted, legacy])["warm"]["genuine"]
        self.assertEqual((result["attempts"], result["unprompted"]), (2, 1))
        self.assertEqual((result["matches"], result["no_matches"]), (1, 1))
        self.assertEqual(result["first_attempt_match_rate"], 0.5)
        self.assertEqual(result["start_to_first_status_including_human"]["samples"], 2)

    def test_report_is_private_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            descriptor = bench.create_report(path)
            self.addCleanup(os.close, descriptor)
            bench.write_report(descriptor, {"complete": False})
            self.assertEqual(json.loads(path.read_text()), {"complete": False})
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                bench.create_report(path)

    def test_dangling_symlink_and_unwritable_directory_fail_at_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / "dangling.json"
            link.symlink_to(Path(directory) / "missing" / "target.json")
            with self.assertRaises(FileExistsError):
                bench.create_report(link)
            self.assertTrue(os.path.lexists(link))
            blocker = Path(directory) / "file"
            blocker.write_text("")
            with self.assertRaises(OSError):
                bench.create_report(blocker / "report.json")

    def test_rewrites_replace_longer_content_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            descriptor = bench.create_report(path)
            self.addCleanup(os.close, descriptor)
            bench.write_report(descriptor, {"attempts": ["x" * 500]})
            bench.write_report(descriptor, {"attempts": []})
            self.assertEqual(json.loads(path.read_text()), {"attempts": []})

    def test_checkpoint_persists_summary_of_completed_trials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            descriptor = bench.create_report(path)
            self.addCleanup(os.close, descriptor)
            report = {"attempts": []}
            bench.checkpoint(descriptor, report)
            report["attempts"].append(self.row("verify-match"))
            bench.checkpoint(descriptor, report)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["summary"]["warm"]["genuine"]["matches"], 1)


class TerminationTests(unittest.TestCase):
    def test_sigterm_and_sighup_become_exceptions_and_handlers_are_restored(self):
        before = {n: signal.getsignal(n) for n in bench.TERMINATION_SIGNALS}
        previous = bench.terminate_on_signal()
        try:
            for number in bench.TERMINATION_SIGNALS:
                bench.terminate_on_signal()
                with self.assertRaises(bench.Terminated) as caught:
                    signal.raise_signal(number)
                self.assertEqual(caught.exception.code, 128 + number)
                self.assertIn(signal.Signals(number).name, str(caught.exception))
                # Cleanup after the first signal must not be interrupted by another.
                self.assertEqual(signal.getsignal(number), signal.SIG_IGN)
        finally:
            bench.restore_signals(previous)
        self.assertEqual({n: signal.getsignal(n) for n in before}, before)

    def run_main(self, directory, trial, name="report.json"):
        output = Path(directory) / name
        gi = Mock()
        gio = gi.repository.Gio
        gio.DBusProxy.new_for_bus_sync.return_value.call_sync.return_value.unpack.return_value = (
            ["/net/reactivated/Fprint/Device/0"],
        )
        client = self.client = Mock(claimed=False)
        client.call.return_value = ((["right-index-finger"],), 1.0)
        client.claim.return_value = 2.0
        client.release.return_value = 3.0
        client.trial.side_effect = trial
        argv = [
            "benchmark_fprintd.py",
            "--enrolled-finger=right-index-finger",
            "--unenrolled-finger=left-index-finger",
            "--genuine-trials=3",
            "--negative-trials=1",
            "--profiles=warm",
            f"--output={output}",
        ]
        with (
            patch.dict(sys.modules, {"gi": gi, "gi.repository": gi.repository}),
            patch.object(bench, "Benchmark", return_value=client),
            patch.object(sys, "argv", argv),
            patch("builtins.input", return_value=""),
            patch("builtins.print"),
        ):
            bench.main()

    @staticmethod
    def prompted_row(number):
        return {
            "profile": "warm",
            "group": "genuine",
            "number": number,
            "status": "verify-match",
            "first_status_ms": 1.0,
            "presence_to_status_ms": None,
            "operator_prompted": True,
        }

    def test_sigterm_mid_run_releases_reader_and_saves_completed_trials(self):
        calls = []

        def trial(profile, group, number, finger):
            calls.append(number)
            if number == 2:
                signal.raise_signal(signal.SIGTERM)
            return self.prompted_row(number)

        before = signal.getsignal(signal.SIGTERM)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(bench.Terminated):
                self.run_main(directory, trial)
            saved = json.loads((Path(directory) / "report.json").read_text())
        self.assertEqual(calls, [1, 2])
        self.assertEqual([row["number"] for row in saved["attempts"]], [1])
        self.assertEqual(saved["interrupted_by"], "Terminated")
        self.assertFalse(saved["complete"])
        self.assertEqual(saved["summary"]["warm"]["genuine"]["matches"], 1)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def test_each_trial_is_on_disk_before_the_next_starts(self):
        seen = []
        with tempfile.TemporaryDirectory() as directory:

            def trial(profile, group, number, finger):
                saved = json.loads((Path(directory) / "report.json").read_text())
                seen.append(len(saved["attempts"]))
                if number == 3:
                    raise RuntimeError("stop")
                return self.prompted_row(number)

            with self.assertRaisesRegex(RuntimeError, "stop"):
                self.run_main(directory, trial)
        self.assertEqual(seen, [0, 1, 2])

    def test_unwritable_output_fails_before_the_reader_is_claimed(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "blocker").write_text("")
            trial = Mock()
            with self.assertRaisesRegex(SystemExit, "Cannot create report"):
                self.run_main(directory, trial, "blocker/report.json")
        trial.assert_not_called()
        self.client.claim.assert_not_called()

    def test_existing_dangling_output_is_refused_before_claiming(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            output.symlink_to(Path(directory) / "missing.json")
            with self.assertRaises(SystemExit) as caught:
                with (
                    patch.object(
                        sys,
                        "argv",
                        [
                            "benchmark_fprintd.py",
                            "--enrolled-finger=right-index-finger",
                            "--unenrolled-finger=left-index-finger",
                            f"--output={output}",
                        ],
                    ),
                    patch("sys.stderr"),
                ):
                    bench.main()
            self.assertEqual(caught.exception.code, 2)
            self.assertFalse((Path(directory) / "missing.json").exists())


class CleanupTests(unittest.TestCase):
    def test_stop_failure_still_releases_and_is_not_hidden(self):
        client = bench.Benchmark.__new__(bench.Benchmark)
        client.claimed = True
        client.stop = Mock(side_effect=RuntimeError("stop failed"))
        client.call = Mock(return_value=((), 2.0))
        with self.assertRaisesRegex(RuntimeError, "stop failed"):
            client.release()
        client.call.assert_called_once_with("Release")
        self.assertFalse(client.claimed)

    def test_only_first_scan_outcome_is_counted(self):
        client = bench.Benchmark.__new__(bench.Benchmark)
        client.loop = Mock()
        client.current = {
            "first_status_ms": None,
            "started": 0.0,
            "presence_at": None,
            "presence_to_status_ms": None,
        }
        with patch.object(bench.time, "monotonic", return_value=1.25):
            client.on_signal(
                None, None, "VerifyStatus", Mock(unpack=lambda: ("verify-retry-scan", False))
            )
            client.on_signal(
                None, None, "VerifyStatus", Mock(unpack=lambda: ("verify-match", True))
            )
        self.assertEqual(client.current["status"], "verify-retry-scan")
        client.loop.quit.assert_called_once()

    def test_ready_feedback_and_presence_use_distinct_clocks(self):
        client = bench.Benchmark.__new__(bench.Benchmark)
        client.loop = Mock()
        client.stage = "ready"
        client.current = {"ready_ms": None, "started": 10.0, "presence_at": None}
        with patch.object(bench.time, "monotonic", return_value=10.015):
            client.on_properties(None, Mock(unpack=lambda: {"finger-needed": True}), [])
        self.assertEqual(client.current["ready_ms"], 15.0)
        client.loop.quit.assert_called_once()
        with patch.object(bench.time, "monotonic", return_value=12.0):
            client.on_properties(None, Mock(unpack=lambda: {"finger-present": True}), [])
        self.assertEqual(client.current["presence_at"], 12.0)
        self.assertEqual(client.current["ready_ms"], 15.0)

    def test_readiness_timeout_does_not_become_a_biometric_rejection(self):
        client = bench.Benchmark.__new__(bench.Benchmark)
        client.current = {"status": "timeout"}
        client.loop = Mock()
        client.GLib = Mock(SOURCE_REMOVE=False)
        client.stage = "ready"
        client.timeout_id = 123
        client.expire()
        self.assertEqual(client.current["status"], "readiness-timeout")
        self.assertEqual(client.current["failure_stage"], "ready")
        self.assertIsNone(client.timeout_id)


if __name__ == "__main__":
    unittest.main()

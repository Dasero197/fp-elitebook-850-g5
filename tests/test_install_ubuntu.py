# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Safety boundaries for unknown or unprovisioned hardware; no USB/system writes."""

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("install_ubuntu", ROOT / "tools/install_ubuntu.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def known_metadata():
    return {
        "usb_id": "138a:00ab",
        "queries": {
            "rom": {
                "status": "0x0000",
                "major": 6,
                "minor": 7,
                "build": 164,
                "product": 48,
                "payload_bytes": 36,
                "timestamp": 1415491824,
            },
            "flash": {"status": "0x0000", "partitions": 5, "bytes": 1048576, "payload_bytes": 74},
            "silicon": {
                "status": "0x0000",
                "reserved": 0,
                "hw_major": "0x0190",
                "hw_version": "0x0070",
                "payload_bytes": 8,
            },
            "firmware": {
                "status": "0x0000",
                "major": 1,
                "minor": 2,
                "modules": 8,
                "payload_bytes": 106,
            },
        },
    }


class MetadataBoundaryTests(unittest.TestCase):
    def test_known_provisioned_reader_allowed(self):
        installer.metadata_check(known_metadata())

    def test_rejects_factory_empty_unknown_or_error_responses(self):
        cases = [
            ("flash", "partitions", 0),
            ("flash", "partitions", 4),
            ("flash", "bytes", 2097152),
            ("rom", "build", 165),
            ("rom", "product", 49),
            ("silicon", "hw_version", "0x0060"),
            ("firmware", "modules", 0),
            ("firmware", "minor", 3),
            ("rom", "status", "0x04b0"),
            ("rom", "timestamp", 0),
            ("rom", "payload_bytes", 16),
            ("firmware", "payload_bytes", 10),
            ("flash", "payload_bytes", 14),
        ]
        for group, field, value in cases:
            with self.subTest(group=group, field=field, value=value):
                data = known_metadata()
                data["queries"][group][field] = value
                with self.assertRaises(ValueError):
                    installer.metadata_check(data)
        for data in ({}, {"error": "short response"}, {"usb_id": "138a:00ab", "queries": {}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                installer.metadata_check(data)

    def test_every_missing_identity_field_rejected(self):
        source = known_metadata()
        for group, values in source["queries"].items():
            for field in values:
                data = copy.deepcopy(source)
                del data["queries"][group][field]
                with self.subTest(group=group, field=field), self.assertRaises(ValueError):
                    installer.metadata_check(data)


class PlatformBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.os = self.root / "os-release"
        self.os.write_text('ID=ubuntu\nVERSION_ID="26.04"\n')
        self.product = self.root / "product_name"
        self.product.write_text("HP EliteBook 840 G5\n")
        self.usb = self.root / "usb"
        self.usb.mkdir()
        self.reader("1-2", "138a", "00ab")

    def reader(self, name, vendor, product, revision="0164"):
        node = self.usb / name
        node.mkdir()
        for field, value in [("idVendor", vendor), ("idProduct", product), ("bcdDevice", revision)]:
            (node / field).write_text(value + "\n")

    def check(self):
        return installer.platform_check(self.os, self.product, self.usb)

    def test_known_platform_allowed(self):
        self.assertEqual(self.check(), self.usb / "1-2")

    def test_wrong_model_os_revision_and_multiple_readers_rejected(self):
        self.product.write_text("HP EliteBook 840 G6")
        with self.assertRaises(ValueError):
            self.check()
        self.product.write_text("HP EliteBook 840 G5")
        self.os.write_text('ID=ubuntu\nVERSION_ID="24.04"')
        with self.assertRaises(ValueError):
            self.check()
        self.os.write_text('ID=ubuntu\nVERSION_ID="26.04"')
        (self.usb / "1-2/bcdDevice").write_text("0165")
        with self.assertRaises(ValueError):
            self.check()
        (self.usb / "1-2/bcdDevice").write_text("0164")
        self.reader("1-3", "138a", "00ab")
        with self.assertRaises(ValueError):
            self.check()

    def test_other_validity_sensor_rejected(self):
        self.reader("1-3", "06cb", "00b7")
        with self.assertRaises(ValueError):
            self.check()


class VendorBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.content = b"pinned vendor data"
        (self.root / "vendor-data.lock.json").write_text(
            json.dumps({"files": {"data.bin": hashlib.sha256(self.content).hexdigest()}})
        )
        self.vendor = self.root / "validity"
        self.vendor.mkdir()
        (self.vendor / "data.bin").write_bytes(self.content)
        self.enterContext(patch.object(installer, "ROOT", self.root))

    def test_pinned_vendor_files_accepted(self):
        installer.vendor_check(self.vendor)

    def test_extra_changed_or_missing_vendor_files_rejected(self):
        (self.vendor / "extra.bin").write_bytes(b"not vendor data")
        with self.assertRaises(ValueError):
            installer.vendor_check(self.vendor)
        (self.vendor / "extra.bin").unlink()
        (self.vendor / "data.bin").write_bytes(b"changed vendor data")
        with self.assertRaises(ValueError):
            installer.vendor_check(self.vendor)
        (self.vendor / "data.bin").unlink()
        with self.assertRaises(ValueError):
            installer.vendor_check(self.vendor)

    def test_vendor_symlinks_rejected(self):
        # Both links resolve to the pinned bytes, so only the symlink rules can refuse them.
        outside = self.root / "outside.bin"
        outside.write_bytes(self.content)
        (self.vendor / "data.bin").unlink()
        (self.vendor / "data.bin").symlink_to(outside)
        with self.assertRaises(ValueError):
            installer.vendor_check(self.vendor)
        (self.vendor / "data.bin").unlink()
        (self.vendor / "data.bin").write_bytes(self.content)
        linked = self.root / "linked-validity"
        linked.symlink_to(self.vendor, target_is_directory=True)
        with self.assertRaises(ValueError):
            installer.vendor_check(linked)


class RecoveryBoundaryTests(unittest.TestCase):
    def test_service_selection_restored_even_if_pam_update_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dropins = root / "dropins"
            dropins.mkdir()
            backup = root / "backup"
            backup.mkdir()
            for name in installer.NAMES:
                (dropins / name).write_text("new library selection")
            (backup / "state.json").write_text(
                json.dumps(
                    {
                        "created_by": "fp840g5-public-installer",
                        "pam_was_enabled": False,
                        "dropins": dict.fromkeys(installer.NAMES, False),
                    }
                )
            )

            def fail_pam(*command, **kwargs):
                if "pam-auth-update" in command:
                    raise subprocess.CalledProcessError(1, command)

            with (
                patch.object(installer, "DROPINS", dropins),
                patch.object(installer, "run", side_effect=fail_pam) as commands,
                self.assertRaises(subprocess.CalledProcessError),
            ):
                installer.restore_config(backup)
            self.assertFalse(any(dropins.iterdir()))
            commands.assert_any_call("systemctl", "daemon-reload")

    def test_existing_service_overrides_require_review(self):
        for override in (
            "/etc/systemd/system/fprintd.service.d/custom.conf",
            "/etc/systemd/system/fprintd.service.d/90-fp840g5-native.conf",
        ):
            with (
                self.subTest(override=override),
                patch.object(
                    installer,
                    "run",
                    side_effect=[
                        subprocess.CompletedProcess(
                            [], 0, "/usr/lib/systemd/system/fprintd.service\n"
                        ),
                        subprocess.CompletedProcess([], 0, override + "\n"),
                    ],
                ),
                self.assertRaises(ValueError),
            ):
                installer.service_check()


class ServiceSelectionTests(unittest.TestCase):
    MASK = ("systemctl", "mask", "--runtime", "--now", "fprintd.service")
    UNMASK = ("systemctl", "unmask", "--runtime", "fprintd.service")
    RELOAD = ("systemctl", "daemon-reload")
    RESTART = ("systemctl", "restart", "fprintd.service")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefix = self.root / "prefix"
        shipped = self.prefix / "share/fp840g5"
        shipped.mkdir(parents=True)
        (shipped / "fprintd.conf").write_text("[Service]\n# native library\n")
        (shipped / "preserve-existing.conf").write_text("[Service]\n# preservation guard\n")
        vendor = self.root / "vendor"
        vendor.mkdir()
        (vendor / "data.bin").write_bytes(b"vendor data")
        self.backup = self.root / "backup"
        self.state = "LoadState=masked\nActiveState=inactive\n"
        self.commands = []
        for name, value in (
            ("PREFIX", self.prefix),
            ("DROPINS", self.root / "dropins"),
            ("VENDOR", vendor),
        ):
            self.enterContext(patch.object(installer, name, value))
        self.enterContext(patch.object(installer, "run", side_effect=self.record))
        self.enterContext(
            patch.object(
                installer.subprocess,
                "run",
                side_effect=lambda command, **kwargs: self.commands.append(tuple(command)),
            )
        )
        self.enterContext(
            patch.object(
                installer,
                "restore_config",
                side_effect=lambda directory: self.commands.append(("restore", directory)),
            )
        )
        self.enterContext(patch.object(installer, "backup_config", return_value=self.backup))
        self.active = self.enterContext(
            patch.object(installer, "service_active", return_value=True)
        )
        self.loaded = self.enterContext(patch.object(installer, "loaded_library_check"))
        self.metadata = self.enterContext(patch.object(installer, "metadata_check"))
        self.enterContext(patch.object(installer, "service_check"))
        self.enterContext(patch.object(installer.os, "chown"))
        self.enterContext(
            patch.dict(sys.modules, {"probe_reader": SimpleNamespace(probe=lambda verbose: {})})
        )
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def record(self, *command, capture=False):
        self.commands.append(command)
        stdout = self.state if "--property=LoadState,ActiveState" in command else ""
        return subprocess.CompletedProcess(command, 0, stdout)

    def assertNeverStopsOrStarts(self):
        self.assertFalse(
            [c for c in self.commands if c[:2] in (("systemctl", "stop"), ("systemctl", "start"))]
        )

    def test_masked_before_stopping_and_restarted_on_private_dropins(self):
        installer.install(Path("package.deb"), no_pam=True)
        self.assertEqual(self.commands[0], self.MASK)
        self.assertNeverStopsOrStarts()
        self.assertIn(self.RESTART, self.commands)
        self.assertLess(self.commands.index(self.UNMASK), self.commands.index(self.RESTART))
        for source, name in zip(
            ("fprintd.conf", "preserve-existing.conf"), installer.NAMES, strict=True
        ):
            self.assertEqual(
                (self.root / "dropins" / name).read_text(),
                (self.prefix / "share/fp840g5" / source).read_text(),
            )

    def test_daemon_still_active_after_mask_refused_before_probe(self):
        self.state = "LoadState=masked\nActiveState=active\n"
        with self.assertRaises(ValueError):
            installer.install(Path("package.deb"), no_pam=True)
        self.metadata.assert_not_called()
        self.assertEqual(self.commands[-3:], [self.UNMASK, self.RELOAD, self.RESTART])

    def test_interrupt_after_selection_restores_backup_while_masked(self):
        self.loaded.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            installer.install(Path("package.deb"), no_pam=True)
        self.assertIn(("restore", self.backup), self.commands)
        restore = self.commands.index(("restore", self.backup))
        self.assertEqual(self.commands[restore - 1], self.MASK)
        self.assertEqual(self.commands[restore + 1 :], [self.UNMASK, self.RELOAD, self.RESTART])
        self.assertNeverStopsOrStarts()

    def test_failure_leaves_previously_stopped_daemon_stopped(self):
        self.active.return_value = False
        self.loaded.side_effect = ValueError("library not loaded")
        with self.assertRaises(ValueError):
            installer.install(Path("package.deb"), no_pam=True)
        self.assertEqual(self.commands[-1], ("systemctl", "try-restart", "fprintd.service"))
        self.assertNeverStopsOrStarts()

    def test_rollback_restores_while_masked_then_restarts(self):
        state = self.root / "state"
        backup = state / "backups/20260101T000000000000Z"
        backup.mkdir(parents=True)
        (state / "latest-backup").write_text(f"{backup}\n")
        with (
            patch.object(installer, "STATE", state),
            patch.object(installer.Path, "stat", return_value=SimpleNamespace(st_uid=0)),
        ):
            installer.rollback()
        self.assertEqual(self.commands[0], self.MASK)
        restore = self.commands.index(("restore", backup.resolve()))
        self.assertEqual(self.commands[restore + 1 :], [self.UNMASK, self.RELOAD, self.RESTART])
        self.assertNeverStopsOrStarts()


if __name__ == "__main__":
    unittest.main()

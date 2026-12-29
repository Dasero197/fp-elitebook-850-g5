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
SPEC = importlib.util.spec_from_file_location("install", ROOT / "tools/install.py")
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


def context(kind):
    return f"system_u:object_r:{kind}:s0\0".encode()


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


class DistributionTests(unittest.TestCase):
    def detect(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "os-release"
            path.write_text(content)
            return installer.detect(path)

    def test_validated_releases_select_their_backend(self):
        self.assertIsInstance(self.detect('ID=ubuntu\nVERSION_ID="26.04"\n'), installer.Ubuntu)
        self.assertIsInstance(self.detect("ID=fedora\nVERSION_ID=45\n"), installer.Fedora)
        self.assertIsInstance(self.detect('ID="fedora"\nVERSION_ID="45"\n'), installer.Fedora)

    def test_other_releases_rejected(self):
        for content in (
            'ID=ubuntu\nVERSION_ID="24.04"\n',
            "ID=fedora\nVERSION_ID=44\n",
            "ID=fedora\nVERSION_ID=46\n",
            'ID=rhel\nID_LIKE=fedora\nVERSION_ID="10.0"\n',
            'ID=debian\nVERSION_ID="13"\n',
            "",
        ):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.detect(content)


class PlatformBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.product = self.root / "product_name"
        self.product.write_text("HP EliteBook 850 G5\n")
        self.usb = self.root / "usb"
        self.usb.mkdir()
        self.reader("1-2", "138a", "00ab")

    def reader(self, name, vendor, product, revision="0164"):
        node = self.usb / name
        node.mkdir()
        for field, value in [("idVendor", vendor), ("idProduct", product), ("bcdDevice", revision)]:
            (node / field).write_text(value + "\n")

    def check(self):
        return installer.platform_check(self.product, self.usb)

    def test_known_platform_allowed(self):
        self.assertEqual(self.check(), self.usb / "1-2")

    def test_hp_elitebook_850_g5_allowed_with_matching_reader(self):
        self.product.write_text("HP EliteBook 850 G5\n")
        self.assertEqual(self.check(), self.usb / "1-2")

    def test_hp_elitebook_840_g5_rejected(self):
        self.product.write_text("HP EliteBook 840 G5\n")
        with self.assertRaisesRegex(ValueError, "850 G5"):
            self.check()

    def test_wrong_model_revision_and_multiple_readers_rejected(self):
        self.product.write_text("HP EliteBook 840 G6")
        with self.assertRaises(ValueError):
            self.check()
        self.product.write_text("HP EliteBook 850 G5")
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


class PackageBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.audited = []
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    "audit_package": SimpleNamespace(
                        checksum_check=self.audited.append, audit_package=self.audited.append
                    )
                },
            )
        )
        self.identity = "fp-elitebook-850-g5-native x86_64\n"
        self.commands = []
        self.enterContext(patch.object(installer, "run", side_effect=self.record))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def record(self, *command, capture=False, check=True):
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, self.identity)

    def package(self, name):
        path = self.root / name
        path.write_bytes(b"package fixture")
        return path

    def test_fedora_package_checked_audited_and_installed_with_rpm(self):
        fedora = installer.Fedora()
        package = self.package("fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm")
        self.assertEqual(installer.package_check(fedora, package), package)
        self.assertEqual(self.audited, [package, package])
        self.assertEqual(self.commands[0][:3], ("rpm", "--query", "--package"))
        fedora.install_package(package)
        self.assertEqual(
            self.commands[-1], ("rpm", "--upgrade", "--replacepkgs", "--nosignature", package)
        )

    def test_other_package_format_refused_before_reading_it(self):
        for distribution, name in (
            (installer.Fedora(), "fp-elitebook-850-g5-native_0.1.0_amd64.deb"),
            (installer.Ubuntu(), "fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm"),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                installer.package_check(distribution, self.package(name))
        self.assertEqual(self.audited, [])

    def test_wrong_rpm_name_or_architecture_refused(self):
        package = self.package("fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm")
        for identity in ("fp-elitebook-850-g5-native aarch64\n", "libfprint x86_64\n", ""):
            self.identity = identity
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                installer.package_check(installer.Fedora(), package)


class AuthselectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fedora = installer.Fedora()
        self.current = "local with-silent-lastlog"
        self.current_status = 0
        self.check_status = 0
        self.applies = True
        self.commands = []
        self.enterContext(patch.object(installer, "run", side_effect=self.record))
        module = self.root / "pam_fprintd.so"
        module.write_bytes(b"module")
        self.enterContext(patch.object(installer.Fedora, "module", module))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def record(self, *command, capture=False, check=True):
        self.commands.append(command)
        status, stdout = 0, ""
        if command[:2] == ("authselect", "current"):
            status, stdout = self.current_status, self.current
        elif command[:2] == ("authselect", "check"):
            status = self.check_status
        elif command[:2] == ("authselect", "enable-feature") and self.applies:
            self.current += " " + command[2]
        elif command[:2] == ("authselect", "disable-feature") and self.applies:
            self.current = " ".join(f for f in self.current.split() if f != command[2])
        if check and status:
            raise subprocess.CalledProcessError(status, command)
        return subprocess.CompletedProcess(command, status, stdout)

    def test_stock_profiles_accepted(self):
        for profile in ("local", "sssd"):
            self.current = f"{profile} with-silent-lastlog"
            with self.subTest(profile=profile):
                self.assertEqual(self.fedora.authselect(), (profile, ["with-silent-lastlog"]))
                self.fedora.preflight(no_pam=False)

    def test_pam_not_managed_by_authselect_refused(self):
        # authselect reports this on stdout with status 2.
        self.current_status, self.current = 2, "No existing configuration detected.\n"
        for no_pam in (False, True):
            with self.subTest(no_pam=no_pam), self.assertRaisesRegex(ValueError, "does not manage"):
                self.fedora.preflight(no_pam)

    def test_unvalidated_profile_refused(self):
        for current in ("winbind with-fingerprint", "custom/kiosk", "minimal"):
            self.current = current
            with self.subTest(current=current), self.assertRaises(ValueError):
                self.fedora.preflight(no_pam=False)

    def test_pam_modified_outside_authselect_refused(self):
        self.check_status = 3
        with self.assertRaises(ValueError):
            self.fedora.preflight(no_pam=False)

    def test_missing_pam_module_refused_unless_pam_is_left_alone(self):
        self.fedora.module.unlink()
        with self.assertRaises(ValueError):
            self.fedora.preflight(no_pam=False)
        self.fedora.preflight(no_pam=True)

    def test_backup_records_prior_profile_and_features(self):
        conf = self.root / "authselect.conf"
        conf.write_text("local\nwith-silent-lastlog\n")
        backup = self.root / "backup"
        backup.mkdir()
        with patch.object(installer.Fedora, "authselect_conf", conf):
            state = self.fedora.backup_pam(backup)
        self.assertEqual(
            state,
            {
                "pam_was_enabled": False,
                "authselect": {"profile": "local", "features": ["with-silent-lastlog"]},
            },
        )
        self.assertEqual((backup / "authselect.conf.before").read_text(), conf.read_text())
        self.current += " with-fingerprint"
        with patch.object(installer.Fedora, "authselect_conf", conf):
            self.assertTrue(self.fedora.backup_pam(backup)["pam_was_enabled"])

    def test_feature_enabled_and_verified(self):
        self.fedora.enable_pam()
        self.assertIn(("authselect", "enable-feature", "with-fingerprint"), self.commands)
        self.assertTrue(self.fedora.pam_enabled())
        self.applies = False
        self.current = "local"
        with self.assertRaises(ValueError):
            self.fedora.enable_pam()

    def test_restore_disables_only_a_feature_that_was_disabled(self):
        self.current = "local with-silent-lastlog with-fingerprint"
        self.fedora.restore_pam({"pam_was_enabled": True})
        self.assertNotIn("disable-feature", [c[1] for c in self.commands])
        self.fedora.restore_pam({"pam_was_enabled": False})
        self.assertIn(("authselect", "disable-feature", "with-fingerprint"), self.commands)
        self.assertEqual(self.current, "local with-silent-lastlog")
        self.current += " with-fingerprint"
        self.applies = False
        with self.assertRaises(ValueError):
            self.fedora.restore_pam({"pam_was_enabled": False})


class SELinuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefix = self.root / "opt/fp-elitebook-850-g5"
        self.dropins = self.root / "dropins"
        for path in (
            self.prefix / "lib/libfprint-2.so.2.0.0",
            self.prefix / "lib/preserve-prints.so",
            self.prefix / "share/fp-elitebook-850-g5/fprintd.conf",
            self.prefix / "share/libfprint/validity/data.bin",
            *(self.dropins / name for name in installer.NAMES),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        self.enforce = self.root / "enforce"
        self.enforce.write_text("1")
        self.labels = {}
        self.policy = {}
        self.commands = []
        for name, value in (
            ("PREFIX", self.prefix),
            ("DROPINS", self.dropins),
            ("SELINUX", self.enforce),
        ):
            self.enterContext(patch.object(installer, name, value))
        self.enterContext(patch.object(installer, "run", side_effect=self.record))
        self.enterContext(patch.object(installer.os, "getxattr", side_effect=self.getxattr))
        self.which = self.enterContext(
            patch.object(installer.shutil, "which", side_effect=lambda tool: f"/usr/bin/{tool}")
        )
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def expected(self, path):
        path = Path(path)
        if path.is_relative_to(self.prefix / "lib"):
            return "lib_t"
        if path.is_relative_to(self.prefix):
            return "usr_t"
        return "systemd_unit_file_t"

    def record(self, *command, capture=False, check=True):
        self.commands.append(command)
        stdout = ""
        if command[0] == "matchpathcon":
            path = Path(command[-1])
            stdout = context(self.policy.get(path, self.expected(path))).decode().rstrip("\0")
        return subprocess.CompletedProcess(command, 0, stdout)

    def getxattr(self, path, name, follow_symlinks=True):
        self.assertEqual(name, "security.selinux")
        return context(self.labels.get(Path(path), self.expected(path)))

    def test_disabled_selinux_needs_no_tools_or_labels(self):
        self.enforce.unlink()
        installer.selinux_preflight()
        installer.relabel(self.prefix)
        self.assertEqual(self.commands, [])
        self.which.assert_not_called()

    def test_policy_types_checked_before_any_change(self):
        installer.selinux_preflight()
        checked = [Path(c[-1]) for c in self.commands if c[0] == "matchpathcon"]
        self.assertEqual(checked, [path for path, _ in installer.selinux_paths()])
        for path, wrong in (
            (self.prefix / "lib/libfprint-2.so.2.0.0", "usr_t"),
            (self.prefix / "share/libfprint/validity", "user_home_t"),
            (self.dropins / installer.NAMES[0], "usr_t"),
        ):
            self.policy = {path: wrong}
            with self.subTest(path=path), self.assertRaises(ValueError):
                installer.selinux_preflight()

    def test_missing_selinux_tools_refused(self):
        for missing in ("matchpathcon", "restorecon"):
            self.which.side_effect = lambda tool, missing=missing: (
                None if tool == missing else f"/usr/bin/{tool}"
            )
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                installer.selinux_preflight()

    def test_restorecon_applied_and_resulting_types_verified(self):
        dropins = [self.dropins / name for name in installer.NAMES]
        installer.relabel(self.prefix, *dropins)
        self.assertEqual(self.commands, [("restorecon", "-R", "-F", self.prefix, *dropins)])

    def test_copied_labels_that_survive_restorecon_refused(self):
        for path, wrong in (
            (self.prefix / "share/libfprint/validity/data.bin", "user_home_t"),
            (self.prefix / "lib/preserve-prints.so", "usr_t"),
            (self.dropins / installer.NAMES[1], "var_lib_t"),
        ):
            self.labels = {path: wrong}
            with self.subTest(path=path), self.assertRaises(ValueError):
                installer.relabel(self.prefix)


class RecoveryBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dropins = self.root / "dropins"
        self.dropins.mkdir()
        self.backup = self.root / "backup"
        self.backup.mkdir()
        for name in installer.NAMES:
            (self.dropins / name).write_text("new library selection")
        self.enterContext(patch.object(installer, "DROPINS", self.dropins))
        self.enterContext(patch.object(installer, "SELINUX", self.root / "no-selinux"))

    def state(self, **fields):
        # Without "distribution", like every backup written before Fedora support.
        state = {
            "created_by": "fp-elitebook-850-g5-public-installer",
            "pam_was_enabled": False,
            "dropins": dict.fromkeys(installer.NAMES, False),
            **fields,
        }
        (self.backup / "state.json").write_text(json.dumps(state))

    def test_service_selection_restored_even_if_pam_update_fails(self):
        self.state()

        def fail_pam(*command, **kwargs):
            if "pam-auth-update" in command:
                raise subprocess.CalledProcessError(1, command)

        with (
            patch.object(installer, "run", side_effect=fail_pam) as commands,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            installer.restore_config(installer.Ubuntu(), self.backup)
        self.assertFalse(any(self.dropins.iterdir()))
        commands.assert_any_call("systemctl", "daemon-reload")

    def test_backup_from_other_distribution_refused_before_changes(self):
        for distribution, fields in (
            (installer.Fedora(), {}),
            (installer.Fedora(), {"distribution": "ubuntu"}),
            (installer.Ubuntu(), {"distribution": "fedora"}),
        ):
            self.state(**fields)
            with (
                self.subTest(distribution=distribution, fields=fields),
                patch.object(installer, "run") as commands,
                self.assertRaises(ValueError),
            ):
                installer.restore_config(distribution, self.backup)
            commands.assert_not_called()
            self.assertEqual(len(list(self.dropins.iterdir())), 2)

    def test_fedora_rollback_restores_selection_relabels_and_disables_feature(self):
        enforce = self.root / "enforce"
        enforce.write_text("1")
        first = installer.NAMES[0]
        (self.backup / first).write_text("previous selection")
        self.state(
            distribution="fedora", dropins={**dict.fromkeys(installer.NAMES, False), first: True}
        )
        current = ["local", "with-fingerprint"]

        def authselect(*command, capture=False, check=True):
            if command[:2] == ("authselect", "disable-feature"):
                current.remove(command[2])
            stdout = " ".join(current) if command[:2] == ("authselect", "current") else ""
            return subprocess.CompletedProcess(command, 0, stdout)

        with (
            patch.object(installer, "SELINUX", enforce),
            patch.object(installer, "PREFIX", self.root / "absent-prefix"),
            patch.object(installer, "run", side_effect=authselect) as commands,
            patch.object(installer.os, "getxattr", return_value=context("systemd_unit_file_t")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            installer.restore_config(installer.Fedora(), self.backup)
        self.assertEqual(sorted(p.name for p in self.dropins.iterdir()), [first])
        self.assertEqual((self.dropins / first).read_text(), "previous selection")
        calls = [call.args for call in commands.call_args_list]
        self.assertEqual(calls[0], ("restorecon", "-R", "-F", self.dropins / first))
        self.assertIn(("authselect", "disable-feature", "with-fingerprint"), calls)
        self.assertEqual(calls[-1], ("systemctl", "daemon-reload"))
        self.assertEqual(current, ["local"])


class ServiceCheckTests(unittest.TestCase):
    DEFAULTS = "/usr/lib/systemd/system/service.d/10-timeout-abort.conf"

    def setUp(self):
        self.properties = {
            "--property=FragmentPath": "/usr/lib/systemd/system/fprintd.service\n",
            "--property=DropInPaths": "\n",
            "--property=EnvironmentFiles": "\n",
            "--property=ExecStart": "{ path=/usr/libexec/fprintd ; argv[]=/usr/libexec/fprintd ; ignore_errors=no }\n",
        }
        self.enterContext(
            patch.object(
                installer,
                "run",
                side_effect=lambda *command, capture=False, check=True: subprocess.CompletedProcess(
                    command, 0, self.properties[command[3]]
                ),
            )
        )
        # No competing reader stack is active.
        self.enterContext(
            patch.object(
                installer.subprocess, "run", return_value=subprocess.CompletedProcess([], 3)
            )
        )

    def test_stock_unit_with_distribution_wide_defaults_accepted(self):
        # Fedora's systemd applies 10-timeout-abort.conf to every service.
        for dropins in ("\n", self.DEFAULTS + "\n"):
            self.properties["--property=DropInPaths"] = dropins
            with self.subTest(dropins=dropins):
                installer.service_check()

    def test_legacy_parent_test_service_is_rejected(self):
        def active_status(command, **kwargs):
            active = command[-1] == "fp-840g5-test.service"
            return subprocess.CompletedProcess(command, 0 if active else 3)

        with patch.object(
            installer.subprocess, "run", side_effect=active_status
        ):
            with self.assertRaisesRegex(ValueError, "fp-840g5-test.service"):
                installer.service_check()

    def test_fprintd_specific_or_local_overrides_require_review(self):
        for overrides in (
            "/etc/systemd/system/fprintd.service.d/custom.conf",
            "/etc/systemd/system/fprintd.service.d/90-fp-elitebook-850-g5-native.conf",
            "/usr/lib/systemd/system/fprintd.service.d/vendor.conf",
            "/run/systemd/system/fprintd.service.d/runtime.conf",
            "/etc/systemd/system/service.d/global.conf",
            f"{self.DEFAULTS} /etc/systemd/system/fprintd.service.d/custom.conf",
        ):
            self.properties["--property=DropInPaths"] = overrides + "\n"
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                installer.service_check()


class BackupTests(unittest.TestCase):
    def test_fedora_backup_records_distribution_and_authselect_state(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fedora = installer.Fedora()
        prior = {
            "pam_was_enabled": True,
            "authselect": {"profile": "sssd", "features": ["with-fingerprint"]},
        }
        with (
            patch.object(installer, "STATE", root / "state"),
            patch.object(installer, "DROPINS", root / "dropins"),
            patch.object(fedora, "backup_pam", return_value=prior),
        ):
            directory = installer.backup_config(fedora)
        state = json.loads((directory / "state.json").read_text())
        self.assertEqual(state["distribution"], "fedora")
        self.assertEqual(state["authselect"], prior["authselect"])
        self.assertTrue(state["pam_was_enabled"])
        self.assertEqual(state["dropins"], dict.fromkeys(installer.NAMES, False))
        self.assertEqual((root / "state/latest-backup").read_text().strip(), str(directory))


class ServiceSelectionTests(unittest.TestCase):
    MASK = ("systemctl", "mask", "--runtime", "--now", "fprintd.service")
    UNMASK = ("systemctl", "unmask", "--runtime", "fprintd.service")
    RELOAD = ("systemctl", "daemon-reload")
    RESTART = ("systemctl", "restart", "fprintd.service")
    distribution = installer.Ubuntu
    package = Path("package.deb")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefix = self.root / "prefix"
        shipped = self.prefix / "share/fp-elitebook-850-g5"
        shipped.mkdir(parents=True)
        (shipped / "fprintd.conf").write_text("[Service]\n# native library\n")
        (shipped / "preserve-existing.conf").write_text("[Service]\n# preservation guard\n")
        vendor = self.root / "vendor"
        vendor.mkdir()
        (vendor / "data.bin").write_bytes(b"vendor data")
        self.backup = self.root / "backup"
        self.state = "LoadState=masked\nActiveState=inactive\n"
        self.authselect = "local with-silent-lastlog"
        self.commands = []
        for name, value in (
            ("PREFIX", self.prefix),
            ("DROPINS", self.root / "dropins"),
            ("VENDOR", vendor),
            ("SELINUX", self.root / "enforce"),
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
                side_effect=lambda distribution, directory: self.commands.append(
                    ("restore", directory)
                ),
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

    def record(self, *command, capture=False, check=True):
        self.commands.append(command)
        stdout = ""
        if "--property=LoadState,ActiveState" in command:
            stdout = self.state
        elif command[:2] == ("authselect", "current"):
            stdout = self.authselect
        elif command[:2] == ("authselect", "enable-feature"):
            self.authselect += " " + command[2]
        return subprocess.CompletedProcess(command, 0, stdout)

    def install(self, no_pam=True):
        installer.install(self.distribution(), self.package, no_pam=no_pam)

    def assertNeverStopsOrStarts(self):
        self.assertFalse(
            [c for c in self.commands if c[:2] in (("systemctl", "stop"), ("systemctl", "start"))]
        )

    def test_masked_before_stopping_and_restarted_on_private_dropins(self):
        self.install()
        self.assertEqual(self.commands[0], self.MASK)
        self.assertNeverStopsOrStarts()
        self.assertIn(self.RESTART, self.commands)
        self.assertLess(self.commands.index(self.UNMASK), self.commands.index(self.RESTART))
        for source, name in zip(
            ("fprintd.conf", "preserve-existing.conf"), installer.NAMES, strict=True
        ):
            self.assertEqual(
                (self.root / "dropins" / name).read_text(),
                (self.prefix / "share/fp-elitebook-850-g5" / source).read_text(),
            )

    def test_daemon_still_active_after_mask_refused_before_probe(self):
        self.state = "LoadState=masked\nActiveState=active\n"
        with self.assertRaises(ValueError):
            self.install()
        self.metadata.assert_not_called()
        self.assertEqual(self.commands[-3:], [self.UNMASK, self.RELOAD, self.RESTART])

    def test_interrupt_after_selection_restores_backup_while_masked(self):
        self.loaded.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.assertIn(("restore", self.backup), self.commands)
        restore = self.commands.index(("restore", self.backup))
        self.assertEqual(self.commands[restore - 1], self.MASK)
        self.assertEqual(self.commands[restore + 1 :], [self.UNMASK, self.RELOAD, self.RESTART])
        self.assertNeverStopsOrStarts()

    def test_failure_leaves_previously_stopped_daemon_stopped(self):
        self.active.return_value = False
        self.loaded.side_effect = ValueError("library not loaded")
        with self.assertRaises(ValueError):
            self.install()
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
            installer.rollback(self.distribution())
        self.assertEqual(self.commands[0], self.MASK)
        restore = self.commands.index(("restore", backup.resolve()))
        self.assertEqual(self.commands[restore + 1 :], [self.UNMASK, self.RELOAD, self.RESTART])
        self.assertNeverStopsOrStarts()


class FedoraServiceSelectionTests(ServiceSelectionTests):
    """The shared sequence, plus rpm, SELinux relabeling and authselect on Fedora."""

    distribution = installer.Fedora
    package = Path("package.rpm")

    def setUp(self):
        super().setUp()
        self.labels = {}
        self.enterContext(patch.object(installer.os, "getxattr", side_effect=self.getxattr))

    def getxattr(self, path, name, follow_symlinks=True):
        path = Path(path)
        if path in self.labels:
            return context(self.labels[path])
        if path.is_relative_to(self.root / "dropins"):
            return context("systemd_unit_file_t")
        return context("lib_t" if path.is_relative_to(self.prefix / "lib") else "usr_t")

    def test_rpm_relabel_and_authselect_in_order(self):
        (self.root / "enforce").write_text("1")
        self.install(no_pam=False)
        dropins = [self.root / "dropins" / name for name in installer.NAMES]
        rpm = ("rpm", "--upgrade", "--replacepkgs", "--nosignature", self.package)
        relabel = ("restorecon", "-R", "-F", self.prefix, *dropins)
        enable = ("authselect", "enable-feature", "with-fingerprint")
        order = [self.commands.index(c) for c in (rpm, relabel, self.UNMASK, self.RESTART, enable)]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("pam-auth-update", [part for c in self.commands for part in c])

    def test_mislabeled_vendor_data_restores_selection_before_daemon_restart(self):
        (self.root / "enforce").write_text("1")
        self.labels = {self.prefix / "share/libfprint/validity/data.bin": "user_home_t"}
        with self.assertRaises(ValueError):
            self.install()
        restore = self.commands.index(("restore", self.backup))
        self.assertNotIn(self.UNMASK, self.commands[:restore])
        self.assertEqual(self.commands[restore - 1], self.MASK)
        self.assertEqual(self.commands[restore + 1 :], [self.UNMASK, self.RELOAD, self.RESTART])


if __name__ == "__main__":
    unittest.main()

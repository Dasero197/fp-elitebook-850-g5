# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
import importlib.util
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "audit_package", Path(__file__).resolve().parents[1] / "tools/audit_package.py"
)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def fixture(extra=None, missing=()):
    files = {
        "./opt/fp-elitebook-850-g5/lib/libfprint-2.so.2.0.0": b"ELF test fixture",
        "./opt/fp-elitebook-850-g5/lib/preserve-prints.so": b"ELF test fixture",
        "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/fprintd.conf": b"[Service]\n",
        "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/preserve-existing.conf": b"[Service]\n",
    }
    for name in missing:
        del files[name]
    if extra:
        files.update(extra)
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as data:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            data.addfile(member, io.BytesIO(content))
    return output.getvalue()


class PackagePublicationTests(unittest.TestCase):
    def test_driver_only_archive_accepted(self):
        self.assertEqual(len(audit.audit_data(fixture())), 4)

    def test_service_dropins_required_under_private_prefix(self):
        for name in (
            "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/fprintd.conf",
            "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/preserve-existing.conf",
        ):
            moved = "./usr/share/doc/fp-elitebook-850-g5-native/" + name.rpartition("/")[2]
            with self.subTest(name=name), self.assertRaises(ValueError):
                audit.audit_data(fixture({moved: b"[Service]\n"}, missing=(name,)))

    def test_vendor_data_and_authentication_storage_rejected(self):
        for path in (
            "./opt/fp-elitebook-850-g5/share/libfprint/validity/reset.bin",
            "./opt/fp-elitebook-850-g5/share/libfprint/validity/data.json",
            "./usr/share/doc/fp-elitebook-850-g5-native/vendor.dll",
            "./var/lib/fprint/user/template",
            "./home/user/key.pem",
            "../escape",
            "/absolute",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                audit.audit_data(fixture({path: b"forbidden fixture"}))

    def test_private_material_and_lab_paths_rejected(self):
        for content in (
            b"-----BEGIN PRIVATE KEY-----",
            b"/home/example/private",
        ):
            with self.subTest(content=content), self.assertRaises(ValueError):
                audit.audit_data(fixture({"./usr/share/doc/fp-elitebook-850-g5-native/test": content}))

    def test_control_archive_cannot_hide_activation_scripts(self):
        def control_archive(name, kind=tarfile.REGTYPE, duplicate=False):
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w") as data:
                for _ in range(2 if duplicate else 1):
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    if kind == tarfile.SYMTYPE:
                        member.linkname = "postinst"
                    data.addfile(member, io.BytesIO())
            return output.getvalue()

        for name, kind, duplicate in (
            ("./postinst", tarfile.REGTYPE, False),
            ("./control", tarfile.SYMTYPE, False),
            ("./control", tarfile.REGTYPE, True),
            ("../control", tarfile.REGTYPE, False),
            ("/control", tarfile.REGTYPE, False),
        ):
            with (
                self.subTest(name=name, kind=kind, duplicate=duplicate),
                patch.object(
                    audit.subprocess,
                    "check_output",
                    side_effect=[control_archive(name, kind, duplicate), fixture()],
                ),
                self.assertRaises(ValueError),
            ):
                audit.audit_package(Path("fixture.deb"))
        with patch.object(
            audit.subprocess,
            "check_output",
            side_effect=[control_archive("./control"), fixture()],
        ):
            self.assertEqual(len(audit.audit_package(Path("fixture.deb"))), 4)


class RpmPublicationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package = directory / "fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm"
        self.package.write_bytes(b"rpm fixture")
        self.scripts = ""
        self.provides = "fp-elitebook-850-g5-native = 0.1.0-1.fc45\nfp-elitebook-850-g5-native(x86-64) = 0.1.0-1.fc45\n"
        self.payload = fixture()

    def check_output(self, command, **kwargs):
        if command[0] == "rpm2archive":
            self.assertEqual(kwargs["stdin"].name, str(self.package))
            return self.payload
        self.assertEqual(command[:3], ["rpm", "--query", "--package"])
        return self.provides if "--provides" in command else self.scripts

    def audit(self):
        with patch.object(audit.subprocess, "check_output", side_effect=self.check_output):
            return audit.audit_package(self.package)

    def test_driver_only_rpm_accepted(self):
        self.assertEqual(len(self.audit()), 4)

    def test_rpm_scriptlets_and_triggers_rejected(self):
        for scripts in (
            "postinstall scriptlet (using /bin/sh):\nsystemctl restart fprintd\n",
            "triggerin scriptlet (using /bin/sh) -- fprintd\n/bin/true\n",
            "filetriggerin scriptlet (using /bin/sh) -- /usr/lib64\n/bin/true\n",
        ):
            self.scripts = scripts
            with self.subTest(scripts=scripts), self.assertRaises(ValueError):
                self.audit()

    def test_rpm_must_not_provide_private_library_sonames(self):
        self.provides += "libfprint-2.so.2()(64bit)\n"
        with self.assertRaises(ValueError):
            self.audit()

    def test_rpm_payload_follows_the_same_rules(self):
        for extra in (
            {"./opt/fp-elitebook-850-g5/share/libfprint/validity/reset.bin": b"vendor"},
            {"./usr/lib/.build-id/ab/cdef": b"link"},
            {"./usr/share/licenses/fp-elitebook-850-g5-native/LICENSE": b"license"},
        ):
            self.payload = fixture(extra)
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.audit()

    def test_unknown_package_format_rejected(self):
        with (
            patch.object(audit.subprocess, "check_output") as check_output,
            self.assertRaises(ValueError),
        ):
            audit.audit_package(self.package.with_suffix(".zip"))
        check_output.assert_not_called()


if __name__ == "__main__":
    unittest.main()

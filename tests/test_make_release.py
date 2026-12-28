# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Release only the package and source that exactly match the pinned base and patch."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
SPEC = importlib.util.spec_from_file_location("make_release", ROOT / "tools/make_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
SPEC = importlib.util.spec_from_file_location("native_build", ROOT / "tools/native_build.py")
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


def tar(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as data:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            data.addfile(member, io.BytesIO(content))
    return output.getvalue()


class GitSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Fixtures use git's defaults; individual tests opt into hostile configuration.
        self.config = self.root / "gitconfig"
        self.config.write_text("")
        self.enterContext(
            patch.dict(
                os.environ, {"GIT_CONFIG_GLOBAL": str(self.config), "GIT_CONFIG_NOSYSTEM": "1"}
            )
        )
        self.source = self.root / "source"
        self.source.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.source / "driver.c").write_text("int base;\n")
        (self.source / "removed.c").write_text("int removed;\n")
        (self.source / "capture.pcapng").write_bytes(b"\xaf\x04")
        self.git("add", ".")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base"
        )
        self.commit = self.git("rev-parse", "HEAD").strip()
        (self.source / "driver.c").write_text("int patched;\n")
        self.patch = self.root / "local.patch"
        self.patch.write_bytes(
            subprocess.check_output(["git", "-C", str(self.source), "diff", "--binary"])
        )

    def git(self, *arguments):
        return subprocess.check_output(["git", "-C", str(self.source), *arguments], text=True)

    def delta(self):
        return release.source_delta(self.source, self.commit, self.patch)

    def test_exact_pin_and_patch_accepted(self):
        self.assertEqual(self.delta(), self.patch.read_bytes())

    def test_user_diff_configuration_does_not_change_comparison(self):
        self.config.write_text(
            "[diff]\n\tnoprefix = true\n\tmnemonicPrefix = true\n"
            "[core]\n\tabbrev = 12\n[color]\n\tdiff = always\n"
        )
        self.assertEqual(self.delta(), self.patch.read_bytes())

    def test_staged_change_outside_patch_rejected(self):
        (self.source / "staged.c").write_text("int hidden_from_plain_diff;\n")
        self.git("add", "staged.c")
        with self.assertRaises(ValueError):
            self.delta()

    def test_untracked_file_rejected(self):
        (self.source / "untracked.c").write_text("int never_diffed;\n")
        with self.assertRaises(ValueError):
            self.delta()

    def test_other_base_revision_rejected(self):
        with self.assertRaises(ValueError):
            release.source_delta(self.source, "0" * 40, self.patch)

    def test_overlay_matches_working_tree_including_staged_changes(self):
        (self.source / "new").mkdir()
        (self.source / "new/added.c").write_text("int added;\n")
        (self.source / "new/capture.png").write_bytes(b"opaque image")
        self.git("add", "new")
        self.git("rm", "-q", "removed.c")
        (self.source / "capture.pcapng").write_bytes(b"\xb0\x04")
        tree = self.root / "tree"
        tree.mkdir()
        self.assertEqual(release.extract_git(self.source, tree), ["capture.pcapng"])
        self.assertEqual(
            release.overlay_changes(self.source, tree), ["capture.pcapng", "new/capture.png"]
        )
        self.assertEqual(
            {str(p.relative_to(tree)): p.read_text() for p in tree.rglob("*") if p.is_file()},
            {"driver.c": "int patched;\n", "new/added.c": "int added;\n"},
        )

    def test_native_build_apply_tracks_created_files(self):
        (self.source / "added.c").write_text("int added;\n")
        (self.source / "capture.pcapng").write_bytes(b"\xb0\x04")
        self.git("add", "-N", "added.c")
        exported = subprocess.check_output(["git", "-C", str(self.source), *release.PINNED_DIFF])
        self.patch.write_bytes(exported)
        self.git("reset", "-q", "--hard")
        self.git("clean", "-fdq")
        self.assertFalse((self.source / "added.c").exists())
        with contextlib.redirect_stdout(io.StringIO()):
            build.apply_patch(self.source, self.patch)
            build.apply_patch(self.source, self.patch)
        self.assertEqual(self.delta(), exported)


class ReleasePackageTests(unittest.TestCase):
    name = "fp-elitebook-850-g5-native_0.1.0_amd64.deb"

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package = directory / self.name
        self.package.write_bytes(b"package fixture")
        self.sidecar = self.package.with_name(self.package.name + ".sha256")
        self.sidecar.write_text(
            hashlib.sha256(b"package fixture").hexdigest() + "  " + self.package.name + "\n"
        )
        self.manifest = {
            "source_commit": "a" * 40,
            "patch_sha256": "b" * 64,
            "project_release": "0.1.0",
        }

    def tools(self, manifest):
        files = {
            "./opt/fp-elitebook-850-g5/lib/libfprint-2.so.2.0.0": b"ELF test fixture",
            "./opt/fp-elitebook-850-g5/lib/preserve-prints.so": b"ELF test fixture",
            "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/fprintd.conf": b"[Service]\n",
            "./opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/preserve-existing.conf": b"[Service]\n",
        }
        if manifest is not None:
            files["./usr/share/doc/fp-elitebook-850-g5-native/manifest.json"] = json.dumps(manifest).encode()
        payload = tar(files)

        def check_output(command, **kwargs):
            if command[0] == "dpkg-deb":
                control = tar({"./control": b"Package: fp-elitebook-850-g5-native\n"})
                return {"--ctrl-tarfile": control, "--fsys-tarfile": payload}[command[1]]
            if command[0] == "rpm2archive":
                return payload
            # rpm --query: no scriptlets, and only the package's own provides.
            return "fp-elitebook-850-g5-native = 0.1.0-1.fc45\n" if "--provides" in command else ""

        return patch.object(subprocess, "check_output", side_effect=check_output)

    def check(self):
        release.release_check(self.package, "a" * 40, "b" * 64, "0.1.0")

    def test_package_built_from_release_inputs_accepted(self):
        with self.tools(self.manifest):
            self.check()

    def test_package_from_other_source_patch_or_version_rejected(self):
        for key in self.manifest:
            manifest = dict(self.manifest, **{key: "other"})
            with self.subTest(key=key), self.tools(manifest), self.assertRaises(ValueError):
                self.check()
        with self.tools(None), self.assertRaises(ValueError):
            self.check()

    def test_checksum_sidecar_must_name_and_hash_this_package(self):
        digest = hashlib.sha256(b"package fixture").hexdigest()
        for sidecar in (
            "0" * 64 + "  " + self.package.name,
            digest + "  other.deb",
            digest + "  " + self.package.name + "  extra",
        ):
            self.sidecar.write_text(sidecar + "\n")
            with self.subTest(sidecar=sidecar), self.tools(self.manifest) as tools:
                with self.assertRaises(ValueError):
                    self.check()
                tools.assert_not_called()


class RpmReleasePackageTests(ReleasePackageTests):
    name = "fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm"


class ReleaseArgumentTests(unittest.TestCase):
    def main(self, *packages):
        argv = ["make_release.py"]
        for package in packages:
            argv += ["--package", package]
        with (
            patch.object(sys, "argv", argv),
            patch.object(subprocess, "check_output") as git,
            self.assertRaises(SystemExit),
        ):
            release.main()
        git.assert_not_called()

    def test_duplicate_or_unportable_package_names_refused_before_any_work(self):
        deb, rpm = "fp-elitebook-850-g5-native_0.1.0_amd64.deb", "fp-elitebook-850-g5-native-0.1.0.fc45.x86_64.rpm"
        self.main(deb, f"other/{deb}")
        self.main(deb, "fp-elitebook-850-g5-native-0.1.0~alpha1.fc45.x86_64.rpm")
        self.main(rpm, rpm)


if __name__ == "__main__":
    unittest.main()

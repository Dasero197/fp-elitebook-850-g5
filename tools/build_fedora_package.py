#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Build a local Fedora RPM under /opt; building never activates a service."""

import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from audit_package import audit_package
from package_build import (
    DESCRIPTION,
    MAINTAINER,
    PACKAGE,
    PREFIX,
    RELEASE,
    ROOT,
    SUMMARY,
    VERSION,
    arguments,
    compile_library,
    os_check,
    run,
    stage,
    write_checksum,
)

FEDORA = "45"


def spec(destination):
    return f"""\
# Ship the staged tree byte for byte as hashed in manifest.json: no stripping,
# debuginfo split, build-id links or other buildroot rewriting.
%global debug_package %{{nil}}
%global _build_id_links none
%global __os_install_post %{{nil}}
%global source_date_epoch_from_changelog 0
# The private library must never satisfy system libfprint dependencies.
%global __provides_exclude_from ^{PREFIX}/
%global __requires_exclude ^libfprint-2[.]so[.]2

Name: {PACKAGE}
Version: {VERSION}
Release: 1%{{?dist}}
Summary: {SUMMARY}
License: LGPL-2.1-or-later
URL: https://github.com/Dasero197/fp-elitebook-850-g5
Packager: {MAINTAINER}
Requires: fprintd >= 1.94.5

%description
{DESCRIPTION}

%install
cp -a {shlex.quote(str(destination))}/. %{{buildroot}}/

%files
{PREFIX}
/usr/share/doc/{PACKAGE}
"""


def main():
    args = arguments(__doc__)
    os_check("fedora", FEDORA, "Fedora")
    architecture = subprocess.check_output(["rpm", "--eval", "%{_arch}"], text=True).strip()
    if architecture != "x86_64":
        raise SystemExit("This validated target is x86_64")
    commit, patch_sha256 = compile_library(args.jobs)
    output = ROOT / "build" / f"{PACKAGE}-{RELEASE}.fc{FEDORA}.{architecture}.rpm"
    with tempfile.TemporaryDirectory(prefix="fedora-package-", dir=ROOT / "build") as temporary:
        working = Path(temporary)
        destination = stage(working, commit, patch_sha256)
        (working / f"{PACKAGE}.spec").write_text(spec(destination))
        run(
            [
                "rpmbuild",
                "-bb",
                "--define",
                f"_topdir {working / 'rpmbuild'}",
                working / f"{PACKAGE}.spec",
            ]
        )
        built = (
            working
            / f"rpmbuild/RPMS/{architecture}/{PACKAGE}-{VERSION}-1.fc{FEDORA}.{architecture}.rpm"
        )
        shutil.copyfile(built, output)
        run(["rpm", "--query", "--package", "--info", "--requires", output])
        audit_package(output)
    write_checksum(output)


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from None

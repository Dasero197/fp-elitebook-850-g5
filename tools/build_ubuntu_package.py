#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Build a local Ubuntu package under /opt; building never activates a service."""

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


def main():
    args = arguments(__doc__)
    os_check("ubuntu", "26.04", "Ubuntu")
    architecture = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    if architecture != "amd64":
        raise SystemExit("This validated target is amd64")
    commit, patch_sha256 = compile_library(args.jobs)
    output = ROOT / "build" / f"{PACKAGE}_{RELEASE}_{architecture}.deb"
    with tempfile.TemporaryDirectory(prefix="ubuntu-package-", dir=ROOT / "build") as temporary:
        working = Path(temporary)
        destination = stage(working, commit, patch_sha256)
        debian = working / "debian"
        debian.mkdir()
        (debian / "control").write_text(
            f"Source: {PACKAGE}\nSection: admin\nPriority: optional\n"
            f"Maintainer: {MAINTAINER}\n\n"
            f"Package: {PACKAGE}\nArchitecture: amd64\n"
            "Description: Local native Validity driver\n"
        )
        dependency_output = subprocess.check_output(
            [
                "dpkg-shlibdeps",
                "-O",
                str(destination / PREFIX.relative_to("/") / "lib/libfprint-2.so.2.0.0"),
            ],
            cwd=working,
            text=True,
        )
        dependencies = next(
            line.partition("=")[2]
            for line in dependency_output.splitlines()
            if line.startswith("shlibs:Depends=")
        )
        control = destination / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(
            f"Package: {PACKAGE}\nVersion: {VERSION}\nArchitecture: {architecture}\n"
            "Section: admin\nPriority: optional\n"
            f"Maintainer: {MAINTAINER}\n"
            f"Depends: fprintd (>= 1.94.5), {dependencies}\n"
            f"Description: {SUMMARY}\n"
            f" {DESCRIPTION}\n"
        )
        run(["dpkg-deb", "--root-owner-group", "--build", destination, output])
        run(["dpkg-deb", "--info", output])
        audit_package(output)
    write_checksum(output)


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from None

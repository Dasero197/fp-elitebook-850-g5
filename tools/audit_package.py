#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Check a release .deb or .rpm for vendor payloads, private paths and activation scripts."""

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

FORBIDDEN_SUFFIXES = {".bin", ".xpfwext", ".exe", ".dll", ".pem", ".key", ".pcap", ".pcapng"}
ALLOWED_ROOTS = ("opt/fp-elitebook-850-g5/", "usr/share/doc/fp-elitebook-850-g5-native/")
# The installer copies these into fprintd's drop-in directory; they live under the
# private prefix because dpkg path-exclude rules and rpm --nodocs drop /usr/share/doc.
SERVICE_DROPINS = (
    "opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/fprintd.conf",
    "opt/fp-elitebook-850-g5/share/fp-elitebook-850-g5/preserve-existing.conf",
)
MANIFEST = "usr/share/doc/fp-elitebook-850-g5-native/manifest.json"


def audit_data(archive):
    names = []
    with tarfile.open(fileobj=io.BytesIO(archive)) as data:
        for member in data.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unsafe package member path")
            name = str(path).removeprefix("./")
            if member.isdir():
                ancestors = {
                    "opt",
                    "opt/fp-elitebook-850-g5",
                    "usr",
                    "usr/share",
                    "usr/share/doc",
                    "usr/share/doc/fp-elitebook-850-g5-native",
                    ".",
                }
                if name not in ancestors and not name.startswith(ALLOWED_ROOTS):
                    raise ValueError(f"Unexpected package directory: {name}")
                if "/share/libfprint/validity" in name:
                    raise ValueError("Vendor data directory forbidden in public package")
                continue
            if not name.startswith(ALLOWED_ROOTS) or "/share/libfprint/validity/" in name:
                raise ValueError(f"Unexpected install path: {name}")
            if path.suffix.lower() in FORBIDDEN_SUFFIXES:
                raise ValueError(f"Vendor/private artifact forbidden in public package: {name}")
            if member.issym():
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or ".." in link.parts:
                    raise ValueError("Package symlink must stay within the private prefix")
            elif member.isfile():
                content = data.extractfile(member).read()
                if b"/home/" in content:
                    raise ValueError(f"Private build-home path in package: {name}")
                if b"-----BEGIN PRIVATE KEY-----" in content:
                    raise ValueError("Private-key material in public package")
            else:
                raise ValueError("Unsupported package member type")
            names.append(name)
    if not any(name.endswith("/libfprint-2.so.2.0.0") for name in names):
        raise ValueError("Release package is missing the native library")
    if not any(name.endswith("/preserve-prints.so") for name in names):
        raise ValueError("Release package is missing the preservation guard")
    for dropin in SERVICE_DROPINS:
        if dropin not in names:
            raise ValueError(f"Release package is missing the fprintd drop-in {dropin}")
    return names


def checksum_check(package):
    fields = package.with_name(package.name + ".sha256").read_text().split()
    if len(fields) != 2 or fields[1] != package.name or not re.fullmatch("[0-9a-f]{64}", fields[0]):
        raise ValueError("Expected a checksum file naming exactly this package")
    if hashlib.sha256(package.read_bytes()).hexdigest() != fields[0]:
        raise ValueError("Package checksum mismatch")


def payload(package):
    """Return the package's file payload as an uncompressed tar archive."""
    if package.suffix == ".deb":
        return subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(package)])
    if package.suffix == ".rpm":
        with package.open("rb") as stream:
            return subprocess.check_output(["rpm2archive", "--nocompression", "-"], stdin=stream)
    raise ValueError("Release packages must be .deb or .rpm files")


def package_manifest(package):
    with tarfile.open(fileobj=io.BytesIO(payload(package))) as data:
        for member in data.getmembers():
            if member.isfile() and str(PurePosixPath(member.name)) == MANIFEST:
                return json.loads(data.extractfile(member).read())
    raise ValueError("Release package is missing its build manifest")


def audit_deb_control(package):
    control = subprocess.check_output(["dpkg-deb", "--ctrl-tarfile", str(package)])
    with tarfile.open(fileobj=io.BytesIO(control)) as data:
        seen = set()
        for member in data.getmembers():
            path = PurePosixPath(member.name)
            name = str(path).removeprefix("./")
            if path.is_absolute() or ".." in path.parts or name in seen:
                raise ValueError("Unsafe or duplicate package control member")
            seen.add(name)
            if member.isdir() and name == ".":
                continue
            if not member.isfile() or name not in ("control", "md5sums"):
                raise ValueError("Release package must not run maintainer/activation scripts")


def audit_rpm_header(package):
    query = ["rpm", "--query", "--package"]
    scripts = subprocess.check_output(
        [*query, "--scripts", "--triggers", "--filetriggers", str(package)], text=True
    )
    if scripts.strip():
        raise ValueError("Release package must not run maintainer/activation scripts")
    # rpm derives soname provides automatically; the private library must not
    # satisfy dependencies on the distribution's libfprint.
    provides = subprocess.check_output([*query, "--provides", str(package)], text=True)
    if any(".so" in line for line in provides.splitlines()):
        raise ValueError("Release package must not provide its private libraries to the system")


def audit_package(package):
    if package.suffix == ".deb":
        audit_deb_control(package)
    elif package.suffix == ".rpm":
        audit_rpm_header(package)
    else:
        raise ValueError("Release packages must be .deb or .rpm files")
    return audit_data(payload(package))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    files = audit_package(args.package)
    print(
        json.dumps(
            {
                "package": args.package.name,
                "vendor_data_included": False,
                "activation_scripts_included": False,
                "files": files,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

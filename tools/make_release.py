#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Make an audited driver-only release and complete corresponding source archive."""

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from audit_package import audit_package, checksum_check, package_manifest

ROOT = Path(__file__).resolve().parents[1]
# Opaque capture/image test fixtures are not needed to build the library.
OMITTED_SUFFIXES = (".pcap", ".pcapng", ".png", ".jpg", ".jpeg")
# Pin the configuration-dependent diff format the exported patch is written in.
PINNED_DIFF = (
    "-c",
    "core.abbrev=7",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "color.diff=false",
    "diff",
    "HEAD",
    "--binary",
    "--no-ext-diff",
    "--no-color",
)


def source_delta(source, commit, patch):
    """Return the native source's complete delta after proving it is exactly pin + patch."""
    git = ["git", "-C", str(source)]
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if head != commit:
        raise ValueError(f"Native source is at {head}, not the pinned {commit}")
    status = subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=all"])
    if any(line.startswith(b"??") for line in status.splitlines()):
        raise ValueError(
            "Native source has untracked files; stage them in the patch or remove them"
        )
    delta = subprocess.check_output([*git, *PINNED_DIFF])
    if delta != patch.read_bytes():
        raise ValueError("Native source changes against HEAD must match the exported patch exactly")
    return delta


def overlay_changes(source, destination):
    """Overlay every change against HEAD, staged or not, onto an extracted HEAD tree.

    Returns changed fixtures left out under the same policy as extract_git.
    """
    excluded = []
    names = subprocess.check_output(
        ["git", "-C", str(source), "diff", "HEAD", "--name-only", "--no-renames", "-z"], text=True
    ).split("\0")
    for name in filter(None, names):
        if Path(name).suffix.lower() in OMITTED_SUFFIXES:
            excluded.append(name)
        elif (source / name).exists():
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, destination / name)
        else:
            (destination / name).unlink(missing_ok=True)
    return excluded


def release_check(package, commit, patch_sha256, version):
    """Accept only the audited package built from this pin, patch and VERSION."""
    checksum_check(package)
    audit_package(package)
    manifest = package_manifest(package)
    expected = {"source_commit": commit, "patch_sha256": patch_sha256, "project_release": version}
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(
                f"Package {key} {manifest.get(key)!r} does not match release {value!r}"
            )


def extract_git(directory, destination):
    archive = subprocess.check_output(
        ["git", "-C", str(directory), "archive", "--format=tar", "HEAD"]
    )
    excluded = []
    with tarfile.open(fileobj=io.BytesIO(archive)) as data:
        members = []
        for member in data.getmembers():
            if Path(member.name).suffix.lower() in OMITTED_SUFFIXES:
                excluded.append(member.name)
            else:
                members.append(member)
        data.extractall(destination, members=members, filter="data")
    return excluded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--package",
        type=Path,
        action="append",
        required=True,
        help="Audited .deb or .rpm; repeat to release several packages together",
    )
    args = parser.parse_args()
    for package in args.package:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", package.name):
            raise SystemExit("Release filenames must use portable characters that GitHub preserves")
    if len({package.name for package in args.package}) != len(args.package):
        raise SystemExit("Each release package must have a distinct filename")
    public_status = subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"])
    if public_status:
        raise SystemExit("Commit the reviewed public source before making a release")
    version = (ROOT / "VERSION").read_text().strip()
    source = ROOT / "sources/libfprint-vcsfw"
    commit = json.loads((ROOT / "sources.lock.json").read_text())["libfprint"]["commit"]
    patch = ROOT / "patches/libfprint-hp840g5.patch"
    patch_sha256 = hashlib.sha256(source_delta(source, commit, patch)).hexdigest()
    for package in args.package:
        release_check(package, commit, patch_sha256, version)
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    binaries = []
    for package in args.package:
        binary = output / package.name
        shutil.copy2(package, binary)
        shutil.copy2(
            package.with_name(package.name + ".sha256"), output / (binary.name + ".sha256")
        )
        binaries.append(binary)
    archive_path = output / f"fp-elitebook-850-g5-native-{version}-source.tar.gz"
    with tempfile.TemporaryDirectory(
        prefix="corresponding-source-", dir=ROOT / "build"
    ) as temporary:
        tree = Path(temporary) / f"fp-elitebook-850-g5-native-{version}"
        tree.mkdir()
        extract_git(ROOT, tree)
        native = tree / "libfprint"
        native.mkdir()
        excluded = extract_git(source, native)
        excluded = sorted({*excluded, *overlay_changes(source, native)})
        (tree / "SOURCE-MANIFEST.json").write_text(
            json.dumps(
                {
                    "project_commit": subprocess.check_output(
                        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
                    ).strip(),
                    "libfprint_base_commit": commit,
                    "patch_sha256": patch_sha256,
                    "omitted_upstream_test_fixtures": excluded,
                    "source_files": {
                        str(p.relative_to(native)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in native.rglob("*")
                        if p.is_file() and not p.is_symlink()
                    },
                },
                indent=2,
            )
            + "\n"
        )
        (tree / "BUILD-CORRESPONDING-SOURCE.md").write_text(
            "# Build the included complete library source\n\n"
            "The libfprint/ directory is the exact patched library source. All library\n"
            "modules, interface headers, Meson files, COPYING and attribution are retained.\n"
            "Opaque image/packet test fixtures were omitted; see SOURCE-MANIFEST.json.\n"
            "The assembly unit test can use deterministic synthetic image data\n"
            "generated locally; no captured fingerprint image is redistributed.\n\n"
            "Install README development prerequisites, then build from this directory:\n\n"
            "```bash\npython3 tools/generate_test_fixture.py\n"
            "meson setup build/included libfprint --prefix=/opt/fp-elitebook-850-g5 --libdir=lib "
            "--buildtype=release -Ddrivers=validity,virtual_image,virtual_device,virtual_device_storage "
            "-Ddoc=false -Dintrospection=false "
            "-Dgtk-examples=false -Dinstalled-tests=false -Dudev_rules=disabled -Dudev_hwdb=disabled\n"
            "meson compile -C build/included\nmeson test -C build/included --suite unit-tests\n```\n\n"
            "The preservation guard source is tools/preserve_prints.c; its build/link\n"
            "recipe is in tools/package_build.py. The library uses replaceable\n"
            "shared linking, and source/build/installation scripts are supplied here.\n"
            "Vendor runtime files remain separate and are not in this source archive.\n"
        )
        with tarfile.open(archive_path, "w:gz") as archive:

            def normalized(member):
                member.uid = member.gid = 0
                member.uname = member.gname = "root"
                return member

            archive.add(tree, arcname=tree.name, filter=normalized)
    assets = [*binaries, archive_path]
    (output / "SHA256SUMS").write_text(
        "".join(
            hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name + "\n"
            for path in assets
        )
    )
    print(
        "[verified] Driver-only binaries, checksum sidecars, full corresponding source and SHA256SUMS prepared"
    )
    for path in [
        *assets,
        *(output / (b.name + ".sha256") for b in binaries),
        output / "SHA256SUMS",
    ]:
        print(path)


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from None

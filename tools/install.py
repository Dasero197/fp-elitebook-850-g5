#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Saatvik Sharma
"""Install or roll back the private driver on the validated HP hardware (Ubuntu or Fedora)."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = Path("/opt/fp-elitebook-850-g5")
STATE = Path("/var/lib/fp-elitebook-850-g5")
DROPINS = Path("/etc/systemd/system/fprintd.service.d")
SERVICE_DEFAULTS = Path("/usr/lib/systemd/system/service.d")
NAMES = ("90-fp-elitebook-850-g5-native.conf", "91-fp-elitebook-850-g5-preserve.conf")
VENDOR = ROOT / "build/stage/share/libfprint/validity"
SELINUX = Path("/sys/fs/selinux/enforce")
OTHER_READERS = {
    "138a:0090",
    "138a:0097",
    "138a:009d",
    "06cb:009a",
    "06cb:00cb",
    "06cb:00b7",
    "06cb:00d2",
}


def run(*command, capture=False, check=True):
    command = [str(part) for part in command]
    print("[command] " + shlex.join(command), flush=True)
    return subprocess.run(
        command, check=check, text=True, stdout=subprocess.PIPE if capture else None
    )


class Ubuntu:
    """Ubuntu 26.04 amd64: dpkg and pam-auth-update's fprintd profile."""

    release = ("ubuntu", "26.04")
    architecture = "amd64"
    suffix = ".deb"
    pam_step = "Configure the standard Ubuntu fingerprint PAM profile"
    pam = Path("/etc/pam.d/common-auth")

    def package(self, version):
        return ROOT / f"build/fp-elitebook-850-g5-native_{version}_amd64.deb"

    def host_architecture(self):
        return run("dpkg", "--print-architecture", capture=True).stdout.strip()

    def package_identity(self, package):
        identity = run(
            "dpkg-deb", "--field", package, "Package", "Architecture", capture=True
        ).stdout
        properties = dict(line.split(":", 1) for line in identity.splitlines() if ":" in line)
        return properties.get("Package", "").strip(), properties.get("Architecture", "").strip()

    def preflight(self, no_pam):
        """pam-auth-update checks its own profile when it runs; nothing to refuse early."""

    def install_package(self, package):
        run("dpkg", "-i", package)

    def pam_enabled(self):
        return (
            re.search(r"^auth\s+.*\bpam_fprintd[.]so\b", self.pam.read_text(), re.MULTILINE)
            is not None
        )

    def backup_pam(self, directory):
        state = {"pam_was_enabled": self.pam_enabled()}
        shutil.copy2(self.pam, directory / "common-auth.before")
        return state

    def enable_pam(self):
        run("env", "DEBIAN_FRONTEND=noninteractive", "pam-auth-update", "--enable", "fprintd")
        if not self.pam_enabled():
            raise ValueError(
                "Ubuntu preserved locally modified PAM files; review with pam-auth-update"
            )

    def restore_pam(self, state):
        if not state["pam_was_enabled"]:
            run("env", "DEBIAN_FRONTEND=noninteractive", "pam-auth-update", "--disable", "fprintd")
            if self.pam_enabled():
                raise ValueError(
                    "Service selection restored; locally modified PAM needs manual review. No --force used"
                )


class Fedora:
    """Fedora 45 x86_64: rpm and authselect's with-fingerprint feature."""

    release = ("fedora", "45")
    architecture = "x86_64"
    suffix = ".rpm"
    pam_step = "Enable fingerprint authentication with authselect"
    feature = "with-fingerprint"
    # Accepted stock profiles; both offer with-fingerprint.
    profiles = ("local", "sssd")
    module = Path("/usr/lib64/security/pam_fprintd.so")
    authselect_conf = Path("/etc/authselect/authselect.conf")

    def package(self, version):
        return ROOT / f"build/fp-elitebook-850-g5-native-{version}.fc{self.release[1]}.x86_64.rpm"

    def host_architecture(self):
        return run("rpm", "--eval", "%{_arch}", capture=True).stdout.strip()

    def package_identity(self, package):
        query = ("rpm", "--query", "--package", "--queryformat", r"%{NAME} %{ARCH}\n")
        return tuple(run(*query, package, capture=True).stdout.split())

    def authselect(self):
        """Return the active profile and features; refuse PAM not managed by authselect."""
        current = run("authselect", "current", "--raw", capture=True, check=False)
        if current.returncode != 0 or not current.stdout.split():
            raise ValueError(
                "authselect does not manage PAM on this system; this installer changes PAM only through authselect"
            )
        profile, *features = current.stdout.split()
        if profile not in self.profiles:
            raise ValueError(
                f"Unvalidated authselect profile {profile}; expected {' or '.join(self.profiles)}"
            )
        if run("authselect", "check", check=False).returncode != 0:
            raise ValueError(
                "PAM files were modified outside authselect; review with authselect check"
            )
        return profile, features

    def preflight(self, no_pam):
        self.authselect()
        if not no_pam and not self.module.is_file():
            raise ValueError("pam_fprintd.so is missing; install fprintd-pam or use --no-pam")

    def install_package(self, package):
        # Local builds are unsigned and rpm requires signatures by default. The
        # checksum sidecar was verified first, and rpm still verifies package digests.
        run("rpm", "--upgrade", "--replacepkgs", "--nosignature", package)

    def pam_enabled(self):
        return self.feature in self.authselect()[1]

    def backup_pam(self, directory):
        profile, features = self.authselect()
        shutil.copy2(self.authselect_conf, directory / "authselect.conf.before")
        return {
            "pam_was_enabled": self.feature in features,
            "authselect": {"profile": profile, "features": features},
        }

    def enable_pam(self):
        run("authselect", "enable-feature", self.feature)
        if not self.pam_enabled():
            raise ValueError(f"authselect did not enable {self.feature}; review authselect current")

    def restore_pam(self, state):
        # Only the feature this installer enables is reverted; other features stay as they are.
        if not state["pam_was_enabled"]:
            run("authselect", "disable-feature", self.feature)
            if self.pam_enabled():
                raise ValueError(
                    f"Service selection restored; {self.feature} is still enabled and needs manual review. No --force used"
                )


def detect(os_release=Path("/etc/os-release")):
    release = dict(
        line.split("=", 1) for line in os_release.read_text().splitlines() if "=" in line
    )
    identity = (release.get("ID", "").strip('"'), release.get("VERSION_ID", "").strip('"'))
    for distribution in (Ubuntu, Fedora):
        if distribution.release == identity:
            return distribution()
    raise ValueError(
        "This installer supports Ubuntu 26.04 and Fedora 45 only; other releases are unvalidated"
    )


def platform_check(
    product=Path("/sys/class/dmi/id/product_name"),
    usb_root=Path("/sys/bus/usb/devices"),
):
    detected_product = product.read_text().strip()
    supported_products = {"HP EliteBook 850 G5"}
    if detected_product not in supported_products:
        raise ValueError(
            "This installer is restricted to HP EliteBook 850 G5"
        )
    found = []
    for node in usb_root.iterdir():
        if not (node / "idVendor").is_file() or not (node / "idProduct").is_file():
            continue
        identity = (
            (node / "idVendor").read_text().strip().lower()
            + ":"
            + (node / "idProduct").read_text().strip().lower()
        )
        if identity in OTHER_READERS:
            raise ValueError(
                "Disconnect other Validity readers before installing this device-specific driver"
            )
        if identity == "138a:00ab":
            if (node / "bcdDevice").read_text().strip().lower() != "0164":
                raise ValueError("Unvalidated USB device revision; installation refused")
            found.append(node)
    if len(found) != 1:
        raise ValueError(f"Expected exactly one 138a:00ab reader; found {len(found)}")
    return found[0]


def metadata_check(result):
    if result.get("error") or result.get("usb_id") != "138a:00ab":
        raise ValueError("USB metadata probe failed")
    queries = result.get("queries", {})
    if any(
        queries.get(name, {}).get("status") != "0x0000"
        for name in ("rom", "flash", "silicon", "firmware")
    ):
        raise ValueError("Reader metadata is incomplete or reports an error")
    rom, flash, silicon, firmware = (
        queries[name] for name in ("rom", "flash", "silicon", "firmware")
    )
    if tuple(
        queries[name].get("payload_bytes") for name in ("rom", "flash", "silicon", "firmware")
    ) != (36, 74, 8, 106):
        raise ValueError("Incomplete or unvalidated metadata record sizes")
    if rom.get("timestamp") != 1415491824:
        raise ValueError("Unvalidated ROM timestamp")
    if (rom.get("major"), rom.get("minor"), rom.get("build"), rom.get("product")) != (
        6,
        7,
        164,
        48,
    ):
        raise ValueError("Unvalidated ROM identity; installation refused")
    if (silicon.get("reserved"), silicon.get("hw_major"), silicon.get("hw_version")) != (
        0,
        "0x0190",
        "0x0070",
    ):
        raise ValueError("Unvalidated silicon identity; installation refused")
    if flash.get("partitions") != 5 or flash.get("bytes") != 1048576:
        raise ValueError("Reader must already have the validated five-partition 1 MiB layout")
    if (firmware.get("major"), firmware.get("minor"), firmware.get("modules")) != (1, 2, 8):
        raise ValueError(
            "Existing firmware extension 1.2/eight modules is required; no provisioning is attempted"
        )


def vendor_check(directory=VENDOR):
    expected = json.loads((ROOT / "vendor-data.lock.json").read_text())["files"]
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing local vendor data; follow the separate download step")
    actual = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlinks are not permitted in local vendor data")
        if path.is_file() and path.name != "local-vendor-manifest.json":
            actual[str(path.relative_to(directory))] = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError(
            "Vendor data does not match the pinned file set and checksums; regenerate it"
        )


def package_check(distribution, package):
    from audit_package import audit_package, checksum_check

    if package.suffix != distribution.suffix:
        raise ValueError(f"This distribution installs a {distribution.suffix} package")
    package = package.resolve(strict=True)
    checksum_check(package)
    if distribution.package_identity(package) != ("fp-elitebook-850-g5-native", distribution.architecture):
        raise ValueError("Unexpected package name or architecture")
    audit_package(package)
    return package


def selinux_paths():
    """Installed paths and the SELinux types stock fprintd and systemd need for them.

    The targeted policy already maps /opt/(.*/)?lib to lib_t and the rest of /opt
    to usr_t, which every domain may read, so no local policy rule is required.
    """
    return [
        (PREFIX / "lib/libfprint-2.so.2.0.0", "lib_t"),
        (PREFIX / "lib/preserve-prints.so", "lib_t"),
        (PREFIX / "share/fp-elitebook-850-g5", "usr_t"),
        (PREFIX / "share/libfprint/validity", "usr_t"),
        *((DROPINS / name, "systemd_unit_file_t") for name in NAMES),
    ]


def selinux_type(context):
    fields = context.split(":")
    return fields[2] if len(fields) >= 4 else context


def selinux_mismatch(path, actual, expected):
    return ValueError(
        f"SELinux labels {path} {actual}, not {expected}. Review the policy, e.g. "
        f"sudo semanage fcontext -a -t {expected} '{path}(/.*)?', then rerun"
    )


def selinux_preflight():
    """Refuse before any change when the loaded policy would mislabel the private files."""
    if not SELINUX.exists():
        return
    for tool in ("matchpathcon", "restorecon"):
        if shutil.which(tool) is None:
            raise ValueError(
                f"SELinux is enabled but {tool} is missing; install libselinux-utils and policycoreutils"
            )
    for path, expected in selinux_paths():
        actual = selinux_type(run("matchpathcon", "-n", path, capture=True).stdout.strip())
        if actual != expected:
            raise selinux_mismatch(path, actual, expected)


def relabel(*paths):
    """Apply policy labels: shutil copies keep the source label (home directory, backups)."""
    if not SELINUX.exists() or not paths:
        return
    run("restorecon", "-R", "-F", *paths)
    for path, expected in selinux_paths():
        if not path.exists():
            continue
        for item in [path, *path.rglob("*")] if path.is_dir() else [path]:
            context = os.getxattr(item, "security.selinux", follow_symlinks=False)
            actual = selinux_type(context.rstrip(b"\0").decode())
            if actual != expected:
                raise selinux_mismatch(item, actual, expected)


def service_active():
    return (
        subprocess.run(
            ["systemctl", "is-active", "--quiet", "fprintd.service"], check=False
        ).returncode
        == 0
    )


def isolate_service():
    # Mask before stopping so D-Bus activation cannot restart the daemon behind us.
    run("systemctl", "mask", "--runtime", "--now", "fprintd.service")
    state = dict(
        line.split("=", 1)
        for line in run(
            "systemctl", "show", "fprintd.service", "--property=LoadState,ActiveState", capture=True
        ).stdout.splitlines()
        if "=" in line
    )
    # A daemon that crashed earlier can remain "failed"; neither state has a process.
    if state.get("LoadState") != "masked" or state.get("ActiveState") not in ("inactive", "failed"):
        raise ValueError("The daemon could not be stopped and isolated from the reader")


def service_check():
    fragment = run(
        "systemctl", "show", "fprintd.service", "--property=FragmentPath", "--value", capture=True
    ).stdout.strip()
    if fragment not in (
        "/usr/lib/systemd/system/fprintd.service",
        "/lib/systemd/system/fprintd.service",
    ):
        raise ValueError(
            "Expected the standard distribution fprintd unit; custom/masked units require manual review"
        )
    dropins = run(
        "systemctl", "show", "fprintd.service", "--property=DropInPaths", "--value", capture=True
    ).stdout.split()
    # Fedora's systemd ships drop-ins applying to every service (10-timeout-abort.conf);
    # anything fprintd-specific or administrator-made needs review.
    if any(Path(path).parent != SERVICE_DEFAULTS for path in dropins):
        raise ValueError(
            "Existing fprintd drop-ins require review. Roll back prior native integration before this initial-activation installer"
        )
    if run(
        "systemctl",
        "show",
        "fprintd.service",
        "--property=EnvironmentFiles",
        "--value",
        capture=True,
    ).stdout.strip():
        raise ValueError("Custom fprintd environment files require manual review")
    command = run(
        "systemctl", "show", "fprintd.service", "--property=ExecStart", "--value", capture=True
    ).stdout
    if (
        "path=/usr/libexec/fprintd ;" not in command
        or "argv[]=/usr/libexec/fprintd ;" not in command
    ):
        raise ValueError("Custom fprintd launch command requires manual review")
    for name in (
        "python3-validity.service",
        "python-validity.service",
        "open-fprintd.service",
        "fp-840g5-test.service",
        "fp-elitebook-850-g5-test.service",
    ):
        if subprocess.run(["systemctl", "is-active", "--quiet", name], check=False).returncode == 0:
            raise ValueError(f"{name} owns the reader; stop that stack before installing")


def backup_config(distribution):
    if STATE.is_symlink() or (STATE.exists() and STATE.stat().st_uid != 0):
        raise ValueError("Unexpected installer state directory ownership")
    directory = STATE / "backups" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    state = {
        "distribution": distribution.release[0],
        **distribution.backup_pam(directory),
        "dropins": {},
        "created_by": "fp-elitebook-850-g5-public-installer",
    }
    if DROPINS.is_symlink():
        raise ValueError("Unexpected symlink for the service drop-in directory")
    for name in NAMES:
        path = DROPINS / name
        if path.is_symlink():
            raise ValueError("Unexpected service drop-in symlink")
        state["dropins"][name] = path.exists()
        if path.exists():
            shutil.copy2(path, directory / name)
    (directory / "state.json").write_text(json.dumps(state, indent=2) + "\n")
    (STATE / "latest-backup").write_text(str(directory) + "\n")
    return directory


def restore_config(distribution, directory):
    state = json.loads((directory / "state.json").read_text())
    if state.get("created_by") != "fp-elitebook-850-g5-public-installer":
        raise ValueError("Backup was not made by this installer")
    # Backups written before Fedora support were all made on Ubuntu.
    if state.get("distribution", "ubuntu") != distribution.release[0]:
        raise ValueError("Backup was made on another distribution; restore it manually")
    DROPINS.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        destination = DROPINS / name
        if state["dropins"][name]:
            shutil.copy2(directory / name, destination)
        else:
            destination.unlink(missing_ok=True)
    try:
        relabel(*(DROPINS / name for name in NAMES if state["dropins"][name]))
        distribution.restore_pam(state)
    finally:
        run("systemctl", "daemon-reload")


def loaded_library_check():
    pid = int(
        run(
            "systemctl", "show", "fprintd.service", "--property=MainPID", "--value", capture=True
        ).stdout.strip()
    )
    if pid <= 0:
        raise ValueError("Normal fprintd daemon has no running process")
    maps = Path(f"/proc/{pid}/maps").read_text()
    for name in ("libfprint-2.so.2.0.0", "preserve-prints.so"):
        if str(PREFIX / "lib" / name) not in maps:
            raise ValueError(
                "The daemon did not load both the private native library and preservation guard"
            )
    print(
        "[verified] Normal daemon loaded the private native library and preservation guard",
        flush=True,
    )


def install(distribution, package, no_pam):
    service_check()
    was_active = service_active()
    masked = False
    backup = None
    changed = False
    successful = False
    try:
        print(
            "[1/6] Temporarily runtime-mask and stop the daemon for metadata preflight", flush=True
        )
        masked = True
        isolate_service()
        from probe_reader import probe

        metadata_check(probe(verbose=True))
        print(
            "[verified] Known ROM, silicon, provisioned flash and installed firmware; no serial read",
            flush=True,
        )
        print("[2/6] Save previous fprintd/PAM configuration", flush=True)
        backup = backup_config(distribution)
        print("[3/6] Install the driver-only local package and check stock-daemon ABI", flush=True)
        distribution.install_package(package)
        run(
            "env",
            "-u",
            "FP_DEVICE_EMULATION",
            "-u",
            "G_MESSAGES_DEBUG",
            "LD_BIND_NOW=1",
            f"LD_LIBRARY_PATH={PREFIX}/lib",
            "/usr/libexec/fprintd",
            "--help",
        )
        print(
            "[4/6] Install separately obtained vendor data and select the private library",
            flush=True,
        )
        target = PREFIX / "share/libfprint/validity"
        if target.is_symlink():
            raise ValueError("Unexpected vendor-data destination symlink")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(VENDOR, target)
        for path in (target, *target.rglob("*")):
            path.chmod(0o755 if path.is_dir() else 0o644)
            os.chown(path, 0, 0)
        DROPINS.mkdir(parents=True, exist_ok=True)
        changed = True
        document = PREFIX / "share/fp-elitebook-850-g5"
        for source, name in zip(("fprintd.conf", "preserve-existing.conf"), NAMES, strict=True):
            shutil.copy2(document / source, DROPINS / name)
            (DROPINS / name).chmod(0o644)
        relabel(PREFIX, *(DROPINS / name for name in NAMES))
        run("systemctl", "unmask", "--runtime", "fprintd.service")
        masked = False
        run("systemctl", "daemon-reload")
        # Restart, not start: an instance activated meanwhile would keep the stock library.
        run("systemctl", "restart", "fprintd.service")
        loaded_library_check()
        print(f"[5/6] {distribution.pam_step}", flush=True)
        if not no_pam:
            distribution.enable_pam()
        else:
            print("[skipped] PAM selection left as configured (--no-pam)", flush=True)
        print("[6/6] Check the normal daemon", flush=True)
        run("systemctl", "status", "fprintd.service", "--no-pager")
        successful = True
        print(
            "Driver installed. Enroll an unused finger through Settings or fprintd-enroll.",
            flush=True,
        )
        print(f"Rollback: sudo python3 {ROOT / 'tools/install.py'} --rollback", flush=True)
    except BaseException:
        if changed and backup is not None:
            print("[recovery] Restore previous service/PAM selection", flush=True)
            masked = True
            subprocess.run(
                ["systemctl", "mask", "--runtime", "--now", "fprintd.service"], check=False
            )
            try:
                restore_config(distribution, backup)
            except (ValueError, OSError, subprocess.CalledProcessError) as recovery:
                print(f"[recovery error] {recovery}; backup retained at {backup}", file=sys.stderr)
        raise
    finally:
        if masked:
            run("systemctl", "unmask", "--runtime", "fprintd.service")
            run("systemctl", "daemon-reload")
        if not successful:
            # try-restart leaves a stopped daemon stopped but replaces one that was
            # started on drop-ins that have since been restored.
            run("systemctl", "restart" if was_active else "try-restart", "fprintd.service")


def rollback(distribution):
    directory = Path((STATE / "latest-backup").read_text().strip()).resolve(strict=True)
    if not directory.is_relative_to((STATE / "backups").resolve(strict=True)):
        raise ValueError("Unexpected rollback backup path")
    if directory.stat().st_uid != 0:
        raise ValueError("Rollback backup must be root-owned")
    was_active = service_active()
    try:
        isolate_service()
        restore_config(distribution, directory)
    finally:
        run("systemctl", "unmask", "--runtime", "fprintd.service")
        run("systemctl", "daemon-reload")
        run("systemctl", "restart" if was_active else "try-restart", "fprintd.service")
    print(
        "Previous service/PAM selection restored. Package/data stay installed; prints were not deleted.",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    version = (ROOT / "VERSION").read_text().strip()
    parser.add_argument(
        "--package", type=Path, help="Default: this distribution's locally built package in build/"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate platform/package/data and show the plan; no changes or USB commands",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="Restore the saved service/PAM selection without deleting prints",
    )
    parser.add_argument(
        "--no-pam", action="store_true", help="Install driver while leaving PAM selection unchanged"
    )
    args = parser.parse_args()
    if args.rollback:
        if args.check or args.no_pam:
            parser.error("--rollback cannot be combined with --check or --no-pam")
        if os.geteuid() != 0:
            parser.error("Rollback requires sudo")
        rollback(detect())
        return
    distribution = detect()
    platform_check()
    if distribution.host_architecture() != distribution.architecture:
        parser.error(f"This validated target is {distribution.architecture}")
    package = package_check(distribution, args.package or distribution.package(version))
    vendor_check()
    distribution.preflight(args.no_pam)
    selinux_preflight()
    if args.check:
        print("[plan] Platform, package checksum and local vendor-data checks passed.", flush=True)
        print(
            "[plan] Root install will probe ROM/silicon/flash/firmware, back up configuration,",
            flush=True,
        )
        print(
            "       install the private library/data, select it in fprintd, and enable PAM unless --no-pam.",
            flush=True,
        )
        if SELINUX.exists():
            print(
                "[plan] SELinux is enabled: installed files are relabeled with restorecon and verified.",
                flush=True,
            )
        print("[plan] No system configuration or sensor state was changed.", flush=True)
        return
    if os.geteuid() != 0:
        parser.error("Install requires sudo; use --check without sudo to inspect the plan")
    install(distribution, package, args.no_pam)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"[error] {error}", file=sys.stderr)
        sys.exit(1)

# HP EliteBook 850 G5 fingerprint support on Fedora 45

Experimental native **libfprint + fprintd** support for the **138a:00ab** Validity
reader on an HP EliteBook 850 G5 running Fedora 45 x86_64. On one physical machine,
enrollment, verification, reboot persistence, and fingerprint/password unlock
through Noctalia 5.8.0 were validated. Other 850 G5 units and reader revisions
remain untested.

**Current fork documentation:**
- [Fedora 45 installation guide](docs/fedora-45-850g5-install.md)
- [850 G5 hardware validation report](docs/fedora-45-850g5-validation.md)
- [Noctalia 5.8.0 PAM configuration](docs/noctalia-fedora.md)

This fork builds on the native Validity/VCSFW driver in
[libfprint !626](https://gitlab.freedesktop.org/libfprint/libfprint/-/merge_requests/626),
with HP-specific fixes, reproducible builds and a preservation guard.
[NOTICE.md](NOTICE.md) credits the upstream work. It uses the distribution's normal
fingerprint stack; python-validity and replacement fprintd daemons are not installed.

This fork adds the Fedora 45 RPM and installer path for the EliteBook 850 G5.
The hardware validation results are documented in the report linked above.
The inherited capture-readiness, retry and performance work is described in the
[code and performance review](docs/performance.md).

**Project code is open source; HP firmware remains proprietary.** The Windows host
driver and firmware-container format were analyzed. The firmware payload remains
encrypted and was not decrypted/decompiled. Vendor payloads are obtained separately
on your computer and excluded from Git and public packages. See [licensing](docs/licensing.md).

## Upstream validation and installation history: HP EliteBook 840 G5 / Ubuntu

The table and legacy instructions through the "Contribute" section below
preserve the original upstream documentation. They are retained for historical
context and are not the installation procedure for this fork. Use the Fedora
45 / 850 G5 guides linked at the top of this README for the current configuration.


| Requirement | Value |
| --- | --- |
| Laptop / OS | HP EliteBook 840 G5, Ubuntu 26.04 amd64 |
| Other supported OS | Fedora 45 x86_64: build-tested; hardware-untested |
| USB ID / revision | `138a:00ab` / `0164` |
| Silicon | `0x0190:0x0070`, captured G5 `0xd51` variant |
| ROM | 6.7, build 164, product 48 |
| Existing flash | Five partitions, 1 MiB |
| Installed firmware extension | 1.2, eight modules |

Check `lsusb` first. Other variants, including `06cb:00b7`, are unvalidated.
The installer refuses unknown identities, empty flash and missing firmware;
it does not provision or flash a factory-empty reader. This is an **alpha release**
based on an unmerged upstream proposal.

## Install from source

Run locally on the matching laptop. Keep the reader clear during setup.
Read [vendor licensing](docs/licensing.md) before the separate download step.

Ubuntu 26.04:

```bash
sudo apt update
sudo apt install --no-install-recommends \
  build-essential git meson ninja-build pkgconf 7zip dpkg-dev \
  libglib2.0-dev libgusb-dev libssl-dev libcairo2-dev \
  python3-usb fprintd libpam-fprintd

git clone https://github.com/saatvik333/fp-840G5.git
cd fp-840G5
git checkout v0.1.0-alpha.4

python3 tools/native_build.py --with-vendor-data --accept-vendor-terms
python3 tools/compile_checks.py --with-vendor-data
python3 tools/build_ubuntu_package.py
python3 tools/install.py --check
sudo python3 tools/install.py
```

Fedora 45 (build-tested; hardware-untested):

```bash
sudo dnf install --setopt=install_weak_deps=False \
  gcc gcc-c++ git meson ninja-build pkgconf-pkg-config 7zip rpm-build \
  glib2-devel libgusb-devel openssl-devel cairo-devel \
  python3-pyusb fprintd fprintd-pam

git clone https://github.com/saatvik333/fp-840G5.git
cd fp-840G5
git checkout v0.1.0-alpha.4

python3 tools/native_build.py --with-vendor-data --accept-vendor-terms
python3 tools/compile_checks.py --with-vendor-data
python3 tools/build_fedora_package.py
python3 tools/install.py --check
sudo python3 tools/install.py
```

Releases up to v0.1.0-alpha.3 name the Ubuntu installer `tools/install_ubuntu.py`.

Commands are verbose. Building opens no reader and changes no system service.
`--check` validates platform/package/data without USB commands or system changes.
Root installation runs a metadata-only preflight, saves configuration, installs
under `/opt/fp-840g5`, selects the library through two standard fprintd drop-ins,
and enables fingerprint PAM: Ubuntu's `pam-auth-update` profile, or authselect's
`with-fingerprint` feature on Fedora. Under SELinux the installed files are
relabeled with `restorecon` and their types verified. Distribution libraries and
existing `/var/lib/fprint` metadata are preserved. `--no-pam` leaves PAM unchanged.

The [prerelease](https://github.com/saatvik333/fp-840G5/releases/tag/v0.1.0-alpha.4)
also provides a **driver-only .deb** and a **driver-only Fedora 45 RPM**
(hardware-untested), SHA-256 checksums and complete corresponding source. The
packages contain no vendor firmware/data and do not activate themselves. See
[installation details](docs/install.md) for the package route, Fedora specifics
and existing-print behavior.

## Enroll and use

Open **Settings → System → Users → Fingerprint Login** and enroll an unused finger.
The local-terminal alternative is:

```bash
fprintd-list "$USER"
fprintd-enroll -f right-middle-finger "$USER"
fprintd-verify -f right-middle-finger "$USER"
sudo -k id -u
```

Wait for the prompt before touching. Ubuntu's tested sudo profile allows one
attempt for ten seconds, followed by password fallback. A rejected scan may need
a retry. Fingerprint PAM skips known remote sessions; test sudo in a local terminal.

The guard denies whole-storage clear and foreign/malformed record deletion,
while permitting native Linux print management. Native-format records can still
be pruned by stock fprintd when storage is full. Format validation is not
cryptographic ownership proof. See [preservation details](docs/install.md#existing-fingerprints).

## Tests and limits

Six native unit suites pass, including **228 Validity cases**, plus four default
preservation API checks and six policy/delegation tests. [Hardware results](docs/validation.md)
record the cancellation failure reproduced and fixed. CI builds/tests source
without vendor downloads or hardware access, on Ubuntu and in the pinned Fedora 45
container, which also builds and audits the RPM.

Cold boot, suspend/resume, fresh-session login/keyring, GUI enrollment/deletion,
multi-print identification and factory-empty provisioning remain untested end to
end. The generalized community installer is also awaiting fresh-system root
activation testing. Settings visibility and fingerprint-only sudo/screen unlock
were confirmed on the test laptop. Some scans needed retries; this is functional
validation on one reader, not a biometric accuracy measurement. Fedora has not
run on the EliteBook: its installer, authselect and SELinux paths are tested
offline and in containers only.

## Rollback

```bash
sudo python3 tools/install.py --rollback
```

This restores saved service/PAM selection while retaining package/data and all
prints. It does not downgrade an earlier package version. [Rollback details](docs/install.md#rollback).

## Contribute

For a source-only build with no HP downloads:

```bash
python3 tools/native_build.py
python3 tools/compile_checks.py
python3 -m unittest discover -s tests -v
```

Read [CONTRIBUTING.md](CONTRIBUTING.md), [host-driver findings](docs/firmware.md),
[source pins](sources.lock.json), and [the patch](patches/libfprint-hp840g5.patch).
Project code is **LGPL-2.1-or-later**; vendor software retains its own terms.

## Fedora 45 / HP EliteBook 850 G5

This fork has been tested on an HP EliteBook 850 G5 running Fedora 45.

- [Installation guide](docs/fedora-45-850g5-install.md)
- [Hardware validation report](docs/fedora-45-850g5-validation.md)
- [Noctalia 5.8.0 PAM configuration](docs/noctalia-fedora.md)

The inherited 840 G5 / Ubuntu instructions above are upstream history.
Use the Fedora 45 / 850 G5 documents for this fork's tested configuration.

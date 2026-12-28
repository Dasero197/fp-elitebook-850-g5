# Fedora 45 installation — HP EliteBook 850 G5

This is the tested local installation path for one HP EliteBook 850 G5 with a
Validity/Synaptics VFS7552 fingerprint reader (`138a:00ab`, revision `0164`).
It is not a general procedure for other reader variants or Fedora releases.

## Licensing and prerequisites

Read [licensing.md](licensing.md) before obtaining or using the HP SoftPaq and
derived runtime data. HP firmware and driver files are proprietary. The public
repository and driver-only RPM must not contain the downloaded executable, DLL,
firmware container, generated vendor payloads, biometric templates or pairing
material. The encrypted firmware remains encrypted; local signature verification
is not claimed.

Install the Fedora build prerequisites:

```bash
sudo dnf install --setopt=install_weak_deps=False \
  gcc gcc-c++ git meson ninja-build pkgconf-pkg-config 7zip rpm-build \
  glib2-devel libgusb-devel openssl-devel cairo-devel \
  python3-pyusb fprintd fprintd-pam
```

## Build and package

Run these commands as the normal user from the repository root:

```bash
python3 tools/native_build.py \
  --with-vendor-data --accept-vendor-terms --jobs 6

python3 tools/compile_checks.py --with-vendor-data
python3 tools/build_fedora_package.py --jobs 6
python3 tools/install.py --check
```

The pinned native driver is built and tested; HP data is downloaded only after
the explicit terms acknowledgement, extracted without executing the Windows
installer, checked against pinned hashes and staged locally. The loader check
verifies the 11,973-byte HP reset command, common data and 196,512-byte encrypted
firmware container. It does not decrypt the firmware or independently validate
the sensor's RSA signature.

The Fedora RPM is driver-only. Vendor data is installed separately by the
installer and is excluded from public packages.

## Install without changing PAM

The tested command was:

```bash
sudo python3 tools/install.py --no-pam
```

The installer checked the exact DMI model, USB ID/revision, provisioned reader
metadata, package and local data manifests, authselect and SELinux path labels.
It temporarily runtime-masked and stopped `fprintd` for the metadata-only
preflight, saved its configuration, installed the RPM and local data, installed
the service drop-ins and restarted the normal Fedora `fprintd` daemon.

`--no-pam` deliberately left authselect unchanged. On the tested machine the
profile was `local with-silent-lastlog with-fingerprint with-mdns4`, and
`authselect check` passed.

No serial number was read, no factory reset was performed, and no firmware was
uploaded. The reader already had the required firmware extension.

## Enroll and verify

List existing prints before enrolling:

```bash
fprintd-list "$USER"
```

The tested Hyprland session had no active Polkit authentication agent, so an
unprivileged `fprintd-enroll` returned `PermissionDenied`. Enrollment succeeded
with administrator authorization while explicitly targeting the regular user:

```bash
sudo fprintd-enroll -f right-index-finger "$USER"
fprintd-list "$USER"
fprintd-verify -f right-index-finger "$USER"
```

The observed enrollment result was `enroll-completed`, and verification returned
`verify-match (done)`. Do not omit the username argument or replace it with
`root` unless root is the intended enrollment account. Each Linux user has
separate enrolled prints.

The test finger was the right index finger. Earlier no-match tests were traced
to presenting a different finger, not to a driver failure.

## Reboot validation

After a full reboot, the following checks passed:

```bash
systemctl is-active fprintd
fprintd-list "$USER"
fprintd-verify -f right-index-finger "$USER"
```

The service returned `active`, the right-index enrollment remained listed, and
verification returned `verify-match (done)`. The fingerprint also unlocked the
Noctalia session.

## Rollback

The installer rollback command is:

```bash
sudo python3 tools/install.py --rollback
```

It restores the prior fprintd drop-ins and saved authselect/PAM selection where
applicable, while retaining enrolled prints. It does not downgrade the package
or remove separately obtained HP runtime files. The root-protected installer
backups are under `/var/lib/fp-elitebook-850-g5/backups/`.

## Scope and limitations

Only one pre-provisioned HP EliteBook 850 G5 / `138a:00ab` reader on Fedora 45
was tested. Other laptop/reader variants, factory-empty devices, firmware upload,
suspend/resume, multi-user enrollment and biometric accuracy rates are not
validated. Noctalia PAM configuration is covered separately in
[noctalia-fedora.md](noctalia-fedora.md).

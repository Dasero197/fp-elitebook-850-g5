# Hardware validation — HP EliteBook 850 G5 / Fedora 45

Test period: **2026-12-28 to 2026-12-29**. One HP EliteBook 850 G5 running
Fedora 45 x86_64. This report records the observed outcome on this machine only.

## Sensor identity and preflight

| Property | Observed value |
|---|---|
| DMI product | `HP EliteBook 850 G5` |
| USB ID / revision | `138a:00ab` / `0164` |
| Silicon | `0x0190:0x0070` |
| ROM | 6.7, build 164, product 48 |
| Flash | 1 MiB, five partitions |
| Firmware extension | 1.2, eight modules |

The reader was already provisioned and had the firmware extension installed.
The installer queried ROM, flash, silicon and firmware metadata successfully.
It did not read a serial number, factory-reset the sensor or upload firmware.

## Build and automated checks

| Check | Observed result |
|---|---|
| Pinned libfprint 1.94.100 build | Completed |
| Staged native unit suites | 6 passed, 0 failed |
| HP data generation | 38 files generated locally |
| Native vendor-data loader | Reset command, common data and encrypted firmware verified |
| Preservation guard | Four deletion entry points blocked by the guard check |
| Preservation policy tests | 6 passed |
| Fedora RPM native unit suites | 4 passed, 0 failed |
| Python suite | 104 passed, 0 skipped |
| RPM construction and audit | Passed |
| Installer `--check` | Passed |

The local loader validated the 11,973-byte reset command and 196,512-byte
encrypted firmware container. The firmware payload was not decrypted, and its
RSA signature was not independently verified locally.

## Installation

The complete build and installation sequence was:

```bash
python3 tools/native_build.py \
  --with-vendor-data --accept-vendor-terms --jobs 6
python3 tools/compile_checks.py --with-vendor-data
python3 tools/build_fedora_package.py --jobs 6
python3 tools/install.py --check
sudo python3 tools/install.py --no-pam
```

The installer recognized the exact DMI and USB identity, passed the metadata
preflight, installed the driver-only RPM and separate local runtime data, and
restarted the stock Fedora `fprintd` daemon. The daemon loaded the private
native library and preservation guard. It was active after installation.
PAM/authselect was intentionally left unchanged by the installer.

## Enrollment and recognition

An unprivileged enrollment attempt was denied by Polkit because the Hyprland
session had no active Polkit authentication agent. Enrollment succeeded when
run with administrator authorization while targeting the normal account:

```bash
sudo fprintd-enroll -f right-index-finger "$USER"
```

The command returned multiple `enroll-stage-passed` events followed by
`enroll-completed`. `fprintd-list "$USER"` showed `right-index-finger`.
Verification with that same finger returned:

```text
Verify result: verify-match (done)
```

The tester later identified earlier `verify-no-match` results as presenting a
different finger. With the enrolled right index finger, verification succeeded.

## Reboot persistence

After a full reboot:

- `systemctl is-active fprintd` returned `active`.
- `fprintd-list "$USER"` still listed `right-index-finger`.
- `fprintd-verify -f right-index-finger "$USER"` returned `verify-match (done)`.

The enrollment therefore persisted across a full restart, and the service was
operational after startup.

## Noctalia 5.8.0 lock-screen validation

Both lock-screen authentication methods worked on the tested Hyprland session:

- Fingerprint unlock using the enrolled right index finger.
- Password unlock after the PAM workaround described in
  [noctalia-fedora.md](noctalia-fedora.md).

The PAM correction changed only the `auth` substack in `/etc/pam.d/login`
from `system-auth` to `password-auth`. `authselect check` remained valid. The
other `account`, `password` and `session` rules were left unchanged.

## Not validated

The following remain untested: other 850 G5 units, other USB reader revisions,
additional Linux users, multiple fingers per user, suspend/resume, factory-empty
reader provisioning, firmware upload, biometric accuracy or spoof resistance,
Noctalia Greeter/greetd, and replacement of GDM. GDM remained installed and
active during these tests.

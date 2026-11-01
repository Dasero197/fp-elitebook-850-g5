# Install, authenticate and roll back

## Before installation

Use the hardware table in [README](../README.md). The installer supports Ubuntu
26.04 amd64 and the captured `138a:00ab` EliteBook 840 G5 with existing firmware.
Fedora 45 x86_64 is also supported but only build-tested; it is hardware-untested.
Other operating systems can build the source but have not been runtime-validated.
Run locally with the reader clear. The installer refuses active python-validity,
open-fprintd or temporary test daemons and custom/masked fprintd units.
This alpha installer handles initial activation: existing fprintd drop-ins are
refused, including a previous native integration. To upgrade, first run the
previous release's rollback (`sudo python3 tools/install_ubuntu.py --rollback`
from an alpha.3 or earlier checkout); automatic in-place upgrades are not
supported. Releases up to v0.1.0-alpha.3 name the installer
`tools/install_ubuntu.py`; it is now `tools/install.py` with the same options.

Build and obtain vendor data as your regular user; only final installation needs
sudo. Read [licensing](licensing.md) before using `--accept-vendor-terms`.

## Source build

Follow [README](../README.md#install-from-source). GLib development tools, GUsb,
OpenSSL 3, Cairo, Meson, Ninja and a C compiler are required. The preservation
policy test uses GLib 2.80 or later. Source commits are pinned and the exported
patch is applied before testing. `compile_checks.py --with-vendor-data` checks
native data loaders and compiles hardware helpers without running them.

## Driver-only release package

Install README's prerequisites and clone/check out the matching release. Prepare
the separately licensed data and run its loader checks:

```bash
python3 tools/native_build.py --with-vendor-data --accept-vendor-terms
python3 tools/compile_checks.py --with-vendor-data
```

Download `fp840g5-native_0.1.0-alpha.4_amd64.deb` and its `.deb.sha256` (or, on
Fedora 45, `fp840g5-native-0.1.0-alpha.4.fc45.x86_64.rpm` and its `.rpm.sha256`) from the
[release](https://github.com/saatvik333/fp-840G5/releases/tag/v0.1.0-alpha.4),
placing both in `build/`. This route still builds/tests local source while
preparing data. Then:

```bash
python3 tools/install.py --check
sudo python3 tools/install.py
```

Release filenames use portable characters so GitHub preserves them. The Debian
package's internal version is `0.1.0~alpha4`; its download filename uses the
project release version `0.1.0-alpha.4`.

`dpkg -i` or `rpm -U` alone does not fetch vendor data, select the library or
enable PAM. The installer checks the package checksum/name/architecture and payload
rules, checks local vendor-data hashes, then probes ROM/silicon/flash/firmware metadata.
It runtime-masks fprintd before stopping it, so D-Bus activation cannot restart
it during that probe, refuses to probe unless it stopped, and removes the mask on
completion or failure. It backs up configuration, installs the private library
and local data, selects the normal fprintd stack with the two drop-ins shipped in
`/opt/fp-840g5/share/fp840g5/`, restarts fprintd and enables its PAM profile.
If a step fails or is interrupted, the previous selection is restored while
fprintd is masked; fprintd is then restarted only if it was running before.
Use `--no-pam` to retain your current PAM selection.

## Fedora 45

Fedora support is build-tested in the pinned container of `Dockerfile.fedora`
and has not run on the EliteBook. Install README's Fedora prerequisites, then use
the released RPM or build it locally with `tools/build_fedora_package.py`. It uses
the Debian package's `/opt/fp-840g5` layout and drop-ins. The RPM version
`0.1.0~alpha4` sorts before `0.1.0`; the file is named
`fp840g5-native-0.1.0-alpha.4.fc45.x86_64.rpm`. The package advertises no
shared-library provides, so the private library never satisfies another
package's libfprint dependency.

The installer requires PAM managed by authselect with the stock `local` or `sssd`
profile, a configuration that passes `authselect check`, and `fprintd-pam`
(unless `--no-pam`). It records the profile and features in its backup, then
enables and verifies `with-fingerprint`. Local builds are unsigned, so after the
checksum sidecar matches it installs with `rpm --upgrade --replacepkgs
--nosignature`; rpm still verifies the package digests. Drop-ins that Fedora's
systemd applies to every service, such as
`/usr/lib/systemd/system/service.d/10-timeout-abort.conf`, are accepted; any
fprintd-specific or administrator drop-in still requires review.

With SELinux enabled, `--check` asks the loaded policy for the types fprintd and
systemd need: `lib_t` for `/opt/fp-840g5/lib`, `usr_t` for data under
`/opt/fp-840g5/share` and `systemd_unit_file_t` for the drop-ins. Fedora's
targeted policy already maps these paths, so no local rule is added. Copies keep
their source's label (your home directory, a backup), so the installer runs
`restorecon` after placing files and verifies every type before fprintd restarts;
a mismatch restores the previous selection. If your policy differs, add a local
rule such as `sudo semanage fcontext -a -t lib_t '/opt/fp-840g5/lib(/.*)?'` and
rerun.

## Existing fingerprints

Existing `/var/lib/fprint` metadata is retained. Another OS's sensor identifiers
may be uninterpretable to this driver and are not silently converted into Linux
enrollment. Choose an unused finger for the first test.

The guard denies synchronous/asynchronous full-storage clear, and deletion of
foreign, malformed or unrecognized-format records. Individual stored Validity
prints with a validated native `FP1-` identity are permitted. Stock fprintd can
therefore manage Linux prints, including pruning host-unknown **native-format**
records when storage is full; that API call cannot be distinguished from an
explicit native deletion. Foreign/Windows-format records remain blocked. If
this protection prevents data-full enrollment, enrollment fails instead of
erasing those records.

Format validation is not cryptographic ownership verification. The guard does
not cover separate programs accessing USB directly. The validated installer
performs no factory reset or firmware upload.

## Authentication

Settings and the CLI use stock fprintd. The tested Ubuntu sudo profile allowed
one attempt for ten seconds, followed by password fallback. GNOME uses its
standard fingerprint PAM service for unlocking. Wait for a prompt before touching.
On Fedora, authselect's `with-fingerprint` adds `pam_fprintd` to `system-auth`
(sudo and local logins) and enables GDM's `fingerprint-auth` service; this has
not been tested on the EliteBook.

Known SSH remote sessions are skipped by `pam_fprintd`; test `sudo -k id -u` in
a local terminal. An administrator working remotely can launch it through the
already logged-in user's local manager:

```bash
systemd-run --user --pty --wait --collect sudo -k id -u
```

This grants no new authorization; a matching fingerprint is still required.
Fresh-session login and keyring behavior remain untested here. A fingerprint
supplies no password for decrypting a password-based login keyring.

## Rollback

```bash
sudo python3 tools/install.py --rollback
```

Backups are root-protected under `/var/lib/fp-840g5/backups/`. Rollback masks and
stops fprintd, restores the previous two service drop-ins or their absence, and
restarts fprintd if it was running. It disables the fingerprint PAM profile if
it was previously disabled. `pam-auth-update` is used without
`--force`; locally modified PAM files require manual review and are preserved.
On Fedora it runs `authselect disable-feature with-fingerprint` only if the
feature was disabled before installation, leaves other features unchanged and
never forces authselect. Restored drop-ins are relabeled under SELinux; the
policy-default labels of `/opt/fp-840g5` need no reversal. A backup is restored
only on the distribution that made it.
Sensor templates and host enrollment metadata are retained. Package/runtime
files stay installed; rollback changes configuration, not the package version.

The generalized installer has offline boundary checks. Hardware testing used the
preceding private activation procedure; this general installer has not yet been
run through fresh-system root activation end to end.

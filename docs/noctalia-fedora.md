# Noctalia 5.8.0 password and fingerprint unlock on Fedora 45

This document records the working configuration tested on one Fedora 45
Hyprland session with Noctalia 5.8.0 and the Validity `138a:00ab` reader.

## Cause

Noctalia uses `fprintd` over D-Bus for lock-screen fingerprint verification.
Its password authentication runs through the separate
`noctalia-pam-helper`. In Noctalia 5.8.0, the helper's PAM service defaults to
`login` unless the application is built with another `-Dpam_service` value.

On the tested Fedora system, `/etc/pam.d/login` initially contained:

```text
#%PAM-1.0
auth       substack     system-auth
```

The authselect-generated `/etc/pam.d/system-auth` contained:

```text
auth        sufficient   pam_fprintd.so
auth        sufficient   pam_unix.so nullok
```

Noctalia therefore entered the fingerprint PAM module in its password path
while also managing fingerprint verification directly through `fprintd`.
The password-unlock attempt failed with a PAM error.

This behavior corresponds to the Noctalia report
[issue #3277](https://github.com/noctalia-dev/noctalia/issues/3277), which
describes the hardcoded `login` PAM service conflicting with `pam_fprintd`.

## Tested workaround

The original `/etc/pam.d/login` was backed up to:

```text
/etc/pam.d/login.before-noctalia-fingerprint
```

Only the `auth` substack was changed:

```diff
-auth       substack     system-auth
+auth       substack     password-auth
```

The `account`, `password` and `session` rules were left unchanged; they continue
to include `system-auth`. The resulting file passed `authselect check`, which
reported `Current authselect configuration is valid.`

After the change, both password unlock and fingerprint unlock worked on the
Noctalia lock screen. The fingerprint remained usable through `fprintd`, and
authselect's global `with-fingerprint` feature was not disabled.

**Scope:** this changes the authentication phase for every consumer of the
PAM service `login`, not just Noctalia. It does not change GDM's separate PAM
service or globally disable fingerprint PAM for `sudo` and other services.
Review local policy before applying it to a different Fedora configuration.

## Apply the tested change

First verify that the current PAM stack has the expected single line and that
the backup does not already exist. Do not overwrite an existing backup.

```bash
set -euo pipefail

PAM_FILE=/etc/pam.d/login
BACKUP=/etc/pam.d/login.before-noctalia-fingerprint
EXPECTED='auth       substack     system-auth'
REPLACEMENT='auth       substack     password-auth'

if sudo test -e "$BACKUP"; then
  echo "Backup already exists; inspect it before proceeding."
  exit 1
fi

if ! sudo test -f "$PAM_FILE"; then
  echo "PAM login file is missing; refusing to continue."
  exit 1
fi

matches=$(sudo grep -Fxc -- "$EXPECTED" "$PAM_FILE" || true)
if [[ "$matches" != "1" ]]; then
  echo "Unexpected PAM configuration; no change was made."
  sudo grep -nE '^(auth|account|password|session)' "$PAM_FILE" || true
  exit 1
fi

if sudo grep -Fqx -- "$REPLACEMENT" "$PAM_FILE"; then
  echo "Replacement rule already exists; inspect the file manually."
  exit 1
fi

EXPECTED_FILE=$(mktemp)
trap 'rm -f "$EXPECTED_FILE"' EXIT

if ! sudo sed \
  's/^auth[[:space:]]\+substack[[:space:]]\+system-auth$/auth       substack     password-auth/' \
  "$PAM_FILE" > "$EXPECTED_FILE"; then
  echo "Could not prepare the expected PAM file; no change was made."
  exit 1
fi

sudo cp -a -- "$PAM_FILE" "$BACKUP"

if ! sudo sed -i \
  's/^auth[[:space:]]\+substack[[:space:]]\+system-auth$/auth       substack     password-auth/' \
  "$PAM_FILE"; then
  echo "PAM edit failed; restoring the backup."
  sudo cp -a -- "$BACKUP" "$PAM_FILE"
  exit 1
fi

if ! sudo cmp -s -- "$EXPECTED_FILE" "$PAM_FILE"; then
  echo "PAM content verification failed; restoring the backup."
  sudo cp -a -- "$BACKUP" "$PAM_FILE"
  exit 1
fi

if ! authselect check; then
  echo "authselect validation failed; restoring the backup."
  sudo cp -a -- "$BACKUP" "$PAM_FILE"
  exit 1
fi

echo "PAM configuration validated."
sudo diff -u -- "$BACKUP" "$PAM_FILE" || true
sudo grep -nE '^(auth|account|password|session)' "$PAM_FILE"
```

Compare the file with its backup and confirm that the only difference is the
single `auth` line. Test password unlock and fingerprint unlock before closing
the current session or rebooting.

## Rollback

Restore the exact previous file:

```bash
sudo cp -a \
  /etc/pam.d/login.before-noctalia-fingerprint \
  /etc/pam.d/login
authselect check
```

Do not remove authselect's `with-fingerprint` feature as a workaround for this
Noctalia password issue. The successful test retained it.

## Alternative not yet tested

Noctalia's Meson build exposes `-Dpam_service=password-auth`. Rebuilding Noctalia
with that service may avoid changing `/etc/pam.d/login` for all its consumers.
That build-time alternative was not tested on this machine; the PAM-file change
above is the configuration that was actually verified.

## Scope

The tested machine used GDM as its display manager. `greetd` and Noctalia Greeter
were not installed or tested as part of this PAM validation.

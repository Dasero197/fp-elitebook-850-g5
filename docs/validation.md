# Hardware validation

Verified **2026-10-13** on one EliteBook 840 G5 running Ubuntu 26.04.1 LTS,
amd64, kernel 7.0.0-38-generic. Reader: `138a:00ab`, revision `0164`, silicon
`0x0190:0x0070`, ROM 6.7/build 164/product 48. It already had five flash partitions
and firmware extension 1.2/eight modules. No firmware upload or factory reset
was performed. Public results omit personal identifiers, biometric payloads,
pairing material, raw USB/TLS traffic and vendor decompilation.

| Test | Observed result |
| --- | --- |
| Initial open/list/close | Three successes, about 0.86–0.97 seconds to open |
| Initial chip records | One |
| New right-middle-finger enrollment | `enroll-completed`; metadata survived daemon restart |
| Correct finger | `verify-match` |
| Requested right index against enrolled middle | `verify-no-match` |
| Initial cancellation/reopen | Calibration failure `0x0450` reproduced |
| Patched VerifyStop | Succeeded in 0.063 seconds |
| Match after cancellation, same open session | `verify-match` |
| Release/reclaim | Succeeded in 1.123 seconds |
| Match after reopen | `verify-match`; physical right middle finger confirmed |
| Enrollment cancellation | Two cancellations in one open session; `G_IO_ERROR_CANCELLED` after cleanup |
| Count after cancellation and reopen | Two; original record plus new Linux enrollment retained |
| Patched open/list/close | 0.984 / 0.850 / 0.862 seconds; two records each time |
| Stock fprintd ABI | Eager relocation passed with private library |
| Normal Ubuntu daemon | Lists retained right-middle-finger enrollment |
| Fresh local sudo | `sudo -k id -u` ran as root after `verify-match`; fingerprint-only use confirmed |
| GNOME unlock | Locked state, then `verify-match` and unlocked state; no-password use confirmed |
| Settings | Fingerprint Login visible, confirmed by tester |
| Cleanup | Temporary daemons stopped, original USB ACL restored |

Cancellation now finishes bounded capture/enrollment/match cleanup before returning
cancellation. Opening establishes an idle boundary before calibration. Those
paths need no provisioning, reset or deletion. Some scans were rejected before
a successful retry. No biometric accuracy or spoof-resistance claim follows
from these functional tests. Physical finger attribution is based on instructions
and tester confirmation, not inferred from USB status.

## Automated verification

alpha.2 had 219 Validity cases; alpha.3 has 228, including capture
classification, byte-identical command caching, re-arm timing and
retry/protocol-error reporting through real libfprint verify/identify actions
with fake device I/O. A 2026-11-02 retest on elitepotato found the pre-release
candidate ended every verification on the chip's no-finger timeout. After the
fix, four of five genuine touches matched, a different finger was not accepted
and identify matched; with immediate re-arming four of five quick taps and four
of five normal touches matched against the stored print. A fresh sensor wipe,
enrollment through GNOME Settings and Fingerprint Login then worked through the
installed package and stock fprintd.

Six unit suites pass. Four default delete/clear guard checks
and six mock production-policy/delegation checks pass without hardware. Separate
local loader checks verify the actual HP reset/firmware/common data. Python tests
cover container corruption/truncation and installer refusal of unknown ROM,
silicon, layout, firmware, OS/model, multiple or conflicting readers. Package
auditing rejects vendor-data paths, activation scripts, authentication storage
and private build-home paths. CI uses no vendor downloads or real reader.

The public driver-only package was built in an isolated Ubuntu 26.04 amd64
container from the pinned Docker base image. Its six native unit suites, guard
checks and eager stock-fprintd ABI check passed. Package auditing confirmed that
vendor data and activation scripts are absent. Offline Python tests also cover
truncated device metadata, service override refusal and service-selection
recovery when a PAM update fails.

The corresponding-source release archive was separately unpacked and rebuilt
without network or vendor data in the Ubuntu container. All six native suites,
four default guard checks and six policy checks passed. The assembly suite used
the supplied deterministic synthetic image generator; captured upstream images
and packets remain excluded. Its 20 offline Python tests passed; the five
vendor-artifact tests were skipped because their private inputs were absent.

## Fedora 45: build-tested, hardware-untested

On 2026-11-02 the pinned `registry.fedoraproject.org/fedora:45` image (GCC 16.2,
GLib 2.90, OpenSSL 4.0, rpm 6.1, Python 3.15, fprintd 1.94.5) built the pinned
patched source from `Dockerfile.fedora`. All six native suites, four default
guard checks and six policy checks passed, as did the 96-test offline Python
suite with its vendor-artifact tests skipped. The driver-only RPM's four native suites and
eager stock-fprintd ABI check passed; auditing confirmed no vendor data,
scriptlets/triggers or shared-library provides, and installed files matched the
build manifest.

A systemd container from that image ran the installer with the reader probe and
DMI/USB check replaced and synthetic data in place of HP's files. The real `rpm`,
systemd and authselect steps ran: stock fprintd loaded the private library and
guard through the two drop-ins, `with-fingerprint` was enabled, and rollback
restored the stock library, the previous authselect features and the absence of
drop-ins. Recovery after an injected failure restored the same state, and
unmanaged PAM, a PAM file edited outside authselect and missing `fprintd-pam`
were refused. Fedora's targeted policy, queried with `matchpathcon`, assigns the
expected `lib_t`, `usr_t` and `systemd_unit_file_t` types, but SELinux was not
enabled in the container: relabeling under an enforcing policy is unexercised.

## Untested paths

Cold boot; suspend/resume; fresh-session login/keyring; GUI enrollment/deletion;
multi-print identification; other devices/OS releases; factory-empty provisioning;
firmware upload; fresh-system root activation with the generalized installer;
anything on Fedora with the reader, including installation, authselect PAM,
GNOME Fingerprint Login and SELinux enforcing.
CLI enrollment and visible Settings are not reported as GUI enrollment testing.
With one host-known print, fprintd's `any` request still uses verification;
gallery identification needs at least two host-known prints.

The later scan-review session used a changed enrollment set and was stopped
at the tester's request to analyze and fix code first. It produced mixed genuine
outcomes and five unenrolled-finger rejections. One armed attempt had no touch
instruction and is unsuitable for accuracy analysis. Prompt-to-result timings
included chat/human delay and are not scanner latency. See [performance review](performance.md).

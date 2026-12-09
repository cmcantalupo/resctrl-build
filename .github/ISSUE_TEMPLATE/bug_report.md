---
name: Bug report
about: Report a resctrl-build build or runtime integration failure
title: ''
labels: ''
assignees: ''
---

<!-- Read https://github.com/intel/resctrl-build/blob/main/CONTRIBUTING.md.
Do not report a security vulnerability here: follow
https://github.com/intel/resctrl-build/blob/main/SECURITY.md instead.
Remove private data from logs. Use "not available" where needed; do not perform
disruptive hardware operations merely to fill in this report. -->

## Failure and reproduction

- What failed, and the steps to reproduce:
- Expected behavior:
- Actual behavior:
- Failing test/command, if any (smoke, conformance, OS matrix or other):

## Source and build

- resctrl-build commit (`git describe --always --dirty`), including local changes:
- Contents of upstream/UPSTREAM_TAG and upstream/PENDING_PATCHES, if generated
  (for a package: its `PROVENANCE` file):
- Distribution and target kernel (`uname -r` on the target; identify cross-builds):
- Native or container build (container image/tag, if used):
- Compiler and version; target build-tree path (`KDIR`):
- Build/sync commands and overrides: `RESCTRL_MODNAME`, `STUBS`, `FORCE_TASK_MAP`,
  `FORCE_PMT_DVSEC`, `LINUX`, `LINUX_URL`, `LINUX_REV`, `KERNFS_REV`,
  `AUTO_SYNC` (`make help` shows them all):

## Runtime environment (if applicable)

- CPU model name, family/model/stepping, socket count (`lscpu`):
- Module load arguments and relevant `/proc/cmdline` contents (both can set `rdt=`):
- Was the kernel's own resctrl mounted before loading the module? Were groups
  or other consumers present?
- Module load line from `dmesg` (resctrl revision, kernfs source, filesystem type,
  task-ID storage and AET provider):

## Logs

Attach the build log for a build failure, or kernel output from module load
through failure for a runtime problem. Include the runner's exit status and
reports, not only its summary. For crashes, include kdump/pstore evidence if
already available. State which logs or measurements could not be collected.

## Additional context

Last known working revision/configuration, frequency of the failure, or other
information that helps distinguish an integration regression from a host issue.

<!-- See https://github.com/intel/resctrl-build/blob/main/CONTRIBUTING.md.
Use "Relates to" for partial work; use "Fixes" only when completing the issue.
Remove the unused relationship line. -->

Relates to #<!-- issue number -->
Fixes #<!-- issue number -->

## Change

Describe the problem, the integration change and why this approach is needed.

## Validation

- Unit/static checks and results:
- Builds: target kernels/OS-matrix rows, copied source and kernfs revisions,
  native/forced paths, warnings:
- Runtime tests: host/CPU, kernel, `rdt=`, smoke/conformance results and logs:
- Not run / not applicable (with reasons):

## Limits

Remaining risks, dependencies or follow-up work; do not claim untested hardware
behavior or unchanged upstream algorithms as newly validated.

## Checklist

Mark items not applicable with a reason rather than claiming they were tested.

- [ ] Commits have DCO sign-offs (`git commit -s`); upstream provenance is preserved.
- [ ] No hand edits or committed generated files under upstream/.
- [ ] New compatibility paths use Kbuild capability probes, not kernel versions.
- [ ] Regression tests cover the local integration change, not duplicate upstream algorithms.
- [ ] Applicable target builds and warnings are recorded above.
- [ ] Authorized runtime tests and results, or reasons not run, are recorded above.
- [ ] Secure coding review done: input validation, error paths, locking, no
  kernel pointers in output (docs/security.md).
- [ ] README/docs are updated for behavior, build-option or status changes.
- [ ] `CHANGELOG.md` has a line under `[Unreleased]` for a user-visible change.

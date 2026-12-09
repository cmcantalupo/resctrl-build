# resctrl-build documentation

Start with the [project README](../README.md): what resctrl-build is, the
tested distributions and a quick start. The pages below go into detail.
They are grouped by reader.

## Users and administrators

| Page | Contents |
|---|---|
| [Packages](packages.md) | Build, install and remove the native package for your kernel; package names, contents, versions and source releases |
| [Usage](usage.md) | Load and unload the module, `rdt=` options and AET events, checks, Secure Boot, differences from the kernel's resctrl, troubleshooting |
| [Status](status.md) | Tested targets, what is verified, what is not done yet |
| [Support](support.md) | Support tiers, the supported distributions, scope, and when to use the kernel's own resctrl instead |
| [Security guide](security.md) | What a build trusts, where the module's code comes from, what the module changes about resctrl's security, recommendations and known limitations |

## Module builders and packagers

| Page | Contents |
|---|---|
| [Docker builds](../docker/README.md) | The per-distribution Dockerfiles: targets, build arguments, proxies, cache |
| [Building](building.md) | `make` on the target: requirements, targets, variables, source selection, offline builds, kernels of other distributions and vendors, Linux 5.11, troubleshooting |
| [Packages: source tarball](packages.md#source-tarball-make-dist) | `make dist` for offline and package builds |
| [Security guide: the build](security.md#the-build) | Build inputs and how each is checked, where the build runs, reproducibility |

## Contributors

| Page | Contents |
|---|---|
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Issues, pull requests, where changes belong, expected validation |
| [Code of Conduct](../CODE_OF_CONDUCT.md) | Expected behavior and how to report a problem |
| [Design](design.md) | How upstream sources become a module: the sync pipeline, source layout, naming, runtime behavior, AET discovery, task storage |
| [DMR AET fallback](dmr-aet.md) | Diamond Rapids GUIDs, fixed RMID counts, source choices and limits |
| [Testing](testing.md) | Unit tests, live smoke and conformance tests, the distribution kernel matrix |
| [Evidence policy](../tests/README.md) | What a test result must show, live verdicts, scoped selftest exceptions |
| [Pending patches](../patches/pending/README.md) | The temporary patch queue |

## Maintainers

| Page | Contents |
|---|---|
| [CI and releases](ci.md) | Which checks a change selects, the GitHub-hosted runners and the trust boundary, row builds, static analysis, releases |
| [Releasing](releasing.md) | Versioning, tags, following upstream, the update cycle, response times, the CHANGELOG and the release checklist |
| [Packages: versions and releases](packages.md#versions-and-releases) | Version strings, and building a `vX.Y.Z` source release |

## Records

Dated documents, kept for their findings and not updated since:

| Page | Contents |
|---|---|
| [OS matrix results](os-matrix-results.md) | Distribution kernel test log, October 2026, with findings and test-host lessons |
| [Upstream loadable module](resctrl-upstream-loadable-module.md) | Proposal: what upstream Linux would need to build resctrl as a module, and what that would mean for resctrl-build |

# Building packages with Docker

Each directory here holds the Dockerfile of one distribution, a row of
[packaging/targets.sh](../packaging/targets.sh). It builds the native package
of the module for one kernel of that distribution, in the distribution's own
container, from this source tree, and writes it to a directory of your
choice. The host needs only Docker 23 or later with BuildKit (the buildx
plugin; `docker build` uses it by default) and network access to the
distribution's image and package repositories and to GitHub (behind a proxy,
see [Proxies](#proxies)). No kernel headers, compiler or Linux checkout are
needed on the host.

The build takes the kernel's packages from the distribution's repositories,
so each Dockerfile builds only that distribution's kernels that the
repositories still have. For another kernel, see
[Kernels of other distributions and vendors](../docs/building.md#kernels-of-other-distributions-and-vendors).

This page is the reference for the Dockerfiles. To build and install a
package, [Packages](../docs/packages.md) is the shorter path.

## Build

From the top of a full clone (the package version comes from its git
history), for the running kernel, e.g. on RHEL 9:

```sh
docker build -f docker/rhel9/Dockerfile --build-arg KVER="$(uname -r)" \
    --output type=local,dest=out .
```

[Packages](../docs/packages.md#install) has the install command for each
distribution.

| Directory | Distribution | Default base image (each is pinned `@sha256:<digest>`) |
|---|---|---|
| `rhel9`, `rhel10` | RHEL 9 and 10 | `rockylinux/rockylinux:9`, `rockylinux/rockylinux:10` |
| `fedora44`, `fedora45` | Fedora 44 and 45 | `fedora:44`, `fedora:45` |
| `amazonlinux2023` | Amazon Linux 2023 | `amazonlinux:2023` |
| `azurelinux30` | Azure Linux 3.0 | `mcr.microsoft.com/azurelinux/base/core:3.0` |
| `sles16`, `sles161` | SLES 16 and 16.1 | `opensuse/leap:16.0`, `opensuse/leap:16.1` |
| `ubuntu2404`, `ubuntu2604` | Ubuntu 24.04 and 26.04 | `ubuntu:24.04`, `ubuntu:26.04` |
| `debian13` | Debian 13 | `debian:13` |

Every Dockerfile also fetches the kernel's own source for the private kernfs,
with [scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh), at the end of its
`kernel` stage; make then selects it (see
[Source selection](../docs/building.md#source-selection)). This adds a
140–360 MB download to each build, and on Fedora and Amazon Linux 2023, whose
source RPMs apply the distribution's patches in `%prep`, about 30 s and 2 GB
of temporary disk for `rpmbuild -bp`. The dnf rows check the signature of
every RPM they download, the kernel's source RPM and its packages, with
[scripts/check-rpm-signature.sh](../scripts/check-rpm-signature.sh)
([Distribution packages](../docs/security.md#distribution-packages)).

## Targets

- `packages` (the default) writes to the `--output` directory the binary
  package, the source package, the `make dist` source tarball and
  `buildinfo-<directory>.env`, the build record that the package also holds
  as `BUILDINFO`.
- `install-test` installs the kernel's packages (without their scripts) and
  then the new package in a fresh container of the same image. It checks the
  module's vermagic, that `modprobe` finds the module and that its symbols
  resolve against the kernel's `System.map` (where it is not a placeholder,
  as on Debian), then removes the package and checks that `modprobe` no
  longer finds the module. It loads nothing. `--output type=cacheonly` runs
  it without keeping an image:

  ```sh
  docker build -f docker/rhel9/Dockerfile --target install-test \
      --build-arg KVER="$(uname -r)" --output type=cacheonly .
  ```

- `module` writes only the `.ko` and its `buildinfo-<directory>.env`, built
  with `W=1`. `FORCE_TASK_MAP=1` and `FORCE_PMT_DVSEC=1` select the fallback
  paths, as with `make` ([Building](../docs/building.md#variables)).
- `test-host` is for maintainers; users do not need it. It writes the
  `module` target's `.ko` to `out/`, its build record as `buildinfo.env`, and
  the kernel's packages to `pkgs/` and their unpacked files to `stage/`.
  [tests/os-matrix/build.sh](../tests/os-matrix/build.sh) builds it for every
  row and repacks these as `.deb` files that boot the distribution's kernel
  on a test host
  ([Distribution kernel matrix](../docs/testing.md#distribution-kernel-matrix)).

## Build arguments

All are optional; set them with `--build-arg NAME=value`.

| Argument | Default | Purpose |
|---|---|---|
| `KVER` | the distribution's newest kernel | Kernel release as `uname -r` prints it, on every distribution. On SUSE, a `kernel-default` version-release works too. |
| `LINUX_REV` | the Makefile's | Upstream resctrl revision. |
| `LINUX_COMMIT` | the Makefile's | The commit `LINUX_REV` must resolve to. With the default `LINUX_REV` the sync fails on another commit; with a `LINUX_REV` you set, it is checked only if you set this too. |
| `RESCTRL_BUILD_VERSION` | from git | Package version. Required when the source has no full git history (a shallow clone, or a release's source archive: `1.2.3` for `v1.2.3`). |
| `RESCTRL_BUILD_REV` | from git | Source revision in the build record (`git describe --always --dirty`). Set it when the build context has no git metadata of its own, as in a linked worktree, whose `.git` names a directory outside it. |
| `SOURCE_DATE_EPOCH` | the commit time | Timestamp of the source tarball and packages. |
| `MAINTAINER` | the first [AUTHORS](../AUTHORS) entry | Package maintainer. |
| `BUILD_JOBS` | `nproc` | Compiler jobs. |
| `BASE_IMAGE` | the row's image, by digest | Another image of the same distribution, e.g. from a mirror. It replaces the pinned digest and is not checked; add `@sha256:<digest>` to pin it. |
| `FORCE_TASK_MAP`, `FORCE_PMT_DVSEC` | `0` | `module` target only, see above. |

Without `KVER`, the build resolves the newest kernel in the repositories (on
Ubuntu and Debian, the one that `linux-image-generic` or `linux-image-amd64`
depends on) once and then keeps it in the build cache: add `--no-cache` to
pick up a newer one. Distributions drop superseded kernels from their
repositories, so an older `KVER` can fail to download; update the kernel
first. Where the devel package is still there but the kernel's source is not,
`scripts/fetch-kernfs.sh` fails with a pointer to the distribution's archive.

## Proxies

Two clients reach the network, and each needs the proxy:

- **The Docker daemon** pulls the base image. It does not read your shell's
  `https_proxy`. Set its proxy in `/etc/docker/daemon.json` (Docker 23 and
  later) and restart Docker:

  ```json
  {
    "proxies": {
      "http-proxy": "http://proxy.example.com:3128",
      "https-proxy": "http://proxy.example.com:3128",
      "no-proxy": "localhost,127.0.0.0/8"
    }
  }
  ```

  Or set `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` with `Environment=`
  lines in a systemd drop-in, such as
  `/etc/systemd/system/docker.service.d/http-proxy.conf`, then run
  `systemctl daemon-reload` and `systemctl restart docker`.
- **The build's `RUN` steps** run the package manager, download the kernel's
  source and fetch the upstream files from GitHub. `http_proxy`,
  `https_proxy` and `no_proxy` are predefined build arguments. Pass them with
  `--build-arg https_proxy` etc., which takes the value from the environment,
  or set `proxies` in `~/.docker/config.json`, which Docker passes to every
  build. Docker leaves them out of the image history.

Check each:

```sh
docker info | grep -i proxy                       # the daemon's proxy
docker pull rockylinux:9                          # the daemon reaches the registry
curl -sSI -x "$https_proxy" https://github.com    # the proxy works from this host
```

| Error | Cause |
|---|---|
| `failed to fetch anonymous token … proxyconnect tcp: … i/o timeout` while loading the base image's metadata | The daemon's proxy is wrong or unreachable |
| `Curl error (28): Timeout was reached`, or `Could not resolve host`, in a `RUN dnf`, `apt-get` or `zypper` step | The build has no proxy: pass the build arguments |

Without access to Docker Hub, take the base image from a mirror with
`--build-arg BASE_IMAGE=<mirror>/rockylinux/rockylinux:9`. Or copy it from a
machine that has access: run
`docker save rockylinux/rockylinux:9 | gzip > rockylinux9.tar.gz`
there, and `docker load < rockylinux9.tar.gz` here. The build still needs the
distribution's package repositories and GitHub, or mirrors of them.

## Notes

- **Proxy.** See [Proxies](#proxies).
- **Build context.** [.dockerignore](../.dockerignore) leaves out the host's
  build state and output (`.cache`, `upstream`, `out`, objects), so a host
  `make` does not affect the build. It keeps `.git` for the version.
- **Cache.** The upstream Linux files are fetched into a BuildKit cache mount
  that all rows share; `docker builder prune` removes it with the rest of the
  build cache. A `--no-cache` build, as CI's, starts with it empty. The
  kernel's source is not cached: every build that runs the `kernel` stage
  downloads it again.
- **Podman** is untested. `podman build` takes the same options, but needs
  `RUN` heredocs, which Buildah supports since 1.33.
- **x86-64 only**, as the module.
- **Consistency.** `make test` checks every Dockerfile against its row in
  `packaging/targets.sh` and requires all stages except the `kernel` stage to
  be the same in every Dockerfile. Change them all together.
- **CI** builds these files: the `module` target, and the `install-test` and
  `packages` targets, of each row (see [CI and releases](../docs/ci.md#how-ci-builds-a-row)).
  None of them depends on the `test-host` stages, so CI never builds them.

# SPDX-License-Identifier: GPL-2.0
# resctrl-build packages for Ubuntu 26.04 (row ubuntu2604 of packaging/targets.sh).
# From the top of a resctrl-build clone (BuildKit: Docker >= 23):
#   docker build -f docker/ubuntu2604/Dockerfile --build-arg KVER="$(uname -r)" \
#       --output type=local,dest=out .
#   sudo apt install ./out/resctrl-modules-"$(uname -r)"_*_amd64.deb
# Targets: packages (default) writes the packages, the source and
# buildinfo-ubuntu2604.env; install-test installs and removes the package in a
# fresh container; module writes only the .ko (FORCE_* exercise fallbacks).
# test-host writes the .ko, the build record, the kernel's packages and their
# unpacked files for the test-host matrix (tests/os-matrix; maintainers only).
# Build arguments, all optional:
#   KVER                   kernel release (uname -r); default the one that
#                          linux-image-generic depends on, resolved once and
#                          then cached
#   LINUX_REV              upstream resctrl revision; default the Makefile's
#   LINUX_COMMIT           expected commit of LINUX_REV; default the Makefile's
#   RESCTRL_BUILD_VERSION  package version; default packaging/version.sh,
#                          which needs the clone's full history
#   RESCTRL_BUILD_REV      source revision for the build record; default
#                          git describe of the clone
#   SOURCE_DATE_EPOCH      default the commit time
#   MAINTAINER             default the first AUTHORS entry
#   BUILD_JOBS             default nproc
#   BASE_IMAGE             default ubuntu:26.04@sha256:d66b366dac61b575bee2aef07e9c26e8070096fbe84a3d4d3eb0da069b5d76db
ARG BASE_IMAGE=ubuntu:26.04@sha256:d66b366dac61b575bee2aef07e9c26e8070096fbe84a3d4d3eb0da069b5d76db

FROM ${BASE_IMAGE} AS kernel
ARG BASE_IMAGE
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
ENV LABEL=ubuntu2604 IMAGE=${BASE_IMAGE} PACK=official DEBIAN_FRONTEND=noninteractive
WORKDIR /w
RUN printf 'Acquire::Retries "5";\nAPT::Update::Error-Mode "any";\n' > /etc/apt/apt.conf.d/80resctrl-build
RUN apt-get update && apt-get -y upgrade
# apt-get update only warns when a download fails, then works from stale lists.

RUN apt-get update && apt-get install -y --no-install-recommends build-essential bc bison \
	flex libelf-dev libssl-dev python3 git patch kmod cpio ca-certificates dpkg-dev debhelper
ARG KVER
# Download the kernel's packages for the install test and install its headers.
RUN <<'EOF'
apt-get update
kver=${KVER:-$(apt-cache depends linux-image-generic |
	sed -n 's/^ *Depends: linux-image-\([0-9].*\)$/\1/p' | head -1)}
[[ -n $kver ]] || { echo 'no kernel behind linux-image-generic' >&2; exit 1; }
apt-get install -y --no-install-recommends "linux-headers-$kver"
want=("linux-image-$kver")
if apt-cache show "linux-modules-extra-$kver" >/dev/null 2>&1; then
	want+=("linux-modules-extra-$kver")
fi
# Keep every package of this kernel that apt picks, such as linux-main-modules-zfs-<kver>.
mkdir -p /w/pkgs/apt/partial
apt-get install -y --no-install-recommends --download-only --reinstall \
	-o Dir::Cache::archives=/w/pkgs/apt "${want[@]}"
mv /w/pkgs/apt/*"$kver"*.deb /w/pkgs/
rm -rf /w/pkgs/apt
# The release and modules directory as the kernel packages install them.
read -ra found < <(for f in /w/pkgs/*.deb; do dpkg-deb -c "$f"; done | awk '{ print $NF }' |
	sed -nE 's,^\.((/usr)?/lib/modules)/([^/]+)/modules\.builtin$,\3 \1,p' | sort -u | xargs)
(( ${#found[@]} == 2 )) || { echo "expected one kernel in the packages: ${found[*]}" >&2; exit 1; }
kdir=/usr/src/linux-headers-${found[0]}
[[ -f $kdir/Module.symvers ]] || { echo "no $kdir/Module.symvers" >&2; exit 1; }
printf 'KVER=%q\nKDIR=%q\nMODDIR=%q\n' "${found[0]}" "$kdir" "${found[1]}" > /w/kernel.env
EOF
# The private kernfs comes from this kernel's own source (docs/building.md,
# Source selection).
COPY scripts/fetch-kernfs.sh scripts/manifest.txt /w/src/scripts/
RUN . /w/kernel.env && bash /w/src/scripts/fetch-kernfs.sh apt "$KVER"

FROM kernel AS source
COPY . /w/src
WORKDIR /w/src
# Synchronize and build as an unprivileged user. Only the package installs of
# the kernel stage and the install test need root.
RUN mkdir -p /w/src/.cache/linux && chown 1000:1000 /w && chown -R 1000:1000 /w/src
USER 1000:1000
ARG LINUX_REV
ARG LINUX_COMMIT
RUN --mount=type=cache,id=resctrl-build-linux-1000,target=/w/src/.cache/linux,uid=1000,gid=1000 \
	. /w/kernel.env && make sync KDIR="$KDIR"

FROM source AS build
ARG RESCTRL_BUILD_VERSION
ARG RESCTRL_BUILD_REV
ARG SOURCE_DATE_EPOCH
ARG MAINTAINER
ARG BUILD_JOBS
RUN <<'EOF'
set -a
. /w/kernel.env
RESCTRL_MODNAME=$(sed -n 's/^RESCTRL_MODNAME ?= //p' Makefile)
PKG_VERSION=${RESCTRL_BUILD_VERSION:-}
if [[ -z $PKG_VERSION ]]; then
	PKG_VERSION=$(bash packaging/version.sh .) ||
		{ echo 'Without full git history, set --build-arg RESCTRL_BUILD_VERSION' >&2; exit 1; }
fi
RESCTRL_BUILD_COMMIT=$(git rev-parse -q --verify HEAD 2>/dev/null || echo unknown)
SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(git show -s --format=%ct HEAD 2>/dev/null || date +%s)}
MAINTAINER=${MAINTAINER:-$(sed -n 1p AUTHORS)}
bash packaging/buildinfo.sh apt /w/pkgs > /w/buildinfo.env
bash packaging/build-package.sh apt
echo BUILD=ok >> /w/buildinfo.env
EOF

FROM source AS module-build
ARG FORCE_TASK_MAP=0
ARG FORCE_PMT_DVSEC=0
ARG BUILD_JOBS
ARG RESCTRL_BUILD_REV
RUN <<'EOF'
set -a
. /w/kernel.env
RESCTRL_MODNAME=$(sed -n 's/^RESCTRL_MODNAME ?= //p' Makefile)
bash packaging/buildinfo.sh apt /w/pkgs > /w/buildinfo.env
make KDIR="$KDIR" -j"${BUILD_JOBS:-$(nproc)}" W=1 RESCTRL_MODNAME="$RESCTRL_MODNAME" \
	FORCE_TASK_MAP="$FORCE_TASK_MAP" FORCE_PMT_DVSEC="$FORCE_PMT_DVSEC"
mkdir -p /w/out
cp "$RESCTRL_MODNAME.ko" /w/out/
echo BUILD=ok >> /w/buildinfo.env
EOF

FROM ${BASE_IMAGE} AS install-test
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
COPY --from=build /w/pkgs /w/pkgs
COPY --from=build /w/packages /w/packages
COPY --from=build /w/buildinfo.env /w/src/packaging/install-test.sh /w/
RUN bash /w/install-test.sh apt

FROM scratch AS module
COPY --from=module-build /w/out/ /
COPY --from=module-build /w/buildinfo.env /buildinfo-ubuntu2604.env

FROM module-build AS test-host-build
# The kernel's packages unpacked, which tests/os-matrix/package.sh repacks for
# the test host.
RUN <<'EOF'
mkdir -p /w/stage
for f in /w/pkgs/*; do
	case $f in
	*.rpm) (cd /w/stage && rpm2cpio "$f" | cpio -idm --quiet) ;;
	*.deb) dpkg-deb -x "$f" /w/stage ;;
	esac
done
EOF

FROM scratch AS test-host
COPY --from=test-host-build /w/out/ /out/
COPY --from=test-host-build /w/pkgs/ /pkgs/
COPY --from=test-host-build /w/stage/ /stage/
COPY --from=test-host-build /w/buildinfo.env /buildinfo.env

FROM scratch AS packages
COPY --from=build /w/packages/ /
COPY --from=build /w/buildinfo.env /buildinfo-ubuntu2604.env

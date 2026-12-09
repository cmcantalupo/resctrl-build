# SPDX-License-Identifier: GPL-2.0
# shellcheck shell=bash
# Target OS rows, sourced by tests/os-matrix/build.sh and tests/ci/build.sh;
# tests/ci/changes.py keeps the same labels in this order.
# label|image|package family|meta package|test-host packaging (see
# tests/os-matrix/package.sh)
# Every row takes kernfs from its kernel's own source, through
# scripts/fetch-kernfs.sh <package family>.
# shellcheck disable=SC2034  # read by the sourcing script
rows=(
	"rhel9|rockylinux/rockylinux:9@sha256:bb5755f96bec05ff26165e779ec843d7167544be9e50770508f307019a6d05c4|dnf||repack"
	"rhel10|rockylinux/rockylinux:10@sha256:d24beedc58f79b9e0e9289fedaa4fcbcbe692b1438883a86f177fd7c51053ca8|dnf||repack"
	"ubuntu2404|ubuntu:24.04@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289|apt|linux-image-generic|official"
	"ubuntu2604|ubuntu:26.04@sha256:d66b366dac61b575bee2aef07e9c26e8070096fbe84a3d4d3eb0da069b5d76db|apt|linux-image-generic|official"
	"sles16|opensuse/leap:16.0@sha256:a4115e2f5aea9712a7c73974fd94000a034fc3051ef29b5f7722fbf04070dd9d|zypper||repack"
	"sles161|opensuse/leap:16.1@sha256:694ba6edced2678a4bee2842cd2fbf509381331b09772978582901086085f184|zypper||repack"
	"debian13|debian:13@sha256:9c6e381421d0f48d1b8133e573f33c185ee16cbf505eda9c4a8a4791b25ea8a6|apt|linux-image-amd64|repack"
	"amazonlinux2023|amazonlinux:2023@sha256:9cf762f5099b606bcd851391317af7cd75b11363c4816ebcb5e91292dd5736a7|dnf||repack"
	"fedora44|fedora:44@sha256:15da97ed9aa94dd3d92c3925eb89520f6c80e07ea7ee24cba848d1f8b6912b3e|dnf||repack"
	"fedora45|fedora:45@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c|dnf||repack"
	"azurelinux30|mcr.microsoft.com/azurelinux/base/core:3.0@sha256:a3546fb21809426d10585a238fcc3c702f5fb120738c2d528c03c4f311b800e7|tdnf||repack"
)

# SPDX-License-Identifier: GPL-2.0
# "make help" describes every variable and shows the sources make would use.
KDIR ?= /lib/modules/$(shell uname -r)/build
PYTHON ?= python3
# The module, and the base of its log prefix, debugfs directory, trace system
# and slab caches. A C identifier; Kbuild and packaging read this default.
RESCTRL_MODNAME ?= resctrl_compat
STUBS ?= 1
# 1: keep task CLOSID/RMID in an XArray even if task_struct has the fields.
FORCE_TASK_MAP ?= 0
# 1: find AET telemetry through PCI DVSEC even if the kernel has the PMT API.
FORCE_PMT_DVSEC ?= 0
# 0: never synchronize implicitly; build only from the last make sync.
AUTO_SYNC ?= 1
# Empty LINUX: fetch only the needed revisions from LINUX_URL into SOURCE_CACHE.
LINUX ?=
LINUX_URL ?= https://github.com/torvalds/linux.git
LINUX_REV ?= v7.3
# The commit LINUX_REV must resolve to; make sync fails on any other. Bump both.
LINUX_COMMIT ?= c03c1a14507dfaf8b856c2608f9ac216021fc222
# Empty: the target kernel's own source (make help); make fails without it.
KERNFS_REV ?=
SOURCE_CACHE ?= $(CURDIR)/.cache
# Empty: from git, see packaging/version.sh.
RESCTRL_BUILD_VERSION ?=
DIST_DIR ?= $(CURDIR)

ifneq ($(AUTO_SYNC),0)
ifneq ($(AUTO_SYNC),1)
$(error AUTO_SYNC must be 0 or 1)
endif
endif

# The script needs each origin: only command-line source variables can
# replace a valid earlier sync.
VARS := KDIR LINUX LINUX_URL LINUX_REV LINUX_COMMIT KERNFS_REV SOURCE_CACHE AUTO_SYNC \
	RESCTRL_MODNAME STUBS FORCE_TASK_MAP FORCE_PMT_DVSEC PYTHON \
	RESCTRL_BUILD_VERSION DIST_DIR
SELECT = $(PYTHON) "$(CURDIR)/scripts/select-source.py" $(1) "$(CURDIR)" \
	$(foreach v,$(VARS),"$(v)=$($(v))" "$(v):$(origin $(v))")

all:
	@$(call SELECT,auto)
	+$(PYTHON) "$(CURDIR)/scripts/check-source-state.py" build "$(CURDIR)" -- \
		$(MAKE) -C "$(KDIR)" M="$(CURDIR)" RESCTRL_BUILD_ROOT="$(CURDIR)" RESCTRL_MODNAME="$(RESCTRL_MODNAME)" \
		RESCTRL_BUILD_STUBS=$(STUBS) RESCTRL_BUILD_PYTHON="$(PYTHON)" \
		RESCTRL_BUILD_FORCE_TASK_MAP=$(FORCE_TASK_MAP) RESCTRL_BUILD_FORCE_PMT_DVSEC=$(FORCE_PMT_DVSEC) modules

dist:
	@$(call SELECT,auto)
	$(PYTHON) "$(CURDIR)/scripts/check-source-state.py" build "$(CURDIR)" -- \
		env RESCTRL_BUILD_PYTHON="$(PYTHON)" bash "$(CURDIR)/packaging/dist.sh" "$(CURDIR)" "$(DIST_DIR)" \
		"$(RESCTRL_BUILD_VERSION)"

clean:
	$(MAKE) -C "$(KDIR)" M="$(CURDIR)" RESCTRL_BUILD_ROOT="$(CURDIR)" RESCTRL_MODNAME="$(RESCTRL_MODNAME)" clean

test:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s tests/unit -p 'test_*.py'

sync:
	@$(call SELECT,sync)

help:
	@$(call SELECT,help)

test-source-sync: test

.PHONY: all clean dist help test sync test-source-sync

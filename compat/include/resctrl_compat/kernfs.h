/* SPDX-License-Identifier: GPL-2.0 */
#ifndef _RESCTRL_COMPAT_KERNFS_H
#define _RESCTRL_COMPAT_KERNFS_H

#include <linux/bug.h>
#include <resctrl_compat/linux/resctrl_compat_kernfs.h>

#ifndef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
/*
 * Unreachable on supported Intel CPUs: the two callers operate on AMD BMEC
 * files, and module init rejects BMEC when this API is missing. Source sync
 * checks that no other uses can silently bind to this stub. This is not an
 * implementation of visibility; unexpected use must be diagnosed.
 */
static inline void
resctrl_compat_kernfs_show(struct resctrl_compat_kernfs_node *kn, bool show)
{
	WARN_ON_ONCE(1);
}
#endif

#ifndef RESCTRL_COMPAT_HAVE_KERNFS_ROOT_TO_NODE
/* Linux fs/kernfs/dir.c; older kernfs exposes struct kernfs_root here. */
static inline struct resctrl_compat_kernfs_node *
resctrl_compat_kernfs_root_to_node(struct resctrl_compat_kernfs_root *root)
{
	return root->kn;
}
#endif

#endif

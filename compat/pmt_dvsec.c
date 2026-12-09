// SPDX-License-Identifier: GPL-2.0
/*
 * The PMT feature-group API for kernels without it (before v6.17 unless
 * backported). Intel telemetry DVSEC/VSEC capabilities in PCI config space
 * describe the AET regions; they are walked as drivers/platform/x86/intel/vsec.c
 * does, with exported PCI APIs only. The kernel's PMT telemetry driver may
 * already own the regions, so they are ioremap()ed but never requested.
 */
/* The force-included prelude already pulled in the kernel's default. */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/bitmap.h>
#include <linux/bits.h>
#include <linux/cpumask.h>
#include <linux/err.h>
#include <linux/intel_pmt_features.h>
#include <linux/intel_vsec.h>
#include <linux/io.h>
#include <linux/kref.h>
#include <linux/numa.h>
#include <linux/overflow.h>
#include <linux/pci.h>
#include <linux/slab.h>
#include <linux/topology.h>

/* Telemetry discovery entry, as decoded by drivers/platform/x86/intel/pmt/. */
#define RESCTRL_COMPAT_PMT_ACCESS(v)	((v) & GENMASK(3, 0))
#define RESCTRL_COMPAT_PMT_SIZE(v)		(((v) & GENMASK(27, 12)) >> 10)
#define RESCTRL_COMPAT_PMT_BIR(v)		((v) & GENMASK(2, 0))
#define RESCTRL_COMPAT_PMT_ADDRESS(v)	((v) & GENMASK(31, 3))
#define RESCTRL_COMPAT_PMT_ACCESS_BARID	2
#define RESCTRL_COMPAT_PMT_ACCESS_LOCAL	3

/*
 * Known Clearwater Forest and Diamond Rapids AET GUIDs. This path does not
 * parse firmware feature discovery: the counts below are fixed platform
 * values, not inferred from the XML's address-space capacity. DMR's documented
 * feature discovery reports 256 tracked RMIDs for both features. Firmware/SKU
 * variants with different capacities require the native PMT feature-group API.
 * CWF perf still needs opt-in (rdt=perf): its XML reserves 576 rows.
 * GUID recognition alone does not enable counters: the copied Linux AET
 * consumer must also have matching event descriptors, supplied by the source
 * baseline or the pending-upstream DMR patch.
 */
static const struct {
	u32 guid;
	enum pmt_feature_id feature;
	u32 num_rmids;
} resctrl_compat_pmt_guids[] = {
	{ 0x26696143, FEATURE_PER_RMID_ENERGY_TELEM, 576 },
	{ 0x26557651, FEATURE_PER_RMID_PERF_TELEM, 256 },
	{ 0x47903099, FEATURE_PER_RMID_ENERGY_TELEM, 256 },
	{ 0x1415910a, FEATURE_PER_RMID_PERF_TELEM, 256 },
};

struct resctrl_compat_pmt_walk {
	enum pmt_feature_id feature;
	struct pmt_feature_group *group;	/* NULL while counting */
	void __iomem **maps;
	int filled;
	int found;
	int error;
	/* Telemetry regions with a GUID that no AET feature here knows, from the counting pass. */
	unsigned int unknown;
	u32 first_unknown;
};

static u32 resctrl_compat_pmt_num_rmids(enum pmt_feature_id feature, u32 guid)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(resctrl_compat_pmt_guids); i++)
		if (resctrl_compat_pmt_guids[i].guid == guid &&
		    resctrl_compat_pmt_guids[i].feature == feature)
			return resctrl_compat_pmt_guids[i].num_rmids;
	return 0;
}

/* A GUID that is known for the other feature is not an unsupported platform. */
static bool resctrl_compat_pmt_guid_known(u32 guid)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(resctrl_compat_pmt_guids); i++)
		if (resctrl_compat_pmt_guids[i].guid == guid)
			return true;
	return false;
}

/* Validate the entire range before mapping either discovery or telemetry. */
static bool resctrl_compat_pmt_bar_address(struct pci_dev *pdev, int bar,
				      resource_size_t offset, resource_size_t size,
				      resource_size_t *base)
{
	resource_size_t start, length, last;

	if (bar < 0 || bar >= PCI_STD_NUM_BARS || !size ||
	    !(pci_resource_flags(pdev, bar) & IORESOURCE_MEM))
		return false;
	start = pci_resource_start(pdev, bar);
	length = pci_resource_len(pdev, bar);
	if (!start || offset >= length || size > length - offset ||
	    check_add_overflow(start, offset, base) ||
	    check_add_overflow(*base, size - 1, &last))
		return false;
	return true;
}

/* Kept apart from regions[].addr, which resctrl clears for regions it skips. */
static void __iomem **resctrl_compat_pmt_maps(struct pmt_feature_group *group)
{
	return (void __iomem **)((u8 *)group + struct_size(group, regions, group->count));
}

/*
 * Upstream gets the package from TPMI. Take the package of the CPUs in the
 * device's NUMA node when they all share one. Otherwise guess: the only
 * package, or with more, bus 0x80 and up is package 1 of two.
 */
static u8 resctrl_compat_pmt_package_id(struct pci_dev *pdev)
{
	int node = dev_to_node(&pdev->dev);
	unsigned int cpu;
	int package;

	if (node != NUMA_NO_NODE) {
		cpu = cpumask_first(cpumask_of_node(node));
		if (cpu < nr_cpu_ids) {
			package = topology_physical_package_id(cpu);
			for_each_cpu(cpu, cpumask_of_node(node))
				if (topology_physical_package_id(cpu) != package)
					goto fallback;
			return package;
		}
	}
fallback:
	if (topology_max_packages() == 1)
		return 0;
	return pdev->bus->number >= 0x80;
}

static void resctrl_compat_pmt_add_entry(struct resctrl_compat_pmt_walk *w, struct pci_dev *pdev,
					 void __iomem *table, int table_bar,
					 resource_size_t table_offset, u32 idx, u32 entry_size)
{
	void __iomem *entry = table + (size_t)idx * entry_size * sizeof(u32);
	u32 header = readl(entry);
	u32 guid = readl(entry + 4);
	u32 offset = readl(entry + 8);
	u32 size = RESCTRL_COMPAT_PMT_SIZE(header);
	struct telemetry_region *region;
	resource_size_t base, data_offset;
	u32 num_rmids;
	void __iomem *addr;

	if (w->error)
		return;
	num_rmids = resctrl_compat_pmt_num_rmids(w->feature, guid);
	if (!num_rmids) {
		/* Counted once, in the counting pass, so that the fill pass does not repeat it. */
		if (!w->group && !resctrl_compat_pmt_guid_known(guid)) {
			if (!w->unknown++)
				w->first_unknown = guid;
		}
		return;
	}

	switch (RESCTRL_COMPAT_PMT_ACCESS(header)) {
	case RESCTRL_COMPAT_PMT_ACCESS_LOCAL:
		if (RESCTRL_COMPAT_PMT_BIR(offset))
			return;
		/* The data follows this entry's slot in the discovery table. */
		if (check_add_overflow(table_offset,
				       (resource_size_t)(idx + 1) * entry_size * sizeof(u32),
				       &data_offset) ||
		    check_add_overflow(data_offset, (resource_size_t)offset, &data_offset) ||
		    !resctrl_compat_pmt_bar_address(pdev, table_bar, data_offset, size, &base))
			return;
		break;
	case RESCTRL_COMPAT_PMT_ACCESS_BARID:
		if (!resctrl_compat_pmt_bar_address(pdev, RESCTRL_COMPAT_PMT_BIR(offset),
						    RESCTRL_COMPAT_PMT_ADDRESS(offset), size,
						    &base))
			return;
		break;
	default:
		return;
	}

	if (!IS_ALIGNED(base, sizeof(u64)))
		return;
	/* Count only entries accepted by the same validation as the fill pass. */
	if (!w->group) {
		if (w->found == INT_MAX)
			w->error = -EOVERFLOW;
		else
			w->found++;
		return;
	}
	/* Enumeration is not a device-lifetime lock; refuse growth between passes. */
	if (w->filled >= w->group->count) {
		w->error = -EAGAIN;
		return;
	}
	addr = ioremap(base, size);
	if (!addr) {
		w->error = -ENOMEM;
		return;
	}
	region = &w->group->regions[w->filled];
	region->plat_info.package_id = resctrl_compat_pmt_package_id(pdev);
	region->addr = addr;
	region->size = size;
	region->guid = guid;
	region->num_rmids = num_rmids;
	w->maps[w->filled++] = addr;
}

static void resctrl_compat_pmt_walk_table(struct resctrl_compat_pmt_walk *w, struct pci_dev *pdev,
					  int pos)
{
	resource_size_t table_base, table_offset, table_size;
	u8 num_entries, entry_size;
	void __iomem *table;
	u32 tbl, i;
	int bar;

	if (w->error)
		return;
	if (pci_read_config_byte(pdev, pos + INTEL_DVSEC_ENTRIES, &num_entries) ||
	    pci_read_config_byte(pdev, pos + INTEL_DVSEC_SIZE, &entry_size) ||
	    pci_read_config_dword(pdev, pos + INTEL_DVSEC_TABLE, &tbl))
		return;
	bar = INTEL_DVSEC_TABLE_BAR(tbl);
	/* An entry holds at least {header, GUID, base offset}. */
	if (!num_entries || entry_size < 3)
		return;

	table_offset = INTEL_DVSEC_TABLE_OFFSET(tbl);
	table_size = (resource_size_t)num_entries * entry_size * sizeof(u32);
	if (!resctrl_compat_pmt_bar_address(pdev, bar, table_offset, table_size, &table_base))
		return;
	table = ioremap(table_base, table_size);
	if (!table) {
		w->error = -ENOMEM;
		return;
	}
	for (i = 0; i < num_entries && !w->error; i++)
		resctrl_compat_pmt_add_entry(w, pdev, table, bar, table_offset, i, entry_size);
	iounmap(table);
}

static void resctrl_compat_pmt_walk_dev(struct resctrl_compat_pmt_walk *w, struct pci_dev *pdev)
{
	DECLARE_BITMAP(seen, PCI_CFG_SPACE_EXP_SIZE / 4);
	u32 hdr1, hdr2;
	int pos = 0;

	/* A device behind an external-facing port can claim any capability. */
	if (w->error || pdev->untrusted)
		return;
	/*
	 * Each search is bounded, but a list that cycles through two matching
	 * capabilities would return them in turn forever.
	 */
	bitmap_zero(seen, PCI_CFG_SPACE_EXP_SIZE / 4);
	while ((pos = pci_find_next_ext_capability(pdev, pos, PCI_EXT_CAP_ID_DVSEC)) &&
	       !__test_and_set_bit(pos / 4, seen)) {
		if (pci_read_config_dword(pdev, pos + PCI_DVSEC_HEADER1, &hdr1) ||
		    pci_read_config_dword(pdev, pos + PCI_DVSEC_HEADER2, &hdr2))
			continue;
		if (PCI_DVSEC_HEADER1_VID(hdr1) == PCI_VENDOR_ID_INTEL &&
		    PCI_DVSEC_HEADER2_ID(hdr2) == VSEC_ID_TELEMETRY)
			resctrl_compat_pmt_walk_table(w, pdev, pos);
	}

	/* A VSEC's ID is defined by the device's vendor. */
	if (pdev->vendor != PCI_VENDOR_ID_INTEL)
		return;
	bitmap_zero(seen, PCI_CFG_SPACE_EXP_SIZE / 4);
	pos = 0;
	while ((pos = pci_find_next_ext_capability(pdev, pos, PCI_EXT_CAP_ID_VNDR)) &&
	       !__test_and_set_bit(pos / 4, seen)) {
		if (pci_read_config_dword(pdev, pos + PCI_VNDR_HEADER, &hdr1))
			continue;
		if (PCI_VNDR_HEADER_ID(hdr1) == VSEC_ID_TELEMETRY)
			resctrl_compat_pmt_walk_table(w, pdev, pos);
	}
}

static void resctrl_compat_pmt_release(struct kref *kref);

struct pmt_feature_group *resctrl_compat_pmt_get_regions_by_feature(enum pmt_feature_id id)
{
	struct resctrl_compat_pmt_walk w = { .feature = id };
	struct pci_dev *pdev = NULL;
	size_t size, maps_size;

	/* Count, then map into a group sized for what was counted. */
	for_each_pci_dev(pdev)
		resctrl_compat_pmt_walk_dev(&w, pdev);
	if (w.error)
		return ERR_PTR(w.error);
	if (!w.found) {
		/* An unsupported platform should not look like one without telemetry. */
		if (w.unknown)
			pr_info_once("no AET telemetry region recognized: skipped %u telemetry region(s) with GUIDs this PCI fallback does not know (first: %#x); a platform needs an entry in compat/pmt_dvsec.c or the kernel's PMT feature-group API\n",
				     w.unknown, w.first_unknown);
		return ERR_PTR(-ENOENT);
	}

	size = struct_size(w.group, regions, w.found);
	if (check_mul_overflow((size_t)w.found, sizeof(*w.maps), &maps_size) ||
	    check_add_overflow(size, maps_size, &size))
		return ERR_PTR(-EOVERFLOW);
	w.group = kzalloc(size, GFP_KERNEL);
	if (!w.group)
		return ERR_PTR(-ENOMEM);
	w.group->id = id;
	/* Keep the allocation count for release, including unfilled zeroed slots. */
	w.group->count = w.found;
	w.maps = resctrl_compat_pmt_maps(w.group);
	kref_init(&w.group->kref);
	for_each_pci_dev(pdev)
		resctrl_compat_pmt_walk_dev(&w, pdev);
	if (w.error || w.filled != w.found) {
		w.error = w.error ?: -EAGAIN;
		kref_put(&w.group->kref, resctrl_compat_pmt_release);
		return ERR_PTR(w.error);
	}
	return w.group;
}

static void resctrl_compat_pmt_release(struct kref *kref)
{
	struct pmt_feature_group *group = container_of(kref, struct pmt_feature_group, kref);
	void __iomem **maps = resctrl_compat_pmt_maps(group);
	int i;

	for (i = 0; i < group->count; i++)
		if (maps[i])
			iounmap(maps[i]);
	kfree(group);
}

void resctrl_compat_pmt_put_feature_group(struct pmt_feature_group *feature_group)
{
	kref_put(&feature_group->kref, resctrl_compat_pmt_release);
}

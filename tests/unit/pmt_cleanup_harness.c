// SPDX-License-Identifier: GPL-2.0
/* Acquisition and range-validation subsets of the pending PMT harness.
 * Real compat/pmt_dvsec.c, ordered API mocks: no hardware access or upstream
 * counter tests.
 */
#include <errno.h>
#include <limits.h>
#include <linux/pci_regs.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint64_t resource_size_t;

static const char *case_name;
static int variant;
#define CHECK(expr) do { \
	if (!(expr)) { \
		fprintf(stderr, "%s[%d]: %s:%d: %s\n", \
			case_name, variant, __FILE__, __LINE__, #expr); \
		exit(EXIT_FAILURE); \
	} \
} while (0)

#define __iomem
#define BIT(n) (1UL << (n))
#define GENMASK(h, l) ((~0UL << (l)) & (~0UL >> (sizeof(unsigned long) * CHAR_BIT - 1 - (h))))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define IS_ALIGNED(n, a) (((n) & ((a) - 1)) == 0)
#define check_add_overflow(a, b, out) __builtin_add_overflow(a, b, out)
#define check_mul_overflow(a, b, out) __builtin_mul_overflow(a, b, out)
#define container_of(p, type, member) ((type *)((char *)(p) - offsetof(type, member)))
#define ERR_PTR(error) ((void *)(intptr_t)(error))
#define GFP_KERNEL 0
#define IORESOURCE_MEM 0x00000200UL
#define IORESOURCE_IO 0x00000100UL
#define PCI_VENDOR_ID_INTEL 0x8086
#define BITS_PER_LONG (sizeof(long) * CHAR_BIT)
#define DECLARE_BITMAP(name, bits) unsigned long name[((bits) + BITS_PER_LONG - 1) / BITS_PER_LONG]
#define bitmap_zero(map, bits) memset((map), 0, ((bits) + BITS_PER_LONG - 1) / BITS_PER_LONG * sizeof(long))

static inline bool __test_and_set_bit(unsigned long bit, unsigned long *map)
{
	unsigned long mask = 1UL << (bit % BITS_PER_LONG);
	bool old = map[bit / BITS_PER_LONG] & mask;

	map[bit / BITS_PER_LONG] |= mask;
	return old;
}

/* Saturating kernel struct_size semantics, including the allocation tail. */
static size_t mock_struct_size(size_t base, size_t element, size_t count)
{
	size_t tail, total;

	if (check_mul_overflow(element, count, &tail) ||
	    check_add_overflow(base, tail, &total))
		return SIZE_MAX;
	return total;
}
#define struct_size(p, member, count) \
	mock_struct_size(sizeof(*(p)), sizeof((p)->member[0]), (count))

struct kref { int refs; };
#include "pmt_abi.h"

enum { DEVICES = 2, CAP_POS = 0x100, VSEC_POS = 0x140,
	TABLE_OFFSET = 0x100, DATA_OFFSET = 0x200, MAPS = 16, NODES = 3, CPUS = 4 };
#define NUMA_NO_NODE (-1)
#define nr_cpu_ids CPUS
struct cpumask { unsigned long bits; };
struct device { int numa_node; };
struct pci_bus { unsigned int number; };
struct mock_bar { resource_size_t start, length; unsigned long flags; };
struct mock_cap { int pos, id; };
struct pci_dev {
	u16 vendor;
	unsigned int untrusted:1;
	/* Nonzero: caps[0] and caps[1] form a cycle for caps[0]'s ID; counts searches. */
	int cycle;
	struct device dev;
	struct pci_bus *bus;
	struct mock_bar bars[PCI_STD_NUM_BARS];
	u8 config[4096];
	struct mock_cap caps[3];
	u32 table[32];
	int refs, fail_config;
};
struct mock_map {
	void *addr;
	resource_size_t base, size;
	bool live, table;
};
static struct {
	struct pci_dev devices[DEVICES];
	struct pci_bus buses[DEVICES];
	struct cpumask node_cpus[NODES];
	int cpu_package[CPUS];
	unsigned int packages;
	int passes, cursor, config_reads;
	unsigned int pass_devices[2];
	struct mock_map maps[MAPS];
	int map_calls, mapped, unmapped, fail_map;
	int alloc_calls, allocations, frees;
	bool fail_alloc;
	void *allocation;
	size_t allocation_size;
} mock;

#define pci_resource_start(pdev, bar) ((pdev)->bars[bar].start)
#define pci_resource_len(pdev, bar) ((pdev)->bars[bar].length)
#define pci_resource_flags(pdev, bar) ((pdev)->bars[bar].flags)

static int dev_to_node(struct device *dev)
{
	return dev->numa_node;
}

static const struct cpumask *cpumask_of_node(int node)
{
	CHECK(node >= 0 && node < NODES);
	return &mock.node_cpus[node];
}

static unsigned int cpumask_first(const struct cpumask *mask)
{
	return mask->bits ? (unsigned int)__builtin_ctzl(mask->bits) : nr_cpu_ids;
}

static unsigned int cpumask_next(unsigned int cpu, const struct cpumask *mask)
{
	unsigned long rest = mask->bits & ~0UL << (cpu + 1);

	return rest ? (unsigned int)__builtin_ctzl(rest) : nr_cpu_ids;
}

#define for_each_cpu(cpu, mask) \
	for ((cpu) = cpumask_first(mask); (cpu) < nr_cpu_ids; (cpu) = cpumask_next((cpu), (mask)))

static int topology_physical_package_id(unsigned int cpu)
{
	CHECK(cpu < nr_cpu_ids);
	return mock.cpu_package[cpu];
}

static unsigned int topology_max_packages(void)
{
	return mock.packages;
}

/* Like pci_get_device(), advancing drops the previous reference, even at EOF. */
static struct pci_dev *mock_pci_next(struct pci_dev *previous)
{
	if (!previous) {
		CHECK(mock.passes < 2);
		mock.passes++;
		mock.cursor = 0;
	} else {
		CHECK(previous->refs == 1);
		previous->refs--;
	}
	while (mock.cursor < DEVICES) {
		int index = mock.cursor++;

		if (mock.pass_devices[mock.passes - 1] & BIT(index)) {
			mock.devices[index].refs++;
			return &mock.devices[index];
		}
	}
	return NULL;
}
#define for_each_pci_dev(pdev) \
	for ((pdev) = mock_pci_next(NULL); (pdev); (pdev) = mock_pci_next(pdev))

static int pci_find_next_ext_capability(struct pci_dev *pdev, int pos, int id)
{
	if (pdev->cycle && id == pdev->caps[0].id) {
		CHECK(++pdev->cycle < 64);
		return pdev->caps[pos == pdev->caps[0].pos].pos;
	}
	for (size_t i = 0; i < ARRAY_SIZE(pdev->caps); i++)
		if (pdev->caps[i].id == id && pdev->caps[i].pos > pos)
			return pdev->caps[i].pos;
	return 0;
}

static int pci_read_config_byte(struct pci_dev *pdev, int pos, u8 *value)
{
	CHECK(pos >= 0 && pos < (int)sizeof(pdev->config));
	mock.config_reads++;
	if (pos == pdev->fail_config) {
		/* Deliberately leave a plausible value: callers must check status. */
		*value = pdev->config[pos];
		return -EIO;
	}
	*value = pdev->config[pos];
	return 0;
}

static int pci_read_config_dword(struct pci_dev *pdev, int pos, u32 *value)
{
	CHECK(pos >= 0 && pos + 4 <= (int)sizeof(pdev->config));
	mock.config_reads++;
	memcpy(value, pdev->config + pos, sizeof(*value));
	if (pos == pdev->fail_config)
		return -EIO;
	return 0;
}

static u32 readl(const void *addr)
{
	u32 value;

	memcpy(&value, addr, sizeof(value));
	return value;
}

static void *ioremap(resource_size_t base, resource_size_t size)
{
	struct mock_map *map;

	CHECK(size && size <= 0x20000);
	mock.map_calls++;
	if (mock.map_calls == mock.fail_map)
		return NULL;
	CHECK(mock.mapped < MAPS);
	map = &mock.maps[mock.mapped++];
	*map = (struct mock_map){ .addr = calloc(1, size), .base = base,
		.size = size, .live = true };
	CHECK(map->addr);
	for (int i = 0; i < DEVICES; i++) {
		struct pci_dev *pdev = &mock.devices[i];

		if (base == pdev->bars[0].start + TABLE_OFFSET) {
			CHECK(size <= sizeof(pdev->table));
			memcpy(map->addr, pdev->table, size);
			map->table = true;
		}
	}
	return map->addr;
}

static void iounmap(void *addr)
{
	for (int i = 0; i < mock.mapped; i++) {
		struct mock_map *map = &mock.maps[i];

		if (map->addr == addr) {
			CHECK(map->live);
			map->live = false;
			mock.unmapped++;
			/* Retain storage until case end to detect duplicate unmaps. */
			return;
		}
	}
	CHECK(false);
}

static void *kzalloc(size_t size, int flags)
{
	CHECK(flags == GFP_KERNEL && !mock.allocation);
	mock.alloc_calls++;
	if (mock.fail_alloc)
		return NULL;
	mock.allocation = calloc(1, size);
	CHECK(mock.allocation);
	mock.allocation_size = size;
	mock.allocations++;
	return mock.allocation;
}

static void kfree(void *allocation)
{
	CHECK(allocation && allocation == mock.allocation);
	CHECK(mock.mapped == mock.unmapped);
	mock.frees++;
	free(allocation);
	mock.allocation = NULL;
}

static void kref_init(struct kref *ref)
{
	ref->refs = 1;
}

static void kref_put(struct kref *ref, void (*release)(struct kref *))
{
	CHECK(ref->refs > 0);
	if (!--ref->refs)
		release(ref);
}

/* Only production's signed ARRAY_SIZE loop is exempt from this diagnostic. */
static char mock_log[512];
static int mock_logs;
/* Like the kernel's: formatted once per call site, so a repeat records nothing. */
#define pr_info_once(fmt, ...) do { \
	static bool once; \
	if (!once) { \
		once = true; \
		mock_logs++; \
		snprintf(mock_log, sizeof(mock_log), fmt, ##__VA_ARGS__); \
	} \
} while (0)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsign-compare"
#include "pmt_dvsec.c"
#pragma GCC diagnostic pop

static void config_dword(struct pci_dev *pdev, int pos, u32 value)
{
	CHECK(pos >= 0 && pos + 4 <= (int)sizeof(pdev->config));
	memcpy(pdev->config + pos, &value, sizeof(value));
}

static void table_header(struct pci_dev *pdev, int pos)
{
	pdev->config[pos + INTEL_DVSEC_ENTRIES] = 1;
	pdev->config[pos + INTEL_DVSEC_SIZE] = PMT_DISC_DWORDS;
	config_dword(pdev, pos + INTEL_DVSEC_TABLE, TABLE_OFFSET);
}

static void entry(u32 *words, bool perf, u32 access, u32 offset)
{
	/* Existing CWF discovery fixtures, not a new firmware capacity calculation. */
	words[0] = ((perf ? 32280U : 9240U) << 10) | access;
	words[1] = perf ? 0x26557651 : 0x26696143;
	words[2] = offset;
}

static void setup(void)
{
	mock.pass_devices[0] = mock.pass_devices[1] = BIT(0) | BIT(1);
	mock.packages = DEVICES;
	for (int i = 0; i < DEVICES; i++) {
		struct pci_dev *pdev = &mock.devices[i];

		/* Node i holds CPU i, in package i. */
		mock.node_cpus[i].bits = BIT(i);
		mock.cpu_package[i] = i;
		pdev->dev.numa_node = i;
		pdev->vendor = PCI_VENDOR_ID_INTEL;
		pdev->fail_config = -1;
		pdev->bus = &mock.buses[i];
		pdev->bus->number = i ? 0x80 : 0;
		pdev->caps[0] = (struct mock_cap){ CAP_POS, PCI_EXT_CAP_ID_DVSEC };
		pdev->bars[0] = (struct mock_bar){ 0x100000 + (u64)i * 0x1000000, 0x20000, IORESOURCE_MEM };
		pdev->bars[1] = (struct mock_bar){ 0x200000 + (u64)i * 0x1000000, 0x20000, IORESOURCE_MEM };
		config_dword(pdev, CAP_POS + PCI_DVSEC_HEADER1, PCI_VENDOR_ID_INTEL);
		config_dword(pdev, CAP_POS + PCI_DVSEC_HEADER2, VSEC_ID_TELEMETRY);
		config_dword(pdev, VSEC_POS + PCI_VNDR_HEADER, VSEC_ID_TELEMETRY);
		table_header(pdev, CAP_POS);
		table_header(pdev, VSEC_POS);
		entry(pdev->table, false, RESCTRL_COMPAT_PMT_ACCESS_BARID, DATA_OFFSET | 1);
	}
}

static void balanced(void)
{
	CHECK(mock.mapped == mock.unmapped);
	CHECK(mock.allocations == mock.frees && !mock.allocation);
	for (int i = 0; i < DEVICES; i++)
		CHECK(!mock.devices[i].refs);
	for (int i = 0; i < mock.mapped; i++) {
		CHECK(!mock.maps[i].live);
		free(mock.maps[i].addr);
	}
}

static void expect_error(int error)
{
	CHECK(resctrl_compat_pmt_get_regions_by_feature(FEATURE_PER_RMID_ENERGY_TELEM) ==
	      ERR_PTR(error));
}

static void test_lifecycle(void)
{
	enum pmt_feature_id feature = variant ? FEATURE_PER_RMID_PERF_TELEM : FEATURE_PER_RMID_ENERGY_TELEM;
	struct pmt_feature_group *group;
	void **maps;

	for (int i = 0; i < DEVICES; i++)
		entry(mock.devices[i].table, variant, RESCTRL_COMPAT_PMT_ACCESS_BARID,
		      DATA_OFFSET | 1);
	group = resctrl_compat_pmt_get_regions_by_feature(feature);
	CHECK(group == mock.allocation && group);
	CHECK(mock.passes == 2 && mock.allocations == 1);
	CHECK(group->id == feature && group->count == DEVICES && group->kref.refs == 1);
	CHECK(mock.allocation_size == sizeof(*group) + DEVICES * (sizeof(group->regions[0]) + sizeof(void *)));
	maps = resctrl_compat_pmt_maps(group);
	CHECK((char *)(maps + DEVICES) == (char *)group + mock.allocation_size);
	for (int i = 0; i < DEVICES; i++) {
		struct telemetry_region *region = &group->regions[i];

		/* The package of the device's node. */
		CHECK(region->plat_info.package_id == i);
		CHECK(region->guid == (variant ? 0x26557651U : 0x26696143U));
		CHECK(region->size == (variant ? 32280U : 9240U));
		CHECK(region->num_rmids == (variant ? 256U : 576U));
		CHECK(region->addr && maps[i] == region->addr);
		/* Upstream may skip a region and clear its public address. */
		region->addr = NULL;
	}
	CHECK(mock.map_calls == 6 && mock.unmapped == 4);
	group->kref.refs++;
	resctrl_compat_pmt_put_feature_group(group);
	CHECK(!mock.frees && mock.unmapped == 4);
	resctrl_compat_pmt_put_feature_group(group);
	CHECK(mock.frees == 1 && mock.unmapped == 6);
}

static void test_empty(void)
{
	if (!variant)
		mock.pass_devices[0] = 0;
	CHECK(resctrl_compat_pmt_get_regions_by_feature(variant ? FEATURE_INVALID : FEATURE_PER_RMID_ENERGY_TELEM) == ERR_PTR(-ENOENT));
	CHECK(mock.passes == 1 && !mock.alloc_calls);
	CHECK(mock.map_calls == (variant ? 2 : 0));
}

/*
 * An unsupported platform must be visible: when no region of the requested
 * feature is recognized, the telemetry regions with unknown GUIDs are logged
 * once. A GUID that is known for the other feature is not unknown.
 */
static void test_unknown(void)
{
	struct pmt_feature_group *group;
	const u32 unknown = 0x12345678;

	switch (variant) {
	case 0:	/* Only unknown GUIDs. */
		for (int i = 0; i < DEVICES; i++)
			mock.devices[i].table[1] = unknown;
		expect_error(-ENOENT);
		CHECK(mock.passes == 1 && !mock.alloc_calls && mock.map_calls == 2);
		CHECK(mock_logs == 1);
		CHECK(strstr(mock_log, "skipped 2 telemetry region(s)"));
		CHECK(strstr(mock_log, "(first: 0x12345678)"));
		/* Once per module load, not once per attempt. */
		expect_error(-ENOENT);
		CHECK(mock_logs == 1);
		break;
	case 1:	/* The perf GUID, asked for energy: known, so not an unsupported platform. */
		for (int i = 0; i < DEVICES; i++)
			entry(mock.devices[i].table, true, RESCTRL_COMPAT_PMT_ACCESS_BARID,
			      DATA_OFFSET | 1);
		expect_error(-ENOENT);
		CHECK(!mock_logs);
		break;
	case 2:	/* One unknown and one recognized region: found, nothing logged. */
		mock.devices[0].table[1] = unknown;
		group = resctrl_compat_pmt_get_regions_by_feature(FEATURE_PER_RMID_ENERGY_TELEM);
		CHECK(group && group == mock.allocation && group->count == 1);
		CHECK(!mock_logs);
		resctrl_compat_pmt_put_feature_group(group);
		break;
	default: /* An unknown GUID on a region whose layout would be rejected is still unknown. */
		mock.devices[0].table[1] = unknown;
		mock.devices[1].table[1] = unknown + 1;
		mock.devices[1].bars[1].flags = IORESOURCE_IO;
		expect_error(-ENOENT);
		CHECK(mock_logs == 1 && strstr(mock_log, "skipped 2 telemetry region(s)"));
		CHECK(strstr(mock_log, "(first: 0x12345678)"));
		break;
	}
}

static void test_allocation(void)
{
	mock.fail_alloc = true;
	expect_error(-ENOMEM);
	CHECK(mock.passes == 1 && mock.alloc_calls == 1 && !mock.allocations);
	CHECK(mock.map_calls == 2 && mock.unmapped == 2);
}

static void test_mapping(void)
{
	mock.fail_map = variant + 1;
	expect_error(-ENOMEM);
	CHECK(mock.map_calls == mock.fail_map);
	CHECK(mock.mapped == mock.fail_map - 1);
	CHECK(mock.passes == (variant < 2 ? 1 : 2));
	CHECK(mock.allocations == (variant < 2 ? 0 : 1));
}

static void test_enumeration(void)
{
	int data_maps = 0;

	if (!variant)
		mock.pass_devices[0] = BIT(0);
	else
		mock.pass_devices[1] = variant == 1 ? BIT(0) : 0;
	expect_error(-EAGAIN);
	CHECK(mock.passes == 2 && mock.allocations == 1);
	/* Growth is rejected before mapping extra data; shrink frees the first. */
	CHECK(mock.map_calls == (variant == 2 ? 2 : 4));
	for (int i = 0; i < mock.mapped; i++)
		data_maps += !mock.maps[i].table;
	CHECK(data_maps == (variant == 2 ? 0 : 1));
}

static void test_access(void)
{
	struct pmt_feature_group *group;
	u32 access = variant == 2 ? 0 : RESCTRL_COMPAT_PMT_ACCESS_LOCAL;

	for (int i = 0; i < DEVICES; i++)
		entry(mock.devices[i].table, false, access, DATA_OFFSET | (variant == 1));
	if (variant) {
		expect_error(-ENOENT);
		CHECK(!mock.alloc_calls && mock.map_calls == 2);
		return;
	}
	group = resctrl_compat_pmt_get_regions_by_feature(FEATURE_PER_RMID_ENERGY_TELEM);
	CHECK(group == mock.allocation && group && group->count == DEVICES);
	resctrl_compat_pmt_put_feature_group(group);
}

static void test_bars(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	struct mock_bar *bar = &pdev->bars[0];
	resource_size_t base;

	CHECK(resctrl_compat_pmt_bar_address(pdev, 0, 0, bar->length, &base));
	CHECK(base == bar->start);
	CHECK(resctrl_compat_pmt_bar_address(pdev, 0, bar->length - 8, 8, &base));
	CHECK(base == bar->start + bar->length - 8);
	CHECK(!resctrl_compat_pmt_bar_address(pdev, -1, 0, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, PCI_STD_NUM_BARS, 0, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 2, 0, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 0, 0, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, bar->length, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, bar->length - 8, 9, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, UINT64_MAX, 8, &base));
	bar->flags = IORESOURCE_IO;
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 0, 8, &base));
	bar->flags = IORESOURCE_MEM;
	bar->start = 0;
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 0, 8, &base));
	bar->start = 0x1000;
	bar->length = 0;
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 0, 8, &base));
	bar->start = UINT64_MAX - 7;
	bar->length = 32;
	CHECK(resctrl_compat_pmt_bar_address(pdev, 0, 0, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 8, 8, &base));
	CHECK(!resctrl_compat_pmt_bar_address(pdev, 0, 0, 9, &base));
	CHECK(!mock.map_calls);
}

static void test_entry(bool local)
{
	struct pci_dev *pdev = &mock.devices[0];
	enum pmt_feature_id feature = FEATURE_PER_RMID_ENERGY_TELEM;
	u32 words[16] = { 0 }, index = local ? 1 : 0, stride = PMT_DISC_DWORDS;
	u32 *slot = words + index * stride;
	resource_size_t table_offset = TABLE_OFFSET, expected;
	struct mock_bar *bar = &pdev->bars[local ? 0 : 1];
	u32 bytes = 9240;
	bool valid = variant == 0;

	entry(slot, false,
	      local ? RESCTRL_COMPAT_PMT_ACCESS_LOCAL : RESCTRL_COMPAT_PMT_ACCESS_BARID,
	      DATA_OFFSET | (local ? 0 : 1));
	expected = bar->start + DATA_OFFSET;
	if (local) {
		expected += table_offset + (index + 1) * stride * sizeof(u32);
		switch (variant) {
		case 0: break;
		case 1: slot[2] |= 1; break;
		case 2: bar->length = expected - bar->start + bytes - 1; break;
		case 3: stride = 3; index = 0;
			entry(words, false, RESCTRL_COMPAT_PMT_ACCESS_LOCAL, DATA_OFFSET); break;
		case 4: table_offset = UINT64_MAX - 7; break;
		case 5: table_offset = UINT64_MAX - (index + 1) * stride * sizeof(u32) - 7; break;
		case 6: bar->start = UINT64_MAX - 7; break;
		case 7: bar->flags = IORESOURCE_IO; break;
		default: CHECK(false);
		}
	} else {
		switch (variant) {
		case 0: break;
		case 1: slot[2] = DATA_OFFSET | PCI_STD_NUM_BARS; break;
		case 2: bar->flags = IORESOURCE_IO; break;
		case 3: bar->start = 0; break;
		case 4: bar->length = 0; break;
		case 5: slot[2] = bar->length | 1; break;
		case 6: bar->length = DATA_OFFSET + bytes - 1; break;
		case 7: bar->start += sizeof(u32); break;
		case 8: bar->start = UINT64_MAX - DATA_OFFSET - 7; break;
		case 9: slot[1] ^= 1; break;
		case 10: slot[0] = RESCTRL_COMPAT_PMT_ACCESS_BARID; break;
		case 11: feature = FEATURE_PER_RMID_PERF_TELEM; break;
		case 12: slot[0] &= ~RESCTRL_COMPAT_PMT_ACCESS(UINT32_MAX); break;
		default: CHECK(false);
		}
	}
	/* Feed identical bytes to the actual helper in count and data modes. */
	for (int fill = 0; fill < 2; fill++) {
		struct resctrl_compat_pmt_walk walk = { .feature = feature };

		if (fill) {
			walk.group = kzalloc(struct_size(walk.group, regions, 1) + sizeof(void *), GFP_KERNEL);
			walk.group->count = 1;
			walk.maps = resctrl_compat_pmt_maps(walk.group);
			kref_init(&walk.group->kref);
		}
		resctrl_compat_pmt_add_entry(&walk, pdev, words, 0, table_offset, index, stride);
		CHECK(!walk.error);
		CHECK(walk.found == (!fill && valid));
		CHECK(walk.filled == (fill && valid));
		CHECK(mock.map_calls == (fill && valid));
		if (fill && valid) {
			CHECK(mock.maps[0].base == expected && mock.maps[0].size == bytes);
			CHECK(walk.group->regions[0].num_rmids == 576);
		}
		if (fill)
			resctrl_compat_pmt_put_feature_group(walk.group);
	}
}

static void test_tables(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	struct mock_bar *bar = &pdev->bars[0];
	struct resctrl_compat_pmt_walk walk = { .feature = FEATURE_PER_RMID_ENERGY_TELEM };

	switch (variant) {
	case 0: pdev->config[CAP_POS + INTEL_DVSEC_ENTRIES] = 0; break;
	case 1: pdev->config[CAP_POS + INTEL_DVSEC_SIZE] = 2; break;
	case 2: config_dword(pdev, CAP_POS + INTEL_DVSEC_TABLE, TABLE_OFFSET | PCI_STD_NUM_BARS); break;
	case 3: bar->flags = IORESOURCE_IO; break;
	case 4: bar->start = 0; break;
	case 5: bar->length = 0; break;
	case 6: config_dword(pdev, CAP_POS + INTEL_DVSEC_TABLE, bar->length); break;
	case 7: bar->length = TABLE_OFFSET + PMT_DISC_DWORDS * sizeof(u32) - 1; break;
	case 8: bar->start = UINT64_MAX - TABLE_OFFSET - 7; break;
	default: CHECK(false);
	}
	resctrl_compat_pmt_walk_table(&walk, pdev, CAP_POS);
	CHECK(!walk.found && !walk.error && !mock.map_calls);
}

static void test_config(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	const int offsets[] = { INTEL_DVSEC_ENTRIES, INTEL_DVSEC_SIZE, INTEL_DVSEC_TABLE,
		PCI_DVSEC_HEADER1, PCI_DVSEC_HEADER2, PCI_VNDR_HEADER };
	const int reads[] = { 3, 4, 5, 1, 2, 1 };
	struct resctrl_compat_pmt_walk walk = { .feature = FEATURE_PER_RMID_ENERGY_TELEM };

	CHECK(variant >= 0 && variant < (int)ARRAY_SIZE(offsets));
	if (variant == 5)
		pdev->caps[0] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR };
	pdev->fail_config = (variant == 5 ? VSEC_POS : CAP_POS) + offsets[variant];
	resctrl_compat_pmt_walk_dev(&walk, pdev);
	CHECK(!walk.found && !walk.error && !mock.map_calls);
	CHECK(mock.config_reads == reads[variant]);
}

static void test_caps(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	struct resctrl_compat_pmt_walk walk = { .feature = FEATURE_PER_RMID_ENERGY_TELEM };
	int expected = variant == 2 || variant == 11 ? 2 : variant < 4 || variant >= 9 ? 1 : 0;

	switch (variant) {
	case 0: break;
	case 1: pdev->caps[0] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR }; break;
	case 2: pdev->caps[1] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR }; break;
	case 3: pdev->vendor = 0xffff; break;
	case 4: config_dword(pdev, CAP_POS + PCI_DVSEC_HEADER1, 0xffff); break;
	case 5: config_dword(pdev, CAP_POS + PCI_DVSEC_HEADER2, VSEC_ID_WATCHER); break;
	case 6: pdev->vendor = 0xffff;
		pdev->caps[0] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR }; break;
	case 7: pdev->caps[0] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR };
		config_dword(pdev, VSEC_POS + PCI_VNDR_HEADER, VSEC_ID_WATCHER); break;
	case 8: pdev->untrusted = 1;
		pdev->caps[1] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR }; break;
	case 9: pdev->cycle = 1;
		pdev->caps[1] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_DVSEC }; break;
	case 10: pdev->cycle = 1;
		pdev->caps[0] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_VNDR };
		pdev->caps[1] = (struct mock_cap){ CAP_POS, PCI_EXT_CAP_ID_VNDR }; break;
	case 11: /* The DVSEC walk stops at 0x1c0; the VSEC is below both DVSECs. */
		pdev->cycle = 1;
		pdev->caps[0] = (struct mock_cap){ 0x1c0, PCI_EXT_CAP_ID_DVSEC };
		pdev->caps[1] = (struct mock_cap){ VSEC_POS, PCI_EXT_CAP_ID_DVSEC };
		pdev->caps[2] = (struct mock_cap){ CAP_POS, PCI_EXT_CAP_ID_VNDR };
		config_dword(pdev, VSEC_POS + PCI_DVSEC_HEADER1, PCI_VENDOR_ID_INTEL);
		config_dword(pdev, VSEC_POS + PCI_DVSEC_HEADER2, VSEC_ID_TELEMETRY);
		table_header(pdev, VSEC_POS);
		config_dword(pdev, CAP_POS + PCI_VNDR_HEADER, VSEC_ID_TELEMETRY); break;
	default: CHECK(false);
	}
	resctrl_compat_pmt_walk_dev(&walk, pdev);
	CHECK(walk.found == expected && !walk.error && mock.map_calls == expected);
}

static void test_package(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	struct pmt_feature_group *group;
	int expected;

	mock.pass_devices[0] = mock.pass_devices[1] = BIT(0);
	pdev->bus->number = 0x80;
	switch (variant) {
	case 0: /* The node decides, not the bus. */
		pdev->bus->number = 0;
		pdev->dev.numa_node = 1;
		expected = 1;
		break;
	case 1: pdev->dev.numa_node = NUMA_NO_NODE; mock.packages = 1; expected = 0; break;
	case 2: pdev->dev.numa_node = NUMA_NO_NODE; expected = 1; break;
	case 3: pdev->dev.numa_node = 2; expected = 1; break;
	case 4: /* A node with CPUs of both packages: the bus decides. */
		mock.node_cpus[2].bits = BIT(2) | BIT(3);
		mock.cpu_package[2] = 0;
		mock.cpu_package[3] = 1;
		pdev->dev.numa_node = 2;
		expected = 1;
		break;
	default: CHECK(false);
	}
	group = resctrl_compat_pmt_get_regions_by_feature(FEATURE_PER_RMID_ENERGY_TELEM);
	CHECK(group == mock.allocation && group && group->count == 1);
	CHECK(group->regions[0].plat_info.package_id == expected);
	resctrl_compat_pmt_put_feature_group(group);
}

static void test_overflow(void)
{
	struct pci_dev *pdev = &mock.devices[0];
	struct resctrl_compat_pmt_walk walk = {
		.feature = FEATURE_PER_RMID_ENERGY_TELEM, .found = INT_MAX,
	};

	resctrl_compat_pmt_add_entry(&walk, pdev, pdev->table, 0, TABLE_OFFSET, 0, PMT_DISC_DWORDS);
	CHECK(walk.error == -EOVERFLOW && walk.found == INT_MAX);
	/* A later mapping failure must not replace the first transaction error. */
	mock.fail_map = 1;
	resctrl_compat_pmt_walk_dev(&walk, pdev);
	resctrl_compat_pmt_walk_table(&walk, pdev, CAP_POS);
	resctrl_compat_pmt_add_entry(&walk, pdev, pdev->table, 0, TABLE_OFFSET, 0, PMT_DISC_DWORDS);
	CHECK(walk.error == -EOVERFLOW && walk.found == INT_MAX);
	CHECK(!mock.map_calls && !mock.alloc_calls);
}

int main(int argc, char **argv)
{
	struct rlimit no_core = { 0, 0 };

	case_name = argc > 1 ? argv[1] : "missing-case";
	CHECK(setrlimit(RLIMIT_CORE, &no_core) == 0);
	CHECK(argc == 3);
	variant = atoi(argv[2]);
	setup();
	if (!strcmp(case_name, "lifecycle")) test_lifecycle();
	else if (!strcmp(case_name, "empty")) test_empty();
	else if (!strcmp(case_name, "unknown")) test_unknown();
	else if (!strcmp(case_name, "allocation")) test_allocation();
	else if (!strcmp(case_name, "mapping")) test_mapping();
	else if (!strcmp(case_name, "enumeration")) test_enumeration();
	else if (!strcmp(case_name, "access")) test_access();
	else if (!strcmp(case_name, "overflow")) test_overflow();
	else if (!strcmp(case_name, "tables")) test_tables();
	else if (!strcmp(case_name, "config")) test_config();
	else if (!strcmp(case_name, "caps")) test_caps();
	else if (!strcmp(case_name, "bars")) test_bars();
	else if (!strcmp(case_name, "package")) test_package();
	else if (!strcmp(case_name, "local")) test_entry(true);
	else if (!strcmp(case_name, "barid")) test_entry(false);
	else CHECK(false);
	balanced();
	return EXIT_SUCCESS;
}

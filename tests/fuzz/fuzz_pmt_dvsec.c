// SPDX-License-Identifier: GPL-2.0
/*
 * libFuzzer target for the PCI DVSEC walk of compat/pmt_dvsec.c.
 *
 * The input describes up to four PCI devices: vendor, bus, BARs, extended
 * capabilities, the config space behind them and the BAR contents. The real
 * code walks them through mocked PCI, MMIO and allocation APIs. The harness
 * checks that every mapping lies inside a memory BAR of the device being
 * walked, that a returned group holds only validated regions of known GUIDs,
 * and that every mapping, allocation and device reference is released.
 *
 * Input layout (missing bytes read as zero):
 *   byte 0   bit 0: feature (0 energy, 1 perf); bits 1-2: devices - 1;
 *            bit 3: the second pass sees other devices (byte 1, high nibble)
 *   byte 1   low nibble: devices in the first pass (0: all); high nibble:
 *            devices in the second pass, with byte 0 bit 3
 *   byte 2   the n-th ioremap() fails (0: none)
 *   byte 3   bit 0: kzalloc() fails
 *   then per device:
 *     byte   bit 0: not an Intel device; bits 1-3: capabilities (at most 4)
 *     byte   bus number; 0x80 and up puts the device in NUMA node 1
 *     byte   config read that fails: offset in the first capability (0: none)
 *     6 x    BAR: flags byte (bit 0 memory, bit 1 I/O), start (u64, little
 *            endian, anywhere in the address space), length (u32, at most
 *            1 MiB)
 *     per capability: byte (bit 0: DVSEC, else vendor-specific; bit 7: another
 *            capability ID), u16 position index (0x100 + 4 * (index % 0x3c0)),
 *            16 config bytes copied to that position
 *     byte   BAR contents length / 16, followed by that many bytes; every BAR
 *            of the device repeats them from its start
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

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint64_t resource_size_t;

#define CHECK(expr) do { \
	if (!(expr)) { \
		fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #expr); \
		abort(); \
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
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((int)(intptr_t)(p))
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
/* pci_read_config_*() return a PCIBIOS code, not an errno. */
#define PCIBIOS_BAD_REGISTER_NUMBER 0x87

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

enum { MAX_DEVICES = 4, MAX_CAPS = 4, MAX_MAPS = 1024, MAP_BUDGET = 1 << 20,
	CONFIG_SIZE = 4096 };
/* Two packages: node n holds CPU n, in package n. */
#define NUMA_NO_NODE (-1)
#define nr_cpu_ids 2U
struct cpumask { unsigned long bits; };
struct device { int numa_node; };
struct pci_bus { unsigned int number; };
struct mock_bar { resource_size_t start, length; unsigned long flags; };
struct mock_cap { int pos, id; };
struct pci_dev {
	u16 vendor;
	unsigned int untrusted:1;
	struct device dev;
	struct pci_bus *bus;
	struct mock_bar bars[PCI_STD_NUM_BARS];
	u8 config[CONFIG_SIZE];
	struct mock_cap caps[MAX_CAPS];
	const u8 *mem;
	size_t mem_len;
	int refs, fail_config;
};
struct mock_map {
	void *addr;
	resource_size_t base, size;
	bool live;
};
static struct {
	struct pci_dev devices[MAX_DEVICES];
	struct pci_bus buses[MAX_DEVICES];
	int ndevices;
	unsigned int pass_devices[2];
	int passes, cursor;
	struct pci_dev *current;
	struct mock_map maps[MAX_MAPS];
	int mapped, unmapped, map_calls, fail_map;
	size_t map_bytes;
	bool fail_alloc;
	void *allocation;
	int allocations, frees;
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
	static const struct cpumask cpus[] = { { BIT(0) }, { BIT(1) } };

	CHECK(node == 0 || node == 1);
	return &cpus[node];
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
	return cpu;
}

static unsigned int topology_max_packages(void)
{
	return 2;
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
	mock.current = NULL;
	while (mock.cursor < mock.ndevices) {
		int index = mock.cursor++;

		if (mock.pass_devices[mock.passes - 1] & BIT(index)) {
			mock.devices[index].refs++;
			mock.current = &mock.devices[index];
			return mock.current;
		}
	}
	return NULL;
}
#define for_each_pci_dev(pdev) \
	for ((pdev) = mock_pci_next(NULL); (pdev); (pdev) = mock_pci_next(pdev))

/* Positions only grow, as on a real capability list, so every walk ends. */
static int pci_find_next_ext_capability(struct pci_dev *pdev, int pos, int id)
{
	int next = 0;

	for (size_t i = 0; i < ARRAY_SIZE(pdev->caps); i++)
		if (pdev->caps[i].id == id && pdev->caps[i].pos > pos &&
		    (!next || pdev->caps[i].pos < next))
			next = pdev->caps[i].pos;
	return next;
}

/* Out-of-range and unaligned reads fail and read all ones, as the PCI core's do. */
static int mock_config_read(struct pci_dev *pdev, int pos, int size, u32 *value)
{
	*value = 0;
	if (pos < 0 || pos > CONFIG_SIZE - size || pos % size) {
		*value = ~0U;
		return PCIBIOS_BAD_REGISTER_NUMBER;
	}
	memcpy(value, pdev->config + pos, size);
	/* A failed read may leave a plausible value: callers must check status. */
	return pos == pdev->fail_config ? -EIO : 0;
}

static int pci_read_config_byte(struct pci_dev *pdev, int pos, u8 *value)
{
	u32 word;
	int ret = mock_config_read(pdev, pos, 1, &word);

	*value = (u8)word;
	return ret;
}

static int pci_read_config_dword(struct pci_dev *pdev, int pos, u32 *value)
{
	return mock_config_read(pdev, pos, 4, value);
}

static u32 readl(const void *addr)
{
	u32 value;
	uintptr_t address = (uintptr_t)addr;

	for (int i = 0; i < mock.mapped; i++) {
		const struct mock_map *map = &mock.maps[i];
		uintptr_t start = (uintptr_t)map->addr;

		if (map->live && address >= start && map->size >= sizeof(value) &&
		    address - start <= map->size - sizeof(value)) {
			memcpy(&value, addr, sizeof(value));
			return value;
		}
	}
	CHECK(false);
	return 0;
}

static void *ioremap(resource_size_t base, resource_size_t size)
{
	struct pci_dev *pdev = mock.current;
	struct mock_bar *bar = NULL;
	struct mock_map *map;
	resource_size_t end;
	u8 *bytes;

	CHECK(pdev && size);
	/* The code must have validated the range against a memory BAR of this
	 * device, without wrapping past the end of the address space. */
	for (int i = 0; i < PCI_STD_NUM_BARS && !bar; i++) {
		struct mock_bar *b = &pdev->bars[i];

		if ((b->flags & IORESOURCE_MEM) && b->start && base >= b->start &&
		    size <= b->length && base - b->start <= b->length - size &&
		    !check_add_overflow(base, size - 1, &end))
			bar = b;
	}
	CHECK(bar);
	mock.map_calls++;
	if (mock.map_calls == mock.fail_map || mock.mapped == MAX_MAPS ||
	    size > MAP_BUDGET - mock.map_bytes)
		return NULL;
	map = &mock.maps[mock.mapped++];
	bytes = malloc(size);
	CHECK(bytes);
	for (resource_size_t i = 0; i < size; i++)
		bytes[i] = pdev->mem_len ? pdev->mem[(base - bar->start + i) % pdev->mem_len] : 0;
	*map = (struct mock_map){ .addr = bytes, .base = base, .size = size, .live = true };
	mock.map_bytes += size;
	return bytes;
}

static void iounmap(void *addr)
{
	for (int i = 0; i < mock.mapped; i++) {
		struct mock_map *map = &mock.maps[i];

		if (map->addr == addr) {
			CHECK(map->live);
			map->live = false;
			mock.unmapped++;
			/* Storage is kept until the input ends, to catch a second unmap. */
			return;
		}
	}
	CHECK(false);
}

static void *kzalloc(size_t size, int flags)
{
	CHECK(flags == GFP_KERNEL && !mock.allocation);
	CHECK(size && size < (1 << 20));
	if (mock.fail_alloc)
		return NULL;
	mock.allocation = calloc(1, size);
	CHECK(mock.allocation);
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

#define pr_info_once(fmt, ...) do { \
	char message[512]; \
	(void)snprintf(message, sizeof(message), fmt, ##__VA_ARGS__); \
} while (0)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsign-compare"
#include "pmt_dvsec.c"
#pragma GCC diagnostic pop

struct input {
	const u8 *data;
	size_t size;
};

static u8 take8(struct input *in)
{
	if (!in->size)
		return 0;
	in->size--;
	return *in->data++;
}

static u32 take32(struct input *in)
{
	u32 value = 0;

	for (int i = 0; i < 4; i++)
		value |= (u32)take8(in) << (8 * i);
	return value;
}

static u64 take64(struct input *in)
{
	u64 value = 0;

	for (int i = 0; i < 8; i++)
		value |= (u64)take8(in) << (8 * i);
	return value;
}

static void read_device(struct input *in, int index)
{
	struct pci_dev *pdev = &mock.devices[index];
	u8 flags = take8(in);
	int ncaps = (flags >> 1) & 7;
	u8 fail;
	size_t len;

	pdev->vendor = flags & 1 ? 0x1234 : PCI_VENDOR_ID_INTEL;
	pdev->bus = &mock.buses[index];
	pdev->bus->number = take8(in);
	pdev->dev.numa_node = pdev->bus->number >= 0x80;
	fail = take8(in);
	pdev->fail_config = -1;
	for (int bar = 0; bar < PCI_STD_NUM_BARS; bar++) {
		u8 bar_flags = take8(in);

		pdev->bars[bar].flags = (bar_flags & 1 ? IORESOURCE_MEM : 0) |
					(bar_flags & 2 ? IORESOURCE_IO : 0);
		pdev->bars[bar].start = take64(in);
		pdev->bars[bar].length = take32(in) % ((1 << 20) + 1);
	}
	if (ncaps > MAX_CAPS)
		ncaps = MAX_CAPS;
	for (int i = 0; i < ncaps; i++) {
		u8 kind = take8(in);
		u16 low = take8(in);
		u16 slot = low | (u16)take8(in) << 8;
		int pos = 0x100 + 4 * (slot % 0x3c0);

		pdev->caps[i].pos = pos;
		pdev->caps[i].id = kind & 0x80 ? PCI_EXT_CAP_ID_ERR :
				   kind & 1 ? PCI_EXT_CAP_ID_DVSEC : PCI_EXT_CAP_ID_VNDR;
		for (int b = 0; b < 16; b++) {
			u8 byte = take8(in);

			if (pos + b < CONFIG_SIZE)
				pdev->config[pos + b] = byte;
		}
	}
	if (fail && ncaps)
		pdev->fail_config = pdev->caps[0].pos + (fail & 0xf);
	len = (size_t)take8(in) * 16;
	if (len > in->size)
		len = in->size;
	pdev->mem = in->data;
	pdev->mem_len = len;
	/* Not advanced past a null pointer: replay.c passes data == NULL when
	 * a file is empty, and adding zero to NULL is undefined in C. */
	if (len) {
		in->data += len;
		in->size -= len;
	}
}

static struct mock_map *find_map(void *addr)
{
	for (int i = 0; i < mock.mapped; i++)
		if (mock.maps[i].addr == addr)
			return &mock.maps[i];
	return NULL;
}

static void check_group(struct pmt_feature_group *group, enum pmt_feature_id feature)
{
	void __iomem **maps = resctrl_compat_pmt_maps(group);
	int live = 0;

	CHECK(group == mock.allocation && mock.passes == 2);
	CHECK(group->id == feature && group->count > 0 && group->kref.refs == 1);
	for (int i = 0; i < group->count; i++) {
		struct telemetry_region *region = &group->regions[i];
		struct mock_map *map = find_map(region->addr);

		CHECK(region->addr && region->addr == maps[i]);
		CHECK(map && map->live && map->size == region->size);
		CHECK(IS_ALIGNED(map->base, sizeof(u64)));
		CHECK((feature == FEATURE_PER_RMID_ENERGY_TELEM &&
		       ((region->guid == 0x26696143U && region->num_rmids == 576U) ||
			(region->guid == 0x47903099U && region->num_rmids == 256U))) ||
		      (feature == FEATURE_PER_RMID_PERF_TELEM &&
		       (region->guid == 0x26557651U || region->guid == 0x1415910aU) &&
		       region->num_rmids == 256U));
		CHECK(region->plat_info.package_id <= 1);
	}
	/* Only the regions stay mapped: every discovery table was unmapped. */
	for (int i = 0; i < mock.mapped; i++)
		live += mock.maps[i].live;
	CHECK(live == group->count);
}

static void check_released(void)
{
	CHECK(mock.mapped == mock.unmapped);
	CHECK(mock.allocations == mock.frees && !mock.allocation);
	for (int i = 0; i < MAX_DEVICES; i++)
		CHECK(!mock.devices[i].refs);
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	struct input in = { data, size };
	enum pmt_feature_id feature;
	struct pmt_feature_group *group;
	u8 head = take8(&in), passes = take8(&in);
	unsigned int all;

	memset(&mock, 0, sizeof(mock));
	feature = head & 1 ? FEATURE_PER_RMID_PERF_TELEM : FEATURE_PER_RMID_ENERGY_TELEM;
	mock.ndevices = ((head >> 1) & 3) + 1;
	all = (1U << mock.ndevices) - 1;
	mock.pass_devices[0] = (passes & 0xf ? passes & 0xf : all) & all;
	mock.pass_devices[1] = head & 8 ? (passes >> 4) & all : mock.pass_devices[0];
	mock.fail_map = take8(&in);
	mock.fail_alloc = take8(&in) & 1;
	for (int i = 0; i < mock.ndevices; i++)
		read_device(&in, i);

	group = resctrl_compat_pmt_get_regions_by_feature(feature);
	if (IS_ERR(group)) {
		int error = PTR_ERR(group);

		CHECK(error == -ENOENT || error == -ENOMEM || error == -EAGAIN ||
		      error == -EOVERFLOW);
		/* Nothing recognized: no allocation, and no second pass. */
		if (error == -ENOENT)
			CHECK(!mock.allocations && mock.passes == 1);
#ifdef FUZZ_REPORT
		fprintf(stderr, "error %d\n", error);
#endif
	} else {
		CHECK(group);
		check_group(group, feature);
#ifdef FUZZ_REPORT
		fprintf(stderr, "group %d\n", group->count);
#endif
		resctrl_compat_pmt_put_feature_group(group);
	}
	check_released();
	for (int i = 0; i < mock.mapped; i++)
		free(mock.maps[i].addr);
	return 0;
}

# Fuzz targets

libFuzzer targets for resctrl-build's own kernel code, compiled into user
space against mocked kernel APIs, as the [unit tests](../unit/) are. They
fuzz the real `compat/` sources; [build.py](build.py) extracts them as the
unit tests do.

| Target | Code | Input | Checks |
|---|---|---|---|
| [fuzz_pmt_dvsec.c](fuzz_pmt_dvsec.c) | The PCI DVSEC walk of `compat/pmt_dvsec.c` | PCI devices: BARs, extended capabilities, config space, BAR contents, failures | Every mapping lies in a memory BAR of the device walked; a returned group holds only validated regions of known GUIDs; every mapping, allocation and device reference is released |
| [fuzz_task_map.c](fuzz_task_map.c) | The XArray task map of `compat/sched.c`, and the records of `tasks` writes that move a new task | Operations on eight task addresses: set, reserve, fork, exit, zombie, reap, allocation failures, interleaved stores; a fork in stages (link, `task_newtask`, wake) with `tasks` writes between them, and tasks reaped while a reservation sleeps | The map and the records agree with a model after every operation; a move before `task_newtask` is kept; nothing outlives its task |

Each file's header describes its input layout. They don't test the
kernel's XArray, real PCI devices or real concurrency.

## Run

With Clang (the `fuzzer` sanitizer) and LLVM's `llvm-profdata` and
`llvm-cov`:

```sh
tests/fuzz/build.py /tmp/fuzz                     # libFuzzer, ASan, UBSan
mkdir -p /tmp/fuzz/corpus/pmt_dvsec /tmp/fuzz/crashes
/tmp/fuzz/fuzz_pmt_dvsec -seed=1 -max_total_time=3600 -timeout=10 \
    -artifact_prefix=/tmp/fuzz/crashes/ /tmp/fuzz/corpus/pmt_dvsec /tmp/fuzz/seeds/pmt_dvsec
```

Record the seed (`-seed`) of every run, so that it can be repeated. To
measure coverage over a corpus:

```sh
tests/fuzz/build.py /tmp/fuzz --mode coverage
LLVM_PROFILE_FILE=/tmp/fuzz/pmt.profraw /tmp/fuzz/fuzz_pmt_dvsec-cov -runs=0 /tmp/fuzz/corpus/pmt_dvsec
llvm-profdata merge -sparse /tmp/fuzz/pmt.profraw -o /tmp/fuzz/pmt.profdata
llvm-cov report /tmp/fuzz/fuzz_pmt_dvsec-cov -instr-profile=/tmp/fuzz/pmt.profdata
```

`CLANG` selects another Clang, for example `CLANG=clang-18`.

## Regression inputs

`make test` builds both targets with `--mode replay` (any C compiler, no
libFuzzer) and runs their seeds and the inputs in `regression/<target>/`
([test_fuzz_targets.py](../unit/test_fuzz_targets.py)). When a fix lands for
a crash that a target found, add the crashing input there, in the same
change. Report a crash that may be a vulnerability as
[SECURITY.md](../../SECURITY.md) describes, and keep its input private until
the fix is public.

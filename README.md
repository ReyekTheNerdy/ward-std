# Ward Standard Library (`ward-std`)

The standard library workspace for the **[Ward](https://github.com/ReyekTheNerdy/ward)** programming language, organized as three layered scrolls: `core`, `alloc`, and `std`.

The Ward compiler and canonical language documentation (`docs/grammar.md`, `docs/semantics.md`, `docs/scroll.md`) live in the upstream repository at [`https://github.com/ReyekTheNerdy/ward`](https://github.com/ReyekTheNerdy/ward).

---

## Scroll Architecture

`ward-std` is a virtual Ward workspace (`scroll.toml`) enforcing a strict one-way dependency hierarchy:

| Scroll | Path | Dependencies | Scope & Status |
| :--- | :--- | :--- | :--- |
| **`core`** | `core/` | **None** (no `libc`, no OS calls) | Implemented: `ptr`, `mem`, `cmp`, `hash` (64-bit FNV-1a), `option`, `result` |
| **`alloc`** | `alloc/` | `core` (+ `libc` via `extern "C"`) | Scaffolded: `Arena`, `Vec(T)`, `String`, `HashMap(K, V)` |
| **`std`** | `std/` | `core`, `alloc` (+ OS/`libc` via `extern "C"`) | Scaffolded: `fs`, `env`, `io`, `process` |

The initial scope focuses on primitives needed to self-host the Ward compiler; networking, `async`, and threading are deferred until after self-hosting.

---

## Prerequisites

- **`ward` compiler** (tested with `ward 0.2.0`), available via `--ward-bin`, the `WARD_BIN` environment variable (either the binary path or the directory containing `ward`), or `PATH`.
- **C11 compiler (`cc`)** (GCC or Clang) for building/running tests and `--sanitize` (ASan + UBSan).
- **Python 3.11+** (standard library only; zero external packages).

---

## Quick Start

### Type-Check & Borrow-Check the Workspace

```sh
ward check
```

### Run the Ward Test Suite

The repository includes a zero-dependency custom Python test runner ([`tools/test_runner.py`](tools/test_runner.py)) that runs standalone `.wd` files and multi-file scroll directories in isolated temporary directories:

```sh
# Run all suites (tests/core, tests/std_tests, tests/should_fail, tests/repro)
python3 tools/test_runner.py --verbose

# Run under AddressSanitizer + UndefinedBehaviorSanitizer
python3 tools/test_runner.py --sanitize --verbose

# Filter to specific tests or suites
python3 tools/test_runner.py --suite tests/core --filter mem_ --sanitize
python3 tools/test_runner.py --ward-bin /path/to/ward --fail-fast
```

### Run the Test Runner's Own Unit Tests

```sh
python3 -m unittest discover -s tests/runner_tests -v
```

---

## Test Directives

Standalone `.wd` tests and scroll-directory tests (either leading `//` comments in the scroll's entrypoint `.wd` file or a `test.toml` in the scroll directory) support the following directives:

```ward
// mode: run | build | check | emit-c   (default: run)
// expect-exit: <int>                   (default: 0)
// expect-stdout: <line>                (repeatable; exact line-by-line match)
// expect-stderr: <substring>           (repeatable; substring match)
// expect-fail                          (asserts non-zero exit status)
// xfail: <reason>                      (expected failure for known compiler gap; alerts XPASS if fixed)
// timeout: <seconds>                   (per-test timeout override)
```

---

## Repository Layout

```text
.
├── scroll.toml             # Virtual workspace: members = ["core", "alloc", "std"]
├── core/                   # Zero-dependency core library scroll
│   ├── scroll.toml
│   └── src/                # lib.wd, ptr.wd, mem.wd, cmp.wd, hash.wd, option.wd, result.wd
├── alloc/                  # Heap allocation & collections scroll (stub)
├── std/                    # OS & I/O standard library scroll (stub)
├── tools/
│   └── test_runner.py      # Zero-dependency Python test runner (with --sanitize support)
└── tests/
    ├── core/               # Scroll-based unit, drop-count, and compile-fail tests for `core`
    ├── std_tests/          # Smoke and integration tests
    ├── should_fail/        # Standalone negative diagnostic tests
    ├── repro/              # Minimal standalone reproducers for upstream compiler gaps (XFAIL)
    └── runner_tests/       # Python unittest suite for tools/test_runner.py
```

---

## Tracked Upstream Compiler Gaps (`ward 0.2.0`)

Known limitations in the current `ward` binary are isolated as `XFAIL` reproducers under `tests/repro/` rather than worked around with distorted APIs:

- [`tests/repro/trait_self_non_receiver.wd`](tests/repro/trait_self_non_receiver.wd) — Non-receiver `Self` in trait method signatures (`fn eq(self: &Self, other: &Self) -> bool;`) fails with `E0302`.
- [`tests/repro/primitive_trait_method_call.wd`](tests/repro/primitive_trait_method_call.wd) — Direct trait method calls on primitive receivers (`x.hash()`) fail with `E0308` (works via `&dyn Hash` and `T.implements(Hash)`).
- [`tests/repro/impl_trait_for_ref_str.wd`](tests/repro/impl_trait_for_ref_str.wd) — `impl Trait for &str` fails to parse (`E0201`).
- [`tests/repro/comptime_unit_type_arg.wd`](tests/repro/comptime_unit_type_arg.wd) — Passing literal `()` as a `comptime T: type` argument fails with `E0504` (`type Unit = ();` works).

---

## License

Dual-licensed under either of:

- **MIT License** ([`LICENSE-MIT`](LICENSE-MIT))
- **Apache License, Version 2.0** ([`LICENSE-APACHE`](LICENSE-APACHE))

at your option.

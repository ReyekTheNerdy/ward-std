# Ward Standard Library (`ward-std`)

The standard library workspace for the **[Ward](https://github.com/ReyekTheNerdy/ward)** programming language, organized as three layered scrolls: `core`, `alloc`, and `std`.

The Ward compiler and canonical language documentation (`docs/grammar.md`, `docs/semantics.md`, `docs/scroll.md`) live in the upstream repository at [`https://github.com/ReyekTheNerdy/ward`](https://github.com/ReyekTheNerdy/ward).

---

## Scroll Architecture

`ward-std` is a virtual Ward workspace (`scroll.toml`) enforcing a strict one-way dependency hierarchy:

| Scroll | Path | Dependencies | Scope & Status |
| :--- | :--- | :--- | :--- |
| **`core`** | `core/` | **None** (no `libc`, no OS calls) | Implemented: `ptr`, `mem`, `cmp`, `hash` (64-bit FNV-1a), `option`, `result` |
| **`alloc`** | `alloc/` | `core` (+ `libc` via `extern "C"`) | Implemented: `arena` (`Arena`), `vec` (`Vec(T)`), `string` (`String`), `hashmap` (`HashMap(K, V)`) |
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
# Run all suites (tests/core, tests/alloc, tests/std_tests, tests/should_fail, tests/repro)
python3 tools/test_runner.py --verbose

# Run under AddressSanitizer + UndefinedBehaviorSanitizer
python3 tools/test_runner.py --sanitize --verbose

# Filter to specific tests or suites
python3 tools/test_runner.py --suite tests/core --filter mem_ --sanitize
python3 tools/test_runner.py --suite tests/alloc --filter hashmap_ --sanitize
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
├── alloc/                  # Heap allocation & collections scroll
│   ├── scroll.toml
│   └── src/                # lib.wd, raw.wd (private), arena.wd, vec.wd, string.wd, hashmap.wd
├── std/                    # OS & I/O standard library scroll (stub)
├── tools/
│   └── test_runner.py      # Zero-dependency Python test runner (with --sanitize support)
└── tests/
    ├── core/               # Scroll-based unit, drop-count, and compile-fail tests for `core`
    ├── alloc/              # Scroll-based unit, drop-count, borrow-check, and visibility tests for `alloc`
    ├── std_tests/          # Smoke and integration tests
    ├── should_fail/        # Standalone negative diagnostic tests
    ├── repro/              # Minimal standalone reproducers for upstream compiler gaps (XFAIL)
    └── runner_tests/       # Python unittest suite for tools/test_runner.py
```

---

## Known Compiler Notes (`ward 0.2.0`)

- Parameterized `impl(comptime ...)` templates (`impl(comptime T: type) Option<T>`, `impl(comptime T: type, comptime E: type) Result<T, E>`, `impl(comptime T: Eq) Eq for &[T]` / `[T; N]` / `Option<T>` / `Result<T, E>`), multi-trait `comptime` bounds (`comptime K: Hash + Eq`), non-nesting block comments (`/* ... */`), non-receiver `Self` in trait signatures, direct trait method calls on primitives and general types, and literal `()` as a `comptime T: type` / `comptime T: Trait` argument are all supported and verified across `tests/core/` and `tests/alloc/`.
- Methods with `comptime` parameters that are invoked via dot-call syntax (such as `arena.alloc(T, val)` and `arena.alloc_slice(T, src)`) must place `self` as the first parameter.
- In expression position (e.g., `comptime` type arguments), `&[T]` parses as taking a reference to an array literal; bind a type alias (e.g., `type I32Slice = &[i32];`) when passing a slice type in expression position.
- Tracked `XFAIL` compiler gaps under `tests/repro/` affecting `alloc`:
  - [`conditional_trait_impl_on_comptime_struct.wd`](tests/repro/conditional_trait_impl_on_comptime_struct.wd) — `impl(comptime T: Eq) Eq for Boxed(T)` does not match `comptime -> type` instantiations (blocks conditional `Eq`/`Hash` on `Vec(T)`).
  - [`comptime_type_call_assoc_fn.wd`](tests/repro/comptime_type_call_assoc_fn.wd) — `Boxed(i32)::new(...)` fails to parse (requires top-level `type` aliases).
  - [`nested_comptime_type_call.wd`](tests/repro/nested_comptime_type_call.wd) — helper `comptime -> type` calls in expression position inside another `comptime -> type` body fail (`E0303`).
  - [`zst_dangling_deref_c11.wd`](tests/repro/zst_dangling_deref_c11.wd) — C11 backend emits real memory dereferences for ZST `&T`/`&mut T`, requiring a static sentinel in `alloc::raw::dangling_mut`.
  - [`unsafe_return_in_comptime_if.wd`](tests/repro/unsafe_return_in_comptime_if.wd) — `return` inside `unsafe { ... }` within `comptime if` triggers `E0307`.
  - [`wildcard_underscore_discard.wd`](tests/repro/wildcard_underscore_discard.wd) — `let _ = ...` is treated as a regular binding name (`E0301` on reuse in the same scope).

---

## License

Dual-licensed under either of:

- **MIT License** ([`LICENSE-MIT`](LICENSE-MIT))
- **Apache License, Version 2.0** ([`LICENSE-APACHE`](LICENSE-APACHE))

at your option.

# AGENTS.md

Guidance for AI coding agents working in the **Ward Standard Library** (`ward-std`) repository.

## Project Identity & Source of Truth

- **Purpose:** Standard library workspace for the **Ward** programming language (`.wd` source files), structured as a virtual workspace (`scroll.toml`) with three scrolls: `core`, `alloc`, and `std`.
- **Canonical Language & Compiler Source of Truth:** [`https://github.com/ReyekTheNerdy/ward`](https://github.com/ReyekTheNerdy/ward) (`docs/grammar.md`, `docs/semantics.md`, `docs/scroll.md`) and the active local `ward` binary.
  - Always verify language features, reflection intrinsics, `scroll.toml` keys, and CLI flags against upstream docs and the installed `ward` binary before relying on them.
- **Repository Boundary:** Do **NOT** modify the `ward` compiler from this workspace. Keep all code here in Ward (plus Python stdlib-only tooling strictly for testing).

## Scroll Dependency Hierarchy (Strict)

1. **`core`** (`core/scroll.toml`) — **Zero dependencies**, no `libc`, no `[c-dependencies]`. Houses `ptr`, `mem`, `cmp`, `hash`, `option`, `result`, and zero-allocation primitives.
2. **`alloc`** (`alloc/scroll.toml`) — Depends on `core` (+ `libc` `malloc`/`realloc`/`free` via `extern "C"` inside `unsafe`). Houses `Arena`, `Vec(T)`, `String`, and `HashMap(K, V)`.
3. **`std`** (`std/scroll.toml`) — Depends on `core` and `alloc` (+ OS/`libc` via `extern "C"` inside `unsafe`). Houses `fs`, `env`, `io`, and `process`.

Keep the initial scope focused on self-hosting compiler primitives—defer networking, `async`, and threading until after self-hosting.

## Build & Test Commands

```sh
# Type-check and borrow-check all workspace scrolls (core, alloc, std)
ward check

# Run all Ward tests (tests/core, tests/alloc, tests/std_tests, tests/should_fail, tests/repro)
python3 tools/test_runner.py --verbose

# Run all Ward tests under ASan + UBSan
python3 tools/test_runner.py --sanitize --verbose

# Run a targeted subset during TDD
python3 tools/test_runner.py --suite tests/core --filter ptr_ --sanitize --verbose

# Run the Python test runner's own unit tests (zero external deps)
python3 -m unittest discover -s tests/runner_tests -v
```

### Compiler Resolution (`tools/test_runner.py`)

The runner resolves the `ward` binary in order:
1. `--ward-bin <path>` CLI flag
2. `WARD_BIN` environment variable (supports either a direct executable path or a directory containing `ward`)
3. `ward` on `PATH`

All tests execute in isolated temporary directories; scroll tests have relative `[dependencies]` paths rewritten to canonical absolute paths in the temp copy so the repository working tree is never polluted with `.ward/` artifacts.

## Mandatory TDD Workflow

All changes follow **Red → Green → Refactor**:

1. **Test First:** Write failing Ward tests (positive `run` behavior, edge cases, drop-count/leak checks, and `check` + `expect-fail` negative tests) before writing production code. For changes to `tools/test_runner.py`, write failing Python `unittest` cases in `tests/runner_tests/test_runner.py` first.
2. **Verify Failure:** Run the test runner and confirm the new tests fail for the expected reason.
3. **Minimal Implementation:** Implement the smallest clean Ward code that makes the tests pass while preserving the scroll dependency hierarchy.
4. **Sanitizer Verification:** Run `python3 tools/test_runner.py --sanitize --verbose` (ASan + UBSan) and `ward check` before finishing any task.

### Test Directives

Place directive headers as leading `//` comments at the top of standalone `.wd` files or scroll entrypoint `.wd` files (or in `test.toml` inside a scroll directory):

- `// mode: run | build | check | emit-c` (default: `run`)
- `// expect-exit: <int>` (default: `0`)
- `// expect-stdout: <line>` (repeatable; exact line list comparison)
- `// expect-stderr: <substring>` (repeatable; substring match)
- `// expect-fail` (asserts non-zero exit code; pair with `expect-stderr` to assert the exact diagnostic or runtime failure)
- `// xfail: <reason>` (expected failure tied to a known compiler gap; alerts `XPASS` when fixed upstream)
- `// timeout: <seconds>`

## Ward Language & Safety Conventions

- **Ownership & Borrowing:** Immutable by default (`let` / `var`), explicit `&T` / `&mut T` (`&mut T` is move-only), lexical lifetimes (`<'a>` + elision), deterministic `fn drop(self: &mut Self)`.
- **No `null`:** Use built-in `Option<T>` (`Some`/`None`, with Null Pointer Optimization for `&T`/`&mut T`/function pointers) and `Result<T, E>` with `?` propagation.
- **`comptime` Generics:** Use `comptime` parameters in regular argument lists (e.g., `pub fn size_of(comptime T: type) -> usize`, `fn Vec(comptime T: type) -> type`).
- **Module Imports:** Ward's `use` imports **items** (`use core::ptr::{read, write};`), not module names directly; use qualified paths (`core::ptr::read(...)`) or item imports. Inside a scroll, use `scroll::<mod>::<item>`.
- **`unsafe` Discipline:**
  - Confine raw pointer dereferences, pointer arithmetic (`ptr.add(n)`), raw reads/writes (`ptr.read()`/`ptr.write(val)`), raw-to-reference casts, `static mut` access, and `extern "C"` calls to `unsafe` blocks/functions.
  - Write a concise invariant comment directly above every `unsafe` block stating the safety invariant being upheld.
  - Guard `count == 0` and ZSTs (`T.size() == 0`) in pointer/memory routines so no invalid dereferences occur under UBSan.
  - Verify ownership-transferring APIs (`replace`, `swap`, containers) with droppable structs that assert exact `fn drop` counts (no double-drops, no leaked drops).
- **C Interop:** Pass null-terminated buffers to `libc` and keep ZST handling (`()`) safe under the C11 backend.

## Compiler Bugs vs. Stdlib Bugs

If a failure stems from a missing feature or bug in the active `ward` compiler rather than the standard library:

1. **Do NOT distort public stdlib APIs** with silent workarounds just to make tests pass.
2. Add a minimal standalone reproducer under `tests/repro/` marked with `// xfail: <reason>` so it automatically alerts `XPASS` once fixed upstream.
3. Mark any dependent stdlib test with `// xfail: <reason>` referencing the compiler limitation and report it clearly.

### Currently Tracked `ward 0.2.0` Compiler Notes

- **Resolved in `ward 0.2.0` (`d6f38579`, `a833b074`):** Multi-trait `comptime` bounds (`comptime K: Hash + Eq`) and non-nesting block comments (`/* ... */`) are supported. `alloc::hashmap::HashMap(K, V)` now uses `comptime K: Hash + Eq` directly (enforcing `E0504` on missing bounds) and `tests/core/` + `tests/alloc/` cover multi-trait bounds across core and alloc types.
- **Resolved in `ward 0.2.0` (`74527f72`):** Parameterized `impl(comptime ...)` templates are supported for both inherent impls (`impl(comptime T: type) Option<T>`, `impl(comptime T: type, comptime E: type) Result<T, E>`) and conditional trait impls (`&[T]`, `[T; N]`, `Option<T>`, `Result<T, E>`, nested types). `core::option` and `core::result` now expose inherent methods directly on `Option<T>` and `Result<T, E>`.
- **Resolved in `ward 0.2.0` (`622aff98`):** Non-receiver `Self` in trait signatures (`trait Eq`), direct trait method calls on primitives and `&str`, general `impl` target types (`&str`, `()`), and literal `()` as a `comptime T: type` / `comptime T: Trait` argument are all supported and covered in `tests/core/`.
- **Receiver position for `comptime`-parameterized methods:** Dot-called methods with `comptime` parameters (such as `arena.alloc(T, val)`) must place `self` as the first parameter.
- **Slice types in expression position:** Writing `&[T]` inside an expression (such as a `comptime` type argument) parses as borrowing an array literal; declare a `type Alias = &[T];` when passing a slice type as a `comptime` argument.
- **Tracked `XFAIL` reproducers under `tests/repro/`:** `conditional_trait_impl_on_comptime_struct.wd`, `comptime_type_call_assoc_fn.wd`, `nested_comptime_type_call.wd`, `zst_dangling_deref_c11.wd`, `unsafe_return_in_comptime_if.wd`, and `wildcard_underscore_discard.wd`.

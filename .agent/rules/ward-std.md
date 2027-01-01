# Ward Standard Library (`core`, `alloc`, `std`) — Workspace Rules

## Project Identity & Source of Truth
- **Repository Purpose:** Standard library workspace for the **Ward** programming language (`.wd` source files), organized as three scrolls: `core`, `alloc`, and `std` (`[workspace] members = ["core", "alloc", "std"]`).
- **Language Documentation & Compiler Repo:** `https://github.com/ReyekTheNerdy/ward`
  - Treat that repository as the canonical source of truth for Ward's syntax, semantics, `scroll.toml` schema, and `ward` CLI flags.
  - Before using a language feature, reflection intrinsic, or CLI flag, verify it against the documentation in that repo and the currently installed/configured `ward` binary rather than guessing or assuming unshipped features.
- **Repo Boundary:** Do NOT modify the `ward` compiler from this workspace. Keep all code here purely in Ward (plus Python/tooling strictly for testing).

## Scroll Dependency Hierarchy (Strict)
1. **`core`** (`core/scroll.toml`) — **Zero dependencies**, not even `libc`. Houses `mem`, `ptr`, `cmp`, `hash`, and zero-allocation helpers.
2. **`alloc`** (`alloc/scroll.toml`) — Depends on `core` (+ `libc` `malloc`/`realloc`/`free` via `extern "C"` inside `unsafe`). Houses `Arena`, `Vec(T)`, `String`, and `HashMap(K, V)`.
3. **`std`** (`std/scroll.toml`) — Depends on `core` and `alloc` (+ OS/`libc` via `extern "C"` inside `unsafe`). Houses `fs`, `env`, `io`, and `process`.

Keep the initial scope focused on self-hosting compiler primitives—defer networking, `async`, and threading until after self-hosting.

## Ward Language & Safety Conventions
- **Ownership & Borrowing:** Immutable by default (`let` / `var`), explicit `&T` / `&mut T`, lexical lifetimes (`<'a>` + elision), deterministic `fn drop(self: &mut Self)`.
- **No `null`:** Use built-in `Option<T>` (`Some`/`None`, leveraging Null Pointer Optimization for `&T`/`&mut T` and nullable C pointers) and `Result<T, E>` with `?` propagation.
- **`comptime` Generics:** Use `comptime` parameters in regular argument lists (e.g., `fn Vec(comptime T: type) -> type`).
- **`unsafe` Discipline:** Confine raw pointer dereferences, pointer arithmetic, raw-to-reference casts, and `extern "C"` calls to `unsafe` blocks/functions. Write a concise comment directly above each `unsafe` block stating the invariant being upheld. Public safe APIs must preserve bounds checks, valid initialization, and clean `drop` semantics (no leaks or double-frees).
- **C Interop:** Pass null-terminated buffers to `libc` (e.g., via `String.as_c_str()`), and keep ZST handling (`()`) safe under the C11 bootstrap backend.

## Testing & TDD Workflow (Mandatory)
All development follows a strict **Red → Green → Refactor** loop verified by the repository's custom Python test runner against the current `ward` compiler (`WARD_BIN` env var, defaulting to `ward` on `PATH`):
1. **Test First:** Write failing Ward tests (positive behavior, edge cases, drop-order/leak checks, and `should_fail` compile-error tests where relevant) before implementing a module or API.
2. **Verify Failure:** Run the Python test runner and confirm the new test fails for the expected reason.
3. **Minimal Implementation:** Write the smallest clean Ward implementation that passes.
4. **Sanitizer Checks:** Run memory-touching tests (`alloc`, `std`, slices, `unsafe`) through the runner's ASan/UBSan mode (`--sanitize`) whenever supported by the emitted C11 output.
5. **Compiler Bugs vs. Stdlib Bugs:** If a failure stems from a bug or missing feature in the current `ward` compiler rather than the standard library:
   - Do NOT distort the public stdlib API with silent hacks just to pass.
   - Add a minimal standalone reproducer under `tests/repro/` and mark the affected test with an explicit `xfail` reason referencing the compiler limitation, then surface it clearly in your report.

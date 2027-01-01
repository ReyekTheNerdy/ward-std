#!/usr/bin/env python3
"""Zero-dependency custom test runner for the Ward standard library workspace."""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Mapping, Sequence

DEFAULT_TIMEOUT_S = 30.0
VALID_MODES = ("run", "build", "check", "emit-c")
SANITIZER_FLAGS = ("-fsanitize=address,undefined", "-fno-omit-frame-pointer")
DEFAULT_SUITES = (
    "tests/core",
    "tests/alloc",
    "tests/std",
    "tests/std_tests",
    "tests/should_fail",
    "tests/repro",
)
SKIP_DIR_NAMES = {".git", ".ward", "__pycache__"}


class RunnerError(Exception):
    """Base error for test runner setup and configuration issues."""


class CompilerNotFoundError(RunnerError):
    """Raised when the `ward` compiler binary cannot be resolved."""


class DirectiveError(RunnerError):
    """Raised when a test directive header or test.toml is malformed."""


class Status(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"
    XFAIL = "XFAIL"
    XPASS = "XPASS"


@dataclass(frozen=True)
class CompilerInfo:
    path: Path
    version: str
    supports_build: bool = True
    supports_run: bool = True
    supports_check: bool = True
    supports_emit_c: bool = True
    help_text: str = ""


@dataclass
class Directives:
    mode: str = "run"
    expect_exit: int = 0
    expect_exit_explicit: bool = False
    expect_stdout: list[str] = field(default_factory=list)
    expect_stderr: list[str] = field(default_factory=list)
    expect_fail: bool = False
    xfail: str | None = None
    timeout: float | None = None


@dataclass(frozen=True)
class TestSpec:
    name: str
    path: Path
    is_scroll: bool
    mode: str = "run"
    expect_exit: int = 0
    expect_exit_explicit: bool = False
    expect_stdout: list[str] = field(default_factory=list)
    expect_stderr: list[str] = field(default_factory=list)
    expect_fail: bool = False
    xfail: str | None = None
    timeout: float | None = None


@dataclass(frozen=True)
class TestResult:
    spec: TestSpec
    status: Status
    command: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    message: str = ""


def _resolve_candidate_binary(candidate: str, source_label: str) -> Path:
    path = Path(candidate).expanduser()
    if path.is_dir():
        for exe_name in ("ward", "ward.exe"):
            nested = path / exe_name
            if nested.is_file() and os.access(nested, os.X_OK):
                return nested.resolve()
        raise CompilerNotFoundError(
            f"{source_label} points to directory '{candidate}', but no executable 'ward' "
            f"binary was found inside it."
        )
    if path.is_file():
        if not os.access(path, os.X_OK):
            raise CompilerNotFoundError(
                f"{source_label} points to '{candidate}', which is not executable."
            )
        return path.resolve()
    raise CompilerNotFoundError(
        f"{source_label} points to '{candidate}', which does not exist."
    )


def resolve_compiler(
    cli_ward_bin: str | None = None,
    env: Mapping[str, str] | None = None,
    path_lookup: Callable[[str], str | None] = shutil.which,
) -> Path:
    """Resolve `ward` compiler binary via --ward-bin, WARD_BIN, or PATH."""
    if cli_ward_bin:
        return _resolve_candidate_binary(cli_ward_bin, "--ward-bin")

    active_env = os.environ if env is None else env
    env_ward_bin = active_env.get("WARD_BIN", "").strip()
    if env_ward_bin:
        return _resolve_candidate_binary(env_ward_bin, "WARD_BIN")

    found = path_lookup("ward")
    if found:
        return _resolve_candidate_binary(found, "PATH")

    raise CompilerNotFoundError(
        "Could not locate the `ward` compiler binary. Pass --ward-bin <path>, "
        "set the WARD_BIN environment variable, or ensure `ward` is on PATH."
    )


def probe_compiler(compiler_path: Path, timeout: float = 5.0) -> CompilerInfo:
    """Probe the compiler for version metadata and supported CLI capabilities."""
    version = "unknown"
    for flag in ("--version", "-V"):
        try:
            proc = subprocess.run(
                [str(compiler_path), flag],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = (proc.stdout or proc.stderr).strip()
            if proc.returncode == 0 and combined:
                version = combined.splitlines()[0].strip()
                break
        except (OSError, subprocess.TimeoutExpired):
            continue

    help_text = ""
    try:
        proc = subprocess.run(
            [str(compiler_path), "--help"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        help_text = (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        help_text = ""

    if help_text:
        supports_build = bool(re.search(r"(?m)^\s*build\b", help_text))
        supports_run = bool(re.search(r"(?m)^\s*run\b", help_text))
        supports_check = bool(re.search(r"(?m)^\s*check\b", help_text))
        supports_emit_c = "--emit=" in help_text and bool(
            re.search(r"--emit=[^\n]*\bc\b", help_text)
        )
    else:
        supports_build = True
        supports_run = True
        supports_check = False
        supports_emit_c = False

    return CompilerInfo(
        path=compiler_path,
        version=version,
        supports_build=supports_build,
        supports_run=supports_run,
        supports_check=supports_check,
        supports_emit_c=supports_emit_c,
        help_text=help_text,
    )


_DIRECTIVE_CANDIDATE_RE = re.compile(
    r"^(mode|expect-[a-z0-9_-]*|xfail|timeout)\b(.*)$",
    re.IGNORECASE,
)


def _validate_directives(d: Directives, source: Path | None) -> Directives:
    loc = f" in {source}" if source else ""
    if d.mode not in VALID_MODES:
        raise DirectiveError(
            f"Invalid mode '{d.mode}'{loc}; expected one of: {', '.join(VALID_MODES)}."
        )
    if d.expect_fail and d.expect_exit_explicit and d.expect_exit == 0:
        raise DirectiveError(
            f"Conflicting directives{loc}: 'expect-fail' cannot be combined with 'expect-exit: 0'."
        )
    if d.timeout is not None and d.timeout <= 0:
        raise DirectiveError(
            f"Invalid timeout '{d.timeout}'{loc}; must be a positive number."
        )
    return d


def parse_directives(
    text: str,
    *,
    comment_prefix: str = "//",
    source: Path | None = None,
) -> Directives:
    """Parse leading directive comments from a test file header."""
    d = Directives()
    loc = f" in {source}" if source else ""

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if not stripped.startswith(comment_prefix):
            break

        body = stripped[len(comment_prefix) :].strip()
        if not body:
            continue

        match = _DIRECTIVE_CANDIDATE_RE.match(body)
        if not match:
            continue

        key = match.group(1).lower()
        rest = match.group(2)

        if key == "expect-fail":
            if rest.strip() == "":
                d.expect_fail = True
                continue
            if rest.startswith(":"):
                val = rest[1:].strip().lower()
                if val in ("", "true", "1", "yes"):
                    d.expect_fail = True
                    continue
                if val in ("false", "0", "no"):
                    d.expect_fail = False
                    continue
            raise DirectiveError(
                f"Malformed directive on line {lineno}{loc}: '{body}'."
            )

        if not rest.startswith(":"):
            raise DirectiveError(
                f"Malformed directive on line {lineno}{loc} (missing ':'): '{body}'."
            )

        value = rest[1:].strip()

        if key == "mode":
            if value not in VALID_MODES:
                raise DirectiveError(
                    f"Invalid mode '{value}' on line {lineno}{loc}; "
                    f"expected one of {', '.join(VALID_MODES)}."
                )
            d.mode = value
        elif key == "expect-exit":
            try:
                d.expect_exit = int(value)
                d.expect_exit_explicit = True
            except ValueError as exc:
                raise DirectiveError(
                    f"Invalid expect-exit integer '{value}' on line {lineno}{loc}."
                ) from exc
        elif key == "expect-stdout":
            d.expect_stdout.append(value)
        elif key == "expect-stderr":
            if not value:
                raise DirectiveError(
                    f"Empty expect-stderr substring on line {lineno}{loc}."
                )
            d.expect_stderr.append(value)
        elif key == "xfail":
            if not value:
                raise DirectiveError(
                    f"Missing reason for xfail directive on line {lineno}{loc}."
                )
            d.xfail = value
        elif key == "timeout":
            try:
                tval = float(value)
            except ValueError as exc:
                raise DirectiveError(
                    f"Invalid timeout '{value}' on line {lineno}{loc}."
                ) from exc
            if tval <= 0:
                raise DirectiveError(
                    f"Timeout must be positive on line {lineno}{loc}, got {tval}."
                )
            d.timeout = tval
        else:
            raise DirectiveError(
                f"Unknown directive '{key}' on line {lineno}{loc}."
            )

    return _validate_directives(d, source)


def _parse_test_toml(path: Path) -> Directives:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DirectiveError(f"Failed to parse {path}: {exc}") from exc

    d = Directives()
    allowed = {
        "mode",
        "expect_exit",
        "expect-exit",
        "expect_stdout",
        "expect-stdout",
        "expect_stderr",
        "expect-stderr",
        "expect_fail",
        "expect-fail",
        "xfail",
        "timeout",
    }
    unknown = set(data.keys()) - allowed
    if unknown:
        raise DirectiveError(f"Unknown keys in {path}: {', '.join(sorted(unknown))}")

    if "mode" in data:
        if not isinstance(data["mode"], str):
            raise DirectiveError(f"'mode' in {path} must be a string.")
        d.mode = data["mode"]

    for key in ("expect_exit", "expect-exit"):
        if key in data:
            val = data[key]
            if isinstance(val, bool) or not isinstance(val, int):
                raise DirectiveError(f"'{key}' in {path} must be an integer.")
            d.expect_exit = val
            d.expect_exit_explicit = True

    for key in ("expect_stdout", "expect-stdout"):
        if key in data:
            val = data[key]
            if isinstance(val, str):
                d.expect_stdout.append(val)
            elif isinstance(val, list) and all(isinstance(x, str) for x in val):
                d.expect_stdout.extend(val)
            else:
                raise DirectiveError(f"'{key}' in {path} must be a string or list of strings.")

    for key in ("expect_stderr", "expect-stderr"):
        if key in data:
            val = data[key]
            if isinstance(val, str):
                d.expect_stderr.append(val)
            elif isinstance(val, list) and all(isinstance(x, str) for x in val):
                d.expect_stderr.extend(val)
            else:
                raise DirectiveError(f"'{key}' in {path} must be a string or list of strings.")

    for key in ("expect_fail", "expect-fail"):
        if key in data:
            val = data[key]
            if not isinstance(val, bool):
                raise DirectiveError(f"'{key}' in {path} must be a boolean.")
            d.expect_fail = val

    if "xfail" in data:
        val = data["xfail"]
        if not isinstance(val, str) or not val.strip():
            raise DirectiveError(f"'xfail' in {path} must be a non-empty string.")
        d.xfail = val.strip()

    if "timeout" in data:
        val = data["timeout"]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise DirectiveError(f"'timeout' in {path} must be a number.")
        d.timeout = float(val)

    return _validate_directives(d, path)


def _find_scroll_entrypoint(scroll_dir: Path) -> Path | None:
    manifest_path = scroll_dir / "scroll.toml"
    if manifest_path.is_file():
        try:
            data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
            entry = data.get("scroll", {}).get("entry")
            if isinstance(entry, str) and entry:
                candidate = scroll_dir / entry
                if candidate.is_file():
                    return candidate
        except (OSError, tomllib.TOMLDecodeError):
            pass

    for default_rel in ("src/main.wd", "src/lib.wd"):
        candidate = scroll_dir / default_rel
        if candidate.is_file():
            return candidate
    return None


def load_test_spec(path: Path, base_dir: Path | None = None) -> TestSpec:
    """Load a standalone `.wd` test or a scroll-directory test into a TestSpec."""
    resolved = path.resolve()
    if base_dir is not None:
        try:
            name = resolved.relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            name = resolved.name
    else:
        name = resolved.name

    if resolved.is_dir():
        test_toml = resolved / "test.toml"
        if test_toml.is_file():
            directives = _parse_test_toml(test_toml)
        else:
            entry = _find_scroll_entrypoint(resolved)
            manifest_path = resolved / "scroll.toml"
            directives = Directives()
            if entry is not None:
                directives = parse_directives(
                    entry.read_text(encoding="utf-8"),
                    comment_prefix="//",
                    source=entry,
                )
            elif manifest_path.is_file():
                directives = parse_directives(
                    manifest_path.read_text(encoding="utf-8"),
                    comment_prefix="#",
                    source=manifest_path,
                )
        return TestSpec(
            name=name,
            path=resolved,
            is_scroll=True,
            mode=directives.mode,
            expect_exit=directives.expect_exit,
            expect_exit_explicit=directives.expect_exit_explicit,
            expect_stdout=directives.expect_stdout,
            expect_stderr=directives.expect_stderr,
            expect_fail=directives.expect_fail,
            xfail=directives.xfail,
            timeout=directives.timeout,
        )

    directives = parse_directives(
        resolved.read_text(encoding="utf-8"),
        comment_prefix="//",
        source=resolved,
    )
    return TestSpec(
        name=name,
        path=resolved,
        is_scroll=False,
        mode=directives.mode,
        expect_exit=directives.expect_exit,
        expect_exit_explicit=directives.expect_exit_explicit,
        expect_stdout=directives.expect_stdout,
        expect_stderr=directives.expect_stderr,
        expect_fail=directives.expect_fail,
        xfail=directives.xfail,
        timeout=directives.timeout,
    )


def discover_tests(
    suite_paths: Sequence[Path],
    base_dir: Path | None = None,
) -> list[TestSpec]:
    """Discover standalone `.wd` tests and scroll-directory tests."""
    specs: list[TestSpec] = []
    seen: set[Path] = set()

    def _walk(target: Path) -> None:
        resolved = target.resolve()
        if resolved in seen or not resolved.exists():
            return
        if resolved.is_file():
            if resolved.suffix == ".wd":
                seen.add(resolved)
                specs.append(load_test_spec(resolved, base_dir=base_dir))
            return

        if (resolved / "scroll.toml").is_file():
            seen.add(resolved)
            specs.append(load_test_spec(resolved, base_dir=base_dir))
            return

        for child in sorted(resolved.iterdir(), key=lambda p: p.name):
            if child.name in SKIP_DIR_NAMES or child.name.startswith("."):
                continue
            if child.is_dir():
                _walk(child)
            elif child.is_file() and child.suffix == ".wd":
                _walk(child)

    for suite in suite_paths:
        _walk(suite)

    specs.sort(key=lambda s: s.name)
    return specs


_SECTION_HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
_INLINE_PATH_RE = re.compile(r"""(\bpath\s*=\s*")([^"]+)(")""")
_STRING_DEP_RE = re.compile(r"""^(\s*[A-Za-z0-9_-]+\s*=\s*")([^"]+)(")(.*)$""")


def _resolve_dep_path(raw_path: str, scroll_dir: Path) -> str:
    p = Path(raw_path)
    if p.is_absolute():
        return raw_path
    return (scroll_dir / p).resolve().as_posix()


def rewrite_scroll_manifest_paths(manifest_text: str, original_scroll_dir: Path) -> str:
    """Rewrite relative `[dependencies]` paths in `scroll.toml` to absolute paths."""
    out_lines: list[str] = []
    section = ""

    for line in manifest_text.splitlines(keepends=True):
        header_match = _SECTION_HEADER_RE.match(line)
        if header_match:
            section = header_match.group(1).strip()
            out_lines.append(line)
            continue

        in_deps = section == "dependencies" or section.startswith("dependencies.")
        if in_deps:
            if _INLINE_PATH_RE.search(line):
                line = _INLINE_PATH_RE.sub(
                    lambda m: f'{m.group(1)}{_resolve_dep_path(m.group(2), original_scroll_dir)}{m.group(3)}',
                    line,
                )
            elif section == "dependencies":
                str_match = _STRING_DEP_RE.match(line.rstrip("\r\n"))
                if str_match:
                    ending = line[len(line.rstrip("\r\n")) :]
                    resolved = _resolve_dep_path(str_match.group(2), original_scroll_dir)
                    line = f"{str_match.group(1)}{resolved}{str_match.group(3)}{str_match.group(4)}{ending}"

        out_lines.append(line)

    return "".join(out_lines)


def _stage_test(spec: TestSpec, tmp_dir: Path) -> Path:
    """Stage a standalone `.wd` file or scroll directory in an isolated temp dir."""
    if not spec.is_scroll:
        dest = tmp_dir / spec.path.name
        shutil.copy2(spec.path, dest)
        return dest

    dest_dir = tmp_dir / spec.path.name
    shutil.copytree(
        spec.path,
        dest_dir,
        ignore=shutil.ignore_patterns(".ward", "__pycache__", "*.pyc"),
    )
    manifest_file = dest_dir / "scroll.toml"
    if manifest_file.is_file():
        original_text = manifest_file.read_text(encoding="utf-8")
        rewritten = rewrite_scroll_manifest_paths(original_text, spec.path)
        manifest_file.write_text(rewritten, encoding="utf-8")
    return dest_dir


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> tuple[int | None, str, str, bool]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr, False
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return None, stdout, stderr, True


def _check_expectations(
    spec: TestSpec,
    exit_code: int | None,
    stdout: str,
    stderr: str,
    timed_out: bool,
    effective_timeout: float,
) -> list[str]:
    failures: list[str] = []

    if timed_out:
        failures.append(f"timed out after {effective_timeout:g}s")
        return failures

    if exit_code is None:
        failures.append("process did not return an exit code")
        return failures

    if spec.expect_fail:
        if exit_code == 0:
            failures.append("expected failure (non-zero exit code), but got exit code 0")
        elif spec.expect_exit_explicit and exit_code != spec.expect_exit:
            failures.append(f"expected exit code {spec.expect_exit}, got {exit_code}")
    else:
        if exit_code != spec.expect_exit:
            failures.append(f"expected exit code {spec.expect_exit}, got {exit_code}")

    if spec.expect_stdout:
        actual_lines = stdout.splitlines()
        if actual_lines != spec.expect_stdout:
            diff = "\n".join(
                difflib.unified_diff(
                    spec.expect_stdout,
                    actual_lines,
                    fromfile="expected-stdout",
                    tofile="actual-stdout",
                    lineterm="",
                )
            )
            failures.append(f"stdout mismatch:\n{diff}")

    for expected_sub in spec.expect_stderr:
        if expected_sub not in stderr:
            failures.append(f"expected stderr to contain {expected_sub!r}")

    return failures


def _finalize_result(
    spec: TestSpec,
    cmd: list[str],
    exit_code: int | None,
    stdout: str,
    stderr: str,
    duration_s: float,
    failures: list[str],
) -> TestResult:
    if spec.xfail:
        if failures:
            return TestResult(
                spec=spec,
                status=Status.XFAIL,
                command=cmd,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_s=duration_s,
                message=f"xfail ({spec.xfail}): {'; '.join(failures)}",
            )
        return TestResult(
            spec=spec,
            status=Status.XPASS,
            command=cmd,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_s=duration_s,
            message=f"unexpected pass (marked xfail: {spec.xfail})",
        )

    if failures:
        return TestResult(
            spec=spec,
            status=Status.FAIL,
            command=cmd,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_s=duration_s,
            message="; ".join(failures),
        )

    return TestResult(
        spec=spec,
        status=Status.PASS,
        command=cmd,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_s=duration_s,
    )


def _sanitizer_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    existing_flags = env.get("WARD_CC_FLAGS", "").strip()
    san_str = " ".join(SANITIZER_FLAGS)
    env["WARD_CC_FLAGS"] = f"{existing_flags} {san_str}".strip() if existing_flags else san_str
    env.setdefault("UBSAN_OPTIONS", "print_stacktrace=1:halt_on_error=1")
    return env


def run_single_test(
    spec: TestSpec,
    compiler: CompilerInfo,
    *,
    sanitize: bool = False,
    default_timeout: float = DEFAULT_TIMEOUT_S,
) -> TestResult:
    """Execute a single Ward test in an isolated temporary directory."""
    start = time.monotonic()
    effective_timeout = spec.timeout if spec.timeout is not None else default_timeout

    if spec.mode == "check" and not compiler.supports_check:
        return TestResult(
            spec=spec,
            status=Status.SKIP,
            command=[],
            exit_code=None,
            stdout="",
            stderr="",
            duration_s=time.monotonic() - start,
            message="compiler does not support 'check' subcommand",
        )
    if spec.mode == "emit-c" and not compiler.supports_emit_c:
        return TestResult(
            spec=spec,
            status=Status.SKIP,
            command=[],
            exit_code=None,
            stdout="",
            stderr="",
            duration_s=time.monotonic() - start,
            message="compiler does not support '--emit=c'",
        )

    with tempfile.TemporaryDirectory(prefix="ward_test_") as td:
        tmp_dir = Path(td)
        staged = _stage_test(spec, tmp_dir)

        if sanitize and spec.mode in ("run", "build") and not spec.is_scroll and compiler.supports_emit_c:
            # Emit C11 via `--emit=c`, compile with system `cc` + ASan/UBSan, and run if `mode == run`.
            emit_cmd = [str(compiler.path), "build", str(staged), "--emit=c"]
            rc, emit_out, emit_err, timed_out = _run_subprocess(
                emit_cmd, cwd=tmp_dir, timeout=effective_timeout
            )
            if timed_out or rc != 0:
                failures = _check_expectations(
                    spec, rc, emit_out, emit_err, timed_out, effective_timeout
                )
                return _finalize_result(
                    spec,
                    emit_cmd,
                    rc,
                    emit_out,
                    emit_err,
                    time.monotonic() - start,
                    failures,
                )

            c_file = tmp_dir / "emitted.c"
            c_file.write_text(emit_out, encoding="utf-8")
            bin_path = tmp_dir / "sanitized_bin"
            cc = os.environ.get("CC", "cc")
            cc_cmd = [cc, "-std=c11", *SANITIZER_FLAGS, str(c_file), "-o", str(bin_path)]
            cc_rc, cc_out, cc_err, cc_timed_out = _run_subprocess(
                cc_cmd, cwd=tmp_dir, timeout=effective_timeout
            )
            if cc_timed_out or cc_rc != 0:
                failures = _check_expectations(
                    spec, cc_rc, cc_out, cc_err, cc_timed_out, effective_timeout
                )
                if not failures and not spec.expect_fail:
                    failures = [f"sanitized C compilation failed with exit code {cc_rc}"]
                return _finalize_result(
                    spec,
                    cc_cmd,
                    cc_rc,
                    cc_out,
                    cc_err,
                    time.monotonic() - start,
                    failures,
                )

            if spec.mode == "build":
                failures = _check_expectations(
                    spec, cc_rc, cc_out, cc_err, cc_timed_out, effective_timeout
                )
                return _finalize_result(
                    spec,
                    cc_cmd,
                    cc_rc,
                    cc_out,
                    cc_err,
                    time.monotonic() - start,
                    failures,
                )

            run_cmd = [str(bin_path)]
            run_rc, run_out, run_err, run_timed_out = _run_subprocess(
                run_cmd,
                cwd=tmp_dir,
                timeout=effective_timeout,
                env=_sanitizer_env(),
            )
            failures = _check_expectations(
                spec, run_rc, run_out, run_err, run_timed_out, effective_timeout
            )
            return _finalize_result(
                spec,
                run_cmd,
                run_rc,
                run_out,
                run_err,
                time.monotonic() - start,
                failures,
            )

        # Standard execution path (and scroll `--sanitize` via WARD_CC_FLAGS).
        env = _sanitizer_env() if (sanitize and spec.mode in ("run", "build")) else None
        if spec.mode == "run":
            cmd = [str(compiler.path), "run", str(staged)]
        elif spec.mode == "build":
            if spec.is_scroll:
                cmd = [str(compiler.path), "build", str(staged)]
            else:
                cmd = [str(compiler.path), "build", str(staged), "-o", str(tmp_dir / "out_bin")]
        elif spec.mode == "check":
            cmd = [str(compiler.path), "check", str(staged)]
        elif spec.mode == "emit-c":
            cmd = [str(compiler.path), "build", str(staged), "--emit=c"]
        else:
            raise DirectiveError(f"Unsupported mode: {spec.mode}")

        rc, out, err, timed_out = _run_subprocess(
            cmd, cwd=tmp_dir, timeout=effective_timeout, env=env
        )
        failures = _check_expectations(spec, rc, out, err, timed_out, effective_timeout)
        return _finalize_result(
            spec,
            cmd,
            rc,
            out,
            err,
            time.monotonic() - start,
            failures,
        )


def _format_cmd(cmd: Sequence[str]) -> str:
    return " ".join(shlex.quote(c) for c in cmd)


def _print_result(result: TestResult, *, verbose: bool) -> None:
    tag = f"[{result.status.value:5s}]"
    timing = f" ({result.duration_s:.2f}s)" if verbose else ""
    extra = f" -- {result.message}" if result.message and result.status != Status.FAIL else ""
    print(f"{tag} {result.spec.name}{timing}{extra}")

    if result.status == Status.FAIL:
        print(f"  reason:    {result.message}")
        if result.command:
            print(f"  command:   {_format_cmd(result.command)}")
        print(f"  exit code: {result.exit_code}")
        if result.stdout:
            print("  stdout:")
            for line in result.stdout.splitlines():
                print(f"    | {line}")
        if result.stderr:
            print("  stderr:")
            for line in result.stderr.splitlines():
                print(f"    | {line}")
    elif verbose:
        if result.command:
            print(f"  command:   {_format_cmd(result.command)}")
        if result.exit_code is not None:
            print(f"  exit code: {result.exit_code}")
        if result.stdout:
            print("  stdout:")
            for line in result.stdout.splitlines():
                print(f"    | {line}")
        if result.stderr:
            print("  stderr:")
            for line in result.stderr.splitlines():
                print(f"    | {line}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="test_runner.py",
        description="Custom zero-dependency test runner for Ward standard library tests.",
    )
    parser.add_argument(
        "--ward-bin",
        default=None,
        help="Path to the `ward` compiler binary (or directory containing it).",
    )
    parser.add_argument(
        "--filter",
        default=None,
        help="Run only tests whose path contains this substring.",
    )
    parser.add_argument(
        "--suite",
        action="append",
        default=None,
        help="Test suite directory or file to run (repeatable).",
    )
    parser.add_argument(
        "--sanitize",
        action="store_true",
        help="Compile and run tests under ASan + UBSan.",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop running tests after the first unexpected failure.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help=f"Default per-test timeout in seconds (default: {DEFAULT_TIMEOUT_S:g}).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print detailed commands, timings, and outputs for every test.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.timeout <= 0:
        print("error: --timeout must be a positive number.", file=sys.stderr)
        return 2

    try:
        compiler_path = resolve_compiler(cli_ward_bin=args.ward_bin)
    except CompilerNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    compiler = probe_compiler(compiler_path)
    caps = []
    if compiler.supports_build:
        caps.append("build")
    if compiler.supports_run:
        caps.append("run")
    if compiler.supports_check:
        caps.append("check")
    if compiler.supports_emit_c:
        caps.append("emit-c")

    print(f"ward compiler: {compiler.path} ({compiler.version})")
    if args.verbose or args.sanitize:
        san_note = "on (ASan+UBSan)" if args.sanitize else "off"
        print(f"capabilities:  {', '.join(caps) or 'none'} | sanitize: {san_note}")

    repo_root = Path(__file__).resolve().parents[1]
    if args.suite:
        suite_paths = [Path(s) for s in args.suite]
        base_dir = Path.cwd()
    else:
        suite_paths = [repo_root / rel for rel in DEFAULT_SUITES]
        base_dir = repo_root

    try:
        specs = discover_tests(suite_paths, base_dir=base_dir)
    except DirectiveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.filter:
        specs = [s for s in specs if args.filter in s.name]

    if not specs:
        print("No tests matched.")
        return 0

    results: list[TestResult] = []
    suite_start = time.monotonic()

    for spec in specs:
        res = run_single_test(
            spec,
            compiler,
            sanitize=args.sanitize,
            default_timeout=args.timeout,
        )
        results.append(res)
        _print_result(res, verbose=args.verbose)
        if args.fail_fast and res.status == Status.FAIL:
            break

    total_time = time.monotonic() - suite_start
    counts = {st: 0 for st in Status}
    for res in results:
        counts[res.status] += 1

    print(
        f"\nSummary ({len(results)} run in {total_time:.2f}s): "
        f"{counts[Status.PASS]} passed, "
        f"{counts[Status.FAIL]} failed, "
        f"{counts[Status.SKIP]} skipped, "
        f"{counts[Status.XFAIL]} xfail, "
        f"{counts[Status.XPASS]} xpass"
    )
    if counts[Status.XPASS] > 0:
        print(
            f"ALERT: {counts[Status.XPASS]} test(s) unexpectedly passed (XPASS) — "
            "review and remove stale xfail directives."
        )

    return 0 if counts[Status.FAIL] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

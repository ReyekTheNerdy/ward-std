"""Unit tests for tools/test_runner.py (stdlib unittest, zero external deps)."""

from __future__ import annotations

import importlib.util
import io
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER_PATH = REPO_ROOT / "tools" / "test_runner.py"


def _load_runner_module():
    spec = importlib.util.spec_from_file_location("ward_test_runner", RUNNER_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load test runner from {RUNNER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["ward_test_runner"] = module
    spec.loader.exec_module(module)
    return module


tr = _load_runner_module()


def _make_executable(path: Path, script: str) -> Path:
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_fake_ward(
    directory: Path,
    *,
    name: str = "ward",
    version: str = "ward 0.2.0-fake",
    include_check: bool = True,
    include_emit_c: bool = True,
    body: str = "",
) -> Path:
    """Create a stub Python-based `ward` executable for isolated runner tests."""
    check_line = "  check [path]    Type-check\n" if include_check else ""
    emit_line = "  --emit=<kind>   Emit output (ast, mir, or c)\n" if include_emit_c else ""
    help_text = (
        "Usage:\n"
        "  ward <command> [path] [options]\n\n"
        "Commands:\n"
        "  build [path]    Compile\n"
        "  run   [path]    Run\n"
        f"{check_line}"
        "\nOptions:\n"
        f"{emit_line}"
        "  -o <path>       Output binary\n"
        "  -h, --help      Help\n"
        "  -V, --version   Version\n"
    )
    script = textwrap.dedent(
        f"""\
        #!/usr/bin/env python3
        import os, sys

        args = sys.argv[1:]
        if "--version" in args or "-V" in args:
            print({version!r})
            sys.exit(0)
        if "--help" in args or "-h" in args:
            sys.stdout.write({help_text!r})
            sys.exit(0)
        """
    ) + textwrap.dedent(body)
    return _make_executable(directory / name, script)


class TestDirectiveParsing(unittest.TestCase):
    def test_defaults_when_no_directives(self) -> None:
        src = textwrap.dedent(
            """\
            // Just a normal description comment.
            fn main() -> i32 {
                return 0;
            }
            """
        )
        d = tr.parse_directives(src)
        self.assertEqual(d.mode, "run")
        self.assertEqual(d.expect_exit, 0)
        self.assertEqual(d.expect_stdout, [])
        self.assertEqual(d.expect_stderr, [])
        self.assertFalse(d.expect_fail)
        self.assertIsNone(d.xfail)
        self.assertIsNone(d.timeout)

    def test_valid_all_directives_and_repeatable_checks(self) -> None:
        src = textwrap.dedent(
            """\
            // Leading description comment
            // mode: run
            // expect-exit: 7
            // expect-stdout: first line
            // expect-stdout: second line
            // expect-stderr: warn: something
            // expect-stderr: detail
            // xfail: compiler issue #12
            // timeout: 12.5

            // Comment after blank line in header is still parsed
            fn main() -> i32 {
                // mode: check  <-- inside code, must be ignored
                return 7;
            }
            """
        )
        d = tr.parse_directives(src)
        self.assertEqual(d.mode, "run")
        self.assertEqual(d.expect_exit, 7)
        self.assertEqual(d.expect_stdout, ["first line", "second line"])
        self.assertEqual(d.expect_stderr, ["warn: something", "detail"])
        self.assertFalse(d.expect_fail)
        self.assertEqual(d.xfail, "compiler issue #12")
        self.assertEqual(d.timeout, 12.5)

    def test_expect_fail_bare_directive(self) -> None:
        src = textwrap.dedent(
            """\
            // mode: check
            // expect-fail
            // expect-stderr: E0301
            fn main() {}
            """
        )
        d = tr.parse_directives(src)
        self.assertEqual(d.mode, "check")
        self.assertTrue(d.expect_fail)
        self.assertEqual(d.expect_stderr, ["E0301"])

    def test_malformed_directives_raise_error(self) -> None:
        cases = [
            "// mode: bogus\nfn main() {}\n",
            "// mode=run\nfn main() {}\n",
            "// expect-exit: abc\nfn main() {}\n",
            "// expect-fail\n// expect-exit: 0\nfn main() {}\n",
            "// expect-unknown: foo\nfn main() {}\n",
            "// xfail:\nfn main() {}\n",
            "// timeout: 0\nfn main() {}\n",
            "// timeout: -3\nfn main() {}\n",
            "// timeout: nope\nfn main() {}\n",
        ]
        for text in cases:
            with self.subTest(text=text.strip()):
                with self.assertRaises(tr.DirectiveError):
                    tr.parse_directives(text)

    def test_scroll_directory_test_toml_and_entrypoint_directives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            s1 = root / "scroll_from_entry"
            (s1 / "src").mkdir(parents=True)
            (s1 / "scroll.toml").write_text(
                '[scroll]\nname = "s1"\nentry = "src/main.wd"\n',
                encoding="utf-8",
            )
            (s1 / "src" / "main.wd").write_text(
                "// mode: run\n// expect-stdout: hi from scroll\nfn main() -> i32 { return 0; }\n",
                encoding="utf-8",
            )

            s2 = root / "scroll_from_test_toml"
            (s2 / "src").mkdir(parents=True)
            (s2 / "scroll.toml").write_text(
                '[scroll]\nname = "s2"\n',
                encoding="utf-8",
            )
            (s2 / "test.toml").write_text(
                'mode = "check"\nexpect_fail = true\nexpect_stderr = ["E0301"]\n',
                encoding="utf-8",
            )
            (s2 / "src" / "main.wd").write_text("fn main() {}\n", encoding="utf-8")

            specs = tr.discover_tests([root], base_dir=root)
            self.assertEqual(len(specs), 2)
            by_name = {s.name: s for s in specs}
            self.assertTrue(by_name["scroll_from_entry"].is_scroll)
            self.assertEqual(by_name["scroll_from_entry"].expect_stdout, ["hi from scroll"])
            self.assertTrue(by_name["scroll_from_test_toml"].is_scroll)
            self.assertEqual(by_name["scroll_from_test_toml"].mode, "check")
            self.assertTrue(by_name["scroll_from_test_toml"].expect_fail)
            self.assertEqual(by_name["scroll_from_test_toml"].expect_stderr, ["E0301"])


class TestCompilerDiscoveryAndCapabilities(unittest.TestCase):
    def test_discovery_precedence_cli_env_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cli_dir = root / "cli"
            env_dir = root / "env"
            path_dir = root / "path"
            for d in (cli_dir, env_dir, path_dir):
                d.mkdir()
            cli_bin = _make_fake_ward(cli_dir)
            env_bin = _make_fake_ward(env_dir)
            path_bin = _make_fake_ward(path_dir)

            # 1. --ward-bin wins over WARD_BIN and PATH
            resolved = tr.resolve_compiler(
                cli_ward_bin=str(cli_bin),
                env={"WARD_BIN": str(env_bin)},
                path_lookup=lambda _: str(path_bin),
            )
            self.assertEqual(resolved, cli_bin.resolve())

            # 2. WARD_BIN wins over PATH (both direct file and directory containing `ward`)
            resolved_env_file = tr.resolve_compiler(
                cli_ward_bin=None,
                env={"WARD_BIN": str(env_bin)},
                path_lookup=lambda _: str(path_bin),
            )
            self.assertEqual(resolved_env_file, env_bin.resolve())

            resolved_env_dir = tr.resolve_compiler(
                cli_ward_bin=None,
                env={"WARD_BIN": str(env_dir)},
                path_lookup=lambda _: str(path_bin),
            )
            self.assertEqual(resolved_env_dir, env_bin.resolve())

            # 3. Fallback to PATH when neither CLI nor WARD_BIN is set
            resolved_path = tr.resolve_compiler(
                cli_ward_bin=None,
                env={},
                path_lookup=lambda _: str(path_bin),
            )
            self.assertEqual(resolved_path, path_bin.resolve())

            # 4. Missing compiler raises clear error
            with self.assertRaises(tr.CompilerNotFoundError):
                tr.resolve_compiler(cli_ward_bin=None, env={}, path_lookup=lambda _: None)

    def test_capability_probing_skips_unsupported_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ward = _make_fake_ward(
                root,
                include_check=False,
                include_emit_c=False,
                body="sys.exit(0)\n",
            )
            info = tr.probe_compiler(ward)
            self.assertEqual(info.version, "ward 0.2.0-fake")
            self.assertFalse(info.supports_check)
            self.assertFalse(info.supports_emit_c)

            t_check = root / "t_check.wd"
            t_check.write_text("// mode: check\nfn main() {}\n", encoding="utf-8")
            t_emit = root / "t_emit.wd"
            t_emit.write_text("// mode: emit-c\nfn main() {}\n", encoding="utf-8")

            res_check = tr.run_single_test(tr.load_test_spec(t_check, root), info)
            res_emit = tr.run_single_test(tr.load_test_spec(t_emit, root), info)
            self.assertEqual(res_check.status, tr.Status.SKIP)
            self.assertEqual(res_emit.status, tr.Status.SKIP)


class TestExecutionAndExpectations(unittest.TestCase):
    def test_expect_exit_stdout_stderr_and_expect_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ward = _make_fake_ward(
                root,
                body="""
                cmd = args[0]
                target = args[1]
                name = os.path.basename(target)
                if name == "ok.wd":
                    print("hello")
                    print("world")
                    sys.exit(0)
                if name == "exit3.wd":
                    sys.stderr.write("warning: code 3\\n")
                    sys.exit(3)
                if name == "bad_stdout.wd":
                    print("wrong")
                    sys.exit(0)
                if name == "compile_err.wd":
                    sys.stderr.write("error[E0301]: type mismatch\\n")
                    sys.exit(1)
                if name == "should_have_failed.wd":
                    sys.exit(0)
                sys.exit(0)
                """,
            )
            info = tr.probe_compiler(ward)

            cases = {
                "ok.wd": (
                    "// mode: run\n// expect-stdout: hello\n// expect-stdout: world\nfn main() {}\n",
                    tr.Status.PASS,
                ),
                "exit3.wd": (
                    "// mode: run\n// expect-exit: 3\n// expect-stderr: code 3\nfn main() {}\n",
                    tr.Status.PASS,
                ),
                "bad_stdout.wd": (
                    "// mode: run\n// expect-stdout: expected\nfn main() {}\n",
                    tr.Status.FAIL,
                ),
                "compile_err.wd": (
                    "// mode: check\n// expect-fail\n// expect-stderr: E0301\n// expect-stderr: type mismatch\nfn main() {}\n",
                    tr.Status.PASS,
                ),
                "should_have_failed.wd": (
                    "// mode: check\n// expect-fail\nfn main() {}\n",
                    tr.Status.FAIL,
                ),
            }

            for filename, (content, expected_status) in cases.items():
                p = root / filename
                p.write_text(content, encoding="utf-8")
                res = tr.run_single_test(tr.load_test_spec(p, root), info)
                with self.subTest(filename=filename):
                    self.assertEqual(res.status, expected_status, msg=res.message)

    def test_xfail_xpass_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ward = _make_fake_ward(
                root,
                body="""
                import time
                name = os.path.basename(args[1])
                if name == "known_bug.wd":
                    sys.stderr.write("internal compiler error\\n")
                    sys.exit(1)
                if name == "fixed_bug.wd":
                    print("fixed")
                    sys.exit(0)
                if name == "hang.wd":
                    time.sleep(5)
                    sys.exit(0)
                """,
            )
            info = tr.probe_compiler(ward)

            p_xfail = root / "known_bug.wd"
            p_xfail.write_text("// xfail: tracked bug #42\nfn main() {}\n", encoding="utf-8")
            res_xfail = tr.run_single_test(tr.load_test_spec(p_xfail, root), info)
            self.assertEqual(res_xfail.status, tr.Status.XFAIL)
            self.assertIn("tracked bug #42", res_xfail.message)

            p_xpass = root / "fixed_bug.wd"
            p_xpass.write_text(
                "// xfail: old bug\n// expect-stdout: fixed\nfn main() {}\n",
                encoding="utf-8",
            )
            res_xpass = tr.run_single_test(tr.load_test_spec(p_xpass, root), info)
            self.assertEqual(res_xpass.status, tr.Status.XPASS)

            p_hang = root / "hang.wd"
            p_hang.write_text("// timeout: 0.2\nfn main() {}\n", encoding="utf-8")
            res_hang = tr.run_single_test(tr.load_test_spec(p_hang, root), info)
            self.assertEqual(res_hang.status, tr.Status.FAIL)
            self.assertIn("timed out", res_hang.message.lower())

    def test_cli_filter_and_fail_fast(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            suite = root / "suite"
            suite.mkdir()
            (suite / "a_fail.wd").write_text("// expect-stdout: ok\n", encoding="utf-8")
            (suite / "b_pass.wd").write_text("// expect-stdout: ok\n", encoding="utf-8")
            (suite / "c_other.wd").write_text("// expect-stdout: ok\n", encoding="utf-8")

            ward = _make_fake_ward(
                root,
                body="""
                name = os.path.basename(args[1])
                if name == "a_fail.wd":
                    print("nope")
                    sys.exit(0)
                print("ok")
                sys.exit(0)
                """,
            )

            # --filter matches only b_pass.wd -> exit 0
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = tr.main(
                    ["--ward-bin", str(ward), "--suite", str(suite), "--filter", "b_pass"]
                )
            self.assertEqual(rc, 0, msg=out.getvalue() + err.getvalue())
            self.assertIn("b_pass.wd", out.getvalue())
            self.assertNotIn("a_fail.wd", out.getvalue())
            self.assertNotIn("c_other.wd", out.getvalue())

            # --fail-fast stops right after a_fail.wd -> b_pass.wd never runs
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = tr.main(
                    ["--ward-bin", str(ward), "--suite", str(suite), "--fail-fast"]
                )
            self.assertEqual(rc, 1)
            self.assertIn("a_fail.wd", out.getvalue())
            self.assertNotIn("b_pass.wd", out.getvalue())

    def test_scroll_dependency_path_rewriting_for_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            core_dir = root / "core"
            core_dir.mkdir()
            scroll_dir = root / "tests" / "my_scroll"
            scroll_dir.mkdir(parents=True)
            manifest = textwrap.dedent(
                """\
                [scroll]
                name = "my_scroll"

                [dependencies]
                core = { path = "../../core" }
                alloc = "../../alloc"
                """
            )
            rewritten = tr.rewrite_scroll_manifest_paths(manifest, scroll_dir)
            self.assertIn(str((root / "core").resolve()), rewritten)
            self.assertIn(str((root / "alloc").resolve()), rewritten)

    def test_sanitize_mode_emits_c_and_runs_sanitized_binary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Fake ward that outputs minimal valid C11 when --emit=c is passed.
            ward = _make_fake_ward(
                root,
                body="""
                if "--emit=c" in args:
                    print('#include <stdio.h>')
                    print('int main(void) { puts("sanitized_ok"); return 0; }')
                    sys.exit(0)
                sys.exit(1)
                """,
            )
            info = tr.probe_compiler(ward)
            test_file = root / "san_test.wd"
            test_file.write_text(
                "// mode: run\n// expect-stdout: sanitized_ok\nfn main() -> i32 { return 0; }\n",
                encoding="utf-8",
            )
            res = tr.run_single_test(
                tr.load_test_spec(test_file, root),
                info,
                sanitize=True,
            )
            self.assertEqual(res.status, tr.Status.PASS, msg=res.message + "\n" + res.stderr)


    def test_default_suites_include_all_workspace_scrolls(self) -> None:
        self.assertIn("tests/core", tr.DEFAULT_SUITES)
        self.assertIn("tests/alloc", tr.DEFAULT_SUITES)
        self.assertIn("tests/std", tr.DEFAULT_SUITES)
        self.assertIn("tests/std_tests", tr.DEFAULT_SUITES)
        self.assertIn("tests/should_fail", tr.DEFAULT_SUITES)
        self.assertIn("tests/repro", tr.DEFAULT_SUITES)


if __name__ == "__main__":
    unittest.main()

"""Tests for the production pixi pin and the action-pin audit of skills/nsls2-repo-setup.

Everything runs offline: the GitHub lookups are replaced by stubs and the
repositories under test are built in a temporary directory.
"""

import contextlib
import importlib.util
import io
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = (
    True  # importing the scripts must not leave __pycache__ in the skill
)

SKILL = pathlib.Path(__file__).resolve().parents[1] / "skills" / "nsls2-repo-setup"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, SKILL / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pins = load("scripts/check_action_pins.py", "check_action_pins")
production = load("scripts/production_pixi.py", "production_pixi")


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class ActionPinTests(unittest.TestCase):
    SHA_A = "a" * 40
    SHA_B = "b" * 40

    def repo(self, tmp, uses):
        root = pathlib.Path(tmp)
        write(root, {".github/workflows/x.yml": "jobs:\n  j:\n    steps:\n" + uses})
        return root

    def test_match_and_mismatch(self):
        uses = (
            f"      - uses: prefix-dev/setup-pixi@{self.SHA_A} # v0.10.2\n"
            f"      - uses: actions/checkout@{self.SHA_B}  # v7.0.1\n"
            f"      - uses: actions/cache@{self.SHA_B} # pinned by hand\n"
            "      - uses: actions/setup-node@v7\n"
        )
        tags = {
            ("prefix-dev/setup-pixi", "v0.10.2"): self.SHA_B,
            ("actions/checkout", "v7.0.1"): self.SHA_B,
        }
        with tempfile.TemporaryDirectory() as tmp:
            mismatches, checked = pins.check(
                self.repo(tmp, uses), lambda repo, tag: tags.get((repo, tag))
            )
        self.assertEqual(checked, 2)
        self.assertEqual(len(mismatches), 1)
        self.assertIn("x.yml:4", mismatches[0])
        self.assertIn("labelled v0.10.2", mismatches[0])

    def test_missing_tag_is_a_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.repo(tmp, f"      - uses: a/b/sub@{self.SHA_A} # v9\n")
            mismatches, _ = pins.check(root, lambda repo, tag: None)
        self.assertIn("has no tag v9", mismatches[0])

    def test_lookup_failure_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.repo(tmp, f"      - uses: a/b@{self.SHA_A} # v1\n")
            with (
                mock.patch.object(
                    pins, "resolve_tag", side_effect=TimeoutError("slow")
                ),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(pins.main([str(root)]), 2)


class ProductionPixiTests(unittest.TestCase):
    SCRIPT = SKILL / "scripts" / "production_pixi.py"

    def run_script(self, binary_output=None, **env):
        """Run the script itself, with a fake pixi binary in place of /usr/bin/pixi."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = pathlib.Path(tmp) / "pixi"
            if binary_output is not None:
                fake.write_text(
                    f"#!/bin/sh\necho '{binary_output}'\n", encoding="utf-8"
                )
                fake.chmod(0o755)
            environment = {
                "PATH": "/usr/bin:/bin",
                "NSLS2_PIXI_BIN": str(fake),
                **env,
            }
            return subprocess.run(
                [sys.executable, str(self.SCRIPT)],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )

    @staticmethod
    def find(tmp, site_text=None, environ=None):
        """production_version with no binary, and a site file holding site_text (none if None)."""
        site = pathlib.Path(tmp) / "nsls2.env"
        if site_text is not None:
            site.write_text(site_text, encoding="utf-8")
        return production.production_version(
            environ={} if environ is None else environ,
            binary=str(pathlib.Path(tmp) / "no-such-pixi"),
            site_file=site,
        )

    def test_reads_the_production_binary(self):
        run = self.run_script("pixi 1.2.3")
        self.assertEqual((run.returncode, run.stdout), (0, "v1.2.3\n"))

    def test_binary_wins_over_the_environment_variable(self):
        run = self.run_script("pixi 1.2.3", NSLS2_PIXI_VERSION="v9.9.9")
        self.assertEqual(run.stdout, "v1.2.3\n")

    def test_environment_variable_without_a_binary(self):
        run = self.run_script(NSLS2_PIXI_VERSION="v1.2.4")
        self.assertEqual((run.returncode, run.stdout), (0, "v1.2.4\n"))

    def test_malformed_values_fail_with_empty_stdout(self):
        for run in (
            self.run_script("oops"),
            self.run_script("pixi 1.2"),
            self.run_script(NSLS2_PIXI_VERSION="latest"),
        ):
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, "")

    def test_site_file_without_a_binary_or_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, source = self.find(
                tmp, "# a comment\nOTHER_KEY=x\nPIXI_PRODUCTION_VERSION=v1.2.5\n"
            )
        self.assertEqual(version, "v1.2.5")
        self.assertIn("site file", source)

    def test_variable_wins_over_the_site_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, _ = self.find(
                tmp,
                "PIXI_PRODUCTION_VERSION=v1.2.5\n",
                environ={"NSLS2_PIXI_VERSION": "v1.2.6"},
            )
        self.assertEqual(version, "v1.2.6")

    def test_no_source_says_where_to_get_the_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            for site_text in (
                None,
                "OTHER_KEY=x\n",
            ):  # no file, then a file without the key
                with self.assertRaisesRegex(ValueError, "satellite-read"):
                    self.find(tmp, site_text)

    def test_a_malformed_site_value_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for text in (
                "PIXI_PRODUCTION_VERSION=latest\n",
                "PIXI_PRODUCTION_VERSION=v1.2\n",
                "not a key value line\n",
            ):
                with self.assertRaises(ValueError, msg=text):
                    self.find(tmp, text)

    def test_the_script_holds_no_version_of_its_own(self):
        source = self.SCRIPT.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"\bv?[0-9]+\.[0-9]+\.[0-9]+\b")

    def test_latest_versions_asks_the_production_pixi_not_github(self):
        script = (SKILL / "scripts" / "latest_versions.py").read_text(encoding="utf-8")
        self.assertIn('lookup("PIXI_VERSION", "version", production_pixi)', script)
        self.assertNotIn("prefix-dev/pixi", script)

    def test_workflow_templates_say_where_the_version_comes_from(self):
        for path in sorted((SKILL / "assets" / "github" / "workflows").glob("*.yml")):
            lines = path.read_text(encoding="utf-8").splitlines()
            for index, line in enumerate(lines):
                if line.strip().startswith("pixi-version:"):
                    self.assertIn(
                        "production pixi", lines[index - 1], f"{path.name}:{index + 1}"
                    )


class PixiVersionAuditTests(unittest.TestCase):
    def audit(self, files, production="v1.2.3", unverified=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            write(root, files)
            return pins.check_pixi(root, production, unverified)

    def workflow(self, version):
        return {
            ".github/workflows/x.yml": f"      - uses: x\n        with:\n          pixi-version: {version}\n"
        }

    @staticmethod
    def manifest(spec, name="pixi.toml"):
        return {name: f'[workspace]\nrequires-pixi = "{spec}"\n'}

    def test_matching_version_passes(self):
        self.assertEqual(self.audit(self.workflow("v1.2.3")), [])
        self.assertEqual(self.audit(self.workflow('"v1.2.3"  # production')), [])

    def test_newer_older_or_floating_versions_are_reported(self):
        for version in ("v1.3.0", "v1.1.0", "latest"):
            problems = self.audit(self.workflow(version))
            self.assertEqual(len(problems), 1, version)
            self.assertIn("x.yml:3", problems[0])
            self.assertIn("production runs v1.2.3", problems[0])

    def test_an_empty_pixi_version_is_reported_as_unpinned(self):
        for value in ("", '""', "''", "# production", '"" # production'):
            problems = self.audit(self.workflow(value))
            self.assertEqual(len(problems), 1, value)
            self.assertIn("x.yml:3: pixi-version is empty", problems[0])
            self.assertIn("installs the latest pixi", problems[0])

    def setup_pixi(self, with_block, dash=True):
        head = "      - name: Setup\n        uses:" if dash else "      - uses:"
        return {
            ".github/workflows/ci.yml": (
                "jobs:\n  a:\n    steps:\n"
                f"{head} prefix-dev/setup-pixi@{'a' * 40} # v0.11.3\n"
                f"{with_block}"
                "      - name: Next\n        uses: actions/checkout@v4\n"
                "        with:\n          pixi-version: v1.2.3\n"
            )
        }

    def test_a_setup_pixi_step_without_pixi_version_is_reported(self):
        for dash in (True, False):
            problems = self.audit(self.setup_pixi("", dash=dash))
            self.assertEqual(len(problems), 1, dash)
            self.assertIn("this setup-pixi step has no pixi-version", problems[0])
            self.assertIn("set it to v1.2.3", problems[0])
            self.assertIn("ci.yml:5" if dash else "ci.yml:4", problems[0])

    def test_a_pixi_version_in_another_step_does_not_count(self):
        problems = self.audit(
            self.setup_pixi("        with:\n          cache: false\n")
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("has no pixi-version", problems[0])

    def test_a_setup_pixi_step_with_the_production_version_passes(self):
        block = "        with:\n          # the production pixi\n\n          pixi-version: v1.2.3\n"
        for dash in (True, False):
            self.assertEqual(self.audit(self.setup_pixi(block, dash=dash)), [], dash)

    def audit_steps(self, text):
        return self.audit({".github/workflows/ci.yml": text})

    SETUP = f"uses: prefix-dev/setup-pixi@{'a' * 40}"

    def test_the_key_order_of_a_step_does_not_matter(self):
        pinned = "with:\n      pixi-version: v1.2.3\n"
        layouts = {
            "uses first": f"  - name: s\n    {self.SETUP}\n    {pinned}",
            "with first": f"  - name: s\n    {pinned}    {self.SETUP}\n",
            "dash with": f"  - {pinned}    {self.SETUP}\n",
            "with, uses, then keys": f"  - name: s\n    {pinned}    {self.SETUP}\n    id: x\n",
            "comment and blank lines": f"  - name: s\n    # prod\n\n    {pinned}\n    {self.SETUP}\n",
        }
        for name, step in layouts.items():
            self.assertEqual(self.audit_steps(f"steps:\n{step}"), [], name)

    def test_a_pixi_version_of_a_neighbouring_step_does_not_count(self):
        other = "  - uses: x/y@v1\n    with:\n      pixi-version: v1.2.3\n"
        mine = f"  - name: s\n    {self.SETUP}\n"
        for name, text in {
            "above": f"steps:\n{other}{mine}",
            "below": f"steps:\n{mine}{other}",
            "with first, unpinned": f"steps:\n  - with:\n      cache: false\n    {self.SETUP}\n",
        }.items():
            problems = self.audit_steps(text)
            self.assertEqual(len(problems), 1, name)
            self.assertIn("has no pixi-version", problems[0], name)

    def test_only_the_unpinned_step_is_reported_when_layouts_are_mixed(self):
        text = (
            f"steps:\n  - with:\n      pixi-version: v1.2.3\n    {self.SETUP}\n"
            f"  - {self.SETUP}\n"
        )
        problems = self.audit_steps(text)
        self.assertEqual(len(problems), 1)
        self.assertIn("ci.yml:5", problems[0])

    def test_each_unpinned_setup_pixi_step_is_reported_once(self):
        step = f"      - uses: prefix-dev/setup-pixi@{'a' * 40}\n"
        files = {".github/workflows/ci.yml": "steps:\n" + step + step}
        problems = self.audit(files)
        self.assertEqual(len(problems), 2)
        self.assertIn("ci.yml:2", problems[0])
        self.assertIn("ci.yml:3", problems[1])

    def test_requirements_that_allow_production_and_exclude_the_floor_pass(self):
        for spec in (
            ">=0.82.1",
            ">0.82.1",
            ">=0.83",
            ">=1.1.5",
            ">=1.2.3",
            "==1.2.3",
            "~=1.2.0",
            ">=1.0,<2",
            ">=0.82.1, <1.3",
            ">=1.0,!=1.1.0",
        ):
            self.assertEqual(self.audit(self.manifest(spec)), [], spec)

    def test_requirements_that_do_not_allow_production_are_reported(self):
        for spec in (
            ">1.2.3",
            "==1.2.4",
            ">=1.9",
            "~=1.1.0",
            ">=1.0,<1.2",
            ">=1.0,!=1.2.3",
        ):
            problems = self.audit(self.manifest(spec))
            self.assertEqual(len(problems), 1, spec)
            self.assertIn("does not allow the production pixi v1.2.3", problems[0])
            self.assertIn("pixi.toml:2", problems[0])

    def test_requirements_that_admit_pixi_below_the_floor_are_reported(self):
        for spec in (">=0.50", ">=0.82.0", ">0.81", "==0.82.0", "~=0.82.0"):
            problems = self.audit(self.manifest(spec))
            self.assertTrue(
                any("below the security floor 0.82.1" in p for p in problems),
                (spec, problems),
            )

    def test_a_requirement_without_a_lower_bound_is_reported(self):
        for spec in ("<2", "!=1.0.0", "<=1.5,!=1.1"):
            problems = self.audit(self.manifest(spec))
            self.assertTrue(
                any("no lower bound" in p for p in problems), (spec, problems)
            )

    def test_a_manifest_without_requires_pixi_is_reported(self):
        problems = self.audit({"backend/pixi.toml": '[workspace]\nname = "x"\n'})
        self.assertEqual(len(problems), 1)
        self.assertIn("backend/pixi.toml: no requires-pixi", problems[0])
        self.assertIn(">=0.82.1", problems[0])

    def test_pyproject_counts_only_with_pixi_tables(self):
        self.assertEqual(self.audit({"pyproject.toml": '[project]\nname = "x"\n'}), [])
        problems = self.audit(
            {"pyproject.toml": "[tool.pixi.workspace]\nchannels = []\n"}
        )
        self.assertIn("pyproject.toml: no requires-pixi", problems[0])
        problems = self.audit(
            {"pyproject.toml": '[tool.pixi.workspace]\nrequires-pixi = ">=1.9"\n'}
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("pyproject.toml:2", problems[0])

    def test_unsupported_forms_are_unverified_not_fine(self):
        for spec in ("1.2.*", "==1.2.*", ">=1.0 | >=2", "latest", "0.83", "~=1"):
            unverified = []
            problems = self.audit(self.manifest(spec), unverified=unverified)
            self.assertEqual(problems, [], spec)
            self.assertEqual(len(unverified), 1, spec)
            self.assertIn("is not a form this check evaluates", unverified[0])

    def test_a_manifest_that_is_not_toml_is_unverified(self):
        unverified = []
        self.audit({"pixi.toml": "[workspace\n"}, unverified=unverified)
        self.assertEqual(len(unverified), 1)
        self.assertIn("pixi.toml: not valid TOML", unverified[0])

    def test_the_production_pixi_below_the_floor_is_reported(self):
        problems = self.audit({}, production="v0.80.0")
        self.assertEqual(len(problems), 1)
        self.assertIn("below the security floor v0.82.1", problems[0])
        self.assertEqual(self.audit({}, production="v0.82.1"), [])

    def test_versions_of_different_length_compare_equal(self):
        self.assertEqual(pins.compare((0, 83), (0, 83, 0)), 0)
        self.assertEqual(pins.compare((0, 82, 1), (0, 83)), -1)
        self.assertEqual(pins.compare((1, 0, 0, 1), (1, 0, 0)), 1)

    def test_the_templates_hold_the_same_floor_as_the_audit(self):
        for name in ("pixi.toml.new", "pixi.toml.lint-only"):
            text = (SKILL / "assets" / name).read_text(encoding="utf-8")
            self.assertIn(f'requires-pixi = ">={pins.SECURITY_FLOOR}"', text, name)

    def test_production_version_override(self):
        self.assertEqual(pins.production_pixi("v1.2.3"), "v1.2.3")
        with self.assertRaises(ValueError):
            pins.production_pixi("1.2.3")

    def run_main(self, files, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            write(root, files)
            out = io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                status = pins.main(["--pixi-version", "v1.2.3", *extra, str(root)])
        return status, out.getvalue()

    def test_main_reports_a_wrong_pixi_version_offline(self):
        status, out = self.run_main(self.workflow("v1.3.0"))
        self.assertEqual(status, 1)
        self.assertIn("pixi-version is v1.3.0", out)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pins.main(["--pixi-version", "bad", "."]), 2)

    def test_main_exit_status_for_unverified_requirements(self):
        status, out = self.run_main(self.manifest("1.2.*"))
        self.assertEqual(status, 2)
        self.assertIn("unverified:", out)
        files = {**self.manifest("1.2.*"), **self.workflow("v1.3.0")}
        self.assertEqual(self.run_main(files)[0], 1)  # a real problem wins
        self.assertEqual(self.run_main(self.manifest(">=0.82.1"))[0], 0)


if __name__ == "__main__":
    unittest.main()

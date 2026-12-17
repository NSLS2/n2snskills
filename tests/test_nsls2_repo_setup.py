"""Tests for the helper scripts and templates of skills/nsls2-repo-setup.

Everything runs offline: the GitHub lookups are replaced by stubs and the
repositories under test are built in a temporary directory.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.dont_write_bytecode = (
    True  # importing the scripts must not leave __pycache__ in the skill
)

SKILL = pathlib.Path(__file__).resolve().parents[1] / "skills" / "nsls2-repo-setup"
HAS_GIT = shutil.which("git") is not None


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, SKILL / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


detect = load("scripts/detect_profile.py", "detect_profile")
pin_release = load("scripts/pin_release_tools.py", "pin_release_tools")
install_tools = load("assets/scripts/install_tools.py", "install_tools")


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class YamlTagTests(unittest.TestCase):
    def test_ansible_vault_is_a_custom_tag(self):
        text = "password: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3162\n"
        self.assertEqual(detect.yaml_custom_tags(text), {"!vault"})

    def test_other_custom_tags(self):
        self.assertEqual(
            detect.yaml_custom_tags("a: !reference [x, y]\n"), {"!reference"}
        )
        self.assertEqual(
            detect.yaml_custom_tags("a: !!python/object:foo.Bar {}\n"),
            {"!!python/object:foo.Bar"},
        )
        self.assertEqual(detect.yaml_custom_tags("- !unsafe '{{ x }}'\n"), {"!unsafe"})

    def test_core_tags_are_not_custom(self):
        self.assertEqual(
            detect.yaml_custom_tags("a: !!str 12\nb: !!binary abc\n"), set()
        )

    def test_expressions_comments_quotes_and_block_scalars_are_ignored(self):
        text = (
            "if: ${{ !cancelled() }}\n"
            "msg: 'it is !important'\n"
            'other: "also !tagged"\n'
            "# a: !commented\n"
            "when: a != b\n"
            "run: |\n"
            "  if ! grep -q x file; then echo !boom; fi\n"
            "  echo !vault\n"
            "next: value  # !trailing\n"
            "tmpl: {{ x | default(!foo) }}\n"
        )
        self.assertEqual(detect.yaml_custom_tags(text), set())

    def test_exclamation_marks_in_plain_text_are_not_tags(self):
        for text in (
            "message: This is !important\n",
            "run: echo !vault\n",
            "note: wow, !x\n",
            "run: echo [!x]\n",
            "- echo hi !vault\n",
            "key: http://host/!path\n",
            "a: b !c: d\n",
            'a: "!quoted"\n',
            "if: ${{ !cancelled() }}\n",
        ):
            self.assertEqual(detect.yaml_custom_tags(text), set(), text)

    def test_tags_are_found_where_a_yaml_node_starts(self):
        for text, expected in {
            "password: !vault |\n  $A\n": {"!vault"},
            "- !unsafe x\n": {"!unsafe"},
            "- - !x y\n": {"!x"},
            "? !k key\n": {"!k"},
            "!top x\n": {"!top"},
            "!vault key: v\n": {"!vault"},
            "a: &ref !vault x\n": {"!vault"},
            "a: !vault &ref x\n": {"!vault"},
            "a: !reference [x, y]\n": {"!reference"},
            "a: [x, !vault y]\n": {"!vault"},
            "a: {k: !vault v}\n": {"!vault"},
            "a: [[!deep x], y]\n": {"!deep"},
            "if: !cancelled()\n": {"!cancelled"},
            "a: !!str x\n": set(),
        }.items():
            self.assertEqual(detect.yaml_custom_tags(text), expected, text)

    def test_verbatim_tags_are_custom_unless_they_are_core(self):
        custom = "!<tag:example.org,2026:custom>"
        self.assertEqual(detect.yaml_custom_tags(f"v: {custom} text\n"), {custom})
        self.assertEqual(detect.yaml_custom_tags(f"- {custom} x\n"), {custom})
        self.assertEqual(detect.yaml_custom_tags("v: !<!local> x\n"), {"!<!local>"})
        self.assertEqual(
            detect.yaml_custom_tags("v: !<tag:yaml.org,2002:str> text\n"), set()
        )
        self.assertEqual(
            detect.yaml_custom_tags("v: !<tag:yaml.org,2002:python/object> x\n"),
            {"!<tag:yaml.org,2002:python/object>"},
        )
        self.assertEqual(detect.yaml_custom_tags(f"v: '{custom} text'\n"), set())
        self.assertEqual(
            detect.yaml_custom_tags(f"v: {custom} |\n  !vault text\nw: 1\n"), {custom}
        )

    def test_a_block_scalar_in_a_sequence_item_ends_at_its_key_column(self):
        text = "- shell: |\n    echo hi\n  vars:\n    pw: !vault |\n      $A\n"
        self.assertEqual(detect.yaml_custom_tags(text), {"!vault"})
        nested = "- - key: |\n      text !vault\n    other: !unsafe y\n"
        self.assertEqual(detect.yaml_custom_tags(nested), {"!unsafe"})
        self.assertEqual(
            detect.yaml_custom_tags("- run: |\n    echo !vault\n  next: 1\n"), set()
        )
        self.assertEqual(
            detect.yaml_custom_tags("- |\n  text !vault\n- b: !unsafe y\n"), {"!unsafe"}
        )

    def test_scan_after_a_block_scalar_resumes(self):
        text = "run: |\n  echo hi\nsecret: !vault |\n  data\n"
        self.assertEqual(detect.yaml_custom_tags(text), {"!vault"})


class ScanTests(unittest.TestCase):
    def scan(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            write(root, files)
            return detect.scan(root, use_git=False)

    def test_docs_repo(self):
        result = self.scan({"README.md": "# docs\n", "mkdocs.yml": "site_name: x\n"})
        self.assertEqual(result["profiles"], ["docs"])
        self.assertEqual(result["hook-groups"], [])
        self.assertFalse(result["check-yaml-unsafe"])

    def test_python_project_with_tests(self):
        result = self.scan(
            {
                "pyproject.toml": '[project]\nname = "x"\n\n[tool.mypy]\nfiles = ["src"]\n',
                "src/x/__init__.py": "",
                "tests/test_x.py": "def test_x():\n    pass\n",
            }
        )
        self.assertEqual(result["profiles"], ["python"])
        self.assertIn("python-mypy", result["hook-groups"])
        self.assertIn("python-test", result["hook-groups"])
        self.assertIn("test.yml (python jobs)", result["workflows"])
        self.assertTrue(result["mypy-config"])

    def test_python_scripts_only_is_not_a_python_project(self):
        result = self.scan({"tool.py": "print(1)\n", "README.md": "x\n"})
        self.assertEqual(result["profiles"], ["docs"])
        self.assertNotIn("python-mypy", result["hook-groups"])

    def test_python_application_with_only_a_pixi_manifest(self):
        result = self.scan(
            {
                "backend/pixi.toml": '[dependencies]\npython = "3.13.*"\nfastapi = "*"\n',
                "backend/app/main.py": "",
                "backend/tests/test_main.py": "",
            }
        )
        self.assertEqual(result["python-dirs"], ["backend"])
        self.assertEqual(result["profiles"], ["fastapi-service"])
        self.assertIn("python-mypy", result["hook-groups"])

    def test_python_in_a_dev_feature_does_not_make_a_python_project(self):
        result = self.scan(
            {
                "pixi.toml": '[feature.dev.dependencies]\npython = ">=3.11"\n',
                "scripts/install_tools.py": "",
                "README.md": "x\n",
            }
        )
        self.assertFalse(result["python-project"])
        self.assertNotIn("python-mypy", result["hook-groups"])

    def test_fastapi_service_with_container(self):
        result = self.scan(
            {
                "pyproject.toml": '[project]\nname = "x"\ndependencies = ["fastapi>=0.1"]\n',
                "src/x/app.py": "",
                "tests/test_app.py": "",
                "Containerfile": "FROM python:3\n",
                ".env.example": "A=1\n",
            }
        )
        self.assertEqual(result["profiles"], ["fastapi-service"])
        self.assertIn("containers", result["hook-groups"])
        self.assertIn("trivy", result["hook-groups"])
        self.assertIn("trivy.yml", result["workflows"])

    def test_vite_ssr_frontend_without_tests(self):
        package = {
            "name": "f",
            "type": "module",
            "scripts": {"build:server": "vite build --ssr"},
            "dependencies": {"express": "^5", "react": "^18"},
            "devDependencies": {
                "vite": "^6",
                "@vitejs/plugin-react": "^4",
                "typescript": "^5",
            },
        }
        result = self.scan(
            {
                "frontend/package.json": json.dumps(package),
                "frontend/index.html": "<html></html>",
            }
        )
        self.assertEqual(result["profiles"], ["vite-ssr"])
        self.assertIn("js-biome", result["hook-groups"])
        self.assertIn("html-htmlhint", result["hook-groups"])
        self.assertNotIn("test.yml (js jobs)", result["workflows"])
        facts = result["node"]["frontend"]
        self.assertEqual(facts["type"], "module")
        self.assertEqual(facts["transformer"], ["@vitejs/plugin-react"])

    def test_nextjs_with_jest(self):
        package = {
            "scripts": {"test": "jest", "build": "next build"},
            "dependencies": {"next": "14", "react": "18"},
            "devDependencies": {
                "jest": "^29",
                "babel-jest": "^29",
                "eslint": "^8",
                "husky": "^8",
            },
        }
        result = self.scan(
            {
                "package.json": json.dumps(package),
                "package-lock.json": "{}",
                "src/app.test.tsx": "test('renders', () => {});\n",
            }
        )
        self.assertEqual(result["profiles"], ["nextjs"])
        self.assertIn("test.yml (js jobs)", result["workflows"])
        self.assertTrue(result["js-tests"])
        self.assertEqual(result["first-test"], [])
        facts = result["node"]["."]
        self.assertEqual(facts["test-runner"], ["jest"])
        self.assertEqual(facts["linters"], ["eslint", "husky"])
        self.assertEqual(facts["lockfile"], "package-lock.json")

    def test_a_text_with_exclamation_marks_does_not_switch_on_unsafe_yaml(self):
        result = self.scan(
            {
                ".github/workflows/x.yml": "jobs:\n  a:\n    steps:\n      - run: echo !important\n",
                "config.yml": "message: This is !important\n",
            }
        )
        self.assertFalse(result["check-yaml-unsafe"])
        self.assertEqual(result["yaml-custom-tags"], {})

    def test_a_js_test_runner_without_test_files_gets_no_job_but_an_offer(self):
        package = {
            "scripts": {"test": "jest"},
            "dependencies": {"next": "14", "react": "18"},
            "devDependencies": {"jest": "^29"},
        }
        result = self.scan({"package.json": json.dumps(package)})
        self.assertNotIn("test.yml (js jobs)", result["workflows"])
        self.assertFalse(result["js-tests"])
        self.assertEqual(result["first-test"], ["js"])

    def test_js_test_files_are_found_at_the_root_and_only_for_js_and_ts(self):
        package = {"dependencies": {"next": "14"}, "devDependencies": {"jest": "^29"}}
        for name, expected in {
            "__tests__/greeting.tsx": True,
            "frontend/__tests__/greeting.tsx": True,
            "src/greeting.spec.mjs": True,
            "__tests__/README.md": False,
            "__tests__/fixture.json": False,
            "my__tests__/greeting.js": False,
        }.items():
            result = self.scan({"package.json": json.dumps(package), name: "x\n"})
            self.assertEqual(result["js-tests"], expected, name)
            self.assertEqual(result["first-test"], [] if expected else ["js"], name)

    def test_a_pytest_dependency_without_test_files_gets_no_job_but_an_offer(self):
        result = self.scan(
            {
                "pyproject.toml": '[project]\nname = "x"\ndependencies = ["pytest"]\n',
                "src/x/__init__.py": "",
            }
        )
        self.assertTrue(result["pytest"])
        self.assertFalse(result["python-tests"])
        self.assertNotIn("python-test", result["hook-groups"])
        self.assertNotIn("test.yml (python jobs)", result["workflows"])
        self.assertEqual(result["first-test"], ["python"])

    def test_no_first_test_is_offered_when_tests_exist_or_there_is_no_code(self):
        with_tests = self.scan(
            {
                "pyproject.toml": '[project]\nname = "x"\n',
                "src/x/__init__.py": "",
                "tests/test_x.py": "def test_x():\n    pass\n",
            }
        )
        self.assertEqual(with_tests["first-test"], [])
        self.assertEqual(self.scan({"README.md": "x\n"})["first-test"], [])

    def test_pixi_tables_in_pyproject_are_reported(self):
        result = self.scan(
            {
                "pyproject.toml": '[project]\nname = "x"\n\n[tool.pixi.workspace]\nchannels = []\n',
                "svc/pyproject.toml": '[project]\nname = "y"\n',
                "pixi.toml": "[workspace]\n",
            }
        )
        self.assertEqual(result["pixi-in-pyproject"], ["pyproject.toml"])
        self.assertEqual(
            self.scan({"pixi.toml": "[workspace]\n"})["pixi-in-pyproject"], []
        )

    def test_nested_pixi_manifest_and_missing_lock(self):
        result = self.scan(
            {
                "pixi.toml": "[workspace]\n",
                "pixi.lock": "",
                "backend/pixi.toml": "[workspace]\n",
                "tool/pyproject.toml": "[tool.pixi.workspace]\n",
            }
        )
        found = {m["manifest"]: m["lock-tracked"] for m in result["pixi-manifests"]}
        self.assertEqual(
            found,
            {
                "pixi.toml": True,
                "backend/pixi.toml": False,
                "tool/pyproject.toml": False,
            },
        )

    def test_custom_tags_are_reported_per_file(self):
        result = self.scan(
            {"roles/a/vars/main.yml": "x: !vault |\n  data\n", "ok.yml": "a: 1\n"}
        )
        self.assertEqual(
            result["yaml-custom-tags"], {"!vault": ["roles/a/vars/main.yml"]}
        )
        self.assertTrue(result["check-yaml-unsafe"])

    @unittest.skipUnless(HAS_GIT, "needs git")
    def test_new_repository_with_nothing_committed(self):
        files = {
            "pixi.toml": "[workspace]\n",
            "pixi.lock": "version: 6\n",
            "site/package.json": '{"devDependencies": {"vite": "1"}}\n',
            "data/raw.json": "{}\n",
            ".gitignore": "data/\n",
        }

        def git(root, *args):
            subprocess.run(
                ["git", "-C", str(root), *args], check=True, capture_output=True
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            write(root, files)
            git(root, "init", "-q")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                listed = detect.list_files(root, use_git=True)
                result = detect.scan(root, use_git=True)
            # nothing is tracked yet: the files that would be added are used
            self.assertEqual(
                listed, [".gitignore", "pixi.lock", "pixi.toml", "site/package.json"]
            )
            self.assertIn("no tracked files", err.getvalue())
            self.assertEqual(result["node-dirs"], ["site"])
            self.assertEqual(
                result["pixi-manifests"],
                [{"manifest": "pixi.toml", "lock-tracked": True}],
            )

            # once something is tracked, only tracked files count, without a note
            git(root, "add", "pixi.toml")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(detect.list_files(root, use_git=True), ["pixi.toml"])
            self.assertEqual(err.getvalue(), "")

    def test_render_and_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(pathlib.Path(tmp), {"README.md": "x\n"})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(detect.main(["--no-git", tmp]), 0)
            self.assertIn("profiles: docs", out.getvalue())
            self.assertEqual(detect.main(["--no-git", tmp + "/missing"]), 2)


class PinReleaseToolsTests(unittest.TestCase):
    def release(self, digest="sha256:" + "1" * 64):
        names = set(pin_release.CATALOG["hadolint"]["assets"].values())
        return {
            "tag_name": "v2.15.1",
            "assets": [
                {
                    "name": n,
                    "digest": digest,
                    "browser_download_url": f"https://github.com/hadolint/hadolint/releases/download/v2.15.1/{n}",
                }
                for n in names
            ],
        }

    def test_pin(self):
        with mock.patch.object(pin_release, "api", return_value=self.release()):
            entry = pin_release.pin("hadolint")
        self.assertEqual(entry["version"], "2.15.1")
        self.assertIsNone(entry["member"])
        self.assertEqual(set(entry["assets"]), set(pin_release.PLATFORMS))
        self.assertEqual(entry["assets"]["linux-64"]["sha256"], "1" * 64)

    def test_missing_digest_fails_closed(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                pin_release, "api", return_value=self.release(digest=None)
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(pin_release.main(["hadolint"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("lookup failed", err.getvalue())

    def test_unknown_tool(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pin_release.main(["nosuchtool"]), 2)

    def test_output_is_loadable_by_install_tools(self):
        out = io.StringIO()
        with (
            mock.patch.object(pin_release, "api", return_value=self.release()),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(pin_release.main(["hadolint"]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "tools.json"
            path.write_text(out.getvalue(), encoding="utf-8")
            tools = install_tools.load_tools(path)
        self.assertEqual(tools["hadolint"].version, "2.15.1")


class InstallToolsTests(unittest.TestCase):
    def tool(self, sha="0" * 64):
        asset = install_tools.Asset("https://example.invalid/tool", sha)
        return install_tools.Tool("1.0.0", None, {"linux-64": asset})

    @staticmethod
    def patch_dirs(stack, tools_dir):
        stack.enter_context(mock.patch.object(install_tools, "TOOLS_DIR", tools_dir))
        stack.enter_context(
            mock.patch.object(install_tools, "BIN_DIR", tools_dir / "bin")
        )

    def test_load_tools_rejects_a_bad_checksum_or_url(self):
        for url, sha in (("https://x/y", "nothex"), ("http://x/y", "0" * 64)):
            data = {
                "tools": {
                    "t": {
                        "version": "1",
                        "member": None,
                        "assets": {"linux-64": {"url": url, "sha256": sha}},
                    }
                }
            }
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "tools.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    install_tools.load_tools(path)

    def test_download_refuses_plain_http(self):
        with self.assertRaises(ValueError):
            install_tools.download(
                "http://example.invalid/x", pathlib.Path("/nonexistent")
            )

    def test_checksum_mismatch_installs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools_dir = pathlib.Path(tmp) / ".tools"
            with contextlib.ExitStack() as stack:
                self.patch_dirs(stack, tools_dir)
                stack.enter_context(
                    mock.patch.object(install_tools, "download", return_value="f" * 64)
                )
                stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                with self.assertRaises(SystemExit) as caught:
                    install_tools.install("t", self.tool(), "linux-64")
            self.assertIn("SHA-256 mismatch", str(caught.exception))
            self.assertFalse((tools_dir / "bin" / "t").exists())

    def test_matching_checksum_installs_the_binary(self):
        def fake_download(url, dest):
            dest.write_bytes(b"#!/bin/sh\n")
            return "0" * 64

        with tempfile.TemporaryDirectory() as tmp:
            tools_dir = pathlib.Path(tmp) / ".tools"
            with contextlib.ExitStack() as stack:
                self.patch_dirs(stack, tools_dir)
                stack.enter_context(
                    mock.patch.object(
                        install_tools, "download", side_effect=fake_download
                    )
                )
                stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                install_tools.install("t", self.tool(), "linux-64")
            self.assertTrue((tools_dir / "bin" / "t").is_file())

    @staticmethod
    def make_tarball(path, members):
        """members: {name: bytes | ("symlink", target) | "dir"}"""
        with tarfile.open(path, "w:gz") as tar:
            for name, content in members.items():
                if content == "dir":
                    info = tarfile.TarInfo(name)
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
                elif isinstance(content, tuple):
                    info = tarfile.TarInfo(name)
                    info.type = tarfile.SYMTYPE
                    info.linkname = content[1]
                    tar.addfile(info)
                else:
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()

    def install_tarball(self, members, member="tool", sha=None):
        """Run install() on a tarball. Returns (tools_dir, exception or None)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        archive = pathlib.Path(tmp.name) / "tool.tar.gz"
        real_sha = self.make_tarball(archive, members)
        tools_dir = pathlib.Path(tmp.name) / ".tools"
        asset = install_tools.Asset(
            "https://example.invalid/tool.tar.gz", sha or real_sha
        )
        tool = install_tools.Tool("1.0.0", member, {"linux-64": asset})

        def fake_download(url, dest):
            dest.write_bytes(archive.read_bytes())
            return real_sha

        caught = None
        with contextlib.ExitStack() as stack:
            self.patch_dirs(stack, tools_dir)
            stack.enter_context(
                mock.patch.object(install_tools, "download", side_effect=fake_download)
            )
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            try:
                install_tools.install("t", tool, "linux-64")
            except (SystemExit, KeyError, ValueError) as exc:
                caught = exc
        return tools_dir, caught

    def assert_nothing_installed(self, tools_dir):
        self.assertFalse((tools_dir / "bin" / "t").exists())
        self.assertFalse((tools_dir / "t.installed").exists())
        leftovers = (
            [p.name for p in (tools_dir / "bin").glob("*")]
            if (tools_dir / "bin").exists()
            else []
        )
        self.assertEqual(leftovers, [])

    def test_a_tarball_member_is_installed_alone(self):
        tools_dir, caught = self.install_tarball(
            {"README": b"readme", "tool": b"#!/bin/sh\necho hi\n", "other": b"x"}
        )
        self.assertIsNone(caught)
        installed = tools_dir / "bin" / "t"
        self.assertEqual(installed.read_bytes(), b"#!/bin/sh\necho hi\n")
        self.assertTrue(installed.stat().st_mode & 0o100)
        self.assertEqual(sorted(p.name for p in (tools_dir / "bin").iterdir()), ["t"])
        self.assertEqual(
            (tools_dir / "t.installed").read_text(),
            f"1.0.0 {hashlib.sha256((tools_dir.parent / 'tool.tar.gz').read_bytes()).hexdigest()}\n",
        )

    def test_a_missing_tarball_member_installs_nothing(self):
        tools_dir, caught = self.install_tarball({"other": b"x"})
        self.assertIsInstance(caught, KeyError)
        self.assert_nothing_installed(tools_dir)

    def test_a_symlink_or_directory_member_is_rejected(self):
        for content in (("symlink", "/etc/passwd"), "dir"):
            tools_dir, caught = self.install_tarball({"tool": content})
            self.assertIsInstance(caught, ValueError, content)
            self.assertIn("not a regular file", str(caught))
            self.assert_nothing_installed(tools_dir)

    def test_a_checksum_mismatch_extracts_nothing_from_the_tarball(self):
        with mock.patch.object(install_tools, "extract_member") as extract:
            tools_dir, caught = self.install_tarball({"tool": b"x"}, sha="f" * 64)
        self.assertIsInstance(caught, SystemExit)
        self.assertIn("SHA-256 mismatch", str(caught))
        extract.assert_not_called()
        self.assert_nothing_installed(tools_dir)


class DownloadRedirectTests(unittest.TestCase):
    def follow(self, newurl):
        handler = install_tools.RedirectPolicy()
        request = urllib.request.Request(
            "https://github.com/o/r/releases/download/v1/x"
        )
        return handler.redirect_request(request, io.BytesIO(), 302, "Found", {}, newurl)

    def test_github_hosts_are_followed_over_https(self):
        for newurl in (
            "https://release-assets.githubusercontent.com/github-production/x?sig=1",
            "https://objects.githubusercontent.com/x",
            "https://github.com/o/r/releases/download/v1/y",
        ):
            self.assertEqual(self.follow(newurl).full_url, newurl)

    def test_other_hosts_and_plain_http_are_refused(self):
        for newurl in (
            "http://github.com/o/r/x",
            "http://objects.githubusercontent.com/x",
            "https://evil.example/x",
            "https://githubusercontent.com.evil.example/x",
            "https://evilgithub.com/x",
            "https://notgithubusercontent.com/x",
            "ftp://github.com/x",
            "//evil.example/x",
        ):
            with self.assertRaises(urllib.error.HTTPError, msg=newurl) as caught:
                self.follow(newurl)
            self.assertIn("refusing a redirect", caught.exception.msg)
            self.assertNotIn("?", caught.exception.msg)  # a signed query is not echoed

    def test_a_refused_redirect_is_not_retried(self):
        self.assertEqual(install_tools.MAX_REDIRECTS, 3)
        calls = []

        class Opener:
            def open(self, url, timeout):
                calls.append(url)
                raise urllib.error.HTTPError(url, 302, "refusing a redirect", {}, None)

        with (
            mock.patch.object(install_tools, "opener", return_value=Opener()),
            mock.patch.object(install_tools.time, "sleep") as sleep,
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaises(urllib.error.HTTPError),
        ):
            install_tools.download("https://github.com/o/r/x", pathlib.Path(tmp) / "f")
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_every_hop_counts_even_when_the_destination_repeats(self):
        handler = install_tools.RedirectPolicy()
        a = "https://objects.githubusercontent.com/a"
        b = "https://objects.githubusercontent.com/b"
        for chain in ([a, a, a, a], [a, a, b, b], [a, b, a, b]):
            request = urllib.request.Request("https://github.com/o/r/x")
            followed = 0
            with self.assertRaises(urllib.error.HTTPError, msg=chain) as caught:
                for newurl in chain:
                    request = handler.redirect_request(
                        request, io.BytesIO(), 302, "Found", {}, newurl
                    )
                    followed += 1
            self.assertEqual(followed, 3, chain)
            self.assertIn("more than 3 redirects", caught.exception.msg)

    def test_three_redirects_are_followed(self):
        handler = install_tools.RedirectPolicy()
        request = urllib.request.Request("https://github.com/o/r/x")
        for newurl in (
            "https://github.com/o/r/y",
            "https://objects.githubusercontent.com/z",
            "https://github.com/o/r/w",
        ):
            request = handler.redirect_request(
                request, io.BytesIO(), 302, "Found", {}, newurl
            )
        self.assertEqual(request.hops, 3)

    def test_download_hashes_what_the_opener_returns(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Opener:
            def open(self, url, timeout):
                return Response(b"payload")

        with (
            mock.patch.object(install_tools, "opener", return_value=Opener()),
            tempfile.TemporaryDirectory() as tmp,
        ):
            dest = pathlib.Path(tmp) / "f"
            digest = install_tools.download("https://github.com/o/r/x", dest)
            self.assertEqual(digest, hashlib.sha256(b"payload").hexdigest())
            self.assertEqual(dest.read_bytes(), b"payload")


class TemplateTests(unittest.TestCase):
    EXTRA_KEYS = frozenset({
        "REPO_NAME", "REPO_DESCRIPTION", "REPO_PURPOSE", "DEFAULT_BRANCH", "BASE_REMOTE", "PY_DIR", "JS_DIR",
        "PROJECT_NOTES", "YEAR", "COPYRIGHT_HOLDER", "SCOPE_HUMAN", "SCOPE_AI", "PURPOSE", "PROVIDERS", "MODELS",
        "LEVEL", "INPUT_DATA", "DATE", "TOOLS",
    })  # fmt: skip

    @staticmethod
    def version_keys():
        script = (SKILL / "scripts" / "latest_versions.py").read_text(encoding="utf-8")
        keys = set(re.findall(r'lookup\(\s*"([A-Z0-9_]+)"', script))
        loop = re.search(r"for package in \(([^)]*)\):", script)
        keys |= {
            "VER_" + name.upper() for name in re.findall(r'"([a-z]+)"', loop.group(1))
        }
        return keys

    def test_every_placeholder_has_a_source(self):
        known = self.version_keys() | self.EXTRA_KEYS
        for path in sorted((SKILL / "assets").rglob("*")):
            if not path.is_file():
                continue
            for key in re.findall(
                r"__([A-Z][A-Z0-9_]*[A-Z0-9])__", path.read_text(encoding="utf-8")
            ):
                self.assertIn(
                    key,
                    known,
                    f"{path.relative_to(SKILL)}: placeholder {key} has no source",
                )

    def test_new_templates_fill_completely(self):
        values = {key: "1.2.3" for key in self.version_keys() | self.EXTRA_KEYS}
        values.update(
            SETUP_PIXI_SHA="a" * 40,
            DEFAULT_BRANCH="main",
            PY_DIR="backend",
            JS_DIR="frontend",
        )
        templates = [
            "assets/github/workflows/lint.yml",
            "assets/github/workflows/pixi-lock.yml",
            "assets/github/workflows/test.yml",
            "assets/github/workflows/trivy.yml",
            "assets/biome.json",
            *sorted(
                str(p.relative_to(SKILL))
                for p in (SKILL / "assets" / "hooks").iterdir()
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            values_file = pathlib.Path(tmp) / "values.env"
            values_file.write_text(
                "".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8"
            )
            for template in templates:
                run = subprocess.run(
                    [
                        sys.executable,
                        str(SKILL / "scripts" / "fill.py"),
                        str(values_file),
                        str(SKILL / template),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(run.returncode, 0, f"{template}: {run.stderr}")
                self.assertNotRegex(run.stdout, r"__[A-Z][A-Z0-9_]*__")

    def test_hook_fragments_are_whole_configs(self):
        for path in sorted((SKILL / "assets" / "hooks").glob("*.yaml")):
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^repos:$", path.name)
            self.assertRegex(text, r"(?m)^  - repo: ", path.name)

    def test_pixi_lock_workflow_finds_the_same_pyproject_manifests_as_the_detector(
        self,
    ):
        text = (SKILL / "assets" / "github" / "workflows" / "pixi-lock.yml").read_text(
            encoding="utf-8"
        )
        match = re.search(r"grep (-\w+) '([^']+)' \{\}", text)
        self.assertIsNotNone(match)
        for content, expected in {
            "[tool.pixi.workspace]\nchannels = []\n": True,
            '[tool.pixi]\nworkspace = { channels = ["conda-forge"] }\n': True,
            '[project]\nname = "x"\n': False,
            "[tool.pixie]\nx = 1\n": False,
            "  [tool.pixi.workspace]\nchannels = []\n": True,
            "\t[tool.pixi]\nworkspace = {}\n": True,
            '[project]\nx = "[tool.pixi.fake]"\n': False,
        }.items():
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "pyproject.toml"
                path.write_text(content, encoding="utf-8")
                found = subprocess.run(
                    ["grep", match.group(1), match.group(2), str(path)],
                    capture_output=True,
                    check=False,
                ).returncode
                detected = bool(
                    detect.scan(pathlib.Path(tmp), use_git=False)["pixi-in-pyproject"]
                )
            self.assertEqual(found == 0, expected, content)
            self.assertEqual(detected, expected, content)

    def test_json_and_workflow_assets_parse(self):
        json.loads(
            (SKILL / "assets" / "editorconfig-checker.json").read_text(encoding="utf-8")
        )
        text = (SKILL / "assets" / "github" / "workflows" / "test.yml").read_text(
            encoding="utf-8"
        )
        for job in (
            "python-test",
            "python-typecheck",
            "python-build",
            "js-test",
            "js-typecheck",
            "js-build",
        ):
            self.assertRegex(text, rf"(?m)^  {job}:$")


if __name__ == "__main__":
    unittest.main()

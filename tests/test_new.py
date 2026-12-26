"""czdev new writes the chosen display name into the scaffolded app-builder.json."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("git"), "czdev new requires git")
class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.template = self.root / "template"
        self.template.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.template)], check=True)
        (self.template / "CMakeLists.txt").write_text(
            'project(template_app)\nset(APP_DISPLAY_NAME "TemplateApp")\n', encoding="utf-8"
        )
        images = self.template / "assets" / "images"
        images.mkdir(parents=True)
        (images / "template.png").write_bytes(b"test fixture")

    def scaffold(self, manifest, *args):
        if isinstance(manifest, str):
            (self.template / "app-builder.json").write_text(manifest, encoding="utf-8")
        elif manifest is not None:
            (self.template / "app-builder.json").write_text(json.dumps(manifest), encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.template, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Fixture"],
            cwd=self.template,
            check=True,
        )
        target = self.root / "generated"
        subprocess.run(
            [
                str(ROOT / "czdev"),
                "new",
                "test-app",
                "--no-git",
                "--template",
                self.template.as_uri(),
                "--dir",
                str(target),
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return target

    def manifest(self, target):
        return json.loads((target / "app-builder.json").read_text(encoding="utf-8"))

    def fixture(self):
        return {
            "app_name": "Template",
            "package_name": "template_app",
            "version": "0.2.1",
            "store": {
                "summary": "TODO: a summary",
                "categories": ["TemplateApp tools", "Games"],
                "screenshots": ["screenshot/test.png"],
                "icon": "assets/images/template.png",
                "author": {"display_name": "Keep this name"},
                "permissions": {"camera": False, "network": True},
            },
        }

    def test_display_name_becomes_store_title(self):
        fixture = self.fixture()
        target = self.scaffold(fixture, "--display-name", "Alternate Title")
        raw = self.manifest(target)
        self.assertEqual(raw["app_name"], "Alternate Title")
        self.assertEqual(raw["package_name"], "test-app")
        self.assertEqual(raw["version"], fixture["version"])
        self.assertEqual(raw["store"]["icon"], "assets/images/test-app.png")
        self.assertEqual(raw["store"]["author"], fixture["store"]["author"])
        self.assertEqual(raw["store"]["categories"], ["Alternate Title tools", "Games"])
        self.assertEqual(raw["store"]["screenshots"], fixture["store"]["screenshots"])
        self.assertEqual(raw["store"]["permissions"], fixture["store"]["permissions"])
        self.assertTrue((target / raw["store"]["icon"]).exists())
        self.assertIn('APP_DISPLAY_NAME "Alternate Title"', (target / "CMakeLists.txt").read_text())

    def test_derived_display_name_when_omitted_and_app_name_missing(self):
        fixture = self.fixture()
        del fixture["app_name"]
        target = self.scaffold(fixture)
        raw = self.manifest(target)
        self.assertEqual(raw["app_name"], "Test App")

    def test_manifest_json_escaping_with_placeholder_values(self):
        fixture = self.fixture()
        fixture["store"]["summary"] = "TemplateApp summary"
        title = 'Café "Clock" \\ Time'
        target = self.scaffold(fixture, "--display-name", title)
        raw = self.manifest(target)
        self.assertEqual(raw["app_name"], title)
        self.assertEqual(raw["store"]["summary"], title + " summary")

    def test_template_without_manifest_is_left_without_one(self):
        target = self.scaffold(None)
        self.assertFalse((target / "app-builder.json").exists())
        self.assertIn('APP_DISPLAY_NAME "Test App"', (target / "CMakeLists.txt").read_text())

    def test_manifest_that_is_not_json_keeps_text_substitution(self):
        raw_manifest = '{ // custom template manifest\n  "package_name": "template_app",\n  "app_name": "Template"\n}\n'
        target = self.scaffold(raw_manifest)
        text = (target / "app-builder.json").read_text(encoding="utf-8")
        self.assertIn('"package_name": "test-app"', text)
        self.assertIn('"app_name": "Template"', text)

    def test_valid_json_non_object_manifest_keeps_text_substitution(self):
        target = self.scaffold('["template_app", "TemplateApp"]\n')
        text = (target / "app-builder.json").read_text(encoding="utf-8")
        self.assertEqual(text, '["test-app", "Test App"]\n')

    def test_only_root_manifest_is_rewritten(self):
        nested = self.template / "sub"
        nested.mkdir()
        (nested / "app-builder.json").write_text(
            json.dumps({"app_name": "Nested", "package_name": "template_app"}), encoding="utf-8"
        )
        target = self.scaffold(self.fixture(), "--display-name", "Alternate Title")
        data = json.loads((target / "sub" / "app-builder.json").read_text(encoding="utf-8"))
        self.assertEqual(data["app_name"], "Nested")
        self.assertEqual(data["package_name"], "test-app")

    def test_deeply_nested_manifest_falls_back_without_crashing(self):
        raw_manifest = '{"app_name":"Template","deep":' + '{"x":' * 1100 + "1" + "}" * 1100 + "}\n"
        target = self.scaffold(raw_manifest)
        text = (target / "app-builder.json").read_text(encoding="utf-8")
        self.assertEqual(text, raw_manifest)


if __name__ == "__main__":
    unittest.main()

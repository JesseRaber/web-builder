"""Unit tests for the open-source Web Builder starter plugin."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
EXPECTED_SKILLS = [
    "website-build-and-launch",
    "website-content-and-maintenance",
    "website-seo-audit",
    "website-competitor-research",
    "search-performance-review",
    "audience-research",
]


class WebBuilderPublicStarterTests(unittest.TestCase):
    def test_prompt_only_skills_and_mit_metadata(self):
        lic = (REPO / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic)
        self.assertIn("Jesse Raber", lic)
        self.assertFalse((REPO / "contracts").exists())

        actual_skills = sorted(p.name for p in (REPO / "skills").iterdir() if p.is_dir())
        self.assertEqual(actual_skills, sorted(EXPECTED_SKILLS))

        for sid in EXPECTED_SKILLS:
            sdir = REPO / "skills" / sid
            self.assertTrue((sdir / "SKILL.md").is_file())
            self.assertFalse((sdir / "scripts").exists(), f"Unexpected scripts/ in public skill {sid}")
            txt = (sdir / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("license: MIT", txt)
            self.assertIn("https://github.com/JesseRaber/web-builder", txt)
            self.assertIn("https://jesseraber.net", txt)

        for mrel in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
            m = json.loads((REPO / mrel).read_text(encoding="utf-8"))
            self.assertEqual(m["license"], "MIT")
            self.assertEqual(m["repository"], "https://github.com/JesseRaber/web-builder")
            self.assertEqual(m["author"]["url"], "https://jesseraber.net")

    def test_deterministic_package_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            d1, d2 = t / "b1", t / "b2"
            subprocess.run([sys.executable, str(REPO / "packaging" / "build_packages.py"), str(d1)], check=True)
            subprocess.run([sys.executable, str(REPO / "packaging" / "build_packages.py"), str(d2)], check=True)
            self.assertEqual((d1 / "SHA256SUMS.txt").read_bytes(), (d2 / "SHA256SUMS.txt").read_bytes())
            zips = sorted(p.name for p in d1.glob("*.zip"))
            self.assertEqual(len(zips), 9)


if __name__ == "__main__":
    unittest.main()

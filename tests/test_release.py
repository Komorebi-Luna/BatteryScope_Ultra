# SPDX-License-Identifier: GPL-3.0-only
"""Release rules use synthetic paths only."""
from unittest import TestCase
from scripts.package_release import check_path, validate


class ReleasePolicy(TestCase):
    def test_sensitive_paths(self):
        for name in ("docs/Config.JSON", "docs/DATA/p.txt", "_internal/Backup/a.txt",
                     "docs/../key", "/drive", "C:/file", "docs/s.APK", "_internal/AdbKey",
                     "docs/snapshots/test", "docs/.env.local", "tmp/a", "report.PFX", "docs/a.miora"):
            with self.subTest(path=name), self.assertRaises(ValueError):
                check_path(name)

    def test_dependencies(self):
        for file in ("Qt6VirtualKeyboard.dll", "QT6QMLMODELS.DLL", "Qt6Pdf.dll", "qpdf.dll",
                     "opengl32sw.dll", "api-ms-win-crt-runtime-l1-1-0.dll", "ucrtbase.dll",
                     "MSVCP140_2.dll", "VCRUNTIME140_1.dll"):
            with self.subTest(file=file), self.assertRaises(ValueError):
                check_path("_internal/PySide6/" + file)
        check_path("_internal/PySide6/Qt6PrintSupport.dll")

    def test_path_collisions_and_incomplete_layout(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate(["README.md", "readme.md"])
        with self.assertRaisesRegex(ValueError, "ui/wireless.pyd"):
            validate(["_internal/wireless.pyd"])

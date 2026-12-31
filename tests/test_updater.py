# SPDX-License-Identifier: GPL-3.0-only
"""Offline tests for GitHub/CDN update checks, verified staging and update dialogs."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import updater

try:
    from tests.test_ui_and_export import HAS_PYSIDE6, _pump
except Exception:
    HAS_PYSIDE6 = False


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _release_zip(docs: dict[str, str] | None = None) -> bytes:
    files = {
        "BatteryScope Ultra/BatteryScope_Ultra.exe": b"MZ-new-exe",
        "BatteryScope Ultra/_internal/runtime.txt": b"runtime",
        "BatteryScope Ultra/docs/CHANGELOG-V4.3.2.md": "# BatteryScope Ultra V4.3.2 更新日志\n\n- 完整更新日志条目\n".encode("utf-8"),
    }
    for name, text in (docs or {}).items():
        files[f"BatteryScope Ultra/docs/{name}"] = text.encode("utf-8")
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class UpdateCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bs_update_")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_version_parse_compare(self):
        self.assertEqual(updater.parse_version("v4.3.2"), (4, 3, 2, 0))
        self.assertEqual(updater.parse_version("V4.3.2.1"), (4, 3, 2, 1))
        self.assertEqual(updater.format_version("v4.3.2.0"), "4.3.2")
        self.assertIsNone(updater.parse_version("latest"))
        self.assertTrue(updater.is_newer("4.3.3", "4.3.2"))
        self.assertTrue(updater.is_newer("v4.10.0", "4.9.9"))
        self.assertFalse(updater.is_newer("4.3.2", "4.3.2"))
        self.assertFalse(updater.is_newer("4.3.1", "4.3.2"))

    def test_manifest_build_normalize_and_notes(self):
        docs = self.root / "docs"
        docs.mkdir()
        for ver in ("4.3.1", "4.3.2", "4.3.3"):
            (docs / f"CHANGELOG-V{ver}.md").write_text(f"# BatteryScope Ultra V{ver} 更新日志\n\n- 版本 {ver} 完整条目\n", encoding="utf-8")
        zpath = self.root / updater.format_version("4.3.3") / "pkg.zip"
        zpath.parent.mkdir()
        zpath.write_bytes(b"zip-bytes")
        manifest = updater.build_manifest("4.3.3", zpath, docs, published_at="2027-01-01T00:00:00")
        norm = updater.normalize_manifest(json.loads(json.dumps(manifest)))
        self.assertEqual(norm["version"], "4.3.3")
        self.assertEqual(norm["zip_name"], "BatteryScope_Ultra_V4.3.3_Windows_x64.zip")
        self.assertEqual(norm["zip_sha256"], _sha(b"zip-bytes"))
        self.assertEqual([x["version"] for x in norm["changelogs"]], ["4.3.1", "4.3.2", "4.3.3"])
        rel = updater.manifest_release(norm)
        self.assertEqual(rel["zip_asset"]["url"], "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/download/v4.3.3/BatteryScope_Ultra_V4.3.3_Windows_x64.zip")
        self.assertEqual(rel["zip_sha256"], _sha(b"zip-bytes"))
        notes = updater.notes_from_changelogs(norm["changelogs"], "4.3.1", "4.3.3")
        self.assertEqual([x["version"] for x in notes], ["4.3.3", "4.3.2"])
        joined = updater.combine_notes(notes)
        self.assertLess(joined.index("版本 4.3.3 完整条目"), joined.index("版本 4.3.2 完整条目"))
        self.assertIn("版本 4.3.2 完整条目", joined)
        self.assertIn("版本 4.3.3 完整条目", joined)
        self.assertNotIn("版本 4.3.1 完整条目", joined)

    def test_manifest_validation_rejects_bad_data(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "CHANGELOG-V4.3.2.md").write_text("# V4.3.2\n\n内容", encoding="utf-8")
        zp = self.root / "a.zip"
        zp.write_bytes(b"x")
        good = updater.build_manifest("4.3.2", zp, docs)
        for mutate in (
            lambda d: d.update(schema=2),
            lambda d: d.update(version="bad"),
            lambda d: d.update(zip_sha256="123"),
            lambda d: d.update(zip_size=0),
            lambda d: d.update(changelogs=[]),
            lambda d: d.update(zip_name="other.zip"),
        ):
            data = json.loads(json.dumps(good))
            mutate(data)
            with self.assertRaises(updater.UpdateError):
                updater.normalize_manifest(data)

    def test_check_for_update_prefers_manifest_and_falls_back_to_api(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "CHANGELOG-V4.3.2.md").write_text("# V4.3.2\n\n- 新条目", encoding="utf-8")
        zp = self.root / "pkg.zip"
        zp.write_bytes(b"z")
        manifest = updater.normalize_manifest(updater.build_manifest("4.3.2", zp, docs))
        with patch.object(updater, "fetch_manifest", return_value=manifest), \
                patch.object(updater, "_check_github_api", side_effect=AssertionError("should not call GitHub API")):
            res = updater.check_for_update("4.3.1")
        self.assertEqual(res["source"], "manifest")
        self.assertEqual(res["target"]["version"], "4.3.2")
        self.assertIn("新条目", res["notes"][0]["text"])
        with patch.object(updater, "fetch_manifest", return_value=manifest):
            res2 = updater.check_for_update("4.3.2")
        self.assertIsNone(res2["target"])
        # manifest mirrors unavailable -> GitHub API fallback
        fake = {"latest": {"version": "4.3.3"}, "target": {"version": "4.3.3", "notes": [{"version": "4.3.3", "text": "x"}]},
                "releases": [], "notes": [{"version": "4.3.3", "text": "x"}]}
        with patch.object(updater, "fetch_manifest", side_effect=updater.UpdateError("offline")), \
                patch.object(updater, "_check_github_api", return_value=fake) as api:
            res3 = updater.check_for_update("4.3.2")
        api.assert_called_once()
        self.assertEqual(res3["source"], "github")
        self.assertEqual(res3["target"]["version"], "4.3.3")

    def test_fetch_manifest_prefers_highest_version_across_routes(self):
        def raw_manifest(ver: str, marker: str) -> str:
            return json.dumps({
                "schema": 1, "version": ver, "tag": f"v{ver}", "name": f"BatteryScope Ultra V{ver}",
                "zip_name": f"BatteryScope_Ultra_V{ver}_Windows_x64.zip", "zip_size": 123,
                "zip_sha256": "a" * 64,
                "changelogs": [{"version": ver, "text": f"# BatteryScope Ultra V{ver} 更新日志\n\n- {marker}"}],
            })

        calls = []
        old = raw_manifest("4.3.2", "旧缓存")
        new = raw_manifest("4.3.3", "新版本")

        def fake_text(url, timeout=8.0, limit=2_000_000):
            calls.append(url)
            if "gh-proxy.com" in url:
                return new
            if "raw.githubusercontent.com" in url:
                return old          # simulate one mirror still serving the previous manifest
            raise updater.UpdateError("blocked")

        with patch.object(updater, "_get_text", side_effect=fake_text):
            m = updater.fetch_manifest(timeout=1.0)
        self.assertEqual(m["version"], "4.3.3")
        self.assertTrue(any("raw.githubusercontent.com" in u for u in calls))
        with patch.object(updater, "_get_text", side_effect=updater.UpdateError("offline")):
            with self.assertRaises(updater.UpdateError):
                updater.fetch_manifest(timeout=0.5)

    def test_safe_extract_and_find_root(self):
        good = self.root / "good.zip"
        _make_zip(good, {
            "BatteryScope Ultra/BatteryScope_Ultra.exe": b"exe",
            "BatteryScope Ultra/_internal/a.txt": b"a",
            "BatteryScope Ultra/docs/CHANGELOG-V4.3.2.md": b"log",
        })
        out = self.root / "out"
        updater.safe_extract_zip(good, out)
        self.assertEqual(updater.find_package_root(out), out / "BatteryScope Ultra")
        bad = self.root / "bad.zip"
        _make_zip(bad, {"../evil.txt": b"x"})
        with self.assertRaises(updater.UpdateError):
            updater.safe_extract_zip(bad, self.root / "bad_out")
        self.assertFalse((self.root / "evil.txt").exists())
        abszip = self.root / "abs.zip"
        _make_zip(abszip, {"/evil.txt": b"x"})
        with self.assertRaises(updater.UpdateError):
            updater.safe_extract_zip(abszip, self.root / "abs_out")

    def test_download_candidates_include_mirrors(self):
        url = "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/download/v4.3.2/BatteryScope_Ultra_V4.3.2_Windows_x64.zip"
        cands = updater.download_candidates(url)
        self.assertEqual(cands[0], url)
        self.assertGreaterEqual(len(cands), 3)
        self.assertTrue(any("gh-proxy.com" in c for c in cands))
        self.assertTrue(any("ghproxy.net" in c for c in cands))
        self.assertTrue(all(c == url or c.endswith(url) for c in cands))

    def test_prepare_update_falls_back_between_download_routes(self):
        zip_bytes = _release_zip()
        digest = _sha(zip_bytes)
        release = {
            "version": "4.3.2", "zip_name": "BatteryScope_Ultra_V4.3.2_Windows_x64.zip",
            "zip_asset": {"name": "BatteryScope_Ultra_V4.3.2_Windows_x64.zip", "size": len(zip_bytes),
                          "url": "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/download/v4.3.2/BatteryScope_Ultra_V4.3.2_Windows_x64.zip"},
            "zip_sha256": digest, "sums_asset": None,
        }
        calls = []
        events = []

        def fake_download(url, dest, **kw):
            calls.append(url)
            if len(calls) == 1:
                raise updater.UpdateError("blocked")
            if len(calls) == 2:
                dest.write_bytes(b"tampered")
                return dest
            dest.write_bytes(zip_bytes)
            return dest

        with patch.object(updater, "_download_to", side_effect=fake_download):
            prep = updater.prepare_update(release, "4.3.1", base_dir=self.root / "upd",
                                          status=events.append, run_self_test=False)
        self.assertEqual(len(calls), 3)
        self.assertEqual(prep["version"], "4.3.2")
        root = Path(prep["staging"])
        self.assertTrue((root / "BatteryScope_Ultra.exe").is_file())
        self.assertTrue((root / "_internal" / "runtime.txt").is_file())
        self.assertTrue((root / "docs" / "CHANGELOG-V4.3.2.md").is_file())
        self.assertTrue(any("线路" in e for e in events))

    def test_prepare_update_rejects_hash_mismatch_and_bad_zip(self):
        release = {
            "version": "4.3.2", "zip_name": "BatteryScope_Ultra_V4.3.2_Windows_x64.zip",
            "zip_asset": {"name": "BatteryScope_Ultra_V4.3.2_Windows_x64.zip", "size": 0,
                          "url": "https://github.com/x/y.zip"},
            "zip_sha256": "0" * 64, "sums_asset": None,
        }

        def fake_bad(url, dest, **kw):
            dest.write_bytes(b"wrong")
            return dest

        with patch.object(updater, "_download_to", side_effect=fake_bad):
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(release, "4.3.1", base_dir=self.root / "upd2", run_self_test=False)
        # valid checksum but ZIP missing executable / changelog
        zfile = self.root / "badpkg.zip"
        _make_zip(zfile, {"x.txt": b"x"})
        data = zfile.read_bytes()
        bad_release = dict(release, zip_asset={"name": release["zip_name"], "size": len(data), "url": "https://github.com/x/y.zip"},
                           zip_sha256=_sha(data))

        def fake_write(url, dest, **kw):
            dest.write_bytes(data)
            return dest

        with patch.object(updater, "_download_to", side_effect=fake_write):
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(bad_release, "4.3.1", base_dir=self.root / "upd3", run_self_test=False)

    def test_state_pending_marker_and_startup_changelog(self):
        docs = self.root / "docs"
        docs.mkdir()
        for ver in ("4.3.1", "4.3.2", "4.3.3"):
            (docs / f"CHANGELOG-V{ver}.md").write_text(f"# BatteryScope Ultra V{ver} 更新日志\n\n- {ver} 全部内容", encoding="utf-8")
        state_dir = self.root / "state"
        state_dir.mkdir()
        with patch.object(updater, "app_state_dir", return_value=state_dir):
            self.assertEqual(updater.load_state()["auto_check"], True)
            # first ever launch (fresh extraction): show the current version full changelog once
            first = updater.startup_changelog(docs, "4.3.2")
            self.assertEqual(first["reason"], "first_run")
            self.assertIsNone(first["from_version"])
            self.assertEqual([x["version"] for x in first["notes"]], ["4.3.2"])
            updater.mark_version_seen("4.3.2")
            self.assertEqual(updater.load_state()["last_run_version"], "4.3.2")
            self.assertIsNone(updater.startup_changelog(docs, "4.3.2"))
            # pending marker (external updater) triggers the new version full log
            updater.write_pending_update("4.3.2", "4.3.3")
            info = updater.startup_changelog(docs, "4.3.3")
            self.assertEqual(info["reason"], "update")
            self.assertEqual(info["from_version"], "4.3.2")
            self.assertIn("4.3.3 全部内容", info["text"])
            self.assertNotIn("4.3.2 全部内容", info["text"])
            self.assertTrue(info["pending"])
            updater.mark_version_seen("4.3.3")
            self.assertFalse(updater.pending_file().exists())
            self.assertIsNone(updater.startup_changelog(docs, "4.3.3"))
            # jump multiple versions without marker -> all intermediate local changelogs
            updater.save_state({"last_run_version": "4.3.1"})
            info2 = updater.startup_changelog(docs, "4.3.3")
            self.assertEqual([x["version"] for x in info2["notes"]], ["4.3.3", "4.3.2"])
            # legacy install without state file but with existing data -> manual upgrade current changelog
            (state_dir / "update_state.json").unlink()
            info3 = updater.startup_changelog(docs, "4.3.2", legacy_data_exists=True)
            self.assertEqual(info3["reason"], "manual_upgrade")
            self.assertEqual([x["version"] for x in info3["notes"]], ["4.3.2"])
            info_fresh = updater.startup_changelog(docs, "4.3.2", legacy_data_exists=False)
            self.assertEqual(info_fresh["reason"], "first_run")
            self.assertEqual([x["version"] for x in info_fresh["notes"]], ["4.3.2"])
            # skipped version and auto check state persist
            updater.save_state({"skipped_version": "4.3.3", "auto_check": False})
            st = updater.load_state()
            self.assertEqual(st["skipped_version"], "4.3.3")
            self.assertFalse(st["auto_check"])

    def test_startup_pending_from_unknown_shows_target_only(self):
        docs = self.root / "docs"
        docs.mkdir()
        for ver in ("4.3.0", "4.3.2"):
            (docs / f"CHANGELOG-V{ver}.md").write_text(f"# V{ver}\n\n- {ver}", encoding="utf-8")
        state_dir = self.root / "state2"
        state_dir.mkdir()
        with patch.object(updater, "app_state_dir", return_value=state_dir):
            updater.write_pending_update("", "4.3.2")
            info = updater.startup_changelog(docs, "4.3.2")
            self.assertEqual([x["version"] for x in info["notes"]], ["4.3.2"])
            self.assertIsNone(info["from_version"])


    def test_delta_package_build_validate_select_and_prepare(self):
        import io
        old_files = {
            "BatteryScope Ultra/BatteryScope_Ultra.exe": b"old-exe",
            "BatteryScope Ultra/_internal/app.pyd": b"old-app",
            "BatteryScope Ultra/_internal/keep.dll": b"keep",
            "BatteryScope Ultra/docs/CHANGELOG-V4.3.3.md": b"# old log",
            "BatteryScope Ultra/obsolete.txt": b"remove-me",
        }
        new_files = {
            "BatteryScope Ultra/BatteryScope_Ultra.exe": b"new-exe",
            "BatteryScope Ultra/_internal/app.pyd": b"new-app",
            "BatteryScope Ultra/_internal/keep.dll": b"keep",
            "BatteryScope Ultra/_internal/added.dll": b"added",
            "BatteryScope Ultra/docs/CHANGELOG-V4.3.3.md": b"# old log",
            "BatteryScope Ultra/docs/CHANGELOG-V4.3.4.md": "# BatteryScope Ultra V4.3.4 更新日志\n\n- delta test".encode("utf-8"),
        }
        def mk(path, files):
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
                for k, v in files.items(): zf.writestr(k, v)
        old_zip, new_zip, delta_zip = self.root/"old.zip", self.root/"new.zip", self.root/"delta.zip"
        mk(old_zip, old_files); mk(new_zip, new_files)
        dm = updater.build_delta_package(old_zip, new_zip, "4.3.3", "4.3.4", delta_zip)
        self.assertEqual(dm["from"], "4.3.3"); self.assertEqual(dm["to"], "4.3.4")
        paths = [f["path"] for f in dm["files"]]
        self.assertIn("BatteryScope_Ultra.exe", paths)
        self.assertIn("_internal/app.pyd", paths)
        self.assertIn("_internal/added.dll", paths)
        self.assertIn("docs/CHANGELOG-V4.3.4.md", paths)
        self.assertNotIn("_internal/keep.dll", paths)
        self.assertEqual(dm["remove"], ["obsolete.txt"])
        dsha, dsize = updater.sha256_file(delta_zip), delta_zip.stat().st_size
        release = {"version": "4.3.4", "zip_name": "BatteryScope_Ultra_V4.3.4_Windows_x64.zip",
                   "zip_asset": {"name": "BatteryScope_Ultra_V4.3.4_Windows_x64.zip", "size": new_zip.stat().st_size,
                                 "url": "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/download/v4.3.4/BatteryScope_Ultra_V4.3.4_Windows_x64.zip"},
                   "zip_sha256": updater.sha256_file(new_zip),
                   "deltas": [{"from": "4.3.3", "to": "4.3.4", "size": dsize, "sha256": dsha,
                               "urls": ["https://cdn.jsdelivr.net/gh/Komorebi-Luna/BatteryScope_Ultra@assets-v4.3.4/update.zip"]}]}
        pkg_delta = updater.select_package(release, "4.3.3")
        self.assertEqual(pkg_delta["kind"], "delta"); self.assertEqual(pkg_delta["size"], dsize)
        pkg_full = updater.select_package(release, "4.3.2")
        self.assertEqual(pkg_full["kind"], "full")
        def fake_download(url, dest, **kw):
            dest.write_bytes(delta_zip.read_bytes()); return dest
        with patch.object(updater, "_download_to", side_effect=fake_download):
            prep = updater.prepare_update(release, "4.3.3", base_dir=self.root/"upd", run_self_test=False)
        self.assertEqual(prep["mode"], "delta"); self.assertEqual(prep["from"], "4.3.3")
        stg = Path(prep["staging"])
        self.assertTrue((stg/"BatteryScope_Ultra.exe").is_file())
        self.assertTrue((stg/"_internal"/"added.dll").is_file())
        self.assertFalse((stg/"_internal"/"keep.dll").exists())
        self.assertFalse((stg/"delta_manifest.json").exists())
        self.assertEqual((stg/"_delta_remove.txt").read_text(encoding="utf-8").strip(), "obsolete.txt")
        # tampered delta file must be rejected
        with patch.object(updater, "_download_to", side_effect=fake_download):
            bad = dict(release, deltas=[dict(release["deltas"][0], sha256="0"*64)])
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(bad, "4.3.3", base_dir=self.root/"upd2", run_self_test=False)


@unittest.skipUnless(HAS_PYSIDE6, "requires Qt")
class UpdateUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app
        cls.qa = app.QApplication.instance() or app.QApplication([])
        cls.qa.setStyle("Fusion")
        cls.qa.setStyleSheet(app.theme.STYLESHEET)

    def test_update_prompt_shows_complete_changelogs_and_choices(self):
        notes = [
            {"version": "4.3.2", "text": "# BatteryScope Ultra V4.3.2 更新日志\n\n- 第一条完整内容\n- 第二条完整内容"},
        ]
        target = {"version": "4.3.2", "notes": notes,
                  "package": {"kind": "delta", "from": "4.3.1", "to": "4.3.2", "size": 7_000_000,
                              "sha256": "a" * 64, "urls": ["https://example.invalid/delta.zip"]},
                  "zip_asset": {"size": 42_000_000},
                  "html_url": "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/tag/v4.3.2"}
        dlg = self.app.UpdateDialog(mode="prompt", current_version="4.3.1", target=target)
        try:
            text = dlg.viewer.toPlainText()
            self.assertIn("第一条完整内容", text)
            self.assertIn("第二条完整内容", text)
            self.assertIn("立即更新", dlg.btn_update.text())
            self.assertIn("跳过此版本", dlg.btn_skip.text())
            self.assertTrue(dlg.is_delta)
            labels = [w.text() for w in dlg.findChildren(self.app.QLabel)]
            self.assertTrue(any("增量更新 6.7 MB" in t for t in labels), labels)
            dlg.btn_skip.click()
            self.assertEqual(dlg.choice, "skip")
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_updated_mode_uses_local_full_changelog(self):
        info = {"from_version": "4.3.1", "to_version": "4.3.2",
                "notes": [{"version": "4.3.2", "text": "# BatteryScope Ultra V4.3.2 更新日志\n\n- 更新后首次启动也要完整显示"}]}
        dlg = self.app.UpdateDialog(mode="updated", current_version="4.3.2", info=info)
        try:
            self.assertIn("更新后首次启动也要完整显示", dlg.viewer.toPlainText())
            self.assertEqual(dlg.btn_ok.text(), "知道了")
            dlg.btn_ok.click()
            self.assertEqual(dlg.choice, "ok")
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_first_run_welcome_mode_and_sidebar_button(self):
        info = {"from_version": None, "to_version": "4.3.3", "reason": "first_run",
                "notes": [{"version": "4.3.3", "text": "# BatteryScope Ultra V4.3.3 更新日志\n\n- 首次启动也要显示完整日志"}]}
        dlg = self.app.UpdateDialog(mode="updated", current_version="4.3.3", info=info)
        try:
            self.assertIn("首次启动也要显示完整日志", dlg.viewer.toPlainText())
            titles = [w.text() for w in dlg.findChildren(self.app.QLabel)]
            self.assertTrue(any("欢迎使用" in t for t in titles), titles)
            dlg.btn_ok.click()
            self.assertEqual(dlg.choice, "ok")
        finally:
            dlg.close()
            dlg.deleteLater()
        win = self.app.MainWindow(demo=True)
        try:
            win.show()
            _pump(self.qa, 50)
            btn = win.btn_update_side
            self.assertIsNotNone(btn)
            self.assertTrue(btn.isVisible())
            self.assertEqual(btn._version, self.app.APP_VERSION)
            self.assertFalse(btn._busy)
            win._set_update_ui("发现新版本 V4.3.4。", ("发现新版本", self.app.theme.ACCENT))
            win.update_latest = {"version": "4.3.4"}
            win.update_checking = True
            win._sync_sidebar_update()
            self.assertTrue(btn._busy)
            self.assertTrue(btn._has_update)
            win.update_checking = False
            win._sync_sidebar_update()
            self.assertFalse(btn._busy)
            calls = []
            win.check_updates = lambda auto=False: calls.append(auto)
            btn.click()
            self.assertEqual(calls, [False])
        finally:
            win.close()
            win.deleteLater()
            _pump(self.qa, 30)

    def test_settings_update_card_and_auto_toggle(self):
        win = self.app.MainWindow(demo=True)
        try:
            page = win.page_set
            self.assertIn("检查更新", page.btn_update_check.text())
            self.assertIn("自动检查", page.btn_update_auto.text())
            self.assertIn("多线路", page.lbl_update_info.text())
            self.assertIn("覆盖", page.lbl_update_info.text())
            before = bool(win.update_state.get("auto_check", True))
            win.toggle_auto_update()
            self.assertNotEqual(bool(win.update_state.get("auto_check", True)), before)
            self.assertIn("开启" if not before else "关闭", page.btn_update_auto.text())
            win.toggle_auto_update()
            self.assertEqual(bool(win.update_state.get("auto_check", True)), before)
        finally:
            win.close()
            win.deleteLater()
            _pump(self.qa, 30)

    def test_progress_dialog_updates_and_cancel(self):
        dlg = self.app.UpdateProgressDialog("4.3.2")
        try:
            dlg.on_progress({"done": 50, "total": 100, "label": "正在下载更新包…"})
            self.assertEqual(dlg.bar.value(), 50)
            self.assertIn("0.0 / 0.0 MB", dlg.detail.text())
            fired = []
            dlg.cancelled.connect(lambda: fired.append(1))
            dlg._cancel()
            self.assertEqual(fired, [1])
        finally:
            dlg.finish()
            dlg.close()
            dlg.deleteLater()

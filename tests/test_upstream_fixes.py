"""Keep fork patches off behavior that Nuvio TV 1.10.1 already provides."""
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import polish


def patched_tree(directory):
    pin = next(p for p in json.loads((ROOT / "deps.lock").read_text())["artifacts"]
               if p["id"] == "nuvio-tv-source")
    archive = Path(os.environ.get("NUVIO_CACHE_DIR", ROOT / ".cache")) / pin["cache_file"]
    if not archive.exists():
        raise unittest.SkipTest("Pinned Nuvio archive not cached; no network fetch")
    with tarfile.open(archive) as handle:
        handle.extractall(directory, filter="data")
    nuvio = Path(directory) / pin["directory"]
    polish.patch_nuvio(nuvio)
    return nuvio


class UpstreamFixTests(unittest.TestCase):
    def test_polish_keeps_bundled_icons_and_upstream_subtitle_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            nuvio = patched_tree(directory)
            search = (nuvio / "js/ui/screens/search/searchScreenMethods-03-render-recent-searches.js").read_text()
            empty = (nuvio / "js/ui/screens/search/searchScreenMethods-02-load-discover-rows.js").read_text()
            catalog = (nuvio / "js/ui/screens/plugin/catalogOrderScreen.js").read_text()
            addon = (nuvio / "js/ui/screens/plugin/addonOrderScreen.js").read_text()
            editor = (nuvio / "js/ui/screens/collection/collectionEditorScreen.js").read_text()
            mdblist = (nuvio / "js/ui/screens/settings/settingsIntegrationDetailMdblist.js").read_text()
            trakt = (nuvio / "js/ui/screens/collection/folderDetailScreenHelpers-04-map-trakt-entity.js").read_text()
            focus = (nuvio / "css/components-60.css").read_text()
            loader = (nuvio / "js/ui/screens/player/playerScreenMethods-68-load-subtitles.js").read_text()

            self.assertIn('<span class="search-action-icon material-icons" aria-hidden="true">explore</span>', search)
            self.assertIn('<span class="material-icons" aria-hidden="true">close</span>', search)
            self.assertEqual(empty.count('<span class="search-empty-icon material-icons" aria-hidden="true">search</span>'), 2)
            self.assertNotIn("search-empty-icon\" width=", empty)
            self.assertIn('<span class="material-icons">lock</span>', catalog)
            self.assertIn('<span class="material-icons" aria-hidden="true">${isMoving ? "check" : "reorder"}</span>', catalog)
            self.assertIn('<span class="material-icons" aria-hidden="true">${isMoving ? "check" : "reorder"}</span>', addon)
            self.assertEqual(editor.count('<span class="material-icons" aria-hidden="true">reorder</span>'), 2)
            self.assertEqual(editor.count('<span class="material-icons" aria-hidden="true">check</span>'), 2)
            self.assertIn('<span class="material-icons" aria-hidden="true">${isMoving ? "check" : "reorder"}</span>', mdblist)
            for source in (search, empty, catalog, addon, editor, mdblist):
                self.assertNotIn('__NUVIO_PS5__ ? (isMoving ? "" : "Move")', source)
                self.assertNotIn("__NUVIO_PS5__ ? '<svg", source)
            self.assertEqual(trakt.count('url.searchParams.set("extended", "full,images");'), 1)
            self.assertIn(".performance-constrained .series-episode-card.focused,", focus)
            self.assertIn(".legacy-tizen .series-cast-card.focused,", focus)
            self.assertIn("subtitleSettings.subtitleStyle?.showOnlyPreferredLanguages", loader)
            self.assertNotIn("PREFERRED_ONLY", loader)
            self.assertNotIn("addonSubtitleStartupMode", loader)

"""The browser update check follows this fork's GitHub releases."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import polish

FIXTURE = ROOT / 'tests/fixtures/nuvio-1.10.1'


class ReleaseCheckTests(unittest.TestCase):
    def test_prerelease_tags_point_at_this_fork(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            shutil.copytree(FIXTURE / 'js', tree / 'js')
            polish.patch_release_check(tree)
            service = (tree / 'js/core/update/appUpdateService.js').read_text()
            prompt = (tree / 'js/ui/components/appUpdatePrompt.js').read_text()
            self.assertIn('speed-y/nuvio-pro-ps5/releases?per_page=100', service)
            self.assertIn('/evo/update/pr-releases', service)
            self.assertIn('globalThis.__NUVIO_PR__ ? "/evo/update/pr-releases" : LATEST_RELEASE_URL', service)
            self.assertNotIn('NuvioMedia', service)
            self.assertNotIn('NuvioTVSmart', service)
            self.assertIn("Download the newer Nuvio Pro package from this project's GitHub releases.", prompt)
            self.assertNotIn('Nuvio TV Installer', prompt)
            self.assertIn('export function normalizeAppVersion', service)
            self.assertIn('Download package', prompt)
            self.assertIn('Open release', prompt)
            self.assertIn('resolvePs5Installer', prompt)
            probe = tree / 'probe.mjs'
            probe.write_text(r'''
import { chooseNewestRelease, parseLatestRelease, isRemoteAppVersionNewer } from "./js/core/update/appUpdateService.js";
if (!isRemoteAppVersionNewer("0.4.0", "0.4.0-beta.1")) throw new Error("stable release must beat the same beta");
if (isRemoteAppVersionNewer("0.4.0-beta.1", "0.4.0")) throw new Error("beta must not beat the same stable release");
if (!isRemoteAppVersionNewer("0.4.0-beta.2", "0.4.0-beta.1")) throw new Error("later beta must win");
if (!isRemoteAppVersionNewer("0.4.0-beta.1", "0.3.0-alpha.3")) throw new Error("beta must beat the previous alpha");
if (isRemoteAppVersionNewer("0.3.0-alpha.3", "0.4.0-beta.1")) throw new Error("older alpha must not prompt");
if (!isRemoteAppVersionNewer("0.4.0-beta.1", "0.4.0-alpha.9")) throw new Error("beta must beat alpha of the same core");
const releases = [
  { draft: true, tag_name: "v0.2.0-alpha.9", html_url: "https://example.invalid/draft" },
  { draft: false, prerelease: true, tag_name: "pr-14-4a7e83101ad4", html_url: "https://example.invalid/pr" },
  { draft: false, prerelease: true, tag_name: "v0.2.0-alpha.7", name: "Nuvio Pro v0.2.0-alpha.7",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/v0.2.0-alpha.7",
    assets: [{ name: "nuvio-pro-ps5-0.2.0-alpha.7.zip",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.7/nuvio-pro-ps5-0.2.0-alpha.7.zip" }] },
  { draft: false, prerelease: true, tag_name: "v0.2.0-alpha.8", name: "Nuvio Pro v0.2.0-alpha.8",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/v0.2.0-alpha.8",
    assets: [{ name: "nuvio-pro-ps5-0.2.0-alpha.8.zip",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.8/nuvio-pro-ps5-0.2.0-alpha.8.zip" }] },
  { draft: false, prerelease: true, tag_name: "v0.2.0-alpha.9", name: "Nuvio Pro v0.2.0-alpha.9",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/v0.2.0-alpha.9",
    assets: [
      { name: "nuvio-pro-ps5-0.2.0-alpha.9.zip",
        browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/nuvio-pro-ps5-0.2.0-alpha.9.zip" },
      { name: "PPSA99996.zip",
        size: 52428800,
        digest: "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.2.0-alpha.9/PPSA99996.zip" }
    ] }
];
if (chooseNewestRelease(releases, "0.2.0-alpha.9") !== null) throw new Error("current tag prompted");
const next = chooseNewestRelease(releases, "0.2.0-alpha.8");
if (next.tag !== "0.2.0-alpha.9") throw new Error(next.tag);
if (!next.downloadUrl.endsWith("nuvio-pro-ps5-0.2.0-alpha.9.zip")) throw new Error(next.downloadUrl);
if (!next.ps5Package || !next.ps5Package.url.endsWith("/PPSA99996.zip") ||
    next.ps5Package.size !== 52428800 || next.ps5Package.sha256.length !== 64) {
  throw new Error("missing ps5Package metadata");
}
const fromPrevious = chooseNewestRelease(releases.filter((release) => release.tag_name !== "v0.2.0-alpha.9"), "0.2.0-alpha.7");
if (fromPrevious.tag !== "0.2.0-alpha.8") throw new Error(fromPrevious.tag);
if (fromPrevious.ps5Package !== null) throw new Error("release without digest should not expose ps5Package");
if (!next.releaseUrl.includes("github.com/speed-y/nuvio-pro-ps5/releases/tag/")) throw new Error(next.releaseUrl);
if (parseLatestRelease(releases[1]) !== null) throw new Error("pull-request tag was accepted");
if (parseLatestRelease({ draft: false, tag_name: "pr-5", assets: [] }) !== null) {
  throw new Error("numbered pull-request tag was accepted by the release check");
}

import { resolvePs5Installer } from "./js/core/update/ps5SelfUpdate.js";
const calls = [];
let statusIdx = 0;
const statuses = [
  { phase: "downloading", percent: 40 },
  { phase: "unpacking", percent: 85 },
  { phase: "ready", percent: 100 }
];
const fakeFetch = async (url, opts) => {
  calls.push([opts?.method || "GET", url, opts?.body || ""]);
  if (url === "/evo/update/capabilities") {
    return { ok: true, status: 200, json: async () => ({ supported: true }) };
  }
  if (url === "/evo/update/start") {
    return { ok: true, status: 200, json: async () => ({ phase: "starting" }) };
  }
  if (url === "/evo/update/status") {
    const cur = statuses[Math.min(statusIdx++, statuses.length - 1)];
    return { ok: true, status: 200, json: async () => cur };
  }
  if (url === "/evo/update/apply") {
    return { ok: true, status: 200, json: async () => ({ ok: true, phase: "applying" }) };
  }
  if (url === "/evo/update/cancel") {
    return { ok: true, status: 200, json: async () => ({ phase: "cancelled" }) };
  }
  return { ok: false, status: 404, json: async () => ({}) };
};
let flushed = 0;
const installer = await resolvePs5Installer(next, {
  fetchImpl: fakeFetch,
  isPs5: true,
  flushStorage: () => { flushed += 1; },
  pollIntervalMs: 1
});
if (!installer) throw new Error("expected PS5 installer");
const progress = [];
await installer.install((ev) => progress.push(ev));
if (flushed !== 1) throw new Error("storage was not flushed before apply");
if (!calls.some(([m, u]) => m === "POST" && u === "/evo/update/apply")) throw new Error("apply was not called");
if (!progress.some((p) => !p.installing && p.percent === 40)) throw new Error("missing download progress");
if (!progress.some((p) => p.installing && p.percent === 85)) throw new Error("missing unpack progress");
await installer.cancel();
if (!calls.some(([m, u]) => m === "POST" && u === "/evo/update/cancel")) throw new Error("cancel was not called");
if (await resolvePs5Installer(next, { fetchImpl: fakeFetch, isPs5: false }) !== null) {
  throw new Error("non-PS5 runtime should not resolve PS5 installer");
}
''')
            subprocess.run(['node', str(probe)], cwd=tree, check=True, timeout=20)

    def test_pr_channel_follows_only_the_newest_pr_release(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            shutil.copytree(FIXTURE / 'js', tree / 'js')
            polish.patch_release_check(tree)
            probe = tree / 'pr-probe.mjs'
            probe.write_text(r'''
globalThis.__NUVIO_PR__ = true;
import { chooseNewestRelease, parsePrRelease } from "./js/core/update/appUpdateService.js";
const releases = [
  { draft: true, tag_name: "pr-9", name: "PR build 9",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/pr-9",
    assets: [{ name: "PPSA99995.zip", size: 40,
      digest: "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      url: "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/99",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/untagged-draft/PPSA99995.zip" }] },
  { draft: false, prerelease: true, tag_name: "v0.4.0-beta.1", name: "Nuvio Pro v0.4.0-beta.1",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/v0.4.0-beta.1",
    assets: [{ name: "PPSA99996.zip", size: 10,
      digest: "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/v0.4.0-beta.1/PPSA99996.zip" }] },
  { draft: false, prerelease: true, tag_name: "pr-4", name: "PR build 4",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/pr-4",
    assets: [{ name: "PPSA99995.zip", size: 20,
      digest: "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      url: "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/4",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/pr-4/PPSA99995.zip" }] },
  { draft: true, prerelease: true, tag_name: "pr-6", name: "PR build 6",
    html_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/tag/pr-6",
    assets: [{ name: "PPSA99995.zip", size: 30,
      digest: "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      url: "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/6",
      browser_download_url: "https://github.com/speed-y/nuvio-pro-ps5/releases/download/untagged-pr6/PPSA99995.zip" }] }
];
if (chooseNewestRelease(releases, "0.4.0-beta.1-pr.9") !== null) throw new Error("current PR build prompted");
const next = chooseNewestRelease(releases, "0.4.0-beta.1-pr.4");
if (!next || next.tag !== "pr-9") throw new Error(next && next.tag);
if (!next.ps5Package || next.ps5Package.url !== "https://api.github.com/repos/speed-y/nuvio-pro-ps5/releases/assets/99") {
  throw new Error("PR package missing");
}
if (parsePrRelease(releases[1]) !== null) throw new Error("release tag was accepted by the PR check");
''')
            subprocess.run(['node', str(probe)], cwd=tree, check=True, timeout=20)

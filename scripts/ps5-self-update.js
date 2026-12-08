/* PS5 in-app self-update client for Nuvio's appUpdatePrompt.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Talks to EVO's loopback /evo/update/* endpoints, reports live download and
 * unpacking progress, flushes browser storage before apply, and lets the app
 * close cleanly while /app0/self-updater.elf swaps the installed folder.
 */

const POLL_INTERVAL_MS = 250;
const STATUS_TIMEOUT_MS = 10000;

async function fetchJson(fetchImpl, url, options = {}) {
  const response = await fetchImpl(url, {
    cache: "no-store",
    ...options
  });
  let data = null;
  try {
    data = await response.json();
  } catch (_) {}
  return { ok: response.ok, status: response.status, data };
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function resolvePs5Installer(
  update,
  {
    fetchImpl = globalThis.fetch,
    isPs5 = Boolean(globalThis.__NUVIO_PS5__),
    flushStorage = () => globalThis.__nuvioFlushStorage?.(),
    pollIntervalMs = POLL_INTERVAL_MS
  } = {}
) {
  const pkg = update?.ps5Package;
  if (!isPs5 || !pkg || !pkg.url || !pkg.sha256 || !pkg.size || typeof fetchImpl !== "function") {
    return null;
  }

  try {
    const caps = await fetchJson(fetchImpl, "/evo/update/capabilities", { method: "GET" });
    if (!caps.ok || !caps.data?.supported) {
      return null;
    }
  } catch (_) {
    return null;
  }

  return {
    subtitle: "Download and install this update on PS5. The app closes while installing.",
    async cancel() {
      try {
        await fetchJson(fetchImpl, "/evo/update/cancel", { method: "POST" });
      } catch (_) {}
    },
    async install(onProgress) {
      const startBody = JSON.stringify({
        url: pkg.url,
        sha256: pkg.sha256,
        size: pkg.size,
        version: /^[vV]/.test(String(update.tag || "")) ? String(update.tag) : `v${update.tag}`
      });
      const started = await fetchJson(fetchImpl, "/evo/update/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: startBody
      });
      if (!started.ok) {
        throw new Error(started.data?.error || "Could not start PS5 update");
      }

      let failedPolls = 0;
      for (;;) {
        let res;
        try {
          res = await fetchJson(fetchImpl, "/evo/update/status", { method: "GET" });
        } catch (err) {
          res = null;
        }
        if (!res || !res.ok) {
          failedPolls += 1;
          if (failedPolls * pollIntervalMs >= STATUS_TIMEOUT_MS) {
            throw new Error("Lost connection to PS5 update service");
          }
          await sleep(pollIntervalMs);
          continue;
        }
        failedPolls = 0;

        const st = res.data || {};
        const phase = String(st.phase || "");
        const percent = typeof st.percent === "number" && Number.isFinite(st.percent)
          ? Math.max(0, Math.min(100, Math.round(st.percent)))
          : null;

        if (phase === "starting" || phase === "downloading") {
          onProgress?.({ installing: false, percent: phase === "downloading" ? percent : null });
        } else if (phase === "unpacking") {
          onProgress?.({ installing: true, percent });
        } else if (phase === "ready") {
          onProgress?.({ installing: true, percent: 100 });
          try {
            flushStorage?.();
          } catch (_) {}
          const applied = await fetchJson(fetchImpl, "/evo/update/apply", { method: "POST" });
          if (!applied.ok) {
            throw new Error(applied.data?.error || "Could not apply staged update");
          }
          // Poll briefly while the helper accepts apply and the title closes;
          // surface helper failures, but treat connection loss on exit as success.
          for (let i = 0; i < 40; i += 1) {
            await sleep(pollIntervalMs);
            let after;
            try {
              after = await fetchJson(fetchImpl, "/evo/update/status", { method: "GET" });
            } catch (_) {
              return;
            }
            if (!after.ok) return;
            const nextPhase = String(after.data?.phase || "");
            if (nextPhase === "failed") {
              throw new Error(after.data?.error || "Could not apply staged update");
            }
            if (nextPhase === "cancelled") {
              throw new Error("Update cancelled");
            }
          }
          return;
        } else if (phase === "applying") {
          onProgress?.({ installing: true, percent: 100 });
          return;
        } else if (phase === "cancelled") {
          throw new Error("Update cancelled");
        } else if (phase === "failed") {
          throw new Error(st.error || "Update failed");
        } else if (phase === "idle") {
          throw new Error("PS5 update session ended unexpectedly");
        }
        await sleep(pollIntervalMs);
      }
    }
  };
}

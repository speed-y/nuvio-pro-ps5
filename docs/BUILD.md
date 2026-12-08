# Build

## Get a release instead

Most users do not build anything. Download `PPSA99996.zip`, when published, from the
[Nuvio Pro releases](https://github.com/speed-y/nuvio-pro-ps5/releases)
and follow [Start here](../README.md#start-here). Build from source only to change the
port or to test native code.

## Work in an Amp orb

Amp runs `.agents/setup` when it prepares a fresh Linux orb without an exact snapshot.
Setup installs the Python and Node.js versions recorded in `deps.lock`.
It installs LLVM/Clang/lld 19, nasm, host zlib, FFmpeg and its development libraries.
It builds the browser UI and runs `make check`.
The UI builder verifies pinned downloads and warms the npm dependency cache.
Setup also caches and verifies the pinned native source, SDK and target-library archives.
Amp snapshots the installed tools, dependencies and generated UI for later orbs.

The repository-scoped login profile selects these tools in new non-interactive shells.
`.agents/resume` checks the pinned versions without downloads or installation.
Setup needs no console address, credentials or background service.
Generated files remain under ignored `build/` and `.cache/` directories.

Use `make check` for host tests, `make ui` for browser UI builds and `make build` for the complete title.
The first native build compiles target FFmpeg from the cached source.
Later builds reuse the archive and FFmpeg caches.
Compilation does not establish console execution.

## CI builds and caches

PR checks and versioned releases share `.github/workflows/build.yml` on Ubuntu 24.04 with LLVM 19.
Manual release-workflow runs can also check macOS, without using its packages for a versioned release.

CI caches downloaded archives, compiled FFmpeg and npm downloads separately.
Restored archives still receive SHA-256 verification against `deps.lock` before use.
The compiled FFmpeg identity includes its source, SDK and pacbrew pins, LLVM version and configuration flags.
Unrelated frontend or build-script edits do not invalidate that identity. Changing compilation inputs does.
The stronger identity causes one cold FFmpeg build when replacing an older cache.

CI also records successful builds by non-Markdown source identity.
Documentation updates in a mixed PR can skip a previously successful native build, but not an unfinished or failed one.
Host checks always run. Missing verification caches cause a rebuild, not a presumed success.

## Prepare a Linux host

Use Debian 12 or Ubuntu 24.04 with the following tools:

```sh
sudo apt-get update
sudo apt-get install -y build-essential clang-19 llvm-19-dev lld-19 nasm \
  zlib1g-dev pkg-config curl ca-certificates xz-utils
```

Install Python and Node.js at the versions in `deps.lock`.
Amp orb setup installs these tools automatically.
On other Linux hosts, install them yourself. The builder does not install host packages.

The builder prefers `llvm-config-19`, then `llvm-config`.
Set `LLVM_CONFIG` to select another installation explicitly.
It uses that installation's compiler, linker and LLVM utilities for target builds.
Linux packaging links the host converter against the system static zlib.
The PS5 title still links the pinned target libraries, not Linux libraries.

```sh
export LLVM_CONFIG=/usr/bin/llvm-config-19
make check
make build
```

## Prepare a macOS host

Install the Xcode command-line tools, then install the tools below yourself.
The builder never installs or updates them.

| Tool | Recorded version | Purpose |
|---|---|---|
| Python | 3.13.7 | Build scripts, tests and file checks |
| Node.js | 22.23.5 | Nuvio UI build and JavaScript tests |
| LLVM and lld | 23.1.2 | PS5 compilation and linking |
| nasm | 3.02 | Assembles FFmpeg's x86-64 optimized routines |
| Homebrew coreutils | Version not recorded | GNU tools for the upstream build |
| Apple command-line tools | Version not recorded | macOS converter and SDK paths |
| FFmpeg | Version not recorded | Optional generated test clip |

```sh
brew install llvm lld coreutils nasm
```

Install the `lld` formula as well as `llvm`. Homebrew keeps `ld.lld` outside the
LLVM prefix from LLVM 19 on, and the SDK linker wrapper reads the `lld` formula
prefix.

Python 3.12 is the minimum in `deps.lock`. The recorded host test uses Python
3.13.7. A different host version needs a new build record. FFmpeg on the computer
only creates the test clip. EVO uses its own target libraries inside the console.

Check the host tools:

```sh
python3 --version
node --version
npm --version
brew --prefix llvm
brew --prefix coreutils
command -v ld.lld
xcrun --show-sdk-path
```

The adapter selects LLVM through Homebrew and finds `ld.lld` on `PATH` before it
sets the build environment. Keep the lld executable on `PATH`.

## Build the title

1. Open a terminal at the repository root.
2. Run the host checks.
3. Run the full build.
4. Save the receipt with the artifacts.

```sh
make check
make build
mkdir -p config
cp build/build.json config/candidate-build.json
```

The build checks each archive against `deps.lock` before it unpacks it, runs
`npm ci` with the upstream lock file, and applies the source changes through
checked anchors. It stops when an anchor moves. It then compiles FFmpeg 7.1.1
(EVO's minimal configuration, minus libdav1d) and installs it over the
sysroot copy, replacing pacbrew's 7.0-era libav* libraries: the integrated
EVO v0.12.0 source refuses any other libavcodec. The build keeps the compiled
output under `.cache/` and later builds reuse it. The build also unpacks the
pinned `ps5-homebrew-ui` archive into `third_party/`, where the EVO Makefile
expects its submodule.
It then rebakes `noto-fallback.huifont` with Thai and Devanagari.
It copies four Noto Sans CJK subset faces into `assets/fonts` for on-demand captions.
The build reuses a cached download when the checksum matches.
The browser bundle reports `VERSION`, not the upstream Nuvio TV version.
The embedded copy is `assets/hui/fonts/noto-fallback.huifont`.

The builder writes `patches/evo.patch` and `patches/nuvio.patch` for review. The
Python adapters already apply those changes, so do not apply the patches again.

The builder records generated file hashes in `build/build.json`. A receipt names
artifacts. It does not certify console execution. The builder leaves
`firmware_validation` as ``.

## Find the output

| Path | Contents |
|---|---|
| `build/ui/` | Browser UI and public runtime configuration |
| `build/EVO-PLAYER-PS5-*/output/app/PPSA99996/` | Native folder title |
| `build/control-1.elf` | Registration helper |
| `build/control-2.elf` | Title information helper |
| `build/control-3.elf` | Launch helper |
| `build/control-4.elf` | Staged runtime hash helper |
| `build/control-5.elf` | On-console eboot hash and rollback-copy helper |
| `build/nuvio.elf` | Single boot payload: privileges and the console UI server |
| `build/promote.elf` | One-time Nuvio permission helper |
| `build/build.json` | Native file, helper and input hashes |
| `.cache/` | Checked input archives |

The title includes the generated `sce_module/libc.prx` runtime and the whole
browser UI under `webui/`. `nuvio.elf` serves that folder from the console, so it
needs no network host. Keep the ELF section headers intact and do not strip the
payload or helper ELFs. The loader reads the section headers to size each
transfer.

## Build the permission diagnostic

Use a dedicated directory for the signing-profile experiment:

```sh
NUVIO_WORK_DIR=/tmp/nuvio-sdk-auth \
NUVIO_UNPROMOTED_LOOPBACK_DIAGNOSTIC=1 \
python3 scripts/build.py --auth-profile sdk-install-app
```

This uses the exact signing metadata from the pinned SDK's install-app example.
The receipt records the profile and its source hash.
The default build keeps EVO's existing signing profile.
The console test for this build is still pending. See [Architecture](ARCHITECTURE.md#unpromoted-loopback-diagnostic).

## Build only the UI

```sh
make ui
```

This writes `build/ui` without touching the native title or the native receipt.
Keep the native receipt for the installed title. A full `make build` copies
`build/ui` into the title as `webui/`. A UI-only build does not, so serve it with
`scripts/serve.py` while you iterate or copy it into an installed title.

## Change generated directories

The builder reads two environment variables:

```sh
export NUVIO_WORK_DIR="/absolute/path/to/dedicated-build-directory"
export NUVIO_CACHE_DIR="/absolute/path/to/dedicated-cache-directory"
```

Use a dedicated directory for each variable. The builder removes existing
extracted source directories before it rebuilds. Use the same values for the
build, server, install and update scripts.

## Public browser configuration

The source build does not carry the official TV login configuration. The builder
reads that configuration from the pinned Nuvio Tizen 1.2.3 package. It accepts an
anonymous or publishable browser key and checks the configured service URLs for
HTTPS. It copies only the selected browser configuration values and installs no
Tizen executables.

The generated UI holds this public configuration. Keep `build/` outside Git and
never substitute a Supabase service key.

## Update a pinned input

```sh
make upstream
```

`scripts/update_upstreams.py` reports which `deps.lock` pins are behind their
upstream release. `--apply` re-pins a changed input only after it downloads and
hashes the new archive, and the builder verifies those hashes as usual. The
FFmpeg source pin is not tracked by that tool: bump it by hand and record the
checksum after verifying the download.

## The build pins its locale

`scripts/build.py` runs the packaging step with `LC_ALL=C`. Do not remove it. The
app link expands `${PS5_SYSROOT}/lib` with a shell glob, and with `--as-needed`
the first stub that satisfies a kernel symbol is the one recorded in the module's
import table. Under a UTF-8 collation `libkernel.so` sorts after
`libkernel_web.so`, so the title imports `libkernel_web.prx` instead of
`libkernel.prx`. Builds from 2026-10-03 did that and the console refused to start
them. The same source built under C collation imports `libkernel.prx`.

## Title-local UI build

Build the packaged UI responder with:

```sh
NUVIO_WORK_DIR=/tmp/nuvio-title-ui python3 scripts/build.py --title-ui
```

This variant serves `/data/homebrew/PPSA99996/webui` through EVO's existing
browser listener and injects the existing Nuvio bridge into HTML entry pages.
It sets the default Nuvio provider address without reading a helper-generated
configuration file. Existing configuration remains the browser storage key.
The build receipt records `ui_hosting: title`. `make build` selects this variant with embedded promotion.

Use `--auth-profile sdk-install-app` separately to compare the SDK example's
signing metadata. Keep the default-profile diagnostic as the comparison.

## Embedded promotion

Build with the configured ELF-loader port:

```sh
NUVIO_WORK_DIR=/tmp/nuvio-bootstrap python3 scripts/build.py --title-ui --auto-bootstrap 9021
```

The title embeds the fixed Nuvio promotion ELF and sends it to the existing
loopback loader before starting its browser listener. The build requires an
explicit loader port. The receipt records the embedded ELF hash and size.
The transfer has a deadline and requires the promotion helper's verified response.

## Addresses

Replace every angle-bracket value below with your own value. Use the ports of the
services that run on your console. The scripts never scan for a console.

```sh
export PS5_HOST="<console-address>"
export PS5_ELF_PORT="<loader-port>"
export PS5_FTP_PORT="<ftp-port>"
```

The test session used loader port 9021 and FTP port 1337. Keep these values in
your terminal or in an ignored local file. The scripts read exported variables and
do not read `config/`.

The FTP scripts log in as `anonymous` by default. Set `PS5_FTP_USER` and
`PS5_FTP_PASS` for an account. Keep both values private.

## Serve the UI during development

Use `scripts/serve.py` to preview the browser bundle on your computer.
The title-local build reads its installed `webui/` folder on the PS5.
Use the verified updater to install browser changes for console testing.

## Install from a source build

Use this procedure when the title and its settings do not exist. The installer
refuses an existing installation path, an existing staging path and an existing
`/data/nuvio/nuvio.conf`.

1. Build with `make build`.
2. Install the title.
3. Check the title information.
4. Launch after registration completes.

```sh
python3 scripts/install.py
python3 scripts/upload.py --file build/control-2.elf
python3 scripts/upload.py --file build/control-3.elf
```

`install.py` checks local hashes before it contacts the console. It stages files
below `/data/homebrew/ps5-homebrew-dev`, checks the staged bytes, then moves the
folder to `/data/homebrew/PPSA99996`. `control-4` hashes the generated runtime on
the console, which avoids the etaHEN FTP runtime download problem.

Add `--from-release <unpacked-release-dir>` to install the files from a release
archive instead of a source build:

```sh
python3 scripts/install.py --from-release /path/to/unpacked-release
```

Registration is asynchronous. `control-1` needs a ShadowMount response with
`present:true`. `control-2` must report `installed:true` before launch.
`control-3` refuses a resident application or a missing signed-in user. A launch
response needs visible output or console logs to count as a result.

Save the installed receipt after a successful install:

```sh
cp build/build.json config/installed-build.json
```

## Update an installed title

1. Save the receipt for the installed build.
2. Let the updater close Nuvio automatically.
3. Keep Nuvio closed during the update.
4. Build the candidate version.
5. Run the updater with the installed receipt.
6. Save the new receipt after the updater succeeds.
7. Launch Nuvio.
8. Check startup, playback and the return to browsing on the console.

```sh
python3 scripts/update.py \
  --previous-receipt config/installed-build.json
cp build/build.json config/installed-build.json
python3 scripts/upload.py --file build/control-3.elf
```

The updater needs an installed, unmounted folder title. It checks the candidate
files and the permitted changes before it replaces app files. For `eboot.bin`,
`control-5.elf` hashes the installed bytes on the console, saves an on-console
rollback copy, and verifies the staged bytes before the updater renames them.
FTP `RETR` transforms PS5 containers, so the updater does not use it to verify
the eboot. It verifies other changed files through staged readback.

The permitted changes are eboot, launch images, icon, loading RML, wordmark and
the `webui/` folder (the browser UI ships inside the title). The updater rejects
runtime changes, removed inventory entries and unrelated assets. An interrupted
update can leave a partial set of new files. Use
[recovery](TROUBLESHOOTING.md#restore-an-interrupted-update) to reconcile it.

## Development feedback

Close Nuvio, update the build, then run the feedback command:

```sh
make check
make build
python3 scripts/update.py --previous-receipt config/installed-build.json
make feedback
```

The command checks helper hashes and the installed eboot before launch.
It reports only startup events added after launch.
It finishes when the listener accepts a connection and Nuvio reports a page route.
Private stream URLs and login values stay out of its output.

Use `--gate loopback` to check listener permissions separately from page loading:

```sh
python3 scripts/feedback.py --gate loopback
```

The command loads only title-information, hash and launch controls.
It never loads the Nuvio permission helper or UI server.
Keep the normal boot payload running for the current release's UI check.
Use a fresh jailbreak without that payload for the unpromoted diagnostic.

Save the new installed receipt after the updater succeeds.

## Copy synced addons into native EVO

Close the title before you change its stored addon list. Run the updater with the
installed receipt:

```sh
python3 scripts/update.py \
  --previous-receipt config/installed-build.json \
  --sync-addons
```

The script reads the active Nuvio profile from its stored browser state. It
copies that profile's addon manifests into `/data/nuvio/addons.json` and updates
an existing `/data/evoplayer` settings directory when one is present. It never
creates a separate EVO application.

Native limits are 12 addons and fewer than 512 bytes per manifest URL. The script
rejects longer lists. It keeps addon URLs and tokens out of printed output.
Private browser backups stay under `/data/nuvio/webui`.

To add a local test addon without the console keyboard:

```sh
python3 scripts/update.py \
  --previous-receipt config/installed-build.json \
  --sync-addons \
  --test-addon "http://<computer-lan-address>:4173/ps5-test/manifest.json"
```

Keep `scripts/serve.py` running while you use that addon.

## Browser storage origin

The title serves its packaged `webui/` through its own loopback listener.
The provider's configured host and port remain the browser-storage key for existing accounts.
Keep the existing `/data/nuvio/nuvio.conf` and browser state when updating.

## Close Nuvio for development

```sh
make close
```

Build once to create the receipt-verified close helper. The command closes only
the unique Nuvio process and verifies an unmounted title. It does not
terminate another foreground app. New build receipts let update and feedback
close Nuvio automatically before their mount checks. Older receipts need the
existing manual close procedure.

## Fast console loop

Export your console address, FTP port and ELF-loader port as described in [Addresses](#addresses).
Keep the receipt from the installed build in an ignored local file.

```sh
make check
make build
python3 scripts/update.py --previous-receipt config/installed-build.json
cp build/build.json config/installed-build.json
make feedback
```

Update and feedback close Nuvio automatically with the fixed-title helper.
The updater verifies the predecessor and staged files before replacement.
Feedback verifies the raw installed eboot, launches the app and reads fresh startup events.
Its UI gate requires packaged HTTP200 responses and a Nuvio page route.
Use `make close` to close Nuvio independently.

For a loader on another port, build with `make build LOADER_PORT=<port>`.
The downloadable single-install build uses 9021.

## Update only the browser inputs

```sh
python3 scripts/update_upstreams.py --apply --only nuvio-tv-source --only nuvio-official-tv-config
make check
make build
```

The update tool downloads and hashes fixed revisions before changing deps.lock.
Review the derived files it prints, then run the console loop above.
Update EVO separately with `--only evo-player-nuvio-source`.
Update the SDK and pacbrew separately because they change target libraries.
Keep the previous receipt and raw eboot backup until console checks pass.


## Network seek regression

The host suite executes the adapted upstream retry policy without the PS5 SDK.
For the HTTP integration test, install host FFmpeg, pkg-config and clang.
Run the local rate-limit server and both readers:

```sh
python3 scripts/check_network_seek.py \
  --source-dir build/network-seek/EVO-PLAYER-PS5-9ee9a5420c73b5be448610e5f0a90a29a75592f3/projects/evoplayer \
  --out-dir build/seek-host-test
```

Use your work directory in `--source-dir`. The test generates its own video.
It checks repeated range seeks, provider headers, temporary rate limits and a
permanent HTTP429 response. Logs and counters stay in the output directory.
The test compiles the probe and adapter with AddressSanitizer and UndefinedBehaviorSanitizer.

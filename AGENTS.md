# Agent guidance

Read README.md and docs/ARCHITECTURE.md before changes.
Read the writing rules in docs/CONTRIBUTING.md before editing documentation.

The owner's target is a retail PS5 on firmware 12.70 with an active jailbreak and ELF loader.
Do not update the firmware.
Do not develop exploits.
Do not assume Linux, a replacement OS or hypervisor access.
Source inspection and compilation do not establish console execution.

Keep the fork's title identity PPSA99996. Historical upstream builds use PPSA99997.
Keep persistent console writes under /data.
Require an explicit console address.
Do not scan for a console.
Do not invent offsets or platform symbols.
Read the actual SDK declarations and examples before using APIs.
Do not strip payload ELFs.
Keep the browser UI served from the console. Never require a network host for it.

Never commit owner configuration, addon URLs, credentials, logs or generated binaries.
Never commit Sony modules or console dumps.
The runtime comes from independently authored source, not extracted Sony code.
Preserve source pins, locally recorded checksums, attribution and GPL notices.

Run make check after an edit batch.
Before you commit, run `git fetch --tags` and `python3 scripts/check_release_version.py`.
If it reports that the version is not above the latest release, bump `VERSION` and `contentVersion` in `sce_sys/param.json` and its copy in `patches/evo.patch`.
Raise the prerelease number, for example 0.2.0-alpha.7 to 0.2.0-alpha.8, and raise `contentVersion` by one, for example 01.000.014 to 01.000.015.
Bump once per branch. Do not bump again when the branch is already above the latest release.
Build changed native code.
Record console results, environment versions and artifact hashes in the pull request description.
Keep untested features marked as pending in README.md. Keep failed results explicit.

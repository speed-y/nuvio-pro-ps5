# Contributing

## Scope

Read [Architecture](ARCHITECTURE.md) before you change code. Read `AGENTS.md` for the project boundaries, and check
`git status --short` before you edit so you keep unrelated work.

Keep the native title identity and the private data paths stable. Use the
existing source adapters for upstream changes. Read the pinned declaration and a
working example before you add a platform API call.

## Check a change

1. Run `make check` after the edit batch.
2. Build the native title if native code changed.
3. Inspect the generated patches for that build.
4. Run `git diff --check`.
5. Check the source inventory for private files.
6. Record new console results in the pull request description. The template lists the fields.
7. Commit and push the reviewed change.

The checks run without a console. A host test never uses a configured console
address. Native build and deployment stay separate operations. A prose edit needs
no rebuild.

## Update a source pin

Choose an explicit upstream commit or release. Download its archive separately.
Record its SHA-256 and the retrieval date in `deps.lock`, and update
[Sources](SOURCES.md). Inspect the diff before you change adapter anchors. Run
the build and the host checks, then test the new artifacts on the console.

Select a fixed revision, never `latest`. Keep dependency archives outside Git.
A checksum identifies the bytes you downloaded. It does not authenticate the
upstream publisher.

## Write documentation

Follow the [writing rules](#writing-rules). Keep command names, flags, paths, hashes and version
identities exact. Check instructions against the implementation before you
simplify them, and keep the safety conditions and evidence limits. Add a term to the
[glossary](#glossary) when a page needs one.

Update the feature status in the README after new console results. Keep
untested features marked as pending. Change a result only when its own test ran.

## Writing rules

### Project rules

Use short, direct English for instructions and explanations. Use one term for
each component or action, and take the terms from the [glossary](#glossary). Keep
technical identifiers exact.

Use these rules for procedures:

- Start each action with a direct verb.
- Give one instruction per sentence.
- Keep instruction sentences within 20 words when possible.
- Put conditions before the actions they restrict.
- Use numbered steps for an ordered procedure.
- State the expected response and the next action after a failure.

Keep descriptive sentences within 25 words when possible. Keep each paragraph on
one topic. Use active voice when you can name the actor. Prefer simple tenses and
ordinary verbs. Cut sales claims, filler, staged introductions and repeated
conclusions. Avoid semicolons and decorative emphasis.

Keep supported uncertainty intact. For example, a possible source failure must
stay possible after an edit. Preserve firmware limits, private-state rules and
required preconditions. When a shorter sentence loses precision, keep the
precise sentence.

### House style

- Use commas, colons or parentheses instead of em dashes and en dashes.
- Use straight quotes, not curly quotes.
- Prefer `is` and `has` to `serves as`, `boasts` and `features`.
- Cut `It is worth noting`, `Importantly` and `Notably`. Let the sentence stand.
- Avoid `It is not just X, it is Y` and other forced contrasts.
- Name the source when you cite one. Drop vague claims about experts or reports.

### Applied guides

The documentation uses the structural rules from the
[ASD-STE100 skill](https://github.com/danyuchn/asd-ste100-skill/tree/7d4a135a199a5d7447c4886bcd7ffe742a627bc9).
Procedures use its strict approach, and reference pages use its simplified prose
approach.

The final prose review also uses
[Humanizer](https://github.com/blader/humanizer/tree/225a6f39ac85f76ee48dbad772ea4abe4ed6c9d8).
Technical documentation keeps a neutral voice and supported facts. The review
removes unnecessary contrasts, repeated closers and generic claims.

Both references use fixed revisions retrieved on 2026-10-01. The guides do not
replace project policy or implementation evidence. This project does not
reproduce the official ASD dictionary and does not claim certified ASD-STE100
compliance.

### Checks and review

`make docs-check` checks local links and the required pages. It also runs the
pinned structural STE linter, which checks a 25-word sentence limit for
descriptions. The linter cannot classify procedure sentences reliably, so review
the 20-word procedure limit by hand.

The checker disables the synonym heuristic because it conflates different
technical actions. For example, service startup and app launch differ here, and a
TV observation differs from a file check. Review term consistency by hand.

Review every advisory finding for meaning and grammar. A technical code name can
resemble an ordinary verb to the linter. Code blocks and exact interface labels
keep their spelling. A clean linter result does not establish technical accuracy
or complete vocabulary compliance.

## Glossary

| Term | Meaning in this project |
|---|---|
| Addon | A service that supplies catalogue, metadata or stream information to Nuvio or EVO. |
| Browser state | The private stored account, profile, addon and route data for one UI origin. |
| Build receipt | The generated JSON file with native file, helper and input hashes. |
| Content version | The `contentVersion` in `sce_sys/param.json`. A console compares it to find updates. |
| Decoder | The component that converts compressed video into frames. |
| Demuxer | The component that separates audio, video and other streams from media input. |
| ELF | The executable format accepted by the configured payload loader. |
| Folder title | A native homebrew app stored as a directory below `/data/homebrew`. |
| Handoff | The transition between Nuvio in the browser and the native playback engine. |
| Helper | A fixed-purpose ELF payload that supports installation, launch or permission. |
| Host | The computer that builds the port. It no longer serves the UI. |
| Installed receipt | A preserved receipt for files that reached the console. |
| Loopback | A network address that refers to the same machine, here the console. |
| Native player | EVO's playback code that runs as the PS5 title. |
| Origin | The protocol, host and port for the Nuvio UI server. |
| Payload | A PS5 ELF program sent to the loader, separate from the native title. |
| Payload Manager | The PS5 Payload Manager homebrew tool that loads payloads from a source file. |
| Pin | A fixed source revision or release with a recorded archive hash. |
| Proxy | EVO's console service that forwards UI requests to the host. |
| Release asset | A file attached to a GitHub release. The store pins one asset per title. |
| Route | A Nuvio page identifier with its saved parameters. |
| RML | The document format that RmlUi uses for the native interface. |
| SHA-256 | The hash function used to check whether file bytes match a receipt. |
| Store catalog | The PS5 Homebrew Store catalog that lists native PS5 homebrew by title ID. |
| Watcher | The resident helper that checks Nuvio process permissions during one boot. |

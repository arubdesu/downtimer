# Downtimer on computers you don't own

What downtimer does on a Mac an employer or school manages, what an operator on one should set, and what downtimer deliberately does not suggest there. It owns that practical summary; the reasoning stays in [decisions.md](decisions.md), cited here by title, and the control flow stays in the reference pages the [README](../README.md) lists, such as [daemon.md](daemon.md).

A managed Mac has software somebody else is responsible for: an MDM, munki, an internal bootstrap package, apps the organization's signing team builds, a mirror that packages must come through, endpoint security, and a network that inspects TLS. Rule 1 in [AGENTS.md](../AGENTS.md) says a light may only fail for something with a known resolution that the operator can act on. On a managed Mac, much of what is installed has a resolution the operator is not allowed to run, so downtimer's job there is to recognize that software and leave it alone.

## What downtimer leaves alone

### Software munki or the MDM manages

Munki's own state on the Mac decides what is managed: the resolved manifest, the catalog and the installed items. Nobody keeps a list (decision *Software somebody else manages is out of scope, and the Mac says which*). A managed app is classified `munki_managed` before any recipe is considered (decision *Provenance is classified before recipes*), so it is not a finding, not a coverage gap, and no AutoPkg command is offered for it. Munki's patching is trusted: downtimer does not compare a munki-managed app against upstream.

The same ownership reaches software that is not an app in a scanned folder:

- **Package receipts.** A package whose id is in the `receipts` of an item munki enforces is exempt, as is a package any catalog item lists, a package the MDM installed, a package whose files an MDM-installed package also laid down, and a package whose id family (everything before its last dot) one enforced item lists three or more of, a leftover component of that item (decision *A package receipt is read through the light's osquery session, and munki's packages are munki's*; `daemon/pkg_receipts.py`).
- **CLI tools, wherever they live.** A tool is munki's when munki's report names it, when the catalog declares its file or that file's enclosing `.app`, or when its file is in the bill of materials of a package an enforced item lists. A tool inside an app bundle takes that app's owner (decision *A tool takes its app's owner, and a recipe naming its receipt's package outranks its name*; `cli_tools.take_app_owner`, `munki_managed.files_from_enforced_packages`). Such a tool is matched to no recipe and asked nothing upstream.

When the catalog cannot be read, which is common because munki's catalog directory is `root:admin 0750`, downtimer records the ownership as unknown, not as "munki manages none of these". The same applies when any one catalog cannot be read, because the others are not every package munki enforces; what the catalogs that did read name stays munki's. A catalog with a malformed `receipts` entry counts as not read in full, with its valid package ids kept. No other package is exempted, none may block, and none is handed a command, an update or a `pkgutil --forget`, until every catalog can be read; a command-line tool no readable catalog names is offered no AutoPkg recipe either. That is rule 2: a munki catalog that cannot be read is not evidence that nobody manages the software.

### Tools an internal bootstrap package installs

A bootstrap package often installs several small tools and records its own version against every file in it. If downtimer believed that receipt, it would compare the wrapper's version against the tool's upstream. desktoppr is the worked example: shipped inside an internal bootstrap package, its receipt reported the package's version, which is far above desktoppr's own release number, so it read as current against an upstream it was in fact unrelated to.

A receipt's version stands for a tool only when the binary's signature does not name another publisher: if the signing identifier is reverse-DNS and shares no label with the receipt's package id, the receipt is refused, recorded in the tool's `receipt_refused`, and the tool is read as if no receipt had answered (decision *A receipt stands for a tool unless the binary's signature names another publisher*; `cli_tools.receipt_refusal`). The bootstrap package itself, delivered by the MDM, is exempt as above, so its tools are not offered for replacement.

### Apps the organization's signing team builds

`AutopkgInHouseTeamIDs` lists the Developer ID Team IDs whose apps are built in-house. It is empty by default, so nothing is classified as in-house until it is set. An app signed by a team in this list is classified `in_house` (`daemon/app_provenance.py`): it is not compared against an upstream, because there is no upstream release to compare against, and it is reported as *built here*. A CLI tool inside such an app takes the same owner and says "it is built in-house, so there is no upstream to compare". An ad-hoc or unsigned bundle is also *built here, unsigned*, whatever this setting contains (decision *A confirmation is a claim, and states the evidence it has*).

To find the Team ID, read it from one of the organization's apps:

```bash
codesign -dv "/Applications/<App>.app" 2>&1 | grep TeamIdentifier
```

Then set it in Settings → All Settings → *Third-party light*, which shows beside each team ID the apps the last third-party check read that it signed, or with `defaults write` on one Mac, or in a configuration profile for a fleet (see *Settings an organization pushes*):

```bash
defaults write com.github.arubdesu.downtimer AutopkgInHouseTeamIDs -array "<TEAMID>"
```

Without it, the organization's own apps fall through to the recipe pipeline and appear as apps with no recipe, which is true and is not useful.

## Where the organization's rules decide the remedy

### An internal package mirror

An organization that routes Node through an approved mirror forbids downloads from nodejs.org, so a command built on nodejs.org's figure fights that rule. The mirror is the `NvmNodejsOrgMirror` setting, else `NVM_NODEJS_ORG_MIRROR` as the operator's login shell exports it (`daemon/nvm_mirror.py`). With a mirror named, node's figure is the newest release on the installed line that the mirror's `index.tab` lists for this Mac, the install command sets `NVM_NODEJS_ORG_MIRROR` for that one install, and nodejs.org's figure stays on the finding beside it (decision *A discrepancy against what a recipe would resolve is flagged; a command that fights the operator's chosen mechanism is not offered*). With none named, the finding says so, and `nvm install` would download from nodejs.org.

The Settings window's *nvm download mirror* field writes the setting only after the daemon has fetched the mirror's index (`dependencies.py --verify-mirror`), which receives the URL on stdin rather than argv and redacts its answer. The finding's install command is the one place a token in the URL is written out (decision *The Settings window writes only what the daemon can verify before it is written*).

### Endpoint security and disk images

A few apps publish a `.dmg` whose version nothing but the image itself states. `AutopkgMountDiskImagesForVersions` attaches such an image read-only to read that version, and it is **off by default** (decision *A disk image is mounted to read its version only when the operator turns it on*; `daemon/mounted_dmg.py`). It is off because a scheduled check runs as *Downtimer Checks*, and whether reading a mounted volume makes macOS ask that background identity for removable-volume access was not measured; an unexpected dialog from a background agent is the failure the app must not produce. On a Mac with endpoint security that inspects disk images, a mount can also stall or be refused.

If it is turned on and a mount fails, the version reads unknown, the finding quotes what hdiutil or the file system said, and the light does not fail for it. A timeout names scanning software as one cause; `Operation not permitted` is named as a refusal by macOS or by security software on this Mac. A refusal, a stall or a denied read stops mounting for the rest of the pass, so a stalling scanner costs one timeout per pass. Santa is not named as a cause, because its removable-media blocking does not evaluate a disk image's virtual device.

### TLS inspection

A recipe check that fails with curl's exit 60 is recorded as "the certificate chain is not trusted by curl (TLS inspection on this network?)" with curl's own line (decision *A certificate curl refuses is named, not diagnosed*; `download_versions.untrusted_chain`). Downtimer makes no connection of its own to learn the issuer, and the question mark is deliberate, because an expired private root fails the same way. The remedy is the network team's: have the inspecting root trusted for curl, or have the vendor's host exempted from inspection. The walkthrough gives the `openssl s_client` command that shows who issued the chain.

## Managed settings

Settings resolve `FALLBACK_DEFAULTS`, then `config.json`, then the `com.github.arubdesu.downtimer` preference domain through CFPreferences, highest wins (decision *The preference domain is always highest precedence*; `daemon/dtconfig.py`). CFPreferences merges a managed layer above the user's own values, so a key a configuration profile sets beats a `defaults write` of the same key, and the daemon logs which layer supplied each key and whether it was managed.

The Settings window shows a managed key locked rather than editable: `objectIsForced(forKey:)` says a profile owns it, and writing it would succeed and change nothing (decision *The Settings window writes only what the daemon can verify before it is written*). A fleet sets values with a profile for the preference domain rather than shipping a `config.json`, which is why the package has no configuration payload ([deployment.md](deployment.md)).

### Essentials settings and a profile

Essentials settings are on unless someone turns them off in Settings → Setup → *Advanced*. They fix most settings at their defaults and leave open the facts about a Mac: its tool paths, the folders it walks, its signing teams and the repos it skips (decision *Essentials fixes every setting it does not leave open, and a new Mac starts with it*). A key a configuration profile sets still wins over Essentials, and the log names it. Among the keys below, Essentials fixes the Node mirror, the SOFA feeds and the munki locations, so a profile sets them on a managed Mac, or the operator turns Essentials off to set them by hand. While a profile forces one of those keys, Essentials cannot be turned back on from Settings, which names the keys.

### Settings an organization pushes

These are the settings that describe the organization rather than the operator, so they are the ones a profile would set:

| Key | Why an organization sets it |
| --- | --- |
| `AutopkgInHouseTeamIDs` | its signing team's Team IDs, so its own apps read *built here* |
| `NvmNodejsOrgMirror` | the approved Node mirror, so the figure and the command come from it |
| `AutopkgStoreManagedBundleIDs` | apps the organization patches through the App Store although they were not installed from it |
| `AutopkgMunkiReportPath`, `AutopkgMunkiCatalogDir`, `AutopkgMunkiArchiveDir`, `AutopkgMunkiExemptLists` | where munki's state is, when it is not in munki's default location |
| `SofaFeedURL`, `SofaBetaFeedURL` | an internal mirror of the SOFA feed, where outbound access is restricted |
| `PythonPath`, `OsqueryiPath`, `MacadminsExtensionPath`, `AutopkgPath`, `GitPath` | the paths where the organization installs the prerequisite tools |
| `UpdatesDisabled` | true to turn the experimental self-updater off: nothing is staged and nothing is offered, and the app never overrides it, so downtimer arrives through munki or AutoPkg instead, and a build staged before it was set is deleted at the next check (decision *An administrator's off switch is final, and nothing forces an update on anyone*). Without it, a copy installed root-owned is still never offered to its user on a Mac enrolled in MDM or running munki or Jamf (decision *A root-owned copy is handed to its user once, with one administrator password, and only on a Mac nobody manages*) |
| `UpdateFeedURL` | the organization's own feed, when it publishes downtimer itself; empty, the default, makes no request |
| `GitSSHMultiplex` | false where a policy forbids a reusable SSH connection: each SSH ask then signs in on its own, and Settings shows the checkbox disabled (decision *A run shares one SSH login per host*) |
| `AutopkgMountDiskImagesForVersions` | on only after the first scheduled light 3 run has been watched on one Mac, and its endpoint security allows the mount |
| `AutopkgScannerReportPath` | where the organization's own AutoPkg scanner processor, run with the organization's VirusTotal or ReversingLabs key, writes its verdicts by sha256; downtimer reads the report offline and never has the key, and a release the report does not name reads as unknown (decision *A release's cooldown counts from when downtimer first saw it*) |

The operator keeps the settings that describe their own work: `GitRoots`, `GitIgnoreRepos`, `GitOwnRemotes`, `AutopkgCliTools` and the thresholds. The full list of keys is in the settings table in [configuration.md](configuration.md).

## What an operator on a managed Mac does

1. Set `AutopkgInHouseTeamIDs` if the organization builds its own apps and no profile sets it.
2. If the organization has an approved Node mirror and no profile sets it, export `NVM_NODEJS_ORG_MIRROR` in the login shell, or turn Essentials settings off and name it in Settings → Dependencies.
3. Leave `AutopkgMountDiskImagesForVersions` off unless the endpoint security policy is known to allow it.
4. Read an *unknown* munki ownership as "the catalog is not readable here", not as a fault: ask IT whether the catalog can be made readable, or accept that receipts are not compared.
5. Treat a *TLS inspection?* note as a request to the network team, not a recipe problem.

## What downtimer will not suggest

- An AutoPkg command for anything munki, the MDM, the App Store, macOS, JetBrains Toolbox or the organization's signing team keeps current. A `make-override` for a munki-managed tool is a command that fights munki.
- Replacing a tool that an internal bootstrap package installed.
- A `.munki` recipe as a substitute for a `.install` one: the munki repo belongs to whoever runs it, not to the operator of this Mac (decision *Software somebody else manages is out of scope, and the Mac says which*).
- A download from nodejs.org when a mirror is named.
- A diagnosis of the inspecting proxy, or any change to the Mac's trust settings.
- Anything run on the operator's behalf. Downtimer hands over commands; it never runs them (decision *Nothing destructive is ever run for you*).

# Deployment

Installing the package is one step of three. This is the other two: loading the agents, and dealing with the consent prompts so they stop appearing.

Read [Every executable on `$PATH`](coverage-gaps.md) for what the checks actually do, and *TCC and the responsible process* in [app.md](app.md#tcc-and-the-responsible-process) for why the prompts exist at all. This document is the procedure.

## 1. Install

**This document starts with a package that is already built and signed.** `build.sh` with no `SIGNING_IDENTITY` produces an ad-hoc bundle, and an ad-hoc bundle cannot be notarized, cannot be covered by a PPPC profile, and earns a fresh row in Privacy & Security on every rebuild — so for anything beyond a dev loop, *Signing a release* in [build-and-delivery.md](build-and-delivery.md#signing-a-release) runs first and this picks up after it.

```sh
munkipkg packaging          # or: swiftpkg packaging
sudo installer -pkg packaging/build/downtimer-arm64-<version>.pkg -target /
```

That places `/Applications/Downtimer.app` and nothing else. `-target /` installs for every account whichever package it is given: the release's package, `Downtimer-<version>-<build>.pkg`, and a swiftpkg build also offer a home-folder install in Installer.app, which a managed Mac does not use. The four agents ship *inside* that bundle and are registered by the app, so there is nothing in `/Library/LaunchAgents` to own and no installer script to do it — which is deliberate, and means the next two steps are yours.

Confirm the thing on disk is the signed one, because every failure below this line reads as a permissions problem instead:

```sh
codesign --verify --deep --strict /Applications/Downtimer.app && echo "seal intact"
codesign -dv /Applications/Downtimer.app 2>&1 | grep -E 'Authority|TeamIdentifier|flags'
```

`Authority=Developer ID Application`, a `TeamIdentifier`, and `flags=…runtime` are the three that matter. `Signature=adhoc` or `TeamIdentifier=not set` means the ad-hoc build was installed, and the TCC work in step 3 will not last past the next rebuild.

**`pkgbuild` prints `write: Permission denied` several times, and it is not about your payload.** It comes from `ownership: recommended` in `build-info.plist`, which records root:wheel for every entry without being root to apply it. A payload of one text file reproduces it; the same payload with `--ownership preserve` does not. The package is unaffected — confirm rather than assume, with two commands that answer it directly:

```sh
pkgutil --expand-full packaging/build/downtimer-arm64-<version>.pkg /tmp/dt-check
lsbom -p UG /tmp/dt-check/downtimer-arm64-<version>.pkg/Bom | sort -u   # expect one line: root wheel
diff <(cd packaging/payload && find . | sort) \
     <(cd /tmp/dt-check/downtimer-arm64-<version>.pkg/Payload && find . | sort)
```

**`build.sh` stages the payload; it does not build the package.** It copies the freshly built bundle into `packaging/payload/Applications/`, and the `.pkg` beside it in `packaging/build/` stays whatever it was until the packaging command above is run again. Installing without that step installs the *previous* package, and nothing about it looks wrong: the payload on disk is new, the installer reports success, and `CFBundleShortVersionString` is identical between the two because it is the semver plus the commit, which has not moved. Build the package after every `build.sh`, or verify the install as below.

## 2. Load the agents

**Opening the app once is what activates the agents.** They ship at `Contents/Library/LaunchAgents/` inside the bundle and are registered through `SMAppService` by `AgentRegistration`, which runs on every launch and registers when the bundle's build stamp or path differs from the last registration, or an agent is not enabled. The package still has no postinstall script and no check loads a plist, so until somebody opens `/Applications/Downtimer.app` once, nothing is registered and nothing is checked. Installing therefore produces a bundle that is doing nothing until it is opened once, and whoever deploys is the one who opens it. That is a deliberate trade — see the no-install-script decision — and the reason it is stated here rather than assumed: an installer that reported success while the Mac checked nothing would be the same silent-green failure this program exists to prevent.

So the whole of this step is:

```sh
open -a Downtimer
```

After that the menubar agent sets `RunAtLoad`, so the icon returns at every login without anything further, and the three checks run on their own intervals. Confirm what the system made of the registration:

```sh
launchctl list | grep arubdesu.downtimer
log show --last 5m --predicate 'subsystem == "com.github.arubdesu.downtimer"'
```

The app logs what the build stamp check decided, then one line per agent naming its status, so `requires approval in Login Items` or `not registered` is stated rather than left to be inferred. The menu says the same thing, which is the point of registering them this way.

**An agent can be switched off, and that is new.** Registered agents appear in **System Settings → General → Login Items & Extensions** under *Allow in the Background*, where the switch governs them. Turning it off stops the checks; the menu then names the stopped agent instead of letting its square go quietly stale.

### A copy that Munki or another management tool installed

None of this is tested on a managed Mac. Each statement below is from the code it names.

- **Nothing runs until each user opens the app once.** `AgentRegistration` registers the agents per user through `SMAppService` when the app launches, and the package has no scripts (`postinstall_action` is `none`, and the release package expands to a Distribution and one component with no `Scripts`). A `com.apple.servicemanagement` profile, described in [The Login Items row](#the-login-items-row-and-whose-name-is-on-it), approves the agents but does not register them. So the options are to have each user open the app, or to deliver something of your own that opens it at login.
- **`sudo installer -pkg Downtimer-<version>-<build>.pkg -target /` installs `/Applications/Downtimer.app` with no prompt.** The home-folder choice exists only in Installer.app.
- **The updater leaves a root-owned copy alone, and says why.** Before it downloads anything, `UpdateOffer.ownershipRefusal` compares the copy's owner with the user. The reason is in About and in the Resolutions title bar: a standard user gets "nothing can be staged beside it", and an administrator on a managed Mac gets "this Mac is managed" (Munki's `ManagedInstalls.plist` or `/Library/Managed Installs`, Jamf, a forced updater key, or MDM enrollment). An administrator on an unmanaged Mac gets the one-time offer in [The one-time hand-over for a root-owned copy](auto-update.md#the-one-time-hand-over-for-a-root-owned-copy).
- **To turn the updater off:** domain `com.github.arubdesu.downtimer`, key `UpdatesDisabled`, boolean `true`. The app reads it through the preference layers, so a profile's forced value wins over the user's.
- **Two copies, such as `~/Applications` from *Install for me only* and `/Applications` from Munki, are not flagged.** `AgentRegistration` registers again whenever the launching bundle's path or build stamp differs from the last registration, so the copy opened last owns that user's agents. Nothing in the app or the checks looks for a second `Downtimer.app`.
- **A pulled build stays.** See [Pull a build from the feed and R2](releasing.md#pull-a-build-from-the-feed-and-r2) for what it leaves on Macs and in a Munki repo.

**Upgrading from a version that installed to `/Library/LaunchAgents` leaves those behind.** The package no longer ships them, and `installer` does not remove files a previous version placed, so they stay — and they stop the bundled agents from registering at all. Background Task Management matches each registration to the old *legacy agent* record by label, checks the code signature of the executable that record names, and refuses the registration as "Operation not permitted" when it cannot. Measured on 2026-10-21 with the old app deleted (`errSecCSStaticCodeNotFound` in the log), so no agent ran and the squares went stale. Removing the files is not always enough: macOS kept the records afterwards and went on refusing until a logout and login, after which all four registered. The app finds the plists on disk, names the block beside each failed registration in its launch log, and offers the removal line in its menu; nothing here runs it, because it needs `sudo`:

```sh
for label in app apple git thirdparty; do
    launchctl bootout "gui/$UID/com.github.arubdesu.downtimer.$label" 2>/dev/null
done
sudo rm /Library/LaunchAgents/com.github.arubdesu.downtimer.*.plist
```

`bootout` before `rm`: deleting the file leaves the job loaded until the session ends, so removing first and never unloading is how an upgrade appears to have worked while the old agents keep firing.

**Upgrades need one more command than installs.** The `app` agent runs continuously, so it is live while the package replaces the bundle underneath it, and it keeps serving the old binary until something restarts it:

```sh
launchctl kickstart -k "gui/$UID/com.github.arubdesu.downtimer.app"
```

The restarted copy sees a build stamp it has not registered and re-registers the three check agents; it never re-registers its own. The three scheduled agents need nothing: each run is a fresh process, so the next interval picks up the new code. If a plist itself changed between versions, `bootout` then `bootstrap` that label — `kickstart` restarts a job, it does not re-read its definition.

Confirm all four are loaded, and that none is reporting a non-zero exit:

```sh
launchctl list | grep arubdesu.downtimer
```

The first column is the PID, the second is the last exit status. A `0` in the second column with no PID is a check that ran and finished, which is correct for the three scheduled agents. The `app` agent should show a PID — unless somebody chose *Quit*, which is the one other way it legitimately reads `-` and `0`.

**A negative number in the second column is a signal, not an exit code.** `-15` is SIGTERM, which is what `kickstart -k` leaves behind on the instance it replaced, and it appears beside a live PID because the restart has already happened. It is the expected reading after an upgrade. `-9` or `-11` is worth looking into; `-15` on the `app` agent is not.

**Quitting the menubar app is not one of those.** *Quit* is an ordinary `exit(0)`, so it reads as `-` and `0` — no PID, no signal — and the icon stays gone. See *Quit, and getting the icon back* below for why, and for the one command that undoes it.

If nothing appears at all, the agents are not loaded — go back to `bootstrap` above, or log out and in.

If they are loaded and no artifacts are being written, run the binary in the foreground, where every failure goes to your terminal:

```sh
"/Applications/Downtimer.app/Contents/Helpers/Downtimer Checks.app/Contents/MacOS/DowntimerChecks" --run-checks --only apple
```

That is the program the check agents run. The main executable accepts `--run-checks` too, but run from it a check does not register with Launch Services, so Secretive names its ssh requests after the terminal instead.

and ask launchd what it thinks of one agent:

```sh
launchctl print "gui/$UID/com.github.arubdesu.downtimer.apple"
```

**`~/Library/Logs/Downtimer/bootstrap.log` is not there until something goes wrong, and its absence is good news.** launchd discards an agent's stderr unless the plist names a file, and naming one would bake an absolute home directory into a plist that ships — so the app binary writes this one itself, and only when it fails *before* the daemon starts: a missing payload, a missing interpreter, a bundle it cannot read. Nothing creates it on load, on a successful run, or on a check that merely fails. `No such file or directory` therefore means no agent has ever failed that early, which is the state you want.

The package ships no LaunchAgent that opens the app at login. A plist in `/Library/LaunchAgents` is what blocked the bundled agents from registering on upgrades. Managed deployment is not an expected use yet, so this is documented and not built.

### The Login Items row, and whose name is on it

Opening the app, not installing the package, raises a notification, called *App Background Activity* on macOS 27. Its name on earlier versions is not checked. Three agents, and a fourth once the Git square is on, then appear in **System Settings → General → Login Items & Extensions** under *Allow in the Background*. That is expected: since Ventura, any third-party launchd agent shows up there and can be switched off by whoever is using the Mac.

**That row is named after the signing certificate, not the app, and no plist key changes it.** Each plist sets `AssociatedBundleIdentifiers`, which `launchd.plist(5)` says a legacy plist installed by an app should include, and it does what it claims: Background Task Management records the item as belonging to the app. What it does not do is decide the row.

Measured with `sudo sfltool dumpbtm`, each of the four agents records:

```text
             Name: Downtimer
            Type: legacy agent (0x10008)
Assoc. Bundle IDs: [ com.github.arubdesu.downtimer ]
Parent Identifier: Allister Banks
```

The item knows the app it belongs to. **System Settings renders `Parent Identifier`,** and for a `legacy agent` that parent is a developer-level container named from the certificate — so all four collapse into one row under the developer, and reloading the jobs or logging out does not change it because nothing about the records is stale. `Generation` and `Last Use` confirm they are current.

**What the parent has to be, and the two ways to get one.** The row is drawn from an `app`-type BTM record. Outset was compared on the same Mac because it solves this and its plists are otherwise identical to these — same key, same string form, executable inside an app bundle:

```text
Type: app (0x2)            Identifier: 2.io.macadmins.Outset
URL: /usr/local/outset/Outset.app
Embedded Item Identifiers:   #1: 16.io.macadmins.Outset.cleanup
```

Every Outset agent and daemon then reads `Parent Identifier: 2.io.macadmins.Outset`. So the key is necessary but not sufficient: something has to create the app record for the association to point at.

The remaining difference between the two is one variable. Outset's items are `Flags: [ legacy, managed ]`; these are `Flags: [ legacy ]`. *Managed* comes from a `com.apple.servicemanagement` profile, which pre-approves background items by `TeamIdentifier`, `Label` or `LabelPrefix` — and Outset is covered twice over, by team and by label prefix. So the two routes to an app-parented row are:

- **A `com.apple.servicemanagement` rule** naming this team or a `com.github.arubdesu.downtimer.` label prefix. That works only where such a profile is delivered, which is not the deployment this is written for.
- **`SMAppService` registration**, which produces an app-owned record natively and needs no profile, as decision *The agents ship inside the bundle and are registered, not installed* in [decisions.md](decisions.md) records.

Keep the key either way: it is what Apple prescribes, it is what supplies `Assoc. Bundle IDs`, and it is the half of the association that already works. What cannot be done is fixing the row from a plist alone, which is why no further plist tuning is warranted here.

This is cosmetic. The agents run, the toggle governs them, and the TCC grant is unaffected.

**"Not running in the background" beside a live menubar icon is usually telling the truth.** It describes the *agent*, and the icon may belong to a copy launched by hand — those are two different jobs. `launchctl list` settles it: a hand-launched instance appears as `application.com.github.arubdesu.downtimer.<numbers>`, while the agent is `com.github.arubdesu.downtimer.app`. An agent showing `-` and `0` has exited cleanly and stayed down, which after a *Quit* is correct.

The profile route is inferred from one app on one Mac. No profile naming Downtimer's team has been tested.

### Quit, and getting the icon back

**The `app` agent restarts on a bad exit, not on every exit,** which is what makes *Quit* mean quit. `KeepAlive` is the dict form with `SuccessfulExit: false`: launchd restarts the job only when its last run ended in a non-zero status or a signal, and `NSApplication.terminate(_:)` exits 0. A crash or a `kill` still brings the icon back; choosing *Quit* does not.

Plain `KeepAlive: true` is what the agent used to set, and it made *Quit* unusable — the icon reappeared within a second or so of being dismissed, because launchd does not distinguish a user's decision from a crash unless it is told to. If an older plist is still installed, this is the symptom, and replacing the plist needs `bootout` then `bootstrap` rather than `kickstart`, which restarts a job without re-reading its definition.

**Quit is scoped to the login session.** `RunAtLoad` starts the icon again at the next login, which is the intended lifetime — quitting silences it for now, not forever. To bring it back before then:

```sh
launchctl kickstart "gui/$UID/com.github.arubdesu.downtimer.app"
```

Opening `/Applications/Downtimer.app` from Finder also works, and gives the same menubar icon; the difference is that the instance is not the launchd job, so `launchctl list` shows the agent as not running while an icon is on screen, and nothing restarts it after a crash. With the build already registered the opened copy registers nothing, so nothing starts launchd's copy; it waits ten seconds for one, logs `this copy stays: launchd's copy did not appear`, and keeps the icon. Had launchd's copy been running, or been started by a registration, the opened copy would have quit and left that one. `kickstart` is the one to prefer for that reason.

**The three checks keep running either way.** They are separate agents on their own intervals, and they write `status.json` whether or not anything is displaying it — so a Mac whose operator has quit the icon is still being measured, and the next login shows current verdicts rather than a gap. Silencing the display and stopping the checks are deliberately different actions: to stop the checks, `bootout` those three labels.

## 3. Make the dialogs go away

**A scheduled check asks as Downtimer Checks.** The check agents run `Contents/Helpers/Downtimer Checks.app`, which has an identifier of its own, and TCC records a grant against the app it treats as responsible. So expect the prompts below to name *Downtimer Checks* the first time a scheduled check reaches each folder after upgrading from a build where the checks ran as Downtimer, even where Downtimer was already allowed; answering once covers every later build signed by the same team. That is the expected behavior of a new identity, not yet measured on this Mac.

A full pass raises **four** prompts, and knowing which check causes which is what makes them tractable:

| Prompt | Caused by | Blocking? |
| --- | --- | --- |
| Documents | the git light walking its configured roots, **and** the scope check | no — a denial fails light 2 with the reason |
| Desktop | the scope check | no |
| Downloads | the scope check | no |
| Network volumes | the scope check | no |

Three of the four come from one query in `unscanned_locations`, which asks osquery for every application LaunchServices knows about on every mounted volume. It is the guard against `app_dirs` being configured too narrowly, and it is *reported and never failed over*. With `AutopkgScopeCheck` unset it waits until setup is complete (`managed_python3`, osquery, the macadmins extension, AutoPkg and the Command Line Tools all present), so those three prompts arrive with the first run after that, not the first run after install. Set the key either way to decide it outright.

Pick whichever of the following four suits the deployment. They are ordered from least to most setup.

### Option A — turn the scope check off

Removes three of the four prompts and costs no light its verdict:

```sh
defaults write com.github.arubdesu.downtimer AutopkgScopeCheck -bool false
```

What you lose is the only thing that notices software installed somewhere `app_dirs` does not cover. If `app_dirs` is trusted — a fleet that installs only to `/Applications` — that loss is nil.

The Documents prompt remains, because light 2 genuinely reads the git roots. Nothing can remove that one except not checking git repositories.

### Option B — answer them once

A **Developer ID-signed, notarized** release keeps one identity across versions, so each folder is asked about once and the answer persists. Nothing to configure; just answer.

This is not true for a development build. An ad-hoc signature has no stable identity, so a rebuilt binary reads to macOS as a different program and the previous answer does not apply. A dev loop re-prompts on every rebuild, which is expected rather than broken, and is why the purpose strings matter most during development.

### Option C — pre-approve in System Settings

**System Settings → Privacy & Security**, before the first run:

- **Files and Folders** lists the app with a toggle per folder. Switch on Documents, Desktop, Downloads and Network Volumes as required.
- **Full Disk Access** supersedes all of those and pre-empts every prompt at once. Heavier than needed, but one switch.

**Full Disk Access instead of the folder toggles, and what that costs.** `kTCCServiceSystemPolicyAllFiles` is checked before the per-folder services, so granting it means Documents, Desktop, Downloads and Network Volumes are not asked about and not toggled separately. Granted *before* the first run, none of the four prompts appears at all rather than appearing once each. One row in **Privacy & Security → Full Disk Access** covers the scheduled checks as well as the menubar app, because a child process inherits its parent's responsible process and the daemon is spawned by the bundle — that is why the LaunchAgents invoke the app with `--run-checks` rather than calling the interpreter.

It is one row only if the signature is stable. An ad-hoc build has no stable identity, so each rebuild is a different program to TCC and accumulates its own entry; a Developer ID signature is what makes one grant last across versions.

What it costs is the size of the claim. Full Disk Access is not "the four folders together": it also reaches Mail, Messages and Safari data, other applications' `~/Library` containers, and the TCC database itself. Nothing here reads any of that — the checks want application bundles, git working trees and a munki report — so granting it hands over a great deal more than the tool uses. That is the same reason `SystemPolicyAllFiles` is left out of the profile below. For one Mac where the operator is the owner it is a reasonable trade for one switch. The four named services are the narrower and more honest grant, and the only one a profile should ever make.

macOS asks to quit and reopen Downtimer after the switch is turned on. On macOS 27 the next checks ran with no prompt while the app stayed open, seen once. The likely reason is that each check is a new process, so it reads the new permission when it starts.

### Option D — a PPPC profile, if this is ever centrally managed

**Not the path this is QA'd against, and nothing here needs it.** It is written down because a stable Developer ID signature makes it possible and because getting the payload wrong is silent, so the details are worth having recorded before anybody needs them — not because managed deployment is the plan.

It is the only option that shows **no prompt at all**. A `com.apple.TCC.configuration-profile-policy` payload grants the services outright, and requires a stable Developer ID signature.

Get the code requirement from the signed app:

```sh
codesign -dr - /Applications/Downtimer.app
codesign -dr - "/Applications/Downtimer.app/Contents/Helpers/Downtimer Checks.app"
```

**Two identities need the grant, not one.** A scheduled check runs as `Downtimer Checks.app` (`com.github.arubdesu.downtimer.checks`), and a check is what reads `~/Documents` on a schedule, so each service below needs a second entry with that identifier and the helper's own requirement. The app's entry alone covers only what the menubar app reads itself, such as a re-check started from the window.

For a Developer ID build that prints a requirement naming the team; paste it into `CodeRequirement` below. For an ad-hoc build it prints a bare `cdhash H"..."`, which changes on every rebuild — an ad-hoc build therefore **cannot** be covered by a profile, and that is the concrete reason rather than a policy preference.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>PayloadType</key>
  <string>Configuration</string>
  <key>PayloadVersion</key>
  <integer>1</integer>
  <key>PayloadIdentifier</key>
  <string>com.github.arubdesu.downtimer.pppc</string>
  <key>PayloadUUID</key>
  <string>REPLACE-WITH-A-FRESH-UUID</string>
  <key>PayloadDisplayName</key>
  <string>Downtimer — file and folder access</string>
  <key>PayloadContent</key>
  <array>
    <dict>
      <key>PayloadType</key>
      <string>com.apple.TCC.configuration-profile-policy</string>
      <key>PayloadVersion</key>
      <integer>1</integer>
      <key>PayloadIdentifier</key>
      <string>com.github.arubdesu.downtimer.pppc.tcc</string>
      <key>PayloadUUID</key>
      <string>REPLACE-WITH-A-SECOND-FRESH-UUID</string>
      <key>Services</key>
      <dict>
        <key>SystemPolicyDocumentsFolder</key>
        <array>
          <dict>
            <key>Identifier</key>
            <string>com.github.arubdesu.downtimer</string>
            <key>IdentifierType</key>
            <string>bundleID</string>
            <key>CodeRequirement</key>
            <string>identifier "com.github.arubdesu.downtimer" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] /* exists */ and certificate leaf[field.1.2.840.113635.100.6.1.13] /* exists */ and certificate leaf[subject.OU] = "4H5SXJ6NRT"</string>
            <key>Authorization</key>
            <string>Allow</string>
          </dict>
        </array>
        <key>SystemPolicyDesktopFolder</key>
        <array>
          <dict>
            <key>Identifier</key>
            <string>com.github.arubdesu.downtimer</string>
            <key>IdentifierType</key>
            <string>bundleID</string>
            <key>CodeRequirement</key>
            <string>identifier "com.github.arubdesu.downtimer" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] /* exists */ and certificate leaf[field.1.2.840.113635.100.6.1.13] /* exists */ and certificate leaf[subject.OU] = "4H5SXJ6NRT"</string>
            <key>Authorization</key>
            <string>Allow</string>
          </dict>
        </array>
        <key>SystemPolicyDownloadsFolder</key>
        <array>
          <dict>
            <key>Identifier</key>
            <string>com.github.arubdesu.downtimer</string>
            <key>IdentifierType</key>
            <string>bundleID</string>
            <key>CodeRequirement</key>
            <string>identifier "com.github.arubdesu.downtimer" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] /* exists */ and certificate leaf[field.1.2.840.113635.100.6.1.13] /* exists */ and certificate leaf[subject.OU] = "4H5SXJ6NRT"</string>
            <key>Authorization</key>
            <string>Allow</string>
          </dict>
        </array>
        <key>SystemPolicyNetworkVolumes</key>
        <array>
          <dict>
            <key>Identifier</key>
            <string>com.github.arubdesu.downtimer</string>
            <key>IdentifierType</key>
            <string>bundleID</string>
            <key>CodeRequirement</key>
            <string>identifier "com.github.arubdesu.downtimer" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] /* exists */ and certificate leaf[field.1.2.840.113635.100.6.1.13] /* exists */ and certificate leaf[subject.OU] = "4H5SXJ6NRT"</string>
            <key>Authorization</key>
            <string>Allow</string>
          </dict>
        </array>
      </dict>
    </dict>
  </array>
</dict>
</plist>
```

Three things about this payload that are easy to get wrong:

- **Fresh UUIDs.** Both `PayloadUUID` values must be replaced, and must differ from each other. `uuidgen` twice.
- **The team ID in `CodeRequirement`** is `4H5SXJ6NRT` above. Verify it against `codesign -dr -` on the actual signed app rather than trusting this file, because a requirement that does not match is silently ineffective rather than an error.
- **A PPPC payload needs an MDM channel.** A profile installed by hand does not grant TCC services; only a supervised or user-approved MDM channel can. Installing it manually to test will appear to do nothing, which reads as a broken payload — so there is no way to try this one on a single Mac without that channel, which is part of why it is not the path taken here.

**The team ID is quoted, and it has to be.** `4H5SXJ6NRT` begins with a digit, and the code-requirement grammar reads a leading digit as the start of a number — so `subject.OU] = 4H5SXJ6NRT` unquoted is a syntax error, not a subtly different match. `csreq` is the one command that answers it, and it is worth running against any requirement before the profile ships:

```sh
codesign -dr - /Applications/Downtimer.app | sed -n 's/^designated => //p' | csreq -r- -b /dev/null
```

Silence is a pass. This is the same trap recorded for osquery's `3522FA9PXF` in decision 66, and the reason it is called out twice: a requirement that does not compile grants nothing, the profile still installs and still reports success, and the only symptom is prompts continuing to appear on a Mac that was meant to be pre-approved.

`SystemPolicyAllFiles` is the Full Disk Access equivalent and is deliberately **not** in this payload. Nothing here needs it, and granting it to a monitoring tool is a larger claim than the tool has any use for.

## 4. Verify

Run one light in the foreground and watch it complete:

```sh
"/Applications/Downtimer.app/Contents/Helpers/Downtimer Checks.app/Contents/MacOS/DowntimerChecks" --run-checks --only apple
```

First confirm you are running the build you meant to install. `CFBundleVersion` is the UTC build stamp and is the only field that distinguishes two builds of one commit:

```sh
defaults read /Applications/Downtimer.app/Contents/Info CFBundleVersion
defaults read "$PWD/packaging/payload/Applications/Downtimer.app/Contents/Info" CFBundleVersion
```

Those two must match. If the installed one is older, the package was built before the bundle was.

Then confirm the artifacts appeared and the light reached a verdict:

```sh
ls ~/Library/Application\ Support/Downtimer/
tail -5 ~/Library/Logs/Downtimer/apple.log
```

A denial is not a crash: `os.listdir` raises `PermissionError`, the check catches it, and the light fails with the reason in its details. So if a grant is missing, the failure is visible and named rather than silent.

Settings resolve `FALLBACK_DEFAULTS` → `config.json` → the `com.github.arubdesu.downtimer` preference domain, highest wins. A fleet should use a settings profile for that domain rather than shipping a `config.json`, which is why the package contains no configuration payload at all.

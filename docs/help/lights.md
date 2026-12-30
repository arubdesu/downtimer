# The three lights

Downtimer's menubar icon is three small squares, called lights in our [glossary](https://github.com/arubdesu/downtimer/blob/main/docs/glossary-tour.md). Like traffic lights there are several states, but our coloring scheme helps indicate only one thing confidently: if action is required. We call a checks result a 'finding' and describe an actionable finding under a category 'blocking' that specific light.

From left to right (or top to bottom, when the preference to stack them vertically is chosen) they are the **Apple** light, the **Git** light and the **Third-party** light. Each light is one category of checks, and the summary answers 100% verifiably current or not*: either it found something actionable, or you can reasonably ignore it for now (unless you have time for [Side Quests](https://github.com/arubdesu/downtimer/blob/main/docs/glossary-tour.md#other-windows)!). There is no "almost" or shades of grey or excessive human thought required - we want you to get in and out easily or we don't attract your attention.

## Reading the squares

A square shows its state by its shape. The colors can be changed in **Settings** > **All Settings** > **This app**, and the macOS setting *Differentiate without color* (System Settings > Accessibility > Display) removes them, so while orange is the default for accessibility, this is the generic way to interpret them:

| Square in the menubar | Mark in the menu | Means |
| --- | --- | --- |
| Filled | ■ | **Failing.** This light found something you can fix. |
| Hollow | □ | **Passing.** Nothing to do. |
| Half filled, split corner to corner | ◩ | **Not known.** There is no result yet, or the last result is more than six hours old, so it is too old to trust. *Should be exceedingly rare*. |

While a light is being checked, its square flashes hollow.

The Git light is off until you turn it on, because only people who keep code repositories need it. With it off the icon shows two squares. To turn it on, open **Settings**, choose the **Setup** tab, and turn on **Check Git repositories** under **Advanced**. While Python or AutoPkg, (the two tools downtimer needs to check your apps at all) is missing, the middle position shows an outlined triangle instead. If you have turned the Git light on, the triangle appears there only while git itself can't be used. Whatever is missing, the menu has a △ **Setup** row that names each missing tool and what adding it unlocks. **Open Setup…** in that row takes you to the Setup tab. The triangle goes away when Python and AutoPkg (and git, with the Git light on) are present.

## How often each light is checked

| Light | Time between checks | Random wait before a check starts | Why this often |
| --- | --- | --- | --- |
| Apple | 30 minutes | up to 10 minutes | The lightest check, about one second of processor time, and Apple's servers are expected to answer without delay. |
| Git | 90 minutes | up to 15 minutes | It reads every folder of code and asks each configured remote/server what is new, roughly timed to use CPU resources for about one minute when checking the status of 110 folders. |
| Third-party | 3 hours | up to 30 minutes | The heaviest check, about two minutes of processor time. It asks the developer of each app, and sometimes downloads an installer to learn its version. |

These times are chosen so that you hear about a change soon, without a cost you would notice. A check that finds the same things as the last one marks nothing as new. The random wait keeps many Macs from asking the same server at the same moment.

The processor times were measured on the developer's Mac, an M4 Pro with 12 cores. Over a whole day there, the three checks together used about 2.5% of one core, and the Third-party check downloaded about 540 MB on a typical day. Yours depends on how many apps and folders of code you have. To see your own Mac's figures, open **Settings**, choose the **Setup** tab, and turn on **Show a Footprint menu in the status menu** under **Advanced**.

A check that comes due while your Mac sleeps runs once after it wakes, after its random wait. Until then its square can be half filled. **Run all checks** in the menu checks everything at once, and **Re-scan** in a light's submenu checks only that light.

There is no setting for these times yet.

## What failing means

A light fails only for something that has a known fix: something you can do now, with a command or a button that downtimer gives you. If the only thing to do is wait, the light does not fail. For example, Apple delivers its XProtect malware definitions in the background, and nothing you run can fetch them sooner, so being one version behind does not fail the Apple light. Only a delay so long that normal delivery has stopped fails it, because then there is a setting to check.

A light also fails when its check could not run, for example because a tool that the check needs is missing. A check that could not look cannot say that your software is current. The menu then says why, and the Resolutions window lists the tools that the checks need above the three lights' categories. If nothing in the Resolutions window can fix that reason, the menu marks it "no finding closes this", so you know that the fix is not a click you missed.

## Optional work

Some things are worth doing but are not wrong: an app that has no AutoPkg recipe yet, a folder of code checked out twice, an update that the App Store does not offer yet. These never fail a light. They are listed in the Resolutions window as optional work, which you can do when you have time, or skip.

You can tell the two kinds apart without color:

- In the menu, an item that fails its light starts with ■ and is bold. Optional items have no mark.
- In the Resolutions window, a category that fails a light has a solid outline. A category with only optional work has a dashed outline. A category with nothing to do has no outline.

## The Apple light

### What the Apple light checks

- macOS itself, against the newest release for the track you are on (the normal releases, or the beta).
- The updates that Software Update offers.
- XProtect, Apple's built-in malware protection.
- Apps from the Mac App Store.

### When the Apple light fails

When macOS is older than the newest release for your track, when Software Update or the App Store offers an update, or when XProtect delivery has stopped.

### Optional work for the Apple light

An App Store update that the App Store does not offer yet, and an XProtect version that is a little behind.

## The Git light

### What the Git light checks

Every Git repository, that is, a folder of code with its history, under the folders you choose. If you set up a pin audit, it also checks the tool versions that your projects pin, such as pre-commit hooks and Terraform providers.

### When the Git light fails

When a repository has work that exists only on this Mac, such as commits that were never pushed, or changes left uncommitted after the repository has gone quiet. It also fails when a repository is not on its default branch, and when a pinned tool version is behind. Recent work in progress does not fail the light.

A repository that is behind its remote does not fail the light, because the code on your Mac is still exactly what you left. The exception is a repository that downtimer has been told is run directly, where old code means old behavior.

To stop checking one repository, for example a checkout you keep on a branch on purpose, clear its **Check** box in Settings > Repositories.

### Optional work for the Git light

A second copy of a repository that AutoPkg already has its own copy of, and a large clone of somebody else's project with more history than you need.

## The Third-party light

### What the Third-party light checks

Apps and command-line tools that came from somewhere other than Apple:

- Apps with an AutoPkg recipe, against the newest version that the recipe finds.
- Apps that update themselves, against their own update feed.
- Installer packages, command-line tools and JetBrains IDEs.
- Updates that an app downloaded and will install when it quits.
- Apps that run as Intel code under Rosetta when a version for Apple silicon exists.
- Apps that nobody has opened in a long time.

It does not compare software that an employer or a school manages, or apps that your own organization builds. [Downtimer on computers you don't own](../work-mac.md) explains this.

### On a phone hotspot or in Low Data Mode

When macOS says the connection is cellular, a personal hotspot, or a Wi-Fi network in Low Data Mode, the Third-party light does not run the checks that could download a large installer: each app or tool whose last download was over 200 MB, or that was never downloaded. Smaller ones are still checked. Each skipped check keeps its last result with its date, the light does not fail because of the skip, and the light says *not checked: third-party recipe checks (low data connection)*. Its menu then has *Check anyway*, which runs those checks once on this connection and downloads what they need. The next scheduled check skips them again until you are on another connection.

### When the Third-party light fails

When a newer version of an app or tool is available and there is a command or a button to install it, when an app needs a one-time AutoPkg setup step before it can be checked, when a downloaded update is older than the installed app, and when an app that nobody uses can be removed.

### Optional work for the Third-party light

An app with no AutoPkg recipe yet, a tool whose recipe repository has not been added to AutoPkg, and AutoPkg's download folder when it grows large.

## What the menu shows

Click the squares to open the menu. From top to bottom:

1. When the checks last ran.
2. One row for each light, marked ■, □ or ◩ like its square. Point at a row to open its submenu:
   - the light's summary, and when that light was last checked
   - each reason the light is failing, one line each
   - the items it found, the ones that fail the light first, marked ■ and bold, and a new item marked "new"
   - **Open in Resolutions…**, which opens the Resolutions window on that light's work
   - **Re-scan** for that light only, which is quicker than running every check
3. **Resolutions…**, with the number of categories that have work.
4. **Side Quests…**, for optional work when you have time.
5. **Run all checks**, then **Settings**, which opens straight to **Setup**, **Advanced**, **Dependencies** or, once the Git light is on, **Repositories**. Then **About Downtimer**, **Help** and **Quit Downtimer**.

Until setup is finished, a **Setup** row marked △ sits after the first light with a bar under it: each of the bar's five parts fills when you add a tool, and the line under the bar says what to add next and how much more it would check on this Mac.

Click an item in a submenu to open the Resolutions window on that item. After you fix something, select it in the Resolutions window and click **Re-check This**: it asks whether that one item is still true. When that clears the last reason its light was failing for, the square changes at once.

# App icon design brief

For whoever draws Downtimer's app icon. It says what the app is for, what the icon has to do, the constraints it lives under, and three directions to start from. It is a brief, not a specification: the directions are starting points, and a better idea that meets the constraints wins.

## What the app is

Downtimer is a small Mac app for the time you set aside to look after your computer. People call that time *downtime*: the quiet hour between projects when you finally catch up on updates. The app answers one question for that hour: **is this Mac current, and if not, what closes the gap?**

It lives in the menubar as three small squares, one each for Apple's software, the code checked out with git, and everything else. A filled square means something needs doing, a hollow one means it is fine, and a hollow one with a dot in the middle means it has not been checked yet. Click them and a window lists what is out of date, with the exact command that fixes each thing, ready to copy. The app never makes the change itself; it tells you, and you decide.

The people using it look after Macs, their own or other people's, and are comfortable in Terminal. The icon is not selling anything to them. It is how they find the app among the other apps in their Dock, Launchpad and Finder.

## What the icon has to do

Two essays inform this brief, both by Louie Mantia.

- [*Icons are not logos*](https://lmnt.me/blog/icons-are-not-logos.html): a logo identifies a brand, but an icon describes what the app does. "The role of an icon is to describe." The icon is seen far more often in the Dock and Finder than anywhere a logo would be, so it should be designed for that. Do not put the app's name, or a letter from it, in the icon: the name is already printed underneath. Brand can travel through color and form rather than through a wordmark.
- [*Refined clarity*](https://lmnt.me/blog/refined-clarity.html): an element should be distinct by its shape, not only by its color or position. When something lost its characteristic shape, "a level of ambiguity that is unnecessary" came in. Thin, low-contrast detail and meaning conveyed by translucency or blur are what that essay argues against.

So, in plain terms:

1. **Describe, don't brand.** Someone who has never seen the app should be able to guess it is about checking or upkeep, and has something to do with time.
2. **One recognizable shape.** The icon should be identifiable from its outline alone, in one color, at 16 pixels: a silhouette you could pick out in a Finder list.
3. **Simple.** One idea, a few large forms. If a detail disappears at Dock size, it was not conveying the meaning and should go.
4. **The name is *downtime*.** The calm, chosen, after-hours sense of the word, not "outage". The app is the opposite of an alarm: it is what you open when you have the time to deal with things.

## Constraints

- **The menubar squares stay as they are.** They are a separate, monochrome template image drawn by the app at text size, and they mean something specific: filled for failing, hollow for fine, dotted for unknown. The app icon may echo them, but it must not reuse a filled square to mean "good" or put the states in a different order, because the meaning is fixed.
- **Color is never the only signal.** The app's default palette is blue and orange, chosen over red and green so that people with the most common color vision deficiency see the same thing as everyone else. Whatever colors the icon uses, its shape has to read in grayscale.
- **Current macOS icon form.** A layered rounded rectangle at 1024 × 1024, per Apple's [*Human Interface Guidelines: App icons*](https://developer.apple.com/design/human-interface-guidelines/app-icons). Draw it as two layers, a background and the foreground elements on it, because that is what lets the system make the dark and tinted versions with a consistent background. The page's own advice applies directly: "Prefer clearly defined edges in foreground layers."
- **Six appearances.** People choose how their icons look, and the HIG lists the variants: default, dark, clear light, clear dark, tinted light and tinted dark. The clear and tinted ones remove most of the color, so the shape has to work without it. [Icon Composer](https://developer.apple.com/icon-composer/), which comes with Xcode, assembles the layers, previews every appearance and exports the file; Apple's templates are in [Apple Design Resources](https://developer.apple.com/design/resources/).
- **Sizes to check.** Draw at 1024, then look at it at 128 (Dock), 32 (Finder icon view) and 16 (Finder list and Spotlight). It must still be recognizable at 16.
- **Avoid confusion with Apple's own features.** macOS already has *Screen Time*, with a setting called Downtime, plus Focus and Sleep. Check the icon does not read as one of them, especially if a moon or an hourglass is involved.
- **No text, no letters, no `$` or terminal prompt.** A prompt symbol says "Terminal", and the app is not a terminal.

## Three directions to start from

These are deliberately different, so the first round of sketches can rule some out.

### A · The time card

A rounded card, like an old punch-in time card, with three square slots across it. In the slots, the menubar's convention: two hollow, or one filled to show work waiting. It says "checking in during your time off" and keeps the three-square idea without being the menubar icon blown up. The silhouette, a card with three square holes, still reads at 16 pixels.

### B · Tools down

A single tool, such as a wrench, resting at an angle on or against a simple base, at ease rather than in use. It says maintenance, and the resting pose says downtime. The risk is that a wrench alone says "settings" or "utility" on macOS, so it needs something that makes it this app: the three squares on the base, or the base shaped as a clock.

### C · The quiet clock

A clock face with no numbers and the hands at an evening hour, with the three squares where the hour markers would be. It describes time directly. The risk is closeness to Apple's own clock and Screen Time imagery, which is why the squares, not the hands, should be the recognizable part.

If only one is taken further, start with **A**: it has the strongest single silhouette, the most direct link to what the app shows in the menubar, and the least overlap with Apple's icons.

## What to send back

- A first round of rough sketches in grayscale, at least one per direction, each shown at 1024 and at 32 and 16, so the silhouette question is answered before any color.
- For the chosen one: the 1024 master, plus how it looks in the default, dark, clear and tinted appearances, ideally as an [Icon Composer](https://developer.apple.com/icon-composer/) file or as layered vector artwork (background and foreground separate) it can be rebuilt from.
- A sentence on what the icon is meant to read as, so the app's documentation can describe it in the same words.

## Questions worth answering early

- Does the icon read as "upkeep" or "checking" to someone who has never heard of the app? Show it, unlabeled, to two people outside the project.
- Does it still read in a single color at 16 pixels?
- Does it look like it belongs beside Apple's own Mac apps, without being mistaken for one of them?

## References

- Louie Mantia, [*Icons are not logos*](https://lmnt.me/blog/icons-are-not-logos.html)
- Louie Mantia, [*Refined clarity*](https://lmnt.me/blog/refined-clarity.html)
- Apple, [*Human Interface Guidelines: App icons*](https://developer.apple.com/design/human-interface-guidelines/app-icons)
- Apple, [Icon Composer](https://developer.apple.com/icon-composer/)
- Apple, [Apple Design Resources](https://developer.apple.com/design/resources/)

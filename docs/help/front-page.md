# Downtimer Help

Downtimer tells you whether the software on your Mac is up to date. It shows the answer as three small squares in the menubar, and when something is out of date it shows you how to fix it.

## What downtimer does

A Mac gets software from many places: Apple's own updates, the App Store, apps downloaded from a developer's website, command-line tools, and, if you write code, the folders where you keep it. Each of these updates in its own way, and none of them knows about the others. Downtimer checks all of them [on a schedule](lights.md#how-often-each-light-is-checked) and answers one question: is this Mac current, and if not, what would make it current?

- **The three squares** in the menubar give the answer at a glance, one square for each kind of software. A filled square means that check found something you can fix. [The three lights](lights.md) explains each one.
- **The menu** under the squares says what each check found and when it last ran, and lets you run a check again.
- **The Resolutions window** lists everything the checks found. For each item it gives the command or the button that fixes it, and its **ⓘ** button opens step-by-step instructions.

## The three lights

From left to right in the menubar:

- [Apple](lights.md#the-apple-light): macOS, the updates Software Update offers, XProtect, and apps from the App Store.
- [Git](lights.md#the-git-light): the folders of code you choose to check, if you write code.
- [Third-party](lights.md#the-third-party-light): apps and command-line tools from everyone other than Apple.

## What downtimer never does

Downtimer never installs, updates or removes anything. When it finds something to fix, it gives you a command to copy and run yourself, or a button that opens the app, the folder or the web page where you can do it. It runs none of those commands. You decide what changes on your Mac, and when.

It also leaves alone the software that somebody else is responsible for. On a Mac that an employer or a school manages, the software their tools install is theirs to update, and downtimer does not suggest replacing it.

## Words you may see

You do not need to know these tools to use downtimer. They appear in some commands and instructions, so here is what each one is:

- **Terminal** is the app in Applications > Utilities where you paste a command and press Return.
- **AutoPkg** is a free tool that downloads apps from their developers. Downtimer uses AutoPkg's recipes to learn the newest version of an app, and some of its suggested commands use AutoPkg to install that version.
- **Git** is a tool that keeps the history of a folder of code. If you do not write code, you can ignore everything about it.

## Where to go next

- [The three lights](lights.md): what each square checks, what a failing square means, what optional work is, and what the menu shows.
- [How often each light is checked](lights.md#how-often-each-light-is-checked): the time between checks, why it was chosen, and what the checks cost your Mac.
- [Downtimer on computers you don't own](../work-mac.md): what downtimer does differently on a Mac an employer or a school manages.
- **Walkthroughs**, listed below: one page for each kind of fix, with the same steps as the **ⓘ** button in the Resolutions window.

# Toolbox

A Windows tray app that shows which of your tools have a new version, and
updates them in one click.

![The Toolbox window](docs/window.png)

It is made for small tools that are published as GitHub releases with an
installer. Install Toolbox on each PC: they all use the same list of tools.

## Features

- **One window** with the installed version, the latest version and the status
  of each tool.
- **Automatic check** at startup and every 6 hours. One notification tells you
  about all the new versions, and only once for each. The tray icon has an
  orange dot while updates are waiting.
- **Update** one tool, or **Update all**. Your installation choices are kept,
  and a tool that was running is started again.
- **Install** the tools that a PC does not have yet.
- **What's new** and the GitHub page of each tool, in the **...** menu.
- **Private tools**, from a second list that only your PCs can read.
- **Hide on this PC** the tools that you do not need there.

Click the tray icon to open the window. Right-click it for the menu.

## The list of tools

The list is [`tools.json`](tools.json) in this repository. To add a tool, edit
the file on GitHub: every PC gets the change at its next check. There is no need
for a new release of Toolbox.

```json
{
  "name": "Desk Clock",
  "description": "Desktop clock that stays on top",
  "repo": "tirlibibi17/desk-clock",
  "installer": "DeskClock-Setup-{version}.exe",
  "app_id": "73F27994-7425-49BE-A26F-A1B11E7D1040",
  "exe": "DeskClock.exe"
}
```

- `installer`: name of the installer in the release.
- `app_id`: the `AppId` of the tool's Inno Setup script, without braces. It is
  used to find the installed version.
- `exe`: name of the program, to know if it is running.

A tool of this list must be in a public repository. Its releases must have a tag such as
`1.2.0` or `v1.2.0`, an [Inno Setup](https://jrsoftware.org/isinfo.php)
installer and a `SHA256SUMS.txt` file.

An entry with a mistake is left out. The log tells why.

## Private tools

Tools in private repositories come from a second list, so that their names stay
private too.

1. Create a private repository for the list, with a `tools.json` file at its
   root. The format is the same as above.
2. Create a [fine-grained token](https://github.com/settings/personal-access-tokens).
   Select only the repository of the list and those of the tools. Give it one
   permission: **Contents**, read-only.
3. On each PC, right-click the tray icon and choose **Private tools...**. Type
   the repository of the list, paste the token, and click **Connect**.

Toolbox keeps the token in Windows Credential Manager. When it expires, the
window says so: create another one and paste it in the same place.
**Disconnect** removes the list and the token from the PC. The tools that are
already installed stay.

To add a tool later, edit the list and add the tool's repository to the token.

A private tool must not check for updates by itself: it has no token. Toolbox
does it.

## Good to know

- Toolbox sees installed copies only, not portable ones.
- Updating a tool that is running closes it at once. Toolbox asks first.
- Wireproxy UI starts again after an update, but you have to start the tunnel
  again yourself.
- Programs that run under your Windows account can read the token. This is why
  it must be read-only and limited to a few repositories.
- Whoever can change a list or publish a release of a tool decides what
  gets installed on your PCs. Protect the GitHub account.
- The settings, the log and a copy of the list are in `%APPDATA%\Toolbox`.

## Download

The [Releases](../../releases) page has two files. Neither needs Python.

- **Toolbox-Setup-x.y.z.exe**: installer. Installs for the current user without
  admin rights, and has an uninstaller.
- **Toolbox.exe**: portable version, just run it.

The installed version checks for a new Toolbox at startup and then once a day,
and offers to install it. The portable version opens the release page instead.

## Run from source

Requirements: Windows 10 or 11, Python 3.9+.

```
pip install -r requirements.txt
pythonw toolbox.py
```

## Build and release

GitHub Actions builds the exe and the installer on every push to `main`. It
also tests them: it installs an old Desk Clock, and has Toolbox update it. To
release, publish a release on GitHub with a new tag such as `1.0.0`. The build
attaches the files, and the release notes are written from the commit history.

The update of Toolbox itself comes from
[app-updater](https://github.com/tirlibibi17/app-updater), which the tools
share. `tools/make_icon.py` (needs Pillow) redraws the icons.

### Publish a release from a PC

```
python tools/new_release.py
```

The script asks which number to increase (patch, minor or major), then
publishes the release with [GitHub CLI](https://cli.github.com) (`gh`), signed
in with `gh auth login`. The release contains what is on GitHub, so push your
changes first. Add `--dry-run` to publish nothing.

## License

MIT, see [LICENSE](LICENSE).

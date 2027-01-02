"""
Smoke test: the real app with the real releases (used by CI).

    python toolbox.py --smoketest       or       dist\\Toolbox.exe --smoketest

Exit code 0 = OK; otherwise see smoketest-errors.txt. When the CI variable is
set (GitHub Actions), it also installs an old Desk Clock and updates it.
"""
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import traceback

OLD = "1.0.2"                                  # an old release of Desk Clock


def run(toolbox):
    here = os.getcwd()
    toolbox.FOLDER = tempfile.mkdtemp(prefix="toolbox ")
    toolbox.set_dpi_awareness()
    app = toolbox.App(smoke=True)
    worker = app.worker

    def wait(what, condition, seconds=60):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                raise RuntimeError(f"timeout: {what}")
            time.sleep(0.1)

    def expect(what, got, wanted):
        if got != wanted:
            raise RuntimeError(f"{what}: got {got!r}, expected {wanted!r}")

    def in_tk(function):
        done, box = threading.Event(), []

        def call():
            try:
                box.append((function(), None))
            except Exception as exc:
                box.append((None, exc))
            done.set()
        app.call(call)
        if not done.wait(30):
            raise RuntimeError("the Tk thread does not answer")
        if box[0][1]:
            raise box[0][1]
        return box[0][0]

    def check():
        before = worker.checked_at
        worker.check()
        wait("check", lambda: worker.checked_at != before and not worker.checking)
        in_tk(lambda: None)                    # the window has been refreshed

    def tool(name="Desk Clock"):
        return next(t for t in app.tools if t.name == name)

    def screenshot(name):
        try:
            from PIL import ImageGrab          # not in the .exe
        except ImportError:
            return
        time.sleep(1)

        def box():
            app.window.window.update_idletasks()
            w = app.window.window
            return w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()
        x, y, width, height = in_tk(box)
        ImageGrab.grab((x - 8, y - 40, x + width + 8, y + height + 8)).save(
            os.path.join(here, f"smoketest-{name}.png"))

    def list_rules():
        with open(os.path.join(toolbox.RESOURCES, "tools.json"), encoding="utf-8") as f:
            text = f.read()
        entries = json.loads(text)["tools"]
        expect("tools in the packed list", len(toolbox.parse_tools(text)), len(entries))
        bad = dict(entries[0], installer=r"..\{version}\evil.exe")
        expect("wrong entry left out",
               len(toolbox.parse_tools(json.dumps({"tools": [bad, entries[1]]}))), 1)

    def private_tools():
        """Connects a private list, with a made-up token and a fake GitHub."""
        secret, answers = "github_pat_SMOKETEST", []
        public = len(app.tools)
        entry = {"name": "Secret", "repo": "tirlibibi17/no-such-repository",
                 "installer": "Secret-Setup-{version}.exe", "exe": "Secret.exe",
                 "app_id": "00000000-0000-0000-0000-000000000000"}
        real_get, real_latest = toolbox.github_get, toolbox.Releases.latest_tag

        def fake_get(path, token, *args):
            answers.append((path, token))
            if token != secret:
                raise toolbox.GitHubError("GitHub refuses the token", 401)
            return io.BytesIO(json.dumps({"tools": [entry]}).encode())

        def connect(token):
            in_tk(app.show_private)
            window = app.private_window

            def fill():
                window.repo.set("https://github.com/me/list")
                window.token.set(token)
                window.connect()
            in_tk(fill)
            wait("answer", lambda: in_tk(
                lambda: app.private_window is None
                or window.connect_button.instate(["!disabled"])))
            return window

        toolbox.TOKEN_NAME = "Toolbox smoke test"
        toolbox.github_get = fake_get
        toolbox.Releases.latest_tag = lambda self: None if self.token else real_latest(self)
        try:
            window = connect("wrong")
            expect("refused token", in_tk(lambda: window.message["text"]),
                   "GitHub refuses the token")
            expect("refused token not kept", (toolbox.read_token(), app.settings.private_list),
                   (None, ""))
            connect(secret)
            expect("path and token sent", answers[-1], ("/repos/me/list/contents/tools.json", secret))
            expect("token kept", toolbox.read_token(), secret)
            expect("list kept", toolbox.Settings().private_list, "me/list")
            check()
            secret_tool = tool("Secret")
            expect("private tool", (secret_tool.private, secret_tool.error, secret_tool.status),
                   (True, None, "none"))
            expect("one more tool", len(app.tools), public + 1)
            screenshot("private")

            toolbox.write_token("expired")     # the copy of the list is used
            check()
            expect("expired token", worker.private_error, "GitHub refuses the token")
            expect("private tool still there", len(app.tools), public + 1)
            screenshot("private-expired")

            for name in os.listdir(toolbox.FOLDER):
                with open(toolbox.path_of(name), encoding="utf-8") as f:
                    if secret in f.read():
                        raise RuntimeError(f"the token is in {name}")

            in_tk(app.show_private)
            in_tk(app.private_window.disconnect)
            check()
            expect("disconnected", (toolbox.read_token(), len(app.tools), worker.private_error,
                                    os.path.exists(toolbox.path_of(toolbox.PRIVATE_COPY))),
                   (None, public, None, False))
        finally:
            toolbox.delete_token()
            toolbox.github_get, toolbox.Releases.latest_tag = real_get, real_latest

    def updates():
        """Install an old version, then update it while it runs."""
        clock = tool()
        path = clock.releases.download_installer(OLD)
        subprocess.run([path, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True)
        check()
        clock = tool()
        expect("old version found", (clock.installed, clock.status), (OLD, "outdated"))
        expect("announced", app.notifications, [f"Desk Clock {clock.latest}"])
        screenshot("update")
        check()
        expect("announced once", len(app.notifications), 1)
        clock = tool()

        in_tk(lambda: app.set_hidden(clock, True))
        expect("hidden tool not offered", app.outdated(), [])
        expect("hidden tool saved", toolbox.Settings().hidden, {clock.repo})
        in_tk(lambda: app.set_hidden(clock, False))

        in_tk(lambda: app.start(clock))
        wait("Desk Clock running", clock.running)
        asked = []
        app.confirm = lambda text: asked.append(text) or False
        in_tk(lambda: app.install([clock]))
        expect("refusal respected", (len(asked), clock.busy), (1, None))
        app.confirm = lambda text: True
        in_tk(lambda: app.install(app.outdated()))
        wait("update", lambda: not clock.busy, 180)
        expect("after the update", (clock.error, clock.installed, clock.status),
               (None, clock.latest, "current"))
        wait("Desk Clock started again", clock.running)
        screenshot("updated")
        subprocess.run(["taskkill", "/F", "/IM", clock.exe], capture_output=True, check=False)
        subprocess.run([os.path.join(clock.folder, "unins000.exe"), "/VERYSILENT",
                        "/SUPPRESSMSGBOXES"], check=True)
        wait("uninstalled", lambda: clock.read_installed() or not clock.installed)

        # A download that fails is shown, and can be tried again
        clock.tag = "99.0.0"
        clock.missing = []
        in_tk(lambda: app.install([clock]))
        wait("failed installation", lambda: not clock.busy)
        if "404" not in (clock.error or "") or not clock.can_install:
            raise RuntimeError(f"failed installation: {clock.error}")

    def scenario():
        list_rules()
        in_tk(app.show_window)
        check()
        for t in app.tools:
            expect(t.name, (t.error, bool(t.latest)), (None, True))
        if not os.path.exists(toolbox.path_of("tools.json")):
            raise RuntimeError("no copy of the list was kept")
        private_tools()
        if os.environ.get("CI"):
            updates()

        # A second Toolbox opens the window of the first
        in_tk(app.window.close)
        toolbox.show_running_instance()
        wait("window opened again", lambda: app.window)

        # Offline: the copy of the list is used, and each tool says so
        address, toolbox.LIST_URL = toolbox.LIST_URL, "https://127.0.0.1:9/tools.json"
        for t in app.tools:
            t.releases.repo = "tirlibibi17/no-such-repository"
        check()
        toolbox.LIST_URL = address
        expect("status when the check fails", {t.status for t in app.tools}, {"error"})
        expect("saved list", len(toolbox.saved_list()), len(app.tools))
        if len(app.tray.menu_items()) != 8 or not app.tray.is_alive():
            raise RuntimeError("the tray icon is not working")

    def thread():
        try:
            scenario()
        except Exception:
            app.errors.append(traceback.format_exc())
        app.call(app.close)

    threading.Thread(target=thread, daemon=True).start()
    app.run()
    if app.errors:
        with open(toolbox.path_of("toolbox.log"), encoding="utf-8") as f:
            app.errors.append(f.read())
        with open(os.path.join(here, "smoketest-errors.txt"), "w", encoding="utf-8") as f:
            f.write("\n\n".join(app.errors))
        return 1
    return 0

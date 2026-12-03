# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Tests of the isolated native-dialog adapter.

Every picker is simulated: fake tkinter objects, fake ``kdialog``/``zenity``
commands and an injected provider.  No test opens a real window.
"""

from types import SimpleNamespace

from logview.ui import native_dialog as nd


# ---- fakes -----------------------------------------------------------------


class FakeRoot:
    def __init__(self):
        self.withdrawn = False
        self.topmost = None
        self.updates = 0
        self.destroyed = False

    def withdraw(self):
        self.withdrawn = True

    def attributes(self, name, value=None):
        if name == "-topmost":
            self.topmost = value

    def update_idletasks(self):
        self.updates += 1

    def destroy(self):
        self.destroyed = True


class FakeFileDialog:
    def __init__(self, **answers):
        self.answers = answers
        self.calls = []

    def _answer(self, name, options):
        self.calls.append((name, options))
        answer = self.answers[name]

        if isinstance(answer, Exception):
            raise answer

        return answer

    def askopenfilenames(self, **options):
        return self._answer("askopenfilenames", options)

    def askdirectory(self, **options):
        return self._answer("askdirectory", options)

    def asksaveasfilename(self, **options):
        return self._answer("asksaveasfilename", options)


def fake_tkinter(dialog, root_error=None):
    """A module-like object with just what WindowsProvider uses."""
    module = SimpleNamespace(filedialog=dialog, roots=[])

    def make_root():
        if root_error is not None:
            raise root_error

        root = FakeRoot()
        module.roots.append(root)
        return root

    module.Tk = make_root

    return module


class FakeRunner:
    def __init__(self, returncode=0, stdout="", error=None):
        self.returncode = returncode
        self.stdout = stdout
        self.error = error
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))

        if self.error is not None:
            raise self.error

        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr="")


def which_map(available):
    return lambda name: available.get(name)


def linux_provider(which, env=None, runner=None):
    return nd.LinuxProvider(
        env={"DISPLAY": ":0", **(env or {})},
        which=which_map(which),
        runner=runner,
        home="/home/tester",
    )


KDE_AND_GNOME = {
    "kdialog": "/usr/bin/kdialog",
    "zenity": "/usr/bin/zenity",
}


# ---- the result type -------------------------------------------------------


def test_results_distinguish_selection_cancel_and_unavailable():
    picked = nd.DialogResult.picked(["/logs/a.log", "/logs/b.log"])
    assert picked.ok and not picked.cancelled and not picked.unavailable
    assert picked.paths == ("/logs/a.log", "/logs/b.log")
    assert picked.path == "/logs/a.log"

    assert nd.DialogResult.picked([]).cancelled
    assert nd.DialogResult.cancel().cancelled
    unavailable = nd.DialogResult.not_available("no display")
    assert unavailable.unavailable
    assert unavailable.message == "no display"


def test_default_extension_comes_from_the_first_file_type():
    assert nd.default_extension([("Log files", "*.log")]) == ".log"
    assert nd.default_extension([("All", "*"), ("Text", "*.txt")]) == ".txt"
    assert nd.default_extension([("No glob", "*")]) == ""


# ---- Windows: tkinter, all mocked -----------------------------------------


def test_windows_open_files_returns_every_path_and_destroys_the_root():
    dialog = FakeFileDialog(
        askopenfilenames=("C:\\logs\\a.log", "C:\\logs\\b file.log")
    )
    tk = fake_tkinter(dialog)
    provider = nd.WindowsProvider(tk_importer=lambda: tk)

    result = provider.pick_files(initial_dir="C:\\logs")

    assert result.ok
    assert result.paths == ("C:\\logs\\a.log", "C:\\logs\\b file.log")
    name, options = dialog.calls[0]
    assert name == "askopenfilenames"
    assert options["title"] == "Open Log Files"
    assert options["initialdir"] == "C:\\logs"
    assert options["parent"] is tk.roots[0]
    root = tk.roots[0]
    assert root.withdrawn is True
    assert root.topmost is True
    assert root.updates == 1
    assert root.destroyed is True


def test_windows_cancel_is_a_silent_cancellation():
    dialog = FakeFileDialog(askopenfilenames=())
    tk = fake_tkinter(dialog)
    provider = nd.WindowsProvider(tk_importer=lambda: tk)

    result = provider.pick_files()

    assert result.cancelled
    assert "initialdir" not in dialog.calls[0][1]
    assert tk.roots[0].destroyed is True


def test_windows_open_folder_returns_one_folder():
    dialog = FakeFileDialog(askdirectory="C:\\logs")
    tk = fake_tkinter(dialog)
    provider = nd.WindowsProvider(tk_importer=lambda: tk)

    result = provider.pick_folder(initial_dir="C:\\")

    assert result.ok and result.path == "C:\\logs"
    _name, options = dialog.calls[0]
    assert options["mustexist"] is True
    assert options["title"] == "Open Log Folder"


def test_windows_save_as_passes_file_types_and_default_name():
    dialog = FakeFileDialog(asksaveasfilename="C:\\out\\logs.csv")
    tk = fake_tkinter(dialog)
    provider = nd.WindowsProvider(tk_importer=lambda: tk)

    result = provider.pick_save_path(
        initial_dir="C:\\out",
        default_name="logs.csv",
        filetypes=[("Log files", "*.log"), ("CSV", "*.csv")],
    )

    assert result.ok and result.path == "C:\\out\\logs.csv"
    _name, options = dialog.calls[0]
    assert options["title"] == "Export Logs"
    assert options["initialfile"] == "logs.csv"
    assert options["filetypes"] == [("Log files", "*.log"), ("CSV", "*.csv")]
    assert options["defaultextension"] == ".log"


def test_windows_picker_error_falls_back_to_unavailable():
    dialog = FakeFileDialog(askopenfilenames=RuntimeError("no desktop"))
    tk = fake_tkinter(dialog)
    provider = nd.WindowsProvider(tk_importer=lambda: tk)

    result = provider.pick_files()

    assert result.unavailable
    assert tk.roots[0].destroyed is True  # the half-made root is cleaned up


def test_windows_missing_tkinter_is_unavailable_without_a_window():
    def broken_importer():
        raise ImportError("no tkinter")

    result = nd.WindowsProvider(tk_importer=broken_importer).pick_files()

    assert result.unavailable


# ---- Debian Linux: kdialog / zenity, all mocked ---------------------------


def test_kde_prefers_kdialog_and_parses_multiple_files():
    runner = FakeRunner(stdout="/logs/a.log\n/logs/b file.log\n")
    provider = linux_provider(
        KDE_AND_GNOME, env={"XDG_CURRENT_DESKTOP": "KDE"}, runner=runner
    )

    result = provider.pick_files(initial_dir="/logs")

    assert result.ok
    assert result.paths == ("/logs/a.log", "/logs/b file.log")
    argv = runner.calls[0]
    assert argv[0] == "/usr/bin/kdialog"
    assert "--multiple" in argv
    assert "--separate-output" in argv
    assert "--getopenfilename" in argv
    assert "/logs" in argv
    assert "--title" in argv and "Open Log Files" in argv


def test_gnome_prefers_zenity_and_parses_newline_separated_files():
    runner = FakeRunner(stdout="/logs/a.log\n/logs/with space/b.log\n")
    provider = linux_provider(
        KDE_AND_GNOME,
        env={"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"},
        runner=runner,
    )

    result = provider.pick_files()

    assert result.ok
    assert result.paths == ("/logs/a.log", "/logs/with space/b.log")
    argv = runner.calls[0]
    assert argv[0] == "/usr/bin/zenity"
    assert "--file-selection" in argv
    assert "--multiple" in argv
    assert "--separator=\n" in argv


def test_kde_falls_back_to_zenity_when_kdialog_is_missing():
    runner = FakeRunner(stdout="/logs/a.log\n")
    provider = linux_provider(
        {"zenity": "/usr/bin/zenity"},
        env={"XDG_CURRENT_DESKTOP": "KDE"},
        runner=runner,
    )

    assert provider.pick_files().ok
    assert runner.calls[0][0] == "/usr/bin/zenity"


def test_gnome_falls_back_to_kdialog_when_zenity_is_missing():
    runner = FakeRunner(stdout="/logs/a.log\n")
    provider = linux_provider(
        {"kdialog": "/usr/bin/kdialog"},
        env={"XDG_CURRENT_DESKTOP": "GNOME"},
        runner=runner,
    )

    assert provider.pick_files().ok
    assert runner.calls[0][0] == "/usr/bin/kdialog"


def test_headless_linux_is_unavailable_and_runs_nothing():
    runner = FakeRunner(stdout="/logs/a.log\n")
    provider = nd.LinuxProvider(
        env={"XDG_CURRENT_DESKTOP": "GNOME"},
        which=which_map(KDE_AND_GNOME),
        runner=runner,
    )

    result = provider.pick_files()

    assert result.unavailable
    assert "graphical display" in result.message
    assert runner.calls == []


def test_linux_without_kdialog_or_zenity_is_unavailable():
    runner = FakeRunner()
    provider = linux_provider({}, env={"XDG_CURRENT_DESKTOP": "KDE"}, runner=runner)

    result = provider.pick_folder()

    assert result.unavailable
    assert runner.calls == []


def test_linux_exit_code_1_is_a_cancellation():
    runner = FakeRunner(returncode=1)
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    result = provider.pick_files()

    assert result.cancelled
    assert result.paths == ()


def test_linux_other_exit_code_is_unavailable():
    runner = FakeRunner(returncode=2, stdout="/logs/a.log\n")
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    result = provider.pick_folder()

    assert result.unavailable
    assert "exit code 2" in result.message


def test_linux_missing_binary_at_run_time_is_unavailable():
    runner = FakeRunner(error=FileNotFoundError("kdialog"))
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    result = provider.pick_files()

    assert result.unavailable


def test_linux_bad_argument_is_unavailable_not_a_crash():
    runner = FakeRunner(error=ValueError("embedded null byte"))
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    result = provider.pick_files()

    assert result.unavailable


def test_linux_start_folder_that_looks_like_an_option_is_neutralised():
    runner = FakeRunner(stdout="/logs/a.log\n")
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    provider.pick_files(initial_dir="-logs")

    assert any("./-logs" in arg for arg in runner.calls[0])


def test_zenity_folder_command_uses_directory_and_a_trailing_slash():
    runner = FakeRunner(stdout="/logs\n")
    provider = linux_provider(
        KDE_AND_GNOME, env={"XDG_CURRENT_DESKTOP": "GNOME"}, runner=runner
    )

    result = provider.pick_folder(initial_dir="/logs")

    assert result.ok and result.path == "/logs"
    argv = runner.calls[0]
    assert "--directory" in argv
    assert "--filename=/logs/" in argv


def test_kdialog_save_uses_a_filter_and_the_default_name():
    runner = FakeRunner(stdout="/out/logs.csv\n")
    provider = linux_provider(
        KDE_AND_GNOME, env={"XDG_CURRENT_DESKTOP": "KDE"}, runner=runner
    )

    result = provider.pick_save_path(
        initial_dir="/out",
        default_name="logs.csv",
        filetypes=[("Log files", "*.log"), ("CSV", "*.csv")],
    )

    assert result.ok and result.path == "/out/logs.csv"
    argv = runner.calls[0]
    assert "--getsavefilename" in argv
    assert "/out/logs.csv" in argv
    assert argv[-1] == "*.log|Log files\n*.csv|CSV"


def test_zenity_save_uses_save_mode_and_file_filters():
    runner = FakeRunner(stdout="/out/logs.csv\n")
    provider = linux_provider(
        KDE_AND_GNOME, env={"XDG_CURRENT_DESKTOP": "GNOME"}, runner=runner
    )

    result = provider.pick_save_path(
        initial_dir="/out",
        default_name="logs.csv",
        filetypes=[("CSV", "*.csv")],
    )

    assert result.ok
    argv = runner.calls[0]
    assert "--save" in argv
    assert "--confirm-overwrite" in argv
    assert "--filename=/out/logs.csv" in argv
    assert "--file-filter=CSV | *.csv" in argv


def test_output_keeps_special_characters_exactly():
    runner = FakeRunner(stdout="/logs/a|b;$(x) 'q'.log\n/logs/trailing space .log\n")
    provider = linux_provider(KDE_AND_GNOME, runner=runner)

    result = provider.pick_files()

    assert result.paths == (
        "/logs/a|b;$(x) 'q'.log",
        "/logs/trailing space .log",
    )


# ---- platform dispatch and the injection seam -----------------------------


def test_default_provider_picks_the_platform_adapter():
    assert isinstance(nd.default_provider("win32"), nd.WindowsProvider)
    assert isinstance(nd.default_provider("linux"), nd.LinuxProvider)
    assert isinstance(nd.default_provider("darwin"), nd.UnavailableProvider)
    assert isinstance(nd.default_provider("freebsd"), nd.UnavailableProvider)


class StubProvider:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def pick_files(self, initial_dir=None, title="Open Log Files"):
        self.calls.append((initial_dir, title))
        return self.result

    def pick_folder(self, initial_dir=None, title="Open Log Folder"):
        self.calls.append((initial_dir, title))
        return self.result

    def pick_save_path(
        self, initial_dir=None, default_name="", filetypes=None, title="Export Logs"
    ):
        self.calls.append((initial_dir, default_name, filetypes, title))
        return self.result


def test_module_functions_are_swappable_for_tests():
    stub = StubProvider(nd.DialogResult.picked(["/synthetic/a.log"]))
    nd.set_provider(stub)

    try:
        result = nd.pick_files(initial_dir="/synthetic")

        assert result.paths == ("/synthetic/a.log",)
        assert stub.calls == [("/synthetic", "Open Log Files")]
    finally:
        nd.reset_provider()

    assert nd._provider is None

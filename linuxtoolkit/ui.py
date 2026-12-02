"""A GTK3 control panel over the Linux kernel interfaces.

Pages are plain :class:`Gtk.Box` subclasses that implement ``refresh()``.
Every call into the kernel layer is wrapped so a permission error or a
missing tool shows up in the status bar instead of killing the window.
"""

from __future__ import annotations

import os
import signal
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import collectors as C  # noqa: E402
from . import sysapi as S  # noqa: E402

APP_ID = "org.linuxtoolkit.ControlPanel"
APP_NAME = "Linux Toolkit"

CSS = b"""
.card        { padding: 10px; }
.card-title  { font-weight: bold; font-size: 90%; opacity: 0.65; }
.metric      { font-size: 150%; font-weight: bold; }
.mono        { font-family: monospace; }
.page-title  { font-size: 130%; font-weight: bold; }
.ok          { color: #2ec27e; }
.warn        { color: #e5a50a; }
.bad         { color: #e01b24; }
"""


# --------------------------------------------------------------------------
# small widget helpers
# --------------------------------------------------------------------------


def label(text: str = "", css: str = "", wrap: bool = False, selectable: bool = False) -> Gtk.Label:
    lbl = Gtk.Label(label=text)
    lbl.set_xalign(0.0)
    if css:
        lbl.get_style_context().add_class(css)
    if wrap:
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if selectable:
        lbl.set_selectable(True)
    return lbl


def title(text: str) -> Gtk.Label:
    return label(text, "page-title")


def card(child: Gtk.Widget, heading: str = "") -> Gtk.Frame:
    frame = Gtk.Frame()
    frame.get_style_context().add_class("card")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.set_border_width(8)
    if heading:
        box.pack_start(label(heading.upper(), "card-title"), False, False, 0)
    box.pack_start(child, True, True, 0)
    frame.add(box)
    return frame


def scrolled(child: Gtk.Widget, vscroll: bool = True, hscroll: bool = False) -> Gtk.ScrolledWindow:
    win = Gtk.ScrolledWindow()
    win.set_policy(
        Gtk.PolicyType.AUTOMATIC if hscroll else Gtk.PolicyType.NEVER,
        Gtk.PolicyType.AUTOMATIC if vscroll else Gtk.PolicyType.NEVER,
    )
    win.add(child)
    return win


def text_view(height: int = 160, editable: bool = False) -> tuple[Gtk.ScrolledWindow, Gtk.TextBuffer]:
    view = Gtk.TextView()
    view.set_editable(editable)
    view.set_monospace(True)
    # Always wrap: without it a single long journal line makes the text view
    # request a window tens of thousands of pixels wide.
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.get_style_context().add_class("mono")
    buf = view.get_buffer()
    win = scrolled(view)
    win.set_size_request(-1, height)
    return win, buf


def set_text(buf: Gtk.TextBuffer, text: str) -> None:
    buf.set_text(text, -1)


def _format_float(column, cell, model, tree_iter, index):
    value = model.get_value(tree_iter, index)
    cell.set_property("text", "" if value is None else "%.1f" % value)


def make_table(spec: list[tuple[str, object]], sortable: bool = True,
               widths: list[int] | None = None, expand_last: bool = False):
    """Build a sortable TreeView. spec: [(column title, GObject type)].

    ``widths`` gives per-column minimum widths, ``expand_last`` lets the final
    column soak up the remaining space (typically a command or description).
    """
    store = Gtk.ListStore(*[gtype for _, gtype in spec])
    view = Gtk.TreeView(model=store)
    view.set_enable_search(False)
    view.set_headers_visible(True)
    last = len(spec) - 1
    for index, (heading, gtype) in enumerate(spec):
        renderer = Gtk.CellRendererText()
        renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
        if gtype is float:
            column = Gtk.TreeViewColumn(heading, renderer)
            column.set_cell_data_func(renderer, _format_float, index)
        else:
            column = Gtk.TreeViewColumn(heading, renderer, text=index)
        column.set_resizable(True)
        if sortable:
            column.set_sort_column_id(index)
        column.set_min_width(60)
        if widths and index < len(widths) and widths[index]:
            column.set_min_width(widths[index])
        if expand_last and index == last:
            column.set_expand(True)
        view.append_column(column)
    return view, store


def tree_in_frame(view: Gtk.Widget, height: int = -1) -> Gtk.ScrolledWindow:
    win = scrolled(view, hscroll=True)
    if height > 0:
        win.set_size_request(-1, height)
    return win


def button(text: str, on_click, css: str = "") -> Gtk.Button:
    btn = Gtk.Button(label=text)
    if css:
        btn.get_style_context().add_class(css)
    btn.connect("clicked", lambda *_: on_click())
    return btn


def entry(placeholder: str = "", width: int = 200) -> Gtk.Entry:
    ent = Gtk.Entry()
    ent.set_placeholder_text(placeholder)
    ent.set_width_chars(max(8, width // 9))
    return ent


def confirm(parent: Gtk.Window, text: str, secondary: str = "") -> bool:
    dialog = Gtk.MessageDialog(
        transient_for=parent,
        flags=Gtk.DialogFlags.MODAL,
        message_type=Gtk.MessageType.QUESTION,
        buttons=Gtk.ButtonsType.OK_CANCEL,
        text=text,
    )
    if secondary:
        dialog.format_secondary_text(secondary)
    response = dialog.run()
    dialog.destroy()
    return response == Gtk.ResponseType.OK


def info_dialog(parent: Gtk.Window, heading: str, body: str) -> None:
    dialog = Gtk.Dialog(title=heading, transient_for=parent, modal=True)
    dialog.set_default_size(760, 560)
    dialog.add_button("Close", Gtk.ResponseType.CLOSE)
    win, buf = text_view(400)
    set_text(buf, body)
    dialog.get_content_area().pack_start(win, True, True, 0)
    dialog.show_all()
    dialog.run()
    dialog.destroy()


def prompt_value(parent: Gtk.Window, heading: str, message: str, initial: str = "") -> str | None:
    dialog = Gtk.Dialog(title=heading, transient_for=parent, modal=True)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    dialog.add_button("Apply", Gtk.ResponseType.OK)
    box = dialog.get_content_area()
    box.set_border_width(10)
    box.pack_start(label(message, wrap=True), False, False, 6)
    ent = Gtk.Entry()
    ent.set_text(initial)
    ent.connect("activate", lambda *_: dialog.response(Gtk.ResponseType.OK))
    box.pack_start(ent, False, False, 6)
    dialog.show_all()
    response = dialog.run()
    value = ent.get_text()
    dialog.destroy()
    return value if response == Gtk.ResponseType.OK else None


class Page(Gtk.Box):
    """Common base: a header strip plus a status helper."""

    icon = ""
    heading = ""

    def __init__(self, app: "App"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.app = app
        self.set_border_width(10)
        self.auto_refresh = False
        self._timer = None
        self._build()

    # -- hooks ------------------------------------------------------------
    def _build(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def refresh(self) -> None:  # pragma: no cover - overridden
        pass

    # -- helpers ----------------------------------------------------------
    def status(self, message: str) -> None:
        self.app.set_status(message)

    def toolbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._toolbar = bar
        return bar

    def header(self, subtitle: str) -> Gtk.Box:
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        head.pack_start(title(self.heading), False, False, 0)
        self.subtitle_label = label(subtitle, "card-title")
        head.pack_end(self.subtitle_label, False, False, 0)
        return head

    def guarded(self, fn, *args) -> None:
        try:
            result = fn(*args)
            if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], bool):
                ok, message = result
                self.status(("✓ " if ok else "✕ ") + str(message))
        except Exception as exc:  # keep the GUI alive no matter what
            self.status("✕ %s: %s" % (type(exc).__name__, exc))


# --------------------------------------------------------------------------
# 1. Dashboard
# --------------------------------------------------------------------------


class DashboardPage(Page):
    heading = "System overview"

    def _build(self) -> None:
        self.pack_start(self.header("live host metrics"), False, False, 0)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_column_homogeneous(True)
        self.fields: dict[str, Gtk.Label] = {}
        specs = [("HOST", "hostname"), ("KERNEL", "kernel"), ("DISTRIBUTION", "distro"),
                 ("ARCHITECTURE", "arch"), ("UPTIME", "uptime"), ("LOAD (1/5/15)", "load")]
        for index, (heading, key) in enumerate(specs):
            holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            holder.pack_start(label(heading, "card-title"), False, False, 0)
            value = label("-", "metric", wrap=True)
            holder.pack_start(value, False, False, 0)
            self.fields[key] = value
            grid.attach(holder, index % 3, index // 3, 1, 1)

        bars = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.bar_cpu = Gtk.ProgressBar()
        self.bar_mem = Gtk.ProgressBar()
        self.bar_swap = Gtk.ProgressBar()
        for bar, name in ((self.bar_cpu, "CPU"), (self.bar_mem, "Memory"),
                          (self.bar_swap, "Swap")):
            bar.set_show_text(True)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            caption = label(name, "card-title")
            caption.set_width_chars(7)
            row.pack_start(caption, False, False, 0)
            row.pack_start(bar, True, True, 0)
            bars.pack_start(row, False, False, 0)

        self.cpu_grid = Gtk.Grid(column_spacing=4, row_spacing=2)
        self.cpu_bars: list[Gtk.ProgressBar] = []
        for i in range(min(32, S.cpu_count()[0] or 1)):
            bar = Gtk.ProgressBar()
            bar.set_show_text(True)
            self.cpu_bars.append(bar)
            self.cpu_grid.attach(bar, i % 8, i // 8, 1, 1)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left.pack_start(card(grid, "identity"), False, False, 0)
        left.pack_start(card(bars, "utilisation"), False, False, 0)
        left.pack_start(card(self.cpu_grid, "per-cpu load"), False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.proc_view, self.proc_store = make_table([
            ("PID", int), ("PROCESS", str), ("USER", str),
            ("CPU%", float), ("MEM MB", float),
        ], widths=[70, 150, 90, 70, 80], expand_last=True)
        right.pack_start(card(tree_in_frame(self.proc_view, 190), "busiest processes"), False, False, 0)

        self.sensor_label = label("no sensors exposed", "mono", selectable=True)
        self.sensor_label.set_ellipsize(Pango.EllipsizeMode.END)
        right.pack_start(card(self.sensor_label, "sensors / battery"), False, False, 0)

        self.alert_label = label("no failed units", "mono", wrap=True, selectable=True)
        right.pack_start(card(self.alert_label, "attention"), False, False, 0)

        self.session_label = label("-", "mono", wrap=True, selectable=True)
        right.pack_start(card(self.session_label, "session"), False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        columns.pack_start(left, True, True, 0)
        columns.pack_start(right, True, True, 0)
        self.pack_start(scrolled(columns), True, True, 0)

        bar = self.toolbar()
        bar.pack_start(button("Refresh now", self.refresh), False, False, 0)
        self.pack_start(bar, False, False, 0)

        self._sampler = S.CpuSampler()
        self.auto_refresh = True
        self._timer = GLib.timeout_add(1500, self._tick)
        self.refresh()

    def _tick(self) -> bool:
        self._update_rates()
        return True

    def _update_rates(self) -> None:
        snapshot = C.cpu_snapshot(self._sampler)
        percent = snapshot["total"]
        self.bar_cpu.set_fraction(percent / 100.0)
        self.bar_cpu.set_text("%.1f %%" % percent)
        loads = snapshot["loads"]
        self.fields["load"].set_text("%.2f  %.2f  %.2f" % loads)
        for index, bar in enumerate(self.cpu_bars):
            value = snapshot["per_cpu"][index + 1] if index + 1 < len(snapshot["per_cpu"]) else 0.0
            bar.set_fraction(value / 100.0)
            bar.set_text("%.0f" % value)

    def refresh(self) -> None:
        data = C.overview()
        self.fields["hostname"].set_text(data["hostname"])
        self.fields["kernel"].set_text(data["kernel"])
        self.fields["distro"].set_text(data["distro"])
        self.fields["arch"].set_text(data["arch"])
        self.fields["uptime"].set_text(S.human_duration(data["uptime"]))
        self.fields["load"].set_text("%.2f / %.2f / %.2f" % data["loads"])

        total = data["mem_total"] or 1
        used = data["mem_used"]
        self.bar_mem.set_fraction(used / total)
        self.bar_mem.set_text("%s of %s (%s cached)" % (
            S.human_bytes(used), S.human_bytes(total), S.human_bytes(data["mem_cached"])))
        if data["swap_total"]:
            self.bar_swap.set_fraction(data["swap_used"] / data["swap_total"])
            self.bar_swap.set_text("%s of %s" % (
                S.human_bytes(data["swap_used"]), S.human_bytes(data["swap_total"])))
        else:
            self.bar_swap.set_fraction(0)
            self.bar_swap.set_text("no swap configured")

        self.proc_store.clear()
        for proc in data["top_procs"]:
            self.proc_store.append([proc["pid"], proc["name"], proc["user"],
                                    round(proc["cpu"], 1), round(proc["mem"], 1)])

        if data["temps"]:
            self.sensor_label.set_text("\n".join(
                "%-24s %5.1f C" % ((t["chip"] + "/" + t["label"])[:24], t["celsius"])
                for t in data["temps"]))
        else:
            self.sensor_label.set_text("no thermal sensors exposed by this machine")
        if data["battery"]:
            self.sensor_label.set_text(self.sensor_label.get_text() + "\n" + "\n".join(
                "%s: %s %d%%" % (b["name"], b["status"], b["capacity"])
                for b in data["battery"]))

        alerts = data["failed_units"]
        ctx = self.alert_label.get_style_context()
        if alerts:
            self.alert_label.set_text("failed systemd units:\n" + "\n".join(alerts[:8]))
            ctx.add_class("bad")
        else:
            self.alert_label.set_text("no failed systemd units")
            ctx.remove_class("bad")

        session = data["session"]
        self.session_label.set_text(
            "user      %s\nsession   %s\n desktop  %s\ndisplay   %s\n"
            "processes %d (kernel reports %d)" % (
                session["user"], session["type"], session["desktop"],
                session["display"], data["proc_total"], data["sysinfo_procs"]))

        freqs = data["cpu_freqs"]
        governor = next(iter(data["governors"].values()), "-")
        self.subtitle_label.set_text(
            "%s · %d threads · %d cores · %s · gov %s" % (
                data["cpu_model"][:60], data["cpu_online"], data["cpu_cores"],
                ("%.0f MHz" % (sum(freqs) / len(freqs) / 1000)) if freqs else "freq n/a",
                governor))
        self.status("refreshed at %s" % time.strftime("%H:%M:%S"))


# --------------------------------------------------------------------------
# 2. Processes
# --------------------------------------------------------------------------


class ProcessesPage(Page):
    heading = "Processes"

    def _build(self) -> None:
        self.pack_start(self.header("every task in /proc"), False, False, 0)
        bar = self.toolbar()
        self.filter = entry("filter by name, user or command line", 260)
        self.filter.connect("changed", lambda *_: self.refresh())
        bar.pack_start(self.filter, False, False, 0)
        for text, handler in (("End (TERM)", lambda: self._signal(signal.SIGTERM, "SIGTERM")),
                              ("Kill (KILL)", lambda: self._signal(signal.SIGKILL, "SIGKILL")),
                              ("Suspend", lambda: self._signal(signal.SIGSTOP, "SIGSTOP")),
                              ("Resume", lambda: self._signal(signal.SIGCONT, "SIGCONT"))):
            bar.pack_start(button(text, handler), False, False, 0)
        bar.pack_start(button("Nice…", self._set_nice), False, False, 0)
        bar.pack_start(button("Affinity…", self._set_affinity), False, False, 0)
        bar.pack_start(button("Details", self._details), False, False, 0)
        bar.pack_end(button("Refresh", self.refresh), False, False, 0)
        self.interval = Gtk.ComboBoxText()
        for text in ("off", "1 s", "2 s", "5 s"):
            self.interval.append_text(text)
        self.interval.set_active(1)
        self.interval.connect("changed", self._change_interval)
        bar.pack_end(self.interval, False, False, 0)
        self.pack_start(bar, False, False, 0)

        self.view, self.store = make_table([
            ("PID", int), ("USER", str), ("NAME", str), ("STATE", str), ("NICE", int),
            ("THREADS", int), ("CPU%", float), ("MEM MB", float), ("COMMAND", str),
        ], widths=[70, 110, 170, 70, 60, 80, 70, 80, 240], expand_last=True)
        self.view.connect("row-activated", lambda *_: self._details())
        self.pack_start(tree_in_frame(self.view, 500), True, True, 0)
        self.count_label = label("", "card-title")
        self.pack_start(self.count_label, False, False, 0)

        self._interval_ms = 2000
        self._timer = GLib.timeout_add(2000, self._tick)
        self.refresh()

    def _change_interval(self, combo) -> None:
        mapping = {"off": 0, "1 s": 1000, "2 s": 2000, "5 s": 5000}
        self._interval_ms = mapping.get(combo.get_active_text() or "off", 0)

    def _tick(self) -> bool:
        if self._interval_ms and self.get_mapped():
            self.refresh()
        return True

    def selected_pid(self) -> int | None:
        model, iteration = self.view.get_selection().get_selected()
        if iteration is None:
            return None
        return model.get_value(iteration, 0)

    def refresh(self) -> None:
        needle = self.filter.get_text().strip().lower()
        chosen = self.selected_pid()
        rows = S.processes()
        self.store.clear()
        shown = 0
        for proc in rows:
            if needle and needle not in proc["name"].lower() \
                    and needle not in proc["user"].lower() \
                    and needle not in proc["cmdline"].lower() \
                    and needle != str(proc["pid"]):
                continue
            self.store.append([
                proc["pid"], proc["user"], proc["name"], proc["state"], proc["nice"],
                proc["threads"], round(proc["cpu"], 1), round(proc["mem"], 1),
                proc["cmdline"][:300],
            ])
            shown += 1
            if shown > 4000:
                break
        if chosen is not None:
            for row in self.store:
                if row[0] == chosen:
                    self.view.get_selection().select_iter(row.iter)
                    break
        self.count_label.set_text("%d processes listed · %d total · refresh %s" % (
            shown, len(rows), "off" if not self._interval_ms else "%dms" % self._interval_ms))

    def _signal(self, sig: int, name: str) -> None:
        pid = self.selected_pid()
        if pid is None:
            self.status("select a process first")
            return
        if sig in (signal.SIGKILL, signal.SIGTERM) and not confirm(
                self.app, "Send %s to PID %d?" % (name, pid),
                "The kernel delivers the signal immediately."):
            return
        self.guarded(S.signal_process, pid, sig)
        self.refresh()

    def _set_nice(self) -> None:
        pid = self.selected_pid()
        if pid is None:
            self.status("select a process first")
            return
        try:
            current = str(os.getpriority(os.PRIO_PROCESS, pid))
        except OSError:
            current = "0"
        value = prompt_value(self.app, "Set nice value", "nice for PID %d (-20 high priority … 19 low):" % pid, current)
        if value is None:
            return
        try:
            self.guarded(S.set_priority, pid, int(value))
        except ValueError:
            self.status("✕ nice must be an integer")
        self.refresh()

    def _set_affinity(self) -> None:
        pid = self.selected_pid()
        if pid is None:
            self.status("select a process first")
            return
        current = S.cpu_affinity(pid) or []
        text = prompt_value(
            self.app, "CPU affinity",
            "Comma separated CPU indexes for PID %d (0-%d):" % (pid, max(0, S.cpu_count()[0] - 1)),
            ",".join(str(c) for c in current),
        )
        if text is None:
            return
        try:
            cpus = [int(part) for part in text.replace(" ", "").split(",") if part != ""]
        except ValueError:
            self.status("✕ expected a list like 0,1,2")
            return
        if not cpus:
            self.status("✕ no CPUs given")
            return
        self.guarded(S.set_affinity, pid, cpus)

    def _details(self) -> None:
        pid = self.selected_pid()
        if pid is None:
            self.status("select a process first")
            return
        try:
            detail = S.process_detail(pid)
        except Exception as exc:
            self.status("✕ %s" % exc)
            return
        lines = [
            "PID %s   exe: %s" % (pid, detail["exe"]),
            "cwd: %s" % detail["cwd"],
            "cmdline: %s" % detail["cmdline"],
            "open file descriptors: %d" % detail["fds"],
            "environment variables: %d" % detail["environ_count"],
            "nice: %s" % detail["nice"],
            "CPU affinity: %s" % (detail["affinity"] or "?"),
            "cgroup: %s" % detail["root"],
            "",
            "-- /proc/%d/status --" % pid,
        ]
        lines += ["%-24s %s" % (k, v) for k, v in detail["status"].items()]
        info_dialog(self.app, "Process %d" % pid, "\n".join(lines))


# --------------------------------------------------------------------------
# 3. Services
# --------------------------------------------------------------------------


class ServicesPage(Page):
    heading = "systemd services"

    def _build(self) -> None:
        self.pack_start(self.header("units known to PID 1"), False, False, 0)
        bar = self.toolbar()
        self.filter = entry("filter units", 220)
        self.filter.connect("changed", lambda *_: self._apply_filter())
        bar.pack_start(self.filter, False, False, 0)
        for text, action in (("Start", "start"), ("Stop", "stop"), ("Restart", "restart"),
                             ("Reload", "reload"), ("Enable", "enable"), ("Disable", "disable")):
            bar.pack_start(button(text, lambda a=action: self._action(a)), False, False, 0)
        bar.pack_start(button("Status", self._status), False, False, 0)
        bar.pack_end(button("Refresh", self.refresh), False, False, 0)
        self.pack_start(bar, False, False, 0)

        self.view, self.store = make_table([
            ("UNIT", str), ("LOAD", str), ("ACTIVE", str), ("SUB", str),
            ("BOOT", str), ("DESCRIPTION", str),
        ], widths=[280, 60, 80, 110, 90, 260], expand_last=True)
        self.pack_start(tree_in_frame(self.view, 400), True, True, 0)

        self.count_label = label("", "card-title")
        self.pack_start(self.count_label, False, False, 0)
        self.output, self.output_buf = text_view(150)
        self.pack_start(card(self.output, "last command output"), False, False, 0)
        self._rows: list[dict] = []
        self.refresh()

    def refresh(self) -> None:
        self._rows = S.services()
        self._apply_filter()
        self.status("%d service units" % len(self._rows))

    def _apply_filter(self) -> None:
        needle = self.filter.get_text().strip().lower()
        selected = self.selected_unit()
        self.store.clear()
        shown = 0
        for row in self._rows:
            if needle and needle not in row["unit"].lower() \
                    and needle not in row["description"].lower():
                continue
            self.store.append([row["unit"], row["load"], row["active"], row["sub"],
                               row["enabled"], row["description"]])
            shown += 1
        for model_row in self.store:
            if model_row[0] == selected:
                self.view.get_selection().select_iter(model_row.iter)
                break
        self.count_label.set_text("%d shown of %d units" % (shown, len(self._rows)))

    def selected_unit(self) -> str | None:
        model, iteration = self.view.get_selection().get_selected()
        if iteration is None:
            return None
        return model.get_value(iteration, 0)

    def _action(self, action: str) -> None:
        unit = self.selected_unit()
        if not unit:
            self.status("select a service first")
            return
        if action in ("stop", "disable") and not confirm(
                self.app, "%s %s?" % (action.capitalize(), unit),
                "This changes the running system."):
            return
        ok, output = S.service_action(unit, action)
        set_text(self.output_buf, "$ systemctl %s %s\n%s" % (action, unit, output))
        self.status(("✓ " if ok else "✕ ") + "systemctl %s %s" % (action, unit))
        self.refresh()

    def _status(self) -> None:
        unit = self.selected_unit()
        if not unit:
            self.status("select a service first")
            return
        set_text(self.output_buf, S.unit_status(unit))


# --------------------------------------------------------------------------
# 4. Storage
# --------------------------------------------------------------------------


class StoragePage(Page):
    heading = "Storage"

    def _build(self) -> None:
        self.pack_start(self.header("mounts, block devices, swap"), False, False, 0)
        bar = self.toolbar()
        bar.pack_start(button("Refresh", self.refresh), False, False, 0)
        bar.pack_start(button("Unmount…", self._unmount), False, False, 0)
        bar.pack_start(button("Mount…", self._mount), False, False, 0)
        bar.pack_start(button("Sync (flush)", self._sync), False, False, 0)
        self.pack_start(bar, False, False, 0)

        self.view, self.store = make_table([
            ("DEVICE", str), ("MOUNTPOINT", str), ("FS", str), ("SIZE", str),
            ("USED", str), ("FREE", str), ("USE%", str), ("OPTIONS", str),
        ], widths=[170, 200, 90, 90, 90, 90, 70, 200], expand_last=True)
        self.view.get_selection().connect("changed", lambda *_: self._show_detail())
        self.pack_start(tree_in_frame(self.view, 260), True, True, 0)

        lower = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.dev_view, self.dev_store = make_table([
            ("DEVICE", str), ("SIZE", str), ("MODEL", str), ("TYPE", str),
        ])
        lower.pack_start(card(tree_in_frame(self.dev_view, 200), "block devices"), True, True, 0)
        self.detail, self.detail_buf = text_view(200)
        lower.pack_start(card(self.detail, "selected mount / /proc/self/mounts"), True, True, 0)
        self.pack_start(lower, False, False, 0)
        self.refresh()

    def refresh(self) -> None:
        data = C.storage()
        self.store.clear()
        for mount in data["mounts"]:
            self.store.append([
                mount["device"], mount["mountpoint"], mount["fstype"],
                S.human_bytes(mount["size"]), S.human_bytes(mount["used"]),
                S.human_bytes(mount["free"]), "%.0f%%" % mount["percent"],
                mount["options"][:60],
            ])
        self.dev_store.clear()
        for dev in data["devices"]:
            self.dev_store.append([
                dev["name"], S.human_bytes(dev["size"]),
                (dev["vendor"] + " " + dev["model"]).strip() or "-",
                ("removable " if dev["removable"] else "") +
                ("ssd" if not dev["rotational"] else "hdd"),
            ])
        swap = data["swaps"]
        self.status("%d filesystems · %d devices · swap %s of %s in %d area(s)" % (
            len(data["mounts"]), len(data["devices"]),
            S.human_bytes(swap["used"]), S.human_bytes(swap["total"]), swap["devices"]))

    def _show_detail(self) -> None:
        model, iteration = self.view.get_selection().get_selected()
        if iteration is None:
            return
        mount = model.get_value(iteration, 1)
        lines = ["mountpoint: %s" % mount]
        try:
            st = os.statvfs(mount)
            lines += [
                "block size: %d bytes" % st.f_frsize,
                "blocks: %d total, %d free, %d available" % (st.f_blocks, st.f_bfree, st.f_bavail),
                "inodes: %d total, %d free" % (st.f_files, st.f_ffree),
                "filesystem id: %d" % st.f_fsid,
                "max name length: %d" % st.f_namemax,
            ]
        except OSError as exc:
            lines.append("statvfs failed: %s" % exc)
        try:
            lines.append("entries: %d" % len(os.listdir(mount)))
        except OSError:
            lines.append("entries: permission denied")
        set_text(self.detail_buf, "\n".join(lines))

    def _unmount(self) -> None:
        model, iteration = self.view.get_selection().get_selected()
        if iteration is None:
            self.status("select a mount first")
            return
        mount = model.get_value(iteration, 1)
        if not confirm(self.app, "Unmount %s?" % mount, "Anything using it will see I/O errors."):
            return
        rc, out = S.run(["umount", mount])
        self.status(("✓ " if rc == 0 else "✕ ") + (out.strip() or "umount %s: exit %d" % (mount, rc)))
        self.refresh()

    def _mount(self) -> None:
        device = prompt_value(self.app, "Mount", "Device to mount (e.g. /dev/sdb1):")
        if not device:
            return
        mountpoint = prompt_value(self.app, "Mount", "Mount point (e.g. /mnt/data):")
        if not mountpoint:
            return
        if not os.path.isdir(mountpoint):
            self.status("✕ %s does not exist" % mountpoint)
            return
        rc, out = S.run(["mount", device, mountpoint])
        self.status(("✓ " if rc == 0 else "✕ ") + (out.strip() or "mount %s %s: exit %d" % (device, mountpoint, rc)))
        self.refresh()

    def _sync(self) -> None:
        try:
            os.sync()
            self.status("✓ sync(2) completed — dirty pages written back")
        except OSError as exc:
            self.status("✕ %s" % exc)


# --------------------------------------------------------------------------
# 5. Network
# --------------------------------------------------------------------------


class NetworkPage(Page):
    heading = "Networking"

    def _build(self) -> None:
        self.pack_start(self.header("/proc/net, ip(8), sockets"), False, False, 0)
        bar = self.toolbar()
        bar.pack_start(button("Refresh", self.refresh), False, False, 0)
        bar.pack_start(button("Interface up", lambda: self._link("up")), False, False, 0)
        bar.pack_start(button("Interface down", lambda: self._link("down")), False, False, 0)
        bar.pack_start(button("Ping…", self._ping), False, False, 0)
        bar.pack_start(button("Resolve DNS…", self._resolve), False, False, 0)
        self.pack_start(bar, False, False, 0)

        self.nic_view, self.nic_store = make_table([
            ("IFACE", str), ("STATE", str), ("MAC", str), ("ADDRESSES", str),
            ("MTU", int), ("RX", str), ("TX", str), ("RX ERR", int), ("TX ERR", int),
        ])
        self.pack_start(card(tree_in_frame(self.nic_view, 150), "interfaces (/sys/class/net)"),
                        False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.sock_view, self.sock_store = make_table([
            ("PROTO", str), ("LOCAL", str), ("REMOTE", str), ("STATE", str), ("USER", str),
        ], widths=[70, 190, 190, 130, 90], expand_last=True)
        columns.pack_start(card(tree_in_frame(self.sock_view, 260), "sockets (/proc/net/tcp,udp)"),
                           True, True, 0)
        self.route_view, self.route_store = make_table([
            ("IFACE", str), ("DEST", str), ("GATEWAY", str), ("MASK", str),
        ])
        columns.pack_start(card(tree_in_frame(self.route_view, 200), "routes / arp"), True, True, 0)
        self.pack_start(columns, True, True, 0)

        self.output, self.output_buf = text_view(120)
        self.pack_start(card(self.output, "output"), False, False, 0)
        self.refresh()

    def refresh(self) -> None:
        data = C.network()
        self.nic_store.clear()
        for nic in data["interfaces"]:
            self.nic_store.append([
                nic["name"], nic["state"], nic["mac"], " ".join(nic["addresses"]) or "-",
                nic["mtu"] or 0, S.human_bytes(nic.get("rx_bytes", 0)),
                S.human_bytes(nic.get("tx_bytes", 0)),
                nic.get("rx_errs", 0), nic.get("tx_errs", 0),
            ])
        self.sock_store.clear()
        for sock in data["sockets"][:500]:
            self.sock_store.append([sock["proto"], sock["local"], sock["remote"],
                                    sock["state"], sock["user"]])
        self.route_store.clear()
        for route in data["routes"]:
            self.route_store.append([route["iface"], route["destination"],
                                     route["gateway"], route["mask"]])
        for arp in data["arp"]:
            self.route_store.append(["arp " + arp["device"], arp["ip"], arp["mac"], arp["flags"]])
        lines = ["-- /etc/resolv.conf --"] + data["resolv"] + ["", "-- /etc/hosts --"] + data["hosts"]
        set_text(self.output_buf, "\n".join(lines))
        self.status("%d interfaces · %d sockets · %d routes" % (
            len(data["interfaces"]), len(data["sockets"]), len(data["routes"])))

    def selected_nic(self) -> str | None:
        model, iteration = self.nic_view.get_selection().get_selected()
        return model.get_value(iteration, 0) if iteration else None

    def _link(self, state: str) -> None:
        nic = self.selected_nic()
        if not nic:
            self.status("select an interface first")
            return
        rc, out = S.run(["ip", "link", "set", nic, state])
        self.status(("✓ " if rc == 0 else "✕ ") + (out.strip() or "ip link set %s %s" % (nic, state)))
        self.refresh()

    def _ping(self) -> None:
        host = prompt_value(self.app, "Ping", "Host to ping:", "1.1.1.1")
        if not host:
            return
        self.status("pinging %s…" % host)
        rc, out = S.run(["ping", "-c", "4", "-W", "2", host], timeout=20)
        set_text(self.output_buf, out)
        self.status(("✓ " if rc == 0 else "✕ ") + "ping %s exit %d" % (host, rc))

    def _resolve(self) -> None:
        host = prompt_value(self.app, "DNS lookup", "Name to resolve:", "example.com")
        if not host:
            return
        import socket
        try:
            addresses = sorted({info[4][0] for info in socket.getaddrinfo(host, None)})
            set_text(self.output_buf, "%s ->\n%s" % (host, "\n".join(addresses)))
            self.status("✓ %s resolved to %d address(es)" % (host, len(addresses)))
        except OSError as exc:
            set_text(self.output_buf, "%s: %s" % (host, exc))
            self.status("✕ %s" % exc)


# --------------------------------------------------------------------------
# 6. Users and groups
# --------------------------------------------------------------------------


class UsersPage(Page):
    heading = "Users & groups"

    def _build(self) -> None:
        self.pack_start(self.header("/etc/passwd, /etc/group, utmp"), False, False, 0)
        bar = self.toolbar()
        bar.pack_start(button("Refresh", self.refresh), False, False, 0)
        bar.pack_start(button("Who is logged in", self._who), False, False, 0)
        bar.pack_start(button("Last logins", self._last), False, False, 0)
        self.pack_start(bar, False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.user_view, self.user_store = make_table([
            ("USER", str), ("UID", int), ("GID", int), ("PRIMARY GROUP", str),
            ("HOME", str), ("SHELL", str), ("NAME", str),
        ], widths=[120, 60, 60, 120, 180, 200, 140], expand_last=True)
        columns.pack_start(card(tree_in_frame(self.user_view, 380), "accounts"), True, True, 0)
        self.group_view, self.group_store = make_table([
            ("GROUP", str), ("GID", int), ("MEMBERS", str),
        ])
        columns.pack_start(card(tree_in_frame(self.group_view, 380), "groups"), True, True, 0)
        self.pack_start(columns, True, True, 0)

        self.output, self.output_buf = text_view(140)
        self.pack_start(card(self.output, "sessions"), False, False, 0)
        self.refresh()

    def refresh(self) -> None:
        data = C.users_view()
        self.user_store.clear()
        for user in data["users"]:
            self.user_store.append([user["name"], user["uid"], user["gid"], user["group"],
                                    user["home"], user["shell"], user["gecos"]])
        self.group_store.clear()
        for group in data["groups"]:
            self.group_store.append([group["name"], group["gid"], group["members"]])
        self.status("%d accounts · %d groups" % (len(data["users"]), len(data["groups"])))

    def _who(self) -> None:
        rc, out = S.run(["who", "-a"])
        if rc == 127:
            out = "who(1) not installed"
        set_text(self.output_buf, out or "no active sessions")

    def _last(self) -> None:
        rc, out = S.run(["last", "-n", "20", "-w"])
        set_text(self.output_buf, out or "no login history available")


# --------------------------------------------------------------------------
# 7. Kernel and sysctl
# --------------------------------------------------------------------------


class KernelPage(Page):
    heading = "Kernel"

    def _build(self) -> None:
        self.pack_start(self.header("/proc/sys, /proc/modules, getrlimit"), False, False, 0)
        bar = self.toolbar()
        bar.pack_start(button("Reload", self.refresh), False, False, 0)
        bar.pack_start(button("Apply value", self._apply), False, False, 0)
        bar.pack_start(button("Unload module", self._modprobe_remove), False, False, 0)
        self.pack_start(bar, False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.tree_combo = Gtk.ComboBoxText()
        self.tree_combo.connect("changed", lambda *_: self._load_namespace())
        left.pack_start(self.tree_combo, False, False, 0)
        self.filter = entry("filter keys", 240)
        self.filter.connect("changed", lambda *_: self._fill_sysctls())
        left.pack_start(self.filter, False, False, 0)
        self.sysctl_view, self.sysctl_store = make_table([
            ("KEY", str), ("VALUE", str),
        ], widths=[320, 120], expand_last=True)
        self.sysctl_view.get_selection().connect("changed", lambda *_: self._show_sysctl())
        left.pack_start(tree_in_frame(self.sysctl_view, 320), True, True, 0)
        columns.pack_start(card(left, "runtime tunables"), True, True, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.detail, self.detail_buf = text_view(180)
        right.pack_start(card(self.detail, "details"), False, False, 0)
        self.mod_view, self.mod_store = make_table([
            ("MODULE", str), ("SIZE", str), ("USED BY", str),
        ])
        right.pack_start(card(tree_in_frame(self.mod_view, 180), "loaded modules"), True, True, 0)
        columns.pack_start(right, True, True, 0)
        self.pack_start(columns, True, True, 0)

        self._rows: list[dict] = []
        self._namespaces: list[str] = []
        self.refresh()

    def refresh(self) -> None:
        view = C.kernel_view()
        namespaces = sorted(view["sysctl_tree"].keys())
        if namespaces != self._namespaces:
            self._namespaces = namespaces
            current = self.tree_combo.get_active_text()
            self.tree_combo.remove_all()
            for ns in namespaces:
                self.tree_combo.append_text(ns)
            match = namespaces.index(current) if current in namespaces else \
                (namespaces.index("net") if "net" in namespaces else 0)
            self.tree_combo.set_active(match)
        else:
            self._load_namespace()

        self.mod_store.clear()
        for module in sorted(view["modules"], key=lambda m: m["name"]):
            self.mod_store.append([module["name"], S.human_bytes(module["size"]),
                                   module["used_by"] or "-"])
        u = view["uname"]
        self.subtitle_label.set_text("%s %s %s" % (u["sysname"], u["release"], u["machine"]))
        self.status("%d modules · %d sysctl namespaces" % (
            len(view["modules"]), len(namespaces)))

    def _load_namespace(self) -> None:
        namespace = self.tree_combo.get_active_text()
        if not namespace:
            return
        self._rows = S.sysctl_list(namespace)
        self._fill_sysctls()

    def _fill_sysctls(self) -> None:
        needle = self.filter.get_text().strip().lower()
        selected = self.selected_key()
        self.sysctl_store.clear()
        for row in self._rows:
            if needle and needle not in row["key"].lower():
                continue
            self.sysctl_store.append([row["key"], row["value"][:120]])
        for model_row in self.sysctl_store:
            if model_row[0] == selected:
                self.sysctl_view.get_selection().select_iter(model_row.iter)
                break

    def selected_key(self) -> str | None:
        model, iteration = self.sysctl_view.get_selection().get_selected()
        return model.get_value(iteration, 0) if iteration else None

    def _show_sysctl(self) -> None:
        key = self.selected_key()
        if not key:
            return
        row = next((r for r in self._rows if r["key"] == key), None)
        if not row:
            return
        lines = [
            "key:   %s" % row["key"],
            "value: %s" % row["value"],
            "file:  %s" % row["path"],
            "",
            "Writable only by privileged users for most namespaces.",
            "Use 'Apply value' to write through /proc/sys.",
            self.documentation_hint(row["key"]),
        ]
        set_text(self.detail_buf, "\n".join(lines))

    @staticmethod
    def documentation_hint(key: str) -> str:
        doc = "/usr/share/doc/linux-doc/admin-guide/sysctl/" + key.split(".")[0] + ".rst"
        return "docs:  man 5 sysctl.conf" + ("" if not os.path.exists(doc) else " · " + doc)

    def _apply(self) -> None:
        key = self.selected_key()
        if not key:
            self.status("select a tunable first")
            return
        current = S.sysctl_get(key)
        value = prompt_value(self.app, "Write sysctl", "%s (current: %s)" % (key, current), current)
        if value is None:
            return
        self.guarded(S.sysctl_set, key, value.strip())
        self._load_namespace()

    def _modprobe_remove(self) -> None:
        model, iteration = self.mod_view.get_selection().get_selected()
        if iteration is None:
            self.status("select a module first")
            return
        name = model.get_value(iteration, 0)
        if not confirm(self.app, "Unload %s?" % name, "rmmod on a module in use will fail."):
            return
        rc, out = S.run(["modprobe", "-r", name])
        self.status(("✓ " if rc == 0 else "✕ ") + (out.strip() or "rmmod %s: exit %d" % (name, rc)))
        self.refresh()


# --------------------------------------------------------------------------
# 8. Hardware
# --------------------------------------------------------------------------


class HardwarePage(Page):
    heading = "Hardware"

    def _build(self) -> None:
        self.pack_start(self.header("sysfs, /proc, lspci, package database"), False, False, 0)
        bar = self.toolbar()
        bar.pack_start(button("Refresh", self.refresh), False, False, 0)
        bar.pack_start(button("Full report", self._report), False, False, 0)
        self.pack_start(bar, False, False, 0)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.cpu_view, self.cpu_store = make_table([
            ("CPU", str), ("ONLINE", str), ("FREQ MHz", int), ("GOVERNOR", str),
        ])
        columns.pack_start(card(tree_in_frame(self.cpu_view, 180), "processing units"), True, True, 0)
        self.usb_view, self.usb_store = make_table([
            ("DEVICE", str), ("ID", str), ("PRODUCT", str), ("SPEED", str),
        ], widths=[80, 100, 220, 90], expand_last=True)
        columns.pack_start(card(tree_in_frame(self.usb_view, 180), "usb devices"), True, True, 0)
        self.pack_start(columns, False, False, 0)

        self.report_view, self.report_buf = text_view(300)
        self.pack_start(card(self.report_view, "sensors · pci · battery · packages"), True, True, 0)
        self.refresh()

    def refresh(self) -> None:
        data = C.hardware()
        self.cpu_store.clear()
        for cpu in data["cpu"]["cpus"]:
            self.cpu_store.append([cpu["cpu"], "yes" if cpu["online"] else "no",
                                   cpu["freq_khz"] // 1000, cpu["governor"] or "-"])
        self.usb_store.clear()
        for dev in data["usb"]:
            self.usb_store.append([dev["id"], dev["vendor_id"] + ":" + dev["product_id"],
                                   (dev["manufacturer"] + " " + dev["product"]).strip(),
                                   dev["speed"] + " Mb/s" if dev["speed"] else "-"])
        set_text(self.report_buf, self._compose(data))
        packages = data["packages"]
        self.status("%s · %d packages · %d usb · %d pci" % (
            data["uname"]["machine"], packages["total"], len(data["usb"]), len(data["pci"])))

    @staticmethod
    def _compose(data: dict) -> str:
        lines = ["== CPU ==", data["cpu"]["model"],
                 "%d online threads" % data["cpu"]["online"], "", "== Temperature ==",
                 "\n".join("%-28s %6.1f °C" % (t["chip"] + "/" + t["label"], t["celsius"])
                           for t in data["temps"]) or "none exposed"]
        if data["fans"]:
            lines += ["", "== Fans =="] + ["%s %s: %d rpm" % (f["chip"], f["label"], f["rpm"])
                                          for f in data["fans"]]
        if data["battery"]:
            lines += ["", "== Power =="] + [
                "%s: %s %s%%  %s" % (b["name"], b["status"],
                                     b["capacity"] if b["capacity"] >= 0 else "?",
                                     S.human_bytes(b["voltage"] / 1e6) + " "
                                     if b["voltage"] else "")
                for b in data["battery"]]
        lines += ["", "== Block devices =="]
        lines += ["%-10s %-10s %s" % (d["name"], S.human_bytes(d["size"]),
                                      (d["vendor"] + " " + d["model"]).strip() or "-")
                  for d in data["disks"]]
        lines += ["", "== PCI =="] + (data["pci"] or ["lspci not available"])
        lines += ["", "== Software ==",
                  "%s %s" % (data["os"].get("NAME", "?"), data["os"].get("VERSION", "")),
                  "kernel %s %s" % (data["uname"]["release"], data["uname"]["machine"]),
                  "%d packages installed (%s)" % (data["packages"]["total"],
                                                  data["packages"]["manager"])]
        return "\n".join(lines)

    def _report(self) -> None:
        info_dialog(self.app, "Hardware report", self._compose(C.hardware()))


# --------------------------------------------------------------------------
# 9. Logs
# --------------------------------------------------------------------------


class LogsPage(Page):
    heading = "Logs"

    def _build(self) -> None:
        self.pack_start(self.header("journald and the kernel ring buffer"), False, False, 0)
        bar = self.toolbar()
        self.unit = entry("unit, e.g. NetworkManager.service", 240)
        bar.pack_start(self.unit, False, False, 0)
        self.lines = Gtk.SpinButton.new_with_range(50, 5000, 50)
        self.lines.set_value(300)
        bar.pack_start(label("lines", "card-title"), False, False, 0)
        bar.pack_start(self.lines, False, False, 0)
        bar.pack_start(button("Journal", self.refresh), False, False, 0)
        bar.pack_start(button("Kernel (dmesg)", self._dmesg), False, False, 0)
        bar.pack_start(button("Priorities: errors", self._errors), False, False, 0)
        self.pack_start(bar, False, False, 0)

        self.view, self.buf = text_view(560)
        self.pack_start(self.view, True, True, 0)
        self.refresh()

    def _show(self, lines: list[str]) -> None:
        set_text(self.buf, "\n".join(lines))
        # scroll to the bottom, where the newest entry is
        end = self.buf.get_end_iter()
        self.buf.place_cursor(end)

    def refresh(self) -> None:
        unit = self.unit.get_text().strip()
        lines = S.journal(int(self.lines.get_value()), unit)
        self._show(lines)
        self.status("%d journal lines%s" % (len(lines), " for " + unit if unit else ""))

    def _dmesg(self) -> None:
        lines = S.dmesg_tail(int(self.lines.get_value()))
        self._show(lines)
        self.status("%d kernel ring buffer lines" % len(lines))

    def _errors(self) -> None:
        rc, out = S.run(["journalctl", "-p", "3", "-n", str(int(self.lines.get_value())),
                         "--no-pager", "-o", "short-iso"], timeout=20)
        if rc == 127:
            self._show(["journalctl not installed"])
            return
        self._show(out.splitlines())
        self.status("priority <= err entries")


# --------------------------------------------------------------------------
# 10. System / power
# --------------------------------------------------------------------------


class SystemPage(Page):
    heading = "Session & power"

    def _build(self) -> None:
        self.pack_start(self.header("systemctl targets and power state"), False, False, 0)

        info = Gtk.Grid(column_spacing=12, row_spacing=6)
        self.info_labels = {}
        rows = ["hostname", "kernel", "distro", "uptime", "booted", "users",
                "session", "desktop", "display", "failed units"]
        for index, key in enumerate(rows):
            info.attach(label(key, "card-title"), 0, index, 1, 1)
            value = label("-", "mono", wrap=True, selectable=True)
            self.info_labels[key] = value
            info.attach(value, 1, index, 1, 1)
        self.pack_start(card(info, "this machine"), False, False, 0)

        actions = Gtk.Grid(column_spacing=8, row_spacing=8)
        specs = [
            ("Lock session", self._lock),
            ("Suspend", lambda: self._power("suspend")),
            ("Hibernate", lambda: self._power("hibernate")),
            ("Hybrid sleep", lambda: self._power("hybrid-sleep")),
            ("Soft reboot", lambda: self._power("soft-reboot")),
            ("Reboot", lambda: self._power("reboot")),
            ("Power off", lambda: self._power("poweroff")),
        ]
        for index, (text, handler) in enumerate(specs):
            actions.attach(button(text, handler), index % 3, index // 3, 1, 1)
        self.pack_start(card(actions, "power actions"), False, False, 0)

        self.output, self.output_buf = text_view(150)
        self.pack_start(card(self.output, "kernel cmdline / systemd state"), True, True, 0)
        self.refresh()

    def refresh(self) -> None:
        si = S.libc_sysinfo()
        data = C.overview()
        self.info_labels["hostname"].set_text(S.gethostname())
        self.info_labels["kernel"].set_text("%s %s" % (S.uname()["release"], S.uname()["machine"]))
        self.info_labels["distro"].set_text(S.distro_name())
        self.info_labels["uptime"].set_text(S.human_duration(S.uptime()))
        self.info_labels["booted"].set_text(time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(S.boot_time())))
        self.info_labels["users"].set_text("%d accounts" % len(S.users()))
        self.info_labels["session"].set_text(data["session"]["type"])
        self.info_labels["desktop"].set_text(data["session"]["desktop"])
        self.info_labels["display"].set_text(data["session"]["display"])
        self.info_labels["failed units"].set_text(
            ", ".join(data["failed_units"]) if data["failed_units"] else "none")

        rc, default = S.run(["systemctl", "get-default"], timeout=5)
        lines = [
            "-- /proc/cmdline --",
            " ".join(S.kernel_cmdline()),
            "",
            "-- systemd --",
            "default target: %s" % (default.strip() if rc == 0 else "unknown"),
            "processes: %d kernel / %d visible" % (si["procs"], data["proc_total"]),
            "load average: %.2f %.2f %.2f" % si["loads"],
            "memory: %s free of %s" % (S.human_bytes(si["freeram"]), S.human_bytes(si["totalram"])),
            "",
            "-- process limits (getrlimit) --",
        ] + ["%-10s soft=%-12s hard=%s" % (r["resource"], r["soft"], r["hard"])
             for r in S.limits()]
        set_text(self.output_buf, "\n".join(lines))
        self.status("session data refreshed")

    def _lock(self) -> None:
        rc, out = S.run(["loginctl", "lock-session"])
        self.status(("✓ " if rc == 0 else "✕ ") + (out.strip() or "session locked"))

    def _power(self, action: str) -> None:
        if not confirm(self.app, "%s this machine?" % action.capitalize(),
                       "This is a real system power transition."):
            return
        self.guarded(S.power_action, action)


# --------------------------------------------------------------------------
# 11. Command runner
# --------------------------------------------------------------------------


class ToolsPage(Page):
    heading = "Command runner"

    def _build(self) -> None:
        self.pack_start(self.header("raw shell access with captured output"), False, False, 0)
        bar = self.toolbar()
        self.command = entry("uname -a", 520)
        self.command.connect("activate", lambda *_: self._run())
        bar.pack_start(self.command, True, True, 0)
        bar.pack_start(button("Run", self._run), False, False, 0)
        bar.pack_start(button("Clear", lambda: set_text(self.buf, "")), False, False, 0)
        self.pack_start(bar, False, False, 0)

        quick = Gtk.FlowBox()
        quick.set_max_children_per_line(8)
        quick.set_selection_mode(Gtk.SelectionMode.NONE)
        for cmd in ("uname -a", "free -h", "df -h", "lsblk", "lsusb", "lspci -nn",
                    "ip addr", "ss -tulpn", "uptime", "nproc", "cat /proc/loadavg",
                    "sensors", "systemctl --failed", "vmstat 1 3", "dmesg | tail -20",
                    "lsmod", "mount | column -t", "env | sort"):
            quick.add(button(cmd, lambda c=cmd: self._run_command(c)))
        self.pack_start(quick, False, False, 0)

        self.output, self.buf = text_view(520)
        self.pack_start(self.output, True, True, 0)
        self.status("commands run as %s" % S.uid_name(os.getuid()))

    def _run(self) -> None:
        self._run_command(self.command.get_text())

    def _run_command(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        self.command.set_text(command)
        started = time.time()
        rc, out = S.run(command, timeout=60)
        elapsed = (time.time() - started) * 1000
        set_text(self.buf, "$ %s\n%s\n[exit %d · %.0f ms]" % (command, out.rstrip(), rc, elapsed))
        self.status("✓ %s (exit %d, %.0f ms)" % (command, rc, elapsed))


# --------------------------------------------------------------------------
# window
# --------------------------------------------------------------------------


class App(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title=APP_NAME)
        self.set_default_size(1240, 860)
        self.set_size_request(900, 600)
        self.set_icon_name("utilities-system-monitor")
        self.connect("destroy", Gtk.main_quit)
        self.connect("key-press-event", self._on_key)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = APP_NAME
        header.set_subtitle("%s · %s" % (S.gethostname(), S.distro_name()))
        refresh_all = Gtk.Button(label="Refresh page")
        refresh_all.connect("clicked", lambda *_: self.refresh_current())
        header.pack_end(refresh_all)
        self.set_titlebar(header)

        # The status bar must exist before the pages are built: every page
        # reports through it while it is being constructed.
        self.statusbar = Gtk.Statusbar()
        self._context = self.statusbar.get_context_id("main")
        self.statusbar.push(self._context, "ready")

        self.notebook = Gtk.Notebook()
        self.notebook.set_scrollable(True)
        self.pages: list[Page] = []
        for cls in (DashboardPage, ProcessesPage, ServicesPage, StoragePage, NetworkPage,
                    UsersPage, KernelPage, HardwarePage, LogsPage, SystemPage, ToolsPage):
            try:
                page = cls(self)
            except Exception as exc:  # a broken page must not hide the others
                page = self._error_page(cls, exc)
            self.pages.append(page)
            self.notebook.append_page(page, Gtk.Label(label=cls.heading))
        self.notebook.connect("switch-page", self._on_switch)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.pack_start(self.notebook, True, True, 0)
        outer.pack_start(self.statusbar, False, False, 0)
        self.add(outer)
        self.show_all()

    def _error_page(self, cls, exc: Exception) -> Page:
        page = Page.__new__(cls)
        Gtk.Box.__init__(page, orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.app = self
        page.auto_refresh = False
        page._timer = None
        page.set_border_width(20)
        page.pack_start(label("%s failed to initialise" % cls.heading, "page-title"), False, False, 0)
        page.pack_start(label("%s: %s" % (type(exc).__name__, exc), wrap=True, selectable=True),
                        False, False, 0)
        return page

    def set_status(self, message: str) -> None:
        self.statusbar.pop(self._context)
        self.statusbar.push(self._context, message)

    def refresh_current(self) -> None:
        index = self.notebook.get_current_page()
        if 0 <= index < len(self.pages):
            page = self.pages[index]
            try:
                page.refresh()
            except Exception as exc:
                self.set_status("✕ %s: %s" % (type(exc).__name__, exc))

    def _on_switch(self, notebook, page, index) -> None:
        # Refresh a page when the user opens it, at most once per second.
        now = time.time()
        last = getattr(page, "_last_visit", 0.0)
        page._last_visit = now
        if now - last >= 1.0:
            try:
                page.refresh()
            except Exception as exc:
                self.set_status("✕ %s: %s" % (type(exc).__name__, exc))

    def _on_key(self, _widget, event) -> bool:
        if event.keyval == Gdk.KEY_F5:
            self.refresh_current()
            return True
        if event.keyval == Gdk.KEY_q and event.state & Gdk.ModifierType.CONTROL_MASK:
            Gtk.main_quit()
            return True
        return False


def main(argv: list[str] | None = None) -> int:
    flags = set(argv or [])
    if "--selftest" in flags:
        import json

        print(json.dumps(C.self_test(), indent=2, default=str))
        return 0
    app = App()
    if "--smoke-test" in flags:
        GLib.timeout_add(1800, Gtk.main_quit)
    Gtk.main()
    return 0

#!/usr/bin/env python3
import json
import os
import shutil
import sys
import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gdk, Gio

from isoforge.workspace import SafeWorkspace, slugify_project, get_free_space_gb, inspect_iso_layout
from isoforge.nspawn_runner import NspawnRunner
from isoforge.preview_vm import QemuPreviewRunner

STEPS = [
    ("source",   "Step 1: Base System",         "Extract a base Linux ISO",              "folder-download-symbolic"),
    ("visual",   "Step 2: Visual DE Editor",    "Live Wayland GNOME Shell &amp; Tweaks",  "applications-graphics-symbolic"),
    ("themes",   "Step 3: DE Themes &amp; GDM", "Wallpapers, GTK/Icon packs &amp; login", "preferences-desktop-theme-symbolic"),
    ("packages", "Step 4: Apps and Tweaks",     "Debloat, install apps, and commands",    "package-x-generic-symbolic"),
    ("boot",     "Step 5: Boot, Splash &amp; GRUB", "OS name, Plymouth splash &amp; GRUB2", "preferences-system-symbolic"),
    ("build",    "Step 6: Test and Export",     "Build final ISO and test in QEMU",       "media-optical-symbolic"),
]


def _load_studio_theme():
    style_mgr = Adw.StyleManager.get_default()
    style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    css_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "theme.css")
    if os.path.exists(css_file):
        provider = Gtk.CssProvider()
        provider.load_from_path(css_file)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )



def resolve_bundled_icon() -> str:
    candidates = [
        os.path.expanduser("~/ScaraLinux-Branding-Assets/icons/scaralinux-logo-128x128.png"),
        "/usr/share/icons/hicolor/128x128/apps/isoforge-studio.png",
        "/opt/isoforge-studio/assets/isoforge-studio.png",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return ""


class IsoForgeWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="IsoForge Studio")
        _load_studio_theme()
        self.ws = SafeWorkspace()
        self.nspawn = NspawnRunner(self.ws)
        self.qemu = QemuPreviewRunner(self.ws)
        self.is_fullscreen = True
        self.current_project_file = None
        self.base_iso_path = ""
        self._allow_close = False
        self.fullscreen()
        self.connect("close-request", self._on_close_request)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.split = Adw.NavigationSplitView(vexpand=True, min_sidebar_width=290)

        # --- LEFT SIDEBAR: Sequential 6-Step Pipeline ---
        sb_view = Adw.ToolbarView()
        sb_header = Adw.HeaderBar()
        logo_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        logo_path = os.path.expanduser("~/ScaraLinux-Branding-Assets/icons/scaralinux-logo-48x48.png")
        if os.path.exists(logo_path):
            logo_img = Gtk.Image.new_from_file(logo_path)
            logo_img.set_pixel_size(28)
            logo_box.append(logo_img)
        logo_box.append(Adw.WindowTitle(title="IsoForge Studio", subtitle="ScaraLinux Build Engine"))
        sb_header.set_title_widget(logo_box)
        sb_view.add_top_bar(sb_header)

        sb_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sb_box.set_margin_top(12)
        sb_box.set_margin_bottom(12)
        sb_box.set_margin_start(10)
        sb_box.set_margin_end(10)

        self.ws_badge = Gtk.Label(xalign=0, wrap=True)
        self.ws_badge.set_margin_start(8)
        self.ws_badge.set_margin_end(8)
        self.ws_badge.set_margin_top(6)
        self.ws_badge.set_margin_bottom(6)
        ws_frame = Gtk.Frame(child=self.ws_badge)
        ws_frame.add_css_class("ws-badge-card")
        sb_box.append(ws_frame)

        self.nav_list = Gtk.ListBox()
        self.nav_list.add_css_class("navigation-sidebar")
        for idx, (pid, title, subtitle, icon) in enumerate(STEPS):
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.add_prefix(Gtk.Image.new_from_icon_name(icon))
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            row.page_id = pid
            row.step_idx = idx
            self.nav_list.append(row)

        sb_box.append(self.nav_list)
        sb_view.set_content(sb_box)
        self.split.set_sidebar(Adw.NavigationPage(title="Build Steps", child=sb_view))

        # --- RIGHT CONTENT AREA ---
        ct_view = Adw.ToolbarView()
        ct_header = Adw.HeaderBar()
        self.page_title_widget = Adw.WindowTitle(title="Step 1: Base System", subtitle="Choose the starting OS image")
        ct_header.set_title_widget(self.page_title_widget)
        self._setup_file_menu(ct_header)

        self.fs_btn = Gtk.Button(icon_name="view-restore-symbolic", tooltip_text="Toggle Full Screen")
        self.fs_btn.connect("clicked", self.toggle_fullscreen)
        ct_header.pack_end(self.fs_btn)
        ct_view.add_top_bar(ct_header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, vhomogeneous=False, vexpand=True)
        self.stack.add_named(self._page_source(), "source")
        self.stack.add_named(self._page_visual(), "visual")
        self.stack.add_named(self._page_themes(), "themes")
        self.stack.add_named(self._page_packages(), "packages")
        self.stack.add_named(self._page_boot(), "boot")
        self.stack.add_named(self._page_build(), "build")

        content_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True)
        content_wrap.set_margin_top(12)
        content_wrap.set_margin_start(16)
        content_wrap.set_margin_end(16)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hero.add_css_class("isoforge-hero")
        emblem_path = resolve_bundled_icon()
        if os.path.exists(emblem_path):
            emblem = Gtk.Image.new_from_file(emblem_path)
            emblem.set_pixel_size(52)
            hero.append(emblem)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        h_title = Gtk.Label(label="SCARALINUX ISOFORGE STUDIO", xalign=0)
        h_title.add_css_class("hero-title")
        h_sub = Gtk.Label(label="Build, theme, test in QEMU, and export bootable Ubuntu-based images", xalign=0, wrap=True)
        h_sub.add_css_class("hero-subtitle")
        hero_text.append(h_title)
        hero_text.append(h_sub)
        hero.append(hero_text)

        pill_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER)
        p1 = Gtk.Label(label="NOBLE 24.04 BASE")
        p1.add_css_class("step-badge")
        p2 = Gtk.Label(label="QEMU / KVM READY")
        p2.add_css_class("amber-badge")
        pill_box.append(p1)
        pill_box.append(p2)
        hero.append(pill_box)

        content_wrap.append(hero)
        content_wrap.append(self.stack)

        scroll = Gtk.ScrolledWindow(child=content_wrap, vexpand=True)
        ct_view.set_content(scroll)
        self.split.set_content(Adw.NavigationPage(title="Editor", child=ct_view))

        self.nav_list.connect("row-selected", self._on_step_selected)
        self.nav_list.select_row(self.nav_list.get_row_at_index(0))
        root_box.append(self.split)

        # --- DOCKED PROGRESS & HALT FOOTER ---
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        footer.set_margin_top(12)
        footer.set_margin_bottom(14)
        footer.set_margin_start(24)
        footer.set_margin_end(24)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.status_lbl = Gtk.Label(label="Ready — Start with Step 1 or continue if a workspace is already loaded.", xalign=0, hexpand=True)
        self.status_lbl.add_css_class("heading")
        status_row.append(self.status_lbl)

        self.halt_btn = Gtk.Button(label="Stop / Halt Process", sensitive=False)
        self.halt_btn.add_css_class("destructive-action")
        self.halt_btn.connect("clicked", self.on_halt)
        status_row.append(self.halt_btn)
        footer.append(status_row)

        self.pbar = Gtk.ProgressBar(show_text=True, text="0%")
        footer.append(self.pbar)

        exp = Gtk.Expander(label="Technical Output Details")
        log_scroll = Gtk.ScrolledWindow(min_content_height=130)
        self.log_view = Gtk.TextView(editable=False, monospace=True)
        self.log_view.add_css_class("build-console")
        self.log_buf = self.log_view.get_buffer()
        log_scroll.set_child(self.log_view)
        exp.set_child(log_scroll)
        footer.append(exp)

        root_box.append(Gtk.Separator())
        root_box.append(footer)
        self.set_content(root_box)
        self.refresh_workspace_status()

    def refresh_workspace_status(self):
        self._auto_scan_visual_assets(silent=True)
        ready = (self.ws.rootfs / "bin/bash").exists()
        if ready:
            self.ws_badge.set_markup("<b>Workspace: Ready</b>\n<small>Unpacked OS found in /var/tmp/isoforge-default</small>")
        else:
            self.ws_badge.set_markup("<b>Workspace: Empty</b>\n<small>Complete Step 1 to load an OS first</small>")

    def go_to_step(self, index: int):
        row = self.nav_list.get_row_at_index(index)
        if row:
            self.nav_list.select_row(row)

    def _on_step_selected(self, _listbox, row):
        if not row:
            return
        pid, title, subtitle, _ = STEPS[row.step_idx]
        self.stack.set_visible_child_name(pid)
        self.page_title_widget.set_title(title.replace("&amp;", "&"))
        self.page_title_widget.set_subtitle(subtitle.replace("&amp;", "&"))

    def _wrap_step(self, content_box, next_step_idx=None, next_label=None):
        if next_step_idx is not None and next_label:
            nav_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            nav_bar.set_margin_top(12)
            next_btn = Gtk.Button(label=next_label, halign=Gtk.Align.END, hexpand=True)
            next_btn.add_css_class("suggested-action")
            next_btn.add_css_class("pill")
            next_btn.connect("clicked", lambda _: self.go_to_step(next_step_idx))
            nav_bar.append(next_btn)
            content_box.append(nav_bar)

        clamp = Adw.Clamp(maximum_size=840, child=content_box, vexpand=True)
        clamp.set_margin_top(24)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(24)
        clamp.set_margin_end(24)
        return clamp

    def _pick_file_generic(self, title: str, mime_types: list[str], filter_label: str, target_attr: str, row_widget: Adw.ActionRow):
        dlg = Gtk.FileDialog(title=title)
        f_filter = Gtk.FileFilter()
        f_filter.set_name(filter_label)
        for m in mime_types:
            f_filter.add_mime_type(m)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f_filter)
        dlg.set_filters(filters)

        def on_done(dialog, res):
            try:
                gfile = dialog.open_finish(res)
                if gfile and gfile.get_path():
                    fpath = gfile.get_path()
                    setattr(self, target_attr, fpath)
                    row_widget.set_subtitle(fpath)
            except Exception:
                pass

        dlg.open(self, None, on_done)

    def _page_source(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        grp = Adw.PreferencesGroup(
            title="Start Your Custom OS Project",
            description="Every custom ISO begins by extracting a base Linux .iso into the isolated workspace."
        )
        r1 = Adw.ActionRow(
            title="Unpack a Base ISO File",
            subtitle="Extracts and merges SquashFS layers from a Zorin OS or Ubuntu .iso"
        )
        b1 = Gtk.Button(label="Browse ISO…", valign=Gtk.Align.CENTER)
        b1.add_css_class("suggested-action")
        b1.connect("clicked", self.on_pick_iso)
        r1.add_suffix(b1)
        grp.add(r1)


        box.append(grp)
        return self._wrap_step(box, next_step_idx=1, next_label="Next: Step 2 (Visual DE Editor) →")

    def _page_visual(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        grp = Adw.PreferencesGroup(
            title="Desktop Environment &amp; Appearance",
            description="Configure default themes, icons, cursors, and fonts directly inside the guest rootfs (works across GNOME, Cinnamon, XFCE, MATE, and KDE)."
        )

        scan_row = Adw.ActionRow(
            title="Scan Extracted Rootfs Assets",
            subtitle="Populate dropdowns from /usr/share/themes, /usr/share/icons, and /usr/share/backgrounds"
        )
        scan_btn = Gtk.Button(label="Scan Rootfs", valign=Gtk.Align.CENTER)
        scan_btn.connect("clicked", self._on_scan_visual_assets)
        scan_row.add_suffix(scan_btn)
        grp.add(scan_row)

        self.vis_scheme_combo = Adw.ComboRow(title="Color Scheme")
        self.vis_scheme_combo.set_model(Gtk.StringList.new(["prefer-dark", "default", "prefer-light"]))
        grp.add(self.vis_scheme_combo)

        self.vis_gtk_combo = Adw.ComboRow(title="GTK / Cinnamon Theme")
        self.vis_gtk_combo.set_model(Gtk.StringList.new(["(Keep Default)"]))
        grp.add(self.vis_gtk_combo)

        self.vis_icon_combo = Adw.ComboRow(title="Icon Theme")
        self.vis_icon_combo.set_model(Gtk.StringList.new(["(Keep Default)"]))
        grp.add(self.vis_icon_combo)

        self.vis_cursor_combo = Adw.ComboRow(title="Cursor Theme")
        self.vis_cursor_combo.set_model(Gtk.StringList.new(["(Keep Default)"]))
        grp.add(self.vis_cursor_combo)

        self.vis_wall_combo = Adw.ComboRow(title="Built-in Guest Wallpaper")
        self.vis_wall_combo.set_model(Gtk.StringList.new(["(Keep Default)"]))
        grp.add(self.vis_wall_combo)

        self.vis_font_entry = Adw.EntryRow(title="Default System Font (e.g. Ubuntu 11 or Noto Sans 10)")
        grp.add(self.vis_font_entry)

        apply_row = Adw.ActionRow(
            title="Write Desktop Defaults to Rootfs",
            subtitle="Compiles dconf system database and XFCE xsettings.xml for all new &amp; live users"
        )
        apply_btn = Gtk.Button(label="Apply Desktop Config", valign=Gtk.Align.CENTER)
        apply_btn.add_css_class("suggested-action")
        apply_btn.connect("clicked", self._on_apply_visual_config)
        apply_row.add_suffix(apply_btn)
        grp.add(apply_row)
        box.append(grp)

        adv_grp = Adw.PreferencesGroup(
            title="Advanced: Raw Container Settings (Experimental)",
            description="Launches the guest DE settings binary inside systemd-nspawn. May lack window borders on X11-only tools."
        )
        raw_row = Adw.ActionRow(title="Launch Container Settings Binary")
        raw_btn = Gtk.Button(label="Open Raw Editor", valign=Gtk.Align.CENTER)
        raw_btn.connect("clicked", self._on_launch_raw_editor)
        raw_row.add_suffix(raw_btn)
        adv_grp.add(raw_row)
        box.append(adv_grp)
        return box

    def _combo_get_value(self, combo, ignore_default=True) -> str:
        item = combo.get_selected_item()
        val = item.get_string() if item else ""
        if ignore_default and val == "(Keep Default)":
            return ""
        return val

    def _combo_set_value(self, combo, target: str):
        model = combo.get_model()
        if not model:
            return
        if not target:
            combo.set_selected(0)
            return
        for idx in range(model.get_n_items()):
            if model.get_string(idx) == target:
                combo.set_selected(idx)
                return
        # If saved item isn't in model yet, append it so the selection is preserved
        items = [model.get_string(i) for i in range(model.get_n_items())]
        items.append(target)
        combo.set_model(Gtk.StringList.new(items))
        combo.set_selected(len(items) - 1)

    def _auto_scan_visual_assets(self, silent: bool = True):
        if not hasattr(self, "vis_gtk_combo") or not (self.ws.rootfs / "bin/bash").exists():
            return
        cur_gtk = self._combo_get_value(self.vis_gtk_combo)
        cur_icon = self._combo_get_value(self.vis_icon_combo)
        cur_cursor = self._combo_get_value(self.vis_cursor_combo)
        cur_wall = self._combo_get_value(self.vis_wall_combo)

        assets = self.nspawn.scan_rootfs_assets()
        self.vis_gtk_combo.set_model(Gtk.StringList.new(["(Keep Default)"] + assets["gtk_themes"]))
        self.vis_icon_combo.set_model(Gtk.StringList.new(["(Keep Default)"] + assets["icon_themes"]))
        self.vis_cursor_combo.set_model(Gtk.StringList.new(["(Keep Default)"] + assets["cursor_themes"]))
        self.vis_wall_combo.set_model(Gtk.StringList.new(["(Keep Default)"] + assets["wallpapers"]))

        self._combo_set_value(self.vis_gtk_combo, cur_gtk)
        self._combo_set_value(self.vis_icon_combo, cur_icon)
        self._combo_set_value(self.vis_cursor_combo, cur_cursor)
        self._combo_set_value(self.vis_wall_combo, cur_wall)

        if not silent:
            self.set_progress(
                1.0,
                f"Found {len(assets['gtk_themes'])} themes, {len(assets['icon_themes'])} icon packs, {len(assets['wallpapers'])} wallpapers."
            )

    def _on_scan_visual_assets(self, *_args):
        self._auto_scan_visual_assets(silent=False)

    def _on_launch_raw_editor(self, *_args):
        self.halt_btn.set_sensitive(True)

        def worker():
            try:
                self.nspawn.launch_visual_editor(self.set_progress, self.log_line)
            finally:
                GLib.idle_add(self.halt_btn.set_sensitive, False)

        threading.Thread(target=worker, daemon=True).start()

    def _on_apply_visual_config(self, *_args):
        def _pick(combo):
            item = combo.get_selected_item()
            val = item.get_string() if item else ""
            return "" if val == "(Keep Default)" else val

        scheme_item = self.vis_scheme_combo.get_selected_item()
        cfg = {
            "color_scheme": scheme_item.get_string() if scheme_item else "prefer-dark",
            "gtk_theme": _pick(self.vis_gtk_combo),
            "icon_theme": _pick(self.vis_icon_combo),
            "cursor_theme": _pick(self.vis_cursor_combo),
            "wallpaper": _pick(self.vis_wall_combo),
            "font_name": self.vis_font_entry.get_text().strip(),
        }
        self.halt_btn.set_sensitive(True)

        def worker():
            try:
                self.nspawn.apply_visual_config(cfg, self.set_progress, self.log_line)
            finally:
                GLib.idle_add(self.halt_btn.set_sensitive, False)

        threading.Thread(target=worker, daemon=True).start()
    def _page_themes(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.de_wallpaper_path = ""
        self.de_gtk_archive_path = ""
        self.de_icon_archive_path = ""

        de_grp = Adw.PreferencesGroup(
            vexpand=False,
            title="Desktop Environment, Wallpapers &amp; Themes",
            description="Bake custom wallpapers, GTK/Icon theme archives, and GDM login banners directly into the target ISO."
        )

        r_wall = Adw.ActionRow(
            title="Default Desktop &amp; Lock Screen Wallpaper",
            subtitle="PNG or JPEG image baked into /usr/share/backgrounds/isoforge/"
        )
        b_wall = Gtk.Button(label="Choose Wallpaper", valign=Gtk.Align.CENTER)
        b_wall.connect("clicked", lambda _: self._pick_file_generic(
            "Select Default Wallpaper", ["image/png", "image/jpeg"], "Images (PNG/JPG)", "de_wallpaper_path", r_wall
        ))
        r_wall.add_suffix(b_wall)
        de_grp.add(r_wall)

        r_gtk = Adw.ActionRow(
            title="Install Custom GTK Theme Archive (.tar.xz / .tar.gz)",
            subtitle="Extracts theme folder into /usr/share/themes/"
        )
        b_gtk = Gtk.Button(label="Choose Archive", valign=Gtk.Align.CENTER)
        b_gtk.connect("clicked", lambda _: self._pick_file_generic(
            "Select GTK Theme Archive",
            ["application/x-xz-compressed-tar", "application/x-compressed-tar", "application/gzip", "application/x-tar"],
            "Theme Archives (.tar.xz, .tar.gz)", "de_gtk_archive_path", r_gtk
        ))
        r_gtk.add_suffix(b_gtk)
        de_grp.add(r_gtk)

        self.gtk_theme_entry = Adw.EntryRow(title="Active GTK Theme Name (Optional, e.g. Adwaita-dark)")
        de_grp.add(self.gtk_theme_entry)

        r_icon = Adw.ActionRow(
            title="Install Custom Icon Pack Archive (.tar.xz / .tar.gz)",
            subtitle="Extracts icon set into /usr/share/icons/"
        )
        b_icon = Gtk.Button(label="Choose Archive", valign=Gtk.Align.CENTER)
        b_icon.connect("clicked", lambda _: self._pick_file_generic(
            "Select Icon Pack Archive",
            ["application/x-xz-compressed-tar", "application/x-compressed-tar", "application/gzip", "application/x-tar"],
            "Icon Archives (.tar.xz, .tar.gz)", "de_icon_archive_path", r_icon
        ))
        r_icon.add_suffix(b_icon)
        de_grp.add(r_icon)

        self.icon_theme_entry = Adw.EntryRow(title="Active Icon Theme Name (Optional, e.g. Papirus-Dark)")
        de_grp.add(self.icon_theme_entry)

        self.gdm_banner_entry = Adw.EntryRow(title="GDM Login Screen Welcome Banner (Optional)")
        de_grp.add(self.gdm_banner_entry)

        r_apply_de = Adw.ActionRow(
            title="Apply Desktop &amp; Theme Customizations",
            subtitle="Compiles system dconf defaults and installs selected wallpapers/themes"
        )
        b_apply_de = Gtk.Button(label="Apply DE & Themes", valign=Gtk.Align.CENTER)
        b_apply_de.add_css_class("amber-action")
        b_apply_de.add_css_class("suggested-action")
        b_apply_de.connect("clicked", lambda _: self.run_bg(
            self.nspawn.apply_desktop_customization,
            self.de_wallpaper_path,
            self.de_gtk_archive_path,
            self.de_icon_archive_path,
            self.gtk_theme_entry.get_text(),
            self.icon_theme_entry.get_text(),
            self.gdm_banner_entry.get_text(),
        ))
        r_apply_de.add_suffix(b_apply_de)
        de_grp.add(r_apply_de)
        box.append(de_grp)

        return self._wrap_step(box, next_step_idx=3, next_label="Next: Step 4 (Apps and Tweaks) →")

    def _page_packages(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        grp = Adw.PreferencesGroup(
            title="Modify Pre-Installed Software",
            description="All package changes run inside an isolated systemd-nspawn container and never affect your host OS."
        )
        r1 = Adw.ActionRow(
            title="Remove Extra Media and Game Packages",
            subtitle="Purges rygel, aisleriot, and default GNOME mini-games to shrink ISO size"
        )
        b1 = Gtk.Button(label="Apply Debloat", valign=Gtk.Align.CENTER)
        b1.connect("clicked", lambda _: self.run_bg(
            self.nspawn.run_commands, "Debloating packages",
            ["apt-get purge -y rygel aisleriot gnome-mahjongg gnome-mines gnome-sudoku || true", "apt-get autoremove -y"]
        ))
        r1.add_suffix(b1)
        grp.add(r1)

        r2 = Adw.ActionRow(
            title="Bundle Pro Audio and Laptop Power Tools",
            subtitle="Installs Ardour, PipeWire-JACK, and TLP battery optimization into the ISO"
        )
        b2 = Gtk.Button(label="Install Stack", valign=Gtk.Align.CENTER)
        b2.add_css_class("suggested-action")
        b2.connect("clicked", lambda _: self.run_bg(
            self.nspawn.run_commands, "Installing Ardour, PipeWire-JACK, and TLP",
            ["apt-get update && apt-get install -y ardour pipewire-jack tlp tlp-rdw"]
        ))
        r2.add_suffix(b2)
        grp.add(r2)
        box.append(grp)

        c_grp = Adw.PreferencesGroup(title="Run Custom Terminal Command in Target OS")
        self.cmd_entry = Adw.EntryRow(title="e.g., apt-get install -y htop fastfetch")
        b_cmd = Gtk.Button(label="Execute", valign=Gtk.Align.CENTER)
        b_cmd.add_css_class("suggested-action")
        b_cmd.connect("clicked", self.on_custom_cmd)
        self.cmd_entry.add_suffix(b_cmd)
        c_grp.add(self.cmd_entry)
        box.append(c_grp)

        return self._wrap_step(box, next_step_idx=4, next_label="Next: Step 5 (Boot, Splash & GRUB) →")

    def _page_boot(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.grub_bg_path = ""
        self.plymouth_logo_path = ""

        brand_grp = Adw.PreferencesGroup(
            vexpand=False,
            title="OS Identity, GRUB2 Menu &amp; Plymouth Boot Splash",
            description="Rebrand os-release, customize GRUB2 boot menu wallpaper/labels, and set the Plymouth startup splash logo."
        )

        self.brand_name_entry = Adw.EntryRow(title="Distribution Name")
        self.brand_name_entry.set_text("ScaraLinux")
        brand_grp.add(self.brand_name_entry)

        self.brand_ver_entry = Adw.EntryRow(title="Release Version")
        self.brand_ver_entry.set_text("26.04 LTS")
        brand_grp.add(self.brand_ver_entry)

        self.brand_host_entry = Adw.EntryRow(title="Live Session Hostname")
        self.brand_host_entry.set_text("scaralinux")
        brand_grp.add(self.brand_host_entry)

        self.grub_timeout_spin = Adw.SpinRow.new_with_range(0, 60, 1)
        self.grub_timeout_spin.set_title("GRUB Boot Menu Timeout (Seconds)")
        self.grub_timeout_spin.set_value(5)
        brand_grp.add(self.grub_timeout_spin)

        r_grub_bg = Adw.ActionRow(
            title="GRUB2 Boot Menu Background Image",
            subtitle="PNG or JPEG wallpaper shown behind the ISO GRUB2 boot menu"
        )
        b_grub_bg = Gtk.Button(label="Choose GRUB Image", valign=Gtk.Align.CENTER)
        b_grub_bg.connect("clicked", lambda _: self._pick_file_generic(
            "Select GRUB2 Boot Background", ["image/png", "image/jpeg"], "Images (PNG/JPG)", "grub_bg_path", r_grub_bg
        ))
        r_grub_bg.add_suffix(b_grub_bg)
        brand_grp.add(r_grub_bg)

        r_ply_logo = Adw.ActionRow(
            title="Plymouth Boot Splash &amp; Login Screen Logo",
            subtitle="Transparent PNG logo shown during boot splash &amp; on GDM login"
        )
        b_ply_logo = Gtk.Button(label="Choose Splash Logo", valign=Gtk.Align.CENTER)
        b_ply_logo.connect("clicked", lambda _: self._pick_file_generic(
            "Select Plymouth Splash Logo (PNG)", ["image/png"], "PNG Images", "plymouth_logo_path", r_ply_logo
        ))
        r_ply_logo.add_suffix(b_ply_logo)
        brand_grp.add(r_ply_logo)

        r_apply_brand = Adw.ActionRow(
            title="Apply Boot, Splash &amp; GRUB Branding",
            subtitle="Updates os-release, GRUB2 config, and rebuilds initrd with Plymouth logo"
        )
        b_apply_brand = Gtk.Button(label="Apply Boot & Splash", valign=Gtk.Align.CENTER)
        b_apply_brand.add_css_class("amber-action")
        b_apply_brand.add_css_class("suggested-action")
        b_apply_brand.connect("clicked", lambda _: self.run_bg(
            self.nspawn.apply_branding,
            self.brand_name_entry.get_text(),
            self.brand_ver_entry.get_text(),
            self.brand_host_entry.get_text(),
            int(self.grub_timeout_spin.get_value()),
            self.grub_bg_path,
            self.plymouth_logo_path,
        ))
        r_apply_brand.add_suffix(b_apply_brand)
        brand_grp.add(r_apply_brand)
        box.append(brand_grp)

        grp = Adw.PreferencesGroup(
            title="Kernel Boot Flags &amp; Initramfs",
            description="Toggle verbose kernel boot output or manually rebuild initramfs."
        )
        r1 = Adw.ActionRow(
            title="Enable Verbose Startup Logs",
            subtitle="Removes 'quiet splash' in /etc/default/grub so kernel boot logs appear"
        )
        b1 = Gtk.Button(label="Set Verbose", valign=Gtk.Align.CENTER)
        b1.connect("clicked", lambda _: self.run_bg(
            self.nspawn.run_commands, "Enabling verbose GRUB boot",
            ["sed -i 's/quiet splash//g' /etc/default/grub || true", "update-grub || true"]
        ))
        r1.add_suffix(b1)
        grp.add(r1)

        r2 = Adw.ActionRow(
            title="Rebuild Initramfs",
            subtitle="Updates boot ramdisk images (update-initramfs -u -k all)"
        )
        b2 = Gtk.Button(label="Rebuild Now", valign=Gtk.Align.CENTER)
        b2.connect("clicked", lambda _: self.run_bg(
            self.nspawn.run_commands, "Rebuilding initramfs", ["update-initramfs -u -k all"]
        ))
        r2.add_suffix(b2)
        grp.add(r2)

        box.append(grp)
        return self._wrap_step(box, next_step_idx=5, next_label="Next: Step 6 (Test and Export) →")

    def _page_build(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

        b_grp = Adw.PreferencesGroup(
            title="1. Export Final Bootable ISO",
            description="Package your customized ScaraLinux rootfs into a hybrid UEFI/BIOS .iso image."
        )
        self.comp_combo = Adw.ComboRow(title="Compression Speed vs Size")
        self.comp_combo.set_model(Gtk.StringList.new(["zstd (Fastest build and live boot)", "xz (Smallest ISO file size)"]))
        b_grp.add(self.comp_combo)

        r_build = Adw.ActionRow(
            title="Create Final Custom ISO",
            subtitle="Exports bootable image to ~/IsoForge-Custom.iso"
        )
        b_build = Gtk.Button(label="Build Final ISO", valign=Gtk.Align.CENTER)
        b_build.add_css_class("suggested-action")
        b_build.connect("clicked", self.on_build_iso)
        r_build.add_suffix(b_build)
        b_grp.add(r_build)
        box.append(b_grp)

        t_grp = Adw.PreferencesGroup(
            title="2. Test Built ISO in QEMU KVM",
            description="Boot your exported ~/IsoForge-Custom.iso in a virtual machine to verify the desktop and installer."
        )
        self.ram_spin = Adw.SpinRow.new_with_range(2048, 32768, 1024)
        self.ram_spin.set_title("Virtual RAM (MB)")
        self.ram_spin.set_value(4096)
        t_grp.add(self.ram_spin)

        self.cpu_spin = Adw.SpinRow.new_with_range(1, 16, 1)
        self.cpu_spin.set_title("Virtual CPU Cores")
        self.cpu_spin.set_value(4)
        t_grp.add(self.cpu_spin)

        r_qemu = Adw.ActionRow(
            title="Boot ~/IsoForge-Custom.iso in QEMU",
            subtitle="Tests the real hybrid CD-ROM boot, wallpaper, and GNOME Tweaks"
        )
        b_qemu = Gtk.Button(label="Test ISO in QEMU", valign=Gtk.Align.CENTER)
        b_qemu.add_css_class("amber-action")
        b_qemu.add_css_class("suggested-action")
        b_qemu.connect("clicked", lambda _: self.run_bg(
            self.qemu.launch, int(self.ram_spin.get_value()), int(self.cpu_spin.get_value())
        ))
        r_qemu.add_suffix(b_qemu)
        t_grp.add(r_qemu)
        box.append(t_grp)

        c_grp = Adw.PreferencesGroup(
            title="3. Workspace and Cache Cleanup",
            description="Wipe unpacked rootfs, staging files, and leftover mounts in /var/tmp/isoforge-* (keeps ~/IsoForge-Custom.iso)."
        )
        self.r_clean = Adw.ActionRow(
            title="Flush Temporary Workspace Files",
            subtitle=f"Current temporary disk usage: {self.ws.get_disk_usage()}"
        )
        b_refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Refresh size")
        b_refresh.connect("clicked", lambda _b: self.r_clean.set_subtitle(f"Current temporary disk usage: {self.ws.get_disk_usage()}"))

        b_clean = Gtk.Button(label="Flush Temporary Files", valign=Gtk.Align.CENTER)
        b_clean.add_css_class("destructive-action")
        b_clean.connect("clicked", self.on_flush_workspace)

        self.r_clean.add_suffix(b_refresh)
        self.r_clean.add_suffix(b_clean)
        c_grp.add(self.r_clean)
        box.append(c_grp)

        return self._wrap_step(box)

    def on_flush_workspace(self, _btn):
        self.qemu.stop()
        self.halt_btn.set_sensitive(True)

        def worker():
            try:
                self.ws.cleanup(self.set_progress, self.log_line)
            finally:
                GLib.idle_add(self.halt_btn.set_sensitive, False)
                GLib.idle_add(self.r_clean.set_subtitle, f"Current temporary disk usage: {self.ws.get_disk_usage()}")
                GLib.idle_add(self.refresh_workspace_status)

        threading.Thread(target=worker, daemon=True).start()

    def toggle_fullscreen(self, _btn):
        if self.is_fullscreen:
            self.unfullscreen()
            self.fs_btn.set_icon_name("view-fullscreen-symbolic")
        else:
            self.fullscreen()
            self.fs_btn.set_icon_name("view-restore-symbolic")
        self.is_fullscreen = not self.is_fullscreen

    def set_progress(self, frac, text: str):
        def _ui():
            self.status_lbl.set_text(text)
            if frac is None:
                self.pbar.pulse()
                self.pbar.set_text("Working…")
            else:
                self.pbar.set_fraction(max(0.0, min(1.0, frac)))
                self.pbar.set_text(f"{int(frac * 100)}%")
        GLib.idle_add(_ui)

    def log_line(self, text: str):
        GLib.idle_add(lambda: self.log_buf.insert(self.log_buf.get_end_iter(), text + "\n"))

    def run_bg(self, fn, *args):
        self.halt_btn.set_sensitive(True)

        def _worker():
            try:
                fn(*args, self.set_progress, self.log_line)
            finally:
                GLib.idle_add(self.halt_btn.set_sensitive, False)
                GLib.idle_add(self.refresh_workspace_status)

        threading.Thread(target=_worker, daemon=True).start()

    def on_halt(self, _btn):
        self.halt_btn.set_sensitive(False)
        threading.Thread(target=lambda: (self.qemu.stop(), self.ws.stop_active(self.set_progress)), daemon=True).start()

    def on_pick_iso(self, _btn):
        dlg = Gtk.FileDialog(title="Select Base Zorin/Ubuntu ISO")

        def _done(d, r):
            try:
                f = d.open_finish(r)
                if f:
                    self.base_iso_path = f.get_path()
                    self.run_bg(self.ws.extract_iso, self.base_iso_path)
            except Exception:
                pass

        dlg.open(self, None, _done)

    def on_pick_wallpaper(self, _btn):
        dlg = Gtk.FileDialog(title="Select Default Wallpaper")

        def _done(d, r):
            try:
                f = d.open_finish(r)
                if not f:
                    return
                src = f.get_path()
                if not src or not os.path.isfile(src):
                    self.set_progress(0.0, f"Error: Wallpaper file not found: {src}")
                    return
                if not (self.ws.rootfs / "bin/bash").exists():
                    self.set_progress(0.0, "Error: Extract a base ISO first.")
                    return
                ext = os.path.splitext(src)[1].lower() or ".png"
                staged_rel = f"/usr/share/backgrounds/isoforge/default-wallpaper{ext}"
                host_dest = self.ws.rootfs / staged_rel.lstrip("/")
                host_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, host_dest)
                cmds = [
                    "mkdir -p /etc/dconf/profile /etc/dconf/db/local.d",
                    "printf 'user-db:user\nsystem-db:local\n' > /etc/dconf/profile/user",
                    f"printf '[org/gnome/desktop/background]\npicture-uri=\\'file://{staged_rel}\\'\npicture-uri-dark=\\'file://{staged_rel}\\'\npicture-options=\\'zoom\\'\n' > /etc/dconf/db/local.d/01-isoforge",
                    "dconf update"
                ]
                self.run_bg(self.nspawn.run_commands, f"Applying default wallpaper ({os.path.basename(src)})", cmds)
            except Exception:
                pass

        dlg.open(self, None, _done)

    def on_custom_cmd(self, _btn):
        cmd = self.cmd_entry.get_text().strip()
        if cmd:
            self.run_bg(self.nspawn.run_commands, f"Custom command: {cmd}", [cmd])

    def on_build_iso(self, _btn):
        comp = "zstd" if self.comp_combo.get_selected() == 0 else "xz"
        self.run_bg(self.ws.build_iso, os.path.expanduser("~/IsoForge-Custom.iso"), comp)



    def _setup_file_menu(self, headerbar):
        menu = Gio.Menu()
        menu.append("New Project", "win.new-project")
        menu.append("Open Project…", "win.open-project")
        menu.append("Save Project", "win.save-project")
        menu.append("Save Project As…", "win.save-project-as")

        file_btn = Gtk.MenuButton(label="File", menu_model=menu)
        headerbar.pack_start(file_btn)

        for name, cb in [
            ("new-project", self.on_new_project),
            ("open-project", self.on_open_project),
            ("save-project", self.on_save_project),
            ("save-project-as", self.on_save_project_as),
        ]:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def _collect_project_data(self) -> dict:
        return {
            "format": "isoforge-project-v1",
            "base_iso_path": self.base_iso_path,
            "de_wallpaper_path": getattr(self, "de_wallpaper_path", ""),
            "de_gtk_archive_path": getattr(self, "de_gtk_archive_path", ""),
            "de_icon_archive_path": getattr(self, "de_icon_archive_path", ""),
            "gtk_theme_name": self.gtk_theme_entry.get_text(),
            "icon_theme_name": self.icon_theme_entry.get_text(),
            "gdm_banner_text": self.gdm_banner_entry.get_text(),
            "distro_name": self.brand_name_entry.get_text(),
            "distro_version": self.brand_ver_entry.get_text(),
            "hostname": self.brand_host_entry.get_text(),
            "grub_timeout": int(self.grub_timeout_spin.get_value()),
            "grub_bg_path": getattr(self, "grub_bg_path", ""),
            "plymouth_logo_path": getattr(self, "plymouth_logo_path", ""),
            "compression_idx": int(self.comp_combo.get_selected()),
            "ram_mb": int(self.ram_spin.get_value()),
            "cpus": int(self.cpu_spin.get_value()),
            "vis_color_scheme": self._combo_get_value(self.vis_scheme_combo, ignore_default=False),
            "vis_gtk_theme": self._combo_get_value(self.vis_gtk_combo),
            "vis_icon_theme": self._combo_get_value(self.vis_icon_combo),
            "vis_cursor_theme": self._combo_get_value(self.vis_cursor_combo),
            "vis_wallpaper": self._combo_get_value(self.vis_wall_combo),
            "vis_font_name": self.vis_font_entry.get_text().strip(),
        }

    def _apply_project_data(self, data: dict):
        proj_slug = data.get("distro_id") or data.get("distro_name") or "default"
        self.ws.switch_project(proj_slug)
        self.base_iso_path = data.get("base_iso_path", "")
        self.de_wallpaper_path = data.get("de_wallpaper_path", "")
        self.de_gtk_archive_path = data.get("de_gtk_archive_path", "")
        self.de_icon_archive_path = data.get("de_icon_archive_path", "")
        self.gtk_theme_entry.set_text(data.get("gtk_theme_name", ""))
        self.icon_theme_entry.set_text(data.get("icon_theme_name", ""))
        self.gdm_banner_entry.set_text(data.get("gdm_banner_text", ""))
        self.brand_name_entry.set_text(data.get("distro_name", "ScaraLinux"))
        self.brand_ver_entry.set_text(data.get("distro_version", "26.04 LTS"))
        self.brand_host_entry.set_text(data.get("hostname", "scaralinux"))
        self.grub_timeout_spin.set_value(data.get("grub_timeout", 5))
        self.grub_bg_path = data.get("grub_bg_path", "")
        self.plymouth_logo_path = data.get("plymouth_logo_path", "")
        self.comp_combo.set_selected(data.get("compression_idx", 0))
        self.ram_spin.set_value(data.get("ram_mb", 4096))
        self.cpu_spin.set_value(data.get("cpus", 4))
        self._auto_scan_visual_assets(silent=True)
        self._combo_set_value(self.vis_scheme_combo, data.get("vis_color_scheme", "prefer-dark"))
        self._combo_set_value(self.vis_gtk_combo, data.get("vis_gtk_theme", ""))
        self._combo_set_value(self.vis_icon_combo, data.get("vis_icon_theme", ""))
        self._combo_set_value(self.vis_cursor_combo, data.get("vis_cursor_theme", ""))
        self._combo_set_value(self.vis_wall_combo, data.get("vis_wallpaper", ""))
        self.vis_font_entry.set_text(data.get("vis_font_name", ""))

    def _load_project_from_path(self, fpath: str):
        with open(fpath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self._apply_project_data(data)
        self.current_project_file = fpath
        self.refresh_workspace_status()

        if (self.ws.rootfs / "bin/bash").exists():
            self.set_progress(1.0, f"Loaded project: {os.path.basename(fpath)} (workspace ready)")
            return

        if self.base_iso_path and os.path.isfile(self.base_iso_path):
            self.set_progress(0.05, f"Loaded {os.path.basename(fpath)} — re-extracting base ISO...")
            self.halt_btn.set_sensitive(True)

            def _reextract():
                try:
                    self.ws.extract_iso(self.base_iso_path, self.set_progress, self.log_line)
                finally:
                    GLib.idle_add(self.halt_btn.set_sensitive, False)
                    GLib.idle_add(self.refresh_workspace_status)

            threading.Thread(target=_reextract, daemon=True).start()
        elif self.base_iso_path:
            self.set_progress(0.0, f"Loaded {os.path.basename(fpath)}, but base ISO was not found at: {self.base_iso_path}")
        else:
            self.set_progress(1.0, f"Loaded project: {os.path.basename(fpath)} (no base ISO saved)")

    def _write_project_file(self, fpath: str):
        if not fpath.endswith(".isoforge"):
            fpath += ".isoforge"
        with open(fpath, "w", encoding="utf-8") as fh:
            json.dump(self._collect_project_data(), fh, indent=2)
        self.current_project_file = fpath
        self.set_progress(1.0, f"Project saved: {os.path.basename(fpath)}")

    def on_new_project(self, *_args):
        self.current_project_file = None
        self._apply_project_data({})
        self.set_progress(0.0, "Started new unsaved project.")

    def on_open_project(self, *_args):
        dlg = Gtk.FileDialog(title="Open IsoForge Project")
        f_filter = Gtk.FileFilter()
        f_filter.set_name("IsoForge Projects (*.isoforge)")
        f_filter.add_pattern("*.isoforge")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f_filter)
        dlg.set_filters(filters)

        def _done(d, r):
            try:
                gfile = d.open_finish(r)
                if gfile and gfile.get_path():
                    fpath = gfile.get_path()
                    self._load_project_from_path(fpath)
            except Exception as e:
                self.set_progress(0.0, f"Could not open project: {e}")

        dlg.open(self, None, _done)

    def on_save_project(self, *_args, after_save=None):
        if self.current_project_file:
            self._write_project_file(self.current_project_file)
            if after_save:
                after_save()
        else:
            self.on_save_project_as(after_save=after_save)

    def on_save_project_as(self, *_args, after_save=None):
        dlg = Gtk.FileDialog(title="Save IsoForge Project As")
        default_name = (self.brand_name_entry.get_text().strip() or "ScaraLinux") + ".isoforge"
        dlg.set_initial_name(default_name)

        def _done(d, r):
            try:
                gfile = d.save_finish(r)
                if gfile and gfile.get_path():
                    self._write_project_file(gfile.get_path())
                    if after_save:
                        after_save()
            except Exception:
                pass

        dlg.save(self, None, _done)

    def _cleanup_and_exit(self):
        self.qemu.stop()
        self.set_progress(None, "Deleting temporary files before exiting...")

        def _worker():
            try:
                self.ws.cleanup(self.set_progress, self.log_line)
            finally:
                self._allow_close = True
                GLib.idle_add(self.close)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close_request(self, _win):
        if self._allow_close:
            return False

        usage = self.ws.get_disk_usage()
        has_temp = (self.ws.rootfs / "bin/bash").exists() or usage not in ("0", "0B", "Unknown")
        if not has_temp:
            return False

        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="Clean Temporary Files Before Exiting?",
            body=f"Temporary workspace files are using {usage} in /var/tmp/isoforge-*.\nYour exported ~/IsoForge-Custom.iso will be kept."
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("keep_exit", "Keep Files & Exit")
        dlg.add_response("save_clean", "Save & Clean")
        dlg.add_response("clean_exit", "Delete & Exit")
        dlg.set_response_appearance("clean_exit", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_response_appearance("keep_exit", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("keep_exit")
        dlg.set_close_response("cancel")

        def _on_resp(_d, resp):
            if resp == "keep_exit":
                self._allow_close = True
                self.close()
            elif resp == "clean_exit":
                self._cleanup_and_exit()
            elif resp == "save_clean":
                self.on_save_project(after_save=self._cleanup_and_exit)

        dlg.connect("response", _on_resp)
        dlg.present()
        return True


class IsoForgeApp(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="org.isoforge.Studio",
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )

    def _get_or_create_window(self):
        win = self.props.active_window
        if not win:
            win = IsoForgeWindow(self)
        return win

    def do_activate(self):
        win = self._get_or_create_window()
        win.present()

    def do_open(self, files, _n_files, _hint):
        win = self._get_or_create_window()
        win.present()
        if files:
            fpath = files[0].get_path()
            if fpath and os.path.isfile(fpath):
                try:
                    win._load_project_from_path(fpath)
                except Exception as e:
                    win.set_progress(0.0, f"Could not open project: {e}")


if __name__ == "__main__":
    if "--flush" in sys.argv:
        ws = SafeWorkspace()
        print(f"Flushing {ws.get_disk_usage()} from /var/tmp/isoforge-*...")
        ws.cleanup()
        print(f"Done. Remaining usage: {ws.get_disk_usage()}")
        sys.exit(0)

    IsoForgeApp().run(sys.argv)
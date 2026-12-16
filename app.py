#!/usr/bin/env python3
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gdk, Gio, GLib

import json, os, re, threading
from pathlib import Path
from isoforge.workspace import SafeWorkspace, slugify_project, get_free_space_gb, inspect_iso_layout
from isoforge.nspawn_runner import NspawnRunner
from isoforge.preview_vm import QemuPreviewRunner

APP_ID = "io.github.beakerbeetle73.IsoForgeStudio"
APP_NAME = "IsoForge Studio"
APP_VERSION = "1.2.0-beta.1"

def resolve_bundled_icon() -> str:
    for p in [
        os.path.expanduser("~/ScaraLinux-Branding-Assets/icons/scaralinux-logo-128x128.png"),
        "/usr/share/icons/hicolor/128x128/apps/isoforge-studio.png",
        "/opt/isoforge-studio/assets/isoforge-studio.png",
    ]:
        if os.path.isfile(p):
            return p
    return ""

def extract_theme_palette(theme_dir: Path) -> dict:
    pal = {"bg": "#242424", "fg": "#f2f2f2", "header": "#1b1b1b", "accent": "#3584e4", "panel": "rgba(20, 20, 24, 0.88)"}
    for rel in ("gtk-3.0/gtk.css", "gtk-4.0/gtk.css", "cinnamon/cinnamon.css"):
        css_file = theme_dir / rel
        if not css_file.is_file():
            continue
        try:
            text = css_file.read_text(errors="ignore")[:30000]
            if any(k in theme_dir.name.lower() for k in ("light", "white", "day", "latte")):
                pal.update({"bg": "#f6f5f4", "fg": "#241f31", "header": "#ebebeb", "panel": "rgba(240, 240, 244, 0.90)"})
            for key, pat in [("accent", r"accent_bg_color|theme_selected_bg_color"), ("bg", r"window_bg_color|theme_bg_color"), ("fg", r"window_fg_color|theme_fg_color")]:
                m = re.search(rf"@define-color\s+(?:{pat})\s+(#[0-9a-fA-F]{{6}})", text)
                if m:
                    pal[key] = m.group(1)
            break
        except Exception:
            pass
    return pal

class IsoForgeVisualWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1260, 820)
        self.ws = SafeWorkspace()
        self.nspawn = NspawnRunner(self.ws)
        self.qemu = QemuPreviewRunner(self.ws)
        self.iso_path = ""
        self.output_iso = str(Path.home() / "IsoForge-Custom.iso")
        self.is_extracted = False
        self.state = {
            "distro_name": "ScaraLinux", "distro_id": "scaralinux", "version": "1.0",
            "hostname": "scaralinux-live", "wallpaper_path": "", "menu_icon_path": resolve_bundled_icon(),
            "gtk_theme": "Mint-Y-Dark", "icon_theme": "Mint-Y", "gtk_archive_path": "",
            "icon_archive_path": "", "gdm_banner_text": "Welcome to ScaraLinux",
            "panel_position": "bottom", "grub_bg_path": "", "grub_timeout": 5,
            "grub_highlight": "#3584e4", "plymouth_logo_path": resolve_bundled_icon(),
            "compression": "zstd", "removed_packages": [], "extra_packages": "",
        }
        self._css_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._build_ui()
        self._apply_canvas_css()
        self._sync_preview_widgets()

    def _build_ui(self):
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(root_box)

        header = Adw.HeaderBar()
        root_box.append(header)

        self.btn_change_iso = Gtk.Button(label="Change ISO", icon_name="document-open-symbolic", visible=False)
        self.btn_change_iso.connect("clicked", self._on_choose_iso)
        header.pack_start(self.btn_change_iso)

        self.btn_save = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Save .isoforge Project", visible=False)
        self.btn_save.connect("clicked", self._on_save_project)
        header.pack_start(self.btn_save)

        self.view_stack = Adw.ViewStack()
        self.view_switcher = Adw.ViewSwitcher(stack=self.view_stack, policy=Adw.ViewSwitcherPolicy.WIDE, visible=False)
        self.welcome_title = Adw.WindowTitle(title=APP_NAME, subtitle="Visual Linux ISO Builder")
        header.set_title_widget(self.welcome_title)
        self._header = header

        self.btn_chroot = Gtk.Button(child=Adw.ButtonContent(icon_name="utilities-terminal-symbolic", label="Chroot Shell"), tooltip_text="Open a root terminal inside the unpacked distro rootfs (apt, .deb, /etc/skel)", visible=False)
        self.btn_chroot.connect("clicked", self._on_open_chroot)
        header.pack_end(self.btn_chroot)
        self.btn_qemu = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic", label="Boot in QEMU"), tooltip_text="Boot the built custom ISO inside a live QEMU virtual machine", visible=False)
        self.btn_qemu.set_sensitive(os.path.isfile(self.output_iso))
        self.btn_qemu.connect("clicked", self._on_test_qemu)
        header.pack_end(self.btn_qemu)

        self.btn_build = Gtk.Button(label="Build & Save ISO", visible=False)
        self.btn_build.add_css_class("suggested-action")
        self.btn_build.connect("clicked", self._on_build_iso)
        header.pack_end(self.btn_build)

        self.progress_bar = Gtk.ProgressBar(visible=False)
        root_box.append(self.progress_bar)

        # Main Screen Switcher: "welcome" (Load ISO) -> "studio" (3-Tab Visual Editor)
        self.main_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        root_box.append(self.main_stack)

        self.main_stack.add_named(self._build_welcome_page(), "welcome")
        self.main_stack.add_named(self.view_stack, "studio")

        self.view_stack.add_titled_with_icon(self._build_desktop_studio_tab(), "desktop", "Desktop Studio", "preferences-desktop-wallpaper-symbolic")
        self.view_stack.add_titled_with_icon(self._build_boot_studio_tab(), "boot", "Boot & Splash", "system-reboot-symbolic")
        self.view_stack.add_titled_with_icon(self._build_identity_apps_tab(), "apps", "OS & Apps", "view-app-grid-symbolic")

        log_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_start=12, margin_end=12, margin_top=4, margin_bottom=4)
        root_box.append(log_bar)
        self.log_toggle = Gtk.ToggleButton(label="Build Console", icon_name="utilities-terminal-symbolic")
        self.log_toggle.add_css_class("flat")
        log_bar.append(self.log_toggle)
        self.lbl_bottom_status = Gtk.Label(label=f"Ready  •  {get_free_space_gb('/var/tmp'):.1f} GB free on /var/tmp", xalign=0, hexpand=True)
        self.lbl_bottom_status.add_css_class("dim-label")
        log_bar.append(self.lbl_bottom_status)

        self.log_revealer = Gtk.Revealer()
        self.log_toggle.bind_property("active", self.log_revealer, "reveal-child", 0)
        root_box.append(self.log_revealer)
        log_scroll = Gtk.ScrolledWindow(min_content_height=150)
        self.log_buffer = Gtk.TextBuffer()
        log_scroll.set_child(Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True))
        self.log_revealer.set_child(log_scroll)

    def _build_welcome_page(self) -> Gtk.Widget:
        status_page = Adw.StatusPage(
            icon_name="media-optical-symbolic",
            title="Load a Base Linux ISO to Start",
            description="Drag and drop an .iso file anywhere here, or click below to select one.\nIsoForge will unpack the system and open the live visual desktop &amp; boot studio.",
        )
        drop_iso = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop_iso.connect("drop", self._on_welcome_iso_drop)
        status_page.add_controller(drop_iso)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        status_page.set_child(btn_box)

        btn_big_open = Gtk.Button(label="Open Base Linux ISO…")
        btn_big_open.add_css_class("suggested-action")
        btn_big_open.add_css_class("pill")
        btn_big_open.set_size_request(280, 50)
        btn_big_open.connect("clicked", self._on_choose_iso)
        btn_box.append(btn_big_open)

        # Detect any already-unpacked workspace in /var/tmp/isoforge-*
        existing = sorted([d.parent for d in Path("/var/tmp").glob("isoforge-*/rootfs/usr")])
        if existing:
            ws_dir = existing[0].parent
            btn_resume = Gtk.Button(label=f"Resume Unpacked Workspace ({ws_dir.name})")
            btn_resume.add_css_class("pill")
            btn_resume.set_size_request(280, 44)
            btn_resume.connect("clicked", lambda *_: self._resume_workspace(ws_dir.name.removeprefix("isoforge-")))
            btn_box.append(btn_resume)

        btn_proj = Gtk.Button(label="Load Saved .isoforge Project")
        btn_proj.add_css_class("flat")
        btn_proj.connect("clicked", self._on_load_project)
        btn_box.append(btn_proj)
        return status_page

    def _enter_studio_mode(self, subtitle: str):
        self.main_stack.set_visible_child_name("studio")
        self._header.set_title_widget(self.view_switcher)
        self.view_switcher.set_visible(True)
        self.btn_change_iso.set_visible(True)
        self.btn_save.set_visible(True)
        self.btn_build.set_visible(True)
        self.btn_chroot.set_visible(True)
        self.btn_qemu.set_visible(True)
        self.btn_qemu.set_sensitive(os.path.isfile(self.output_iso))
        self.lbl_bottom_status.set_text(subtitle)

    def _build_desktop_studio_tab(self) -> Gtk.Widget:
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=840)
        stage_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=20, margin_bottom=20, margin_start=20, margin_end=20, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        paned.set_start_child(stage_wrap)

        hint = Gtk.Label(label="Live Desktop Preview — Click the wallpaper or menu icon (or drop an image onto the canvas)")
        hint.add_css_class("dim-label")
        stage_wrap.append(hint)

        aspect = Gtk.AspectFrame(ratio=16 / 9, obey_child=False, width_request=760, height_request=428)
        stage_wrap.append(aspect)
        self.desktop_overlay = Gtk.Overlay()
        self.desktop_overlay.add_css_class("desktop-stage")
        aspect.set_child(self.desktop_overlay)

        drop_target = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_canvas_image_drop)
        self.desktop_overlay.add_controller(drop_target)

        self.wallpaper_picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        click_wall = Gtk.GestureClick()
        click_wall.connect("released", lambda *_: self._pick_file_for("wallpaper_path", "Choose Desktop Wallpaper", ["*.png", "*.jpg", "*.jpeg", "*.webp"]))
        self.wallpaper_picture.add_controller(click_wall)
        self.desktop_overlay.set_child(self.wallpaper_picture)

        self.preview_window = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=420, height_request=240, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.preview_window.add_css_class("sim-window")
        win_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        win_header.add_css_class("sim-win-header")
        self.lbl_sim_win_title = Gtk.Label(label="Welcome to ScaraLinux", hexpand=True, xalign=0)
        win_header.append(self.lbl_sim_win_title)
        for cls in ("sim-dot-min", "sim-dot-max", "sim-dot-close"):
            d = Gtk.Box(width_request=12, height_request=12)
            d.add_css_class(cls)
            win_header.append(d)
        self.preview_window.append(win_header)

        win_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=18, margin_bottom=18, margin_start=18, margin_end=18, vexpand=True)
        win_body.append(Gtk.Label(label="Theme, colors, wallpaper, and menu branding update live.\nClick any element on the canvas or adjust options on the right.", wrap=True, xalign=0))
        btn_sample = Gtk.Button(label="Primary Accent Button", halign=Gtk.Align.START)
        btn_sample.add_css_class("sim-accent-btn")
        win_body.append(btn_sample)
        self.preview_window.append(win_body)
        self.desktop_overlay.add_overlay(self.preview_window)

        self.sim_panel = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, valign=Gtk.Align.END, halign=Gtk.Align.FILL)
        self.sim_panel.add_css_class("sim-panel")
        self.btn_panel_menu = Gtk.Button(tooltip_text="Click to change Panel Menu Logo")
        self.btn_panel_menu.add_css_class("flat")
        self.btn_panel_menu.connect("clicked", lambda *_: self._pick_file_for("menu_icon_path", "Choose Panel Menu Icon", ["*.png", "*.svg"]))
        mbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.img_panel_logo = Gtk.Image(pixel_size=22)
        self.lbl_panel_name = Gtk.Label(label="ScaraLinux")
        mbox.append(self.img_panel_logo)
        mbox.append(self.lbl_panel_name)
        self.btn_panel_menu.set_child(mbox)
        self.sim_panel.append(self.btn_panel_menu)
        self.sim_panel.append(Gtk.Box(hexpand=True))
        self.sim_panel.append(Gtk.Label(label="18:36", margin_end=10))
        self.desktop_overlay.add_overlay(self.sim_panel)

        insp_scroll = Gtk.ScrolledWindow()
        paned.set_end_child(insp_scroll)
        insp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=16, margin_bottom=16, margin_start=16, margin_end=16)
        insp_scroll.set_child(insp_box)

        wgroup = Adw.PreferencesGroup(title="Wallpaper &amp; Panel Logo")
        insp_box.append(wgroup)
        r_wall = Adw.ActionRow(title="Desktop Wallpaper", subtitle="Click to browse custom image")
        b_wall = Gtk.Button(icon_name="insert-image-symbolic", valign=Gtk.Align.CENTER)
        b_wall.connect("clicked", lambda *_: self._pick_file_for("wallpaper_path", "Choose Desktop Wallpaper", ["*.png", "*.jpg", "*.jpeg", "*.webp"]))
        r_wall.add_suffix(b_wall)
        wgroup.add(r_wall)

        self.wall_flow = Gtk.FlowBox(max_children_per_line=3, selection_mode=Gtk.SelectionMode.SINGLE)
        self.wall_flow.set_row_spacing(6)
        self.wall_flow.set_column_spacing(6)
        self.wall_flow.connect("child-activated", self._on_wall_thumb_selected)
        wgroup.add(self.wall_flow)

        r_logo = Adw.ActionRow(title="Panel Menu Icon", subtitle="Shown in taskbar &amp; app launcher")
        b_logo = Gtk.Button(icon_name="emblem-system-symbolic", valign=Gtk.Align.CENTER)
        b_logo.connect("clicked", lambda *_: self._pick_file_for("menu_icon_path", "Choose Panel Menu Icon", ["*.png", "*.svg"]))
        r_logo.add_suffix(b_logo)
        wgroup.add(r_logo)

        tgroup = Adw.PreferencesGroup(title="Theme &amp; Login Banner")
        insp_box.append(tgroup)
        self.theme_model = Gtk.StringList.new(["Mint-Y-Dark", "Mint-Y", "Adwaita-dark", "Adwaita"])
        self.row_gtk_theme = Adw.ComboRow(title="GTK / Cinnamon Theme", model=self.theme_model)
        self.row_gtk_theme.connect("notify::selected", self._on_theme_changed)
        tgroup.add(self.row_gtk_theme)

        self.icon_model = Gtk.StringList.new(["Mint-Y", "Papirus", "Adwaita", "Yaru"])
        self.row_icon_theme = Adw.ComboRow(title="Icon Pack", model=self.icon_model)
        tgroup.add(self.row_icon_theme)

        self.row_panel_pos = Adw.ComboRow(title="Taskbar Position", model=Gtk.StringList.new(["Bottom Panel", "Top Panel"]))
        self.row_panel_pos.connect("notify::selected", self._on_panel_pos_changed)
        tgroup.add(self.row_panel_pos)

        self.entry_gdm_banner = Adw.EntryRow(title="Login Screen Banner Text")
        self.entry_gdm_banner.set_text(self.state["gdm_banner_text"])
        tgroup.add(self.entry_gdm_banner)

        btn_nested = Gtk.Button(label="Open Live Guest Desktop Editor (Nested)")
        btn_nested.connect("clicked", self._on_launch_visual_editor)
        insp_box.append(btn_nested)
        return paned

    def _build_boot_studio_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20, margin_top=20, margin_bottom=20, margin_start=20, margin_end=20)
        previews = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, hexpand=True)
        box.append(previews)

        h1 = Gtk.Label(label="GRUB Bootloader Menu Preview", xalign=0)
        h1.add_css_class("heading")
        previews.append(h1)

        gframe = Gtk.AspectFrame(ratio=16 / 9, obey_child=False, width_request=620, height_request=260)
        previews.append(gframe)
        goverlay = Gtk.Overlay()
        goverlay.add_css_class("grub-stage")
        gframe.set_child(goverlay)
        self.grub_bg_pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER)
        goverlay.set_child(self.grub_bg_pic)

        gmenu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=24, margin_bottom=24, margin_start=24, margin_end=24, valign=Gtk.Align.CENTER)
        self.lbl_grub_header = Gtk.Label(label="GNU GRUB  —  ScaraLinux 1.0", xalign=0)
        self.lbl_grub_header.add_css_class("grub-title")
        gmenu.append(self.lbl_grub_header)
        self.lbl_grub_entry1 = Gtk.Label(label="▸ Start ScaraLinux (Live Session)", xalign=0)
        self.lbl_grub_entry1.add_css_class("grub-selected")
        gmenu.append(self.lbl_grub_entry1)
        g2 = Gtk.Label(label="  Start in Compatibility Mode (nomodeset)", xalign=0)
        g2.add_css_class("grub-item")
        gmenu.append(g2)
        goverlay.add_overlay(gmenu)

        h2 = Gtk.Label(label="Plymouth Boot Splash Preview", xalign=0)
        h2.add_css_class("heading")
        previews.append(h2)
        ply = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, width_request=620, height_request=200, valign=Gtk.Align.CENTER, halign=Gtk.Align.FILL)
        ply.add_css_class("plymouth-stage")
        previews.append(ply)
        self.img_plymouth_logo = Gtk.Image(pixel_size=72, margin_top=36)
        ply.append(self.img_plymouth_logo)
        self.lbl_plymouth_name = Gtk.Label(label="ScaraLinux")
        self.lbl_plymouth_name.add_css_class("plymouth-label")
        ply.append(self.lbl_plymouth_name)

        ctrl = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, width_request=340)
        box.append(ctrl)
        ggroup = Adw.PreferencesGroup(title="Boot &amp; Splash Branding")
        ctrl.append(ggroup)
        for key, title, sub, pats in [
            ("grub_bg_path", "GRUB Background Image", "PNG/JPG 1920x1080", ["*.png", "*.jpg", "*.jpeg"]),
            ("plymouth_logo_path", "Plymouth Boot Logo", "Centered spinner/watermark PNG", ["*.png"]),
        ]:
            row = Adw.ActionRow(title=title, subtitle=sub)
            btn = Gtk.Button(icon_name="insert-image-symbolic", valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_, k=key, t=title, pt=pats: self._pick_file_for(k, t, pt))
            row.add_suffix(btn)
            ggroup.add(row)

        self.row_timeout = Adw.SpinRow.new_with_range(0, 30, 1)
        self.row_timeout.set_title("GRUB Timeout (seconds)")
        self.row_timeout.set_value(5)
        ggroup.add(self.row_timeout)
        return box

    def _build_identity_apps_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        clamp = Adw.Clamp(maximum_size=900, margin_top=20, margin_bottom=20, margin_start=20, margin_end=20)
        scroll.set_child(clamp)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        clamp.set_child(vbox)

        igroup = Adw.PreferencesGroup(title="Distribution Identity &amp; SquashFS Compression")
        vbox.append(igroup)
        self.entry_distro_name = Adw.EntryRow(title="OS Display Name")
        self.entry_distro_name.set_text(self.state["distro_name"])
        self.entry_distro_name.connect("changed", self._on_identity_changed)
        igroup.add(self.entry_distro_name)

        self.entry_version = Adw.EntryRow(title="Version")
        self.entry_version.set_text(self.state["version"])
        self.entry_version.connect("changed", self._on_identity_changed)
        igroup.add(self.entry_version)

        self.entry_hostname = Adw.EntryRow(title="Live Hostname")
        self.entry_hostname.set_text(self.state["hostname"])
        igroup.add(self.entry_hostname)

        self.row_compression = Adw.ComboRow(title="SquashFS Compression", model=Gtk.StringList.new(["zstd", "xz"]))
        igroup.add(self.row_compression)

        agroup = Adw.PreferencesGroup(title="Pre-Installed Applications", description="Toggle built-in apps off to purge during build, or enter extra apt packages below")
        vbox.append(agroup)
        self.entry_extra_pkgs = Adw.EntryRow(title="Install Extra Packages (space-separated)")
        agroup.add(self.entry_extra_pkgs)
        self.apps_list_box = Gtk.ListBox()
        self.apps_list_box.add_css_class("boxed-list")
        agroup.add(self.apps_list_box)
        return scroll

    def _apply_canvas_css(self):
        tdir = self.ws.rootfs / "usr/share/themes" / self.state["gtk_theme"]
        pal = extract_theme_palette(tdir) if tdir.is_dir() else extract_theme_palette(Path("/nonexistent"))
        css = f"""
        .desktop-stage {{ background-color: #181920; border-radius: 12px; border: 1px solid alpha(@borders, 0.7); }}
        .sim-window {{ background-color: {pal['bg']}; color: {pal['fg']}; border-radius: 10px; box-shadow: 0 12px 32px rgba(0,0,0,0.45); }}
        .sim-win-header {{ background-color: {pal['header']}; padding: 8px 12px; border-top-left-radius: 10px; border-top-right-radius: 10px; font-weight: bold; }}
        .sim-dot-min {{ background-color: #f6d32d; border-radius: 6px; }}
        .sim-dot-max {{ background-color: #33d17a; border-radius: 6px; }}
        .sim-dot-close {{ background-color: #e01b24; border-radius: 6px; }}
        .sim-accent-btn {{ background-color: {pal['accent']}; color: #fff; border-radius: 6px; padding: 6px 14px; font-weight: bold; }}
        .sim-panel {{ background-color: {pal['panel']}; color: {pal['fg']}; padding: 4px 10px; }}
        .grub-stage {{ background-color: #0d1117; border-radius: 10px; }}
        .grub-title {{ color: #e6edf3; font-family: monospace; font-size: 16px; font-weight: bold; margin-bottom: 10px; }}
        .grub-selected {{ background-color: {self.state['grub_highlight']}; color: #fff; font-family: monospace; padding: 4px 10px; border-radius: 4px; }}
        .grub-item {{ color: #c9d1d9; font-family: monospace; padding: 4px 10px; }}
        .plymouth-stage {{ background-color: #08090c; border-radius: 10px; }}
        .plymouth-label {{ color: #e6edf3; font-size: 16px; font-weight: 600; }}
        """
        self._css_provider.load_from_data(css.encode("utf-8"))

    def _sync_preview_widgets(self):
        name, ver = self.state["distro_name"] or "Custom OS", self.state["version"] or "1.0"
        self.lbl_panel_name.set_text(name)
        self.lbl_sim_win_title.set_text(f"Welcome to {name}")
        self.lbl_grub_header.set_text(f"GNU GRUB  —  {name} {ver}")
        self.lbl_grub_entry1.set_text(f"▸ Start {name} (Live Session)")
        self.lbl_plymouth_name.set_text(name)
        for key, widget, setter in [
            ("wallpaper_path", self.wallpaper_picture, "set_filename"),
            ("grub_bg_path", self.grub_bg_pic, "set_filename"),
            ("menu_icon_path", self.img_panel_logo, "set_from_file"),
            ("plymouth_logo_path", self.img_plymouth_logo, "set_from_file"),
        ]:
            if self.state[key] and os.path.isfile(self.state[key]):
                getattr(widget, setter)(self.state[key])

    def _on_identity_changed(self, *_):
        self.state["distro_name"] = self.entry_distro_name.get_text().strip() or "Custom OS"
        self.state["distro_id"] = slugify_project(self.state["distro_name"])
        self.state["version"] = self.entry_version.get_text().strip() or "1.0"
        self._sync_preview_widgets()

    def _on_theme_changed(self, row, _):
        if item := row.get_selected_item():
            self.state["gtk_theme"] = item.get_string()
            self._apply_canvas_css()

    def _on_panel_pos_changed(self, row, _):
        self.sim_panel.set_valign(Gtk.Align.START if row.get_selected() == 1 else Gtk.Align.END)

    def _on_canvas_image_drop(self, _t, value, _x, _y):
        if isinstance(value, Gio.File) and (p := value.get_path()) and p.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            self.state["wallpaper_path"] = p
            self._sync_preview_widgets()
            self._toast(f"Applied wallpaper: {os.path.basename(p)}")
            return True
        return False

    def _on_welcome_iso_drop(self, _t, value, _x, _y):
        if isinstance(value, Gio.File) and (p := value.get_path()) and p.lower().endswith(".iso"):
            self._load_and_extract_iso(p)
            return True
        return False

    def _pick_file_for(self, key: str, title: str, patterns: list[str]):
        dlg = Gtk.FileDialog(title=title)
        flt = Gtk.FileFilter(name=title)
        for pat in patterns:
            flt.add_pattern(pat)
        st = Gio.ListStore.new(Gtk.FileFilter)
        st.append(flt)
        dlg.set_filters(st)
        dlg.open(self, None, lambda d, r: (f := d.open_finish(r)) and f.get_path() and (self.state.update({key: f.get_path()}) or self._sync_preview_widgets()))

    def _on_wall_thumb_selected(self, _flow, child):
        if (p := getattr(child, "wall_path", "")) and os.path.isfile(p):
            self.state["wallpaper_path"] = p
            self._sync_preview_widgets()

    def _on_choose_iso(self, _btn):
        dlg = Gtk.FileDialog(title="Select Base Linux ISO")
        flt = Gtk.FileFilter(name="ISO Images (*.iso)")
        flt.add_pattern("*.iso")
        st = Gio.ListStore.new(Gtk.FileFilter)
        st.append(flt)
        dlg.set_filters(st)
        dlg.open(self, None, lambda d, r: (f := d.open_finish(r)) and f.get_path() and self._load_and_extract_iso(f.get_path()))

    def _hydrate_from_rootfs(self):
        os_rel = self.ws.rootfs / "etc/os-release"
        if os_rel.is_file():
            txt = os_rel.read_text(errors="ignore")
            if m := re.search(r"^NAME=\"?([^\"\n]+)\"?", txt, re.M):
                self.state["distro_name"] = m.group(1).strip()
                self.state["distro_id"] = slugify_project(self.state["distro_name"])
            if m := re.search(r"^VERSION_ID=\"?([^\"\n]+)\"?", txt, re.M):
                self.state["version"] = m.group(1).strip()
        hn = self.ws.rootfs / "etc/hostname"
        if hn.is_file() and (val := hn.read_text(errors="ignore").strip()):
            self.state["hostname"] = val

    def _resume_workspace(self, slug: str):
        try:
            self.ws.switch_project(slug)
            self.is_extracted = True
            self._hydrate_from_rootfs()
            for pf in sorted(Path.home().glob("*.isoforge")):
                data = json.loads(pf.read_text())
                if data.get("workspace_slug") == slug or data.get("distro_id") == self.state.get("distro_id"):
                    self.state.update(data)
                    break
            self._scan_guest_assets()
            self._restore_state_to_ui()
            self._enter_studio_mode(f"Resumed {self.state['distro_name']} ({self.ws.root.name})")
            self._toast(f"Restored {self.state['distro_name']}")
        except Exception as exc:
            import traceback; traceback.print_exc()
            self._toast(f"Resume error: {exc}")

    def _load_and_extract_iso(self, iso_path: str):
        ok, msg = self._run_preflight_checks(iso_path)
        self._log(msg + "\n")
        if not ok:
            self._toast(msg)
            return
        self.iso_path = iso_path
        self.ws.switch_project(slugify_project(Path(iso_path).stem))
        self.lbl_bottom_status.set_text(f"Unpacking {os.path.basename(iso_path)}...")
        self.progress_bar.set_visible(True)
        self.progress_bar.set_fraction(0.05)
        self.log_toggle.set_active(True)

        def worker():
            try:
                self.ws.init_dirs()
                self.ws.extract_iso(iso_path, lambda f, s: GLib.idle_add(self._on_progress, f, s), lambda m: GLib.idle_add(self._log, m))
                GLib.idle_add(self._on_extract_finished, True, f"Loaded {os.path.basename(iso_path)}  •  Workspace: {self.ws.root}")
            except Exception as exc:
                GLib.idle_add(self._on_extract_finished, False, f"Extraction error: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_extract_finished(self, success: bool, msg: str):
        self.progress_bar.set_visible(False)
        self._toast(msg)
        if success:
            self.is_extracted = True
            self._scan_guest_assets()
            self._enter_studio_mode(msg)
        else:
            self.lbl_bottom_status.set_text(msg)

    def _scan_guest_assets(self):
        rootfs = self.ws.rootfs
        if not rootfs.is_dir():
            return
        try:
            assets = self.nspawn.scan_rootfs_assets()
        except Exception:
            assets = {}
        for attr, sub, model in [("themes", "usr/share/themes", self.theme_model), ("icons", "usr/share/icons", self.icon_model)]:
            items = assets.get(attr) or (sorted(d.name for d in (rootfs / sub).iterdir() if d.is_dir()) if (rootfs / sub).is_dir() else [])
            if items:
                model.splice(0, model.get_n_items(), items)

        while c := self.wall_flow.get_first_child():
            self.wall_flow.remove(c)
        if (bg_dir := rootfs / "usr/share/backgrounds").is_dir():
            imgs = [p for p in bg_dir.rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg")][:9]
            for ip in imgs:
                pic = Gtk.Picture.new_for_filename(str(ip))
                pic.set_size_request(88, 54)
                pic.set_content_fit(Gtk.ContentFit.COVER)
                fc = Gtk.FlowBoxChild(child=pic)
                fc.wall_path = str(ip)
                self.wall_flow.append(fc)
            if imgs and not self.state["wallpaper_path"]:
                self.state["wallpaper_path"] = str(imgs[0])
                self._sync_preview_widgets()

        while r := self.apps_list_box.get_first_child():
            self.apps_list_box.remove(r)
        if (apps_dir := rootfs / "usr/share/applications").is_dir():
            seen = set()
            for df in sorted(apps_dir.glob("*.desktop"))[:40]:
                txt = df.read_text(errors="ignore")
                if "NoDisplay=true" in txt or not (m := re.search(r"^Name=(.+)$", txt, re.M)):
                    continue
                title = m.group(1).strip()
                if title in seen:
                    continue
                seen.add(title)
                arow = Adw.SwitchRow(title=title, subtitle=df.name, active=True)
                arow.connect("notify::active", self._on_app_toggled, df.stem.lower())
                self.apps_list_box.append(arow)

    def _on_app_toggled(self, row, _, pkg: str):
        rem = set(self.state["removed_packages"])
        rem.discard(pkg) if row.get_active() else rem.add(pkg)
        self.state["removed_packages"] = sorted(rem)

    def _on_launch_visual_editor(self, _btn):
        self.log_toggle.set_active(True)
        threading.Thread(target=lambda: self.nspawn.launch_visual_editor(lambda f, s: GLib.idle_add(self._on_progress, f, s), lambda m: GLib.idle_add(self._log, m)), daemon=True).start()

    def _on_build_iso(self, _btn):
        self.btn_build.set_sensitive(False)
        self.progress_bar.set_visible(True)
        self.log_toggle.set_active(True)
        self.lbl_bottom_status.set_text("Applying visual customizations and mastering ISO...")
        dname = self.entry_distro_name.get_text().strip() or "ScaraLinux"
        dver = self.entry_version.get_text().strip() or "1.0"
        host = self.entry_hostname.get_text().strip() or "scaralinux-live"
        tout = int(self.row_timeout.get_value())
        gbg, plogo, wpath = self.state["grub_bg_path"], self.state["plymouth_logo_path"], self.state["wallpaper_path"]
        gtheme = self.row_gtk_theme.get_selected_item().get_string() if self.row_gtk_theme.get_selected_item() else self.state["gtk_theme"]
        itheme = self.row_icon_theme.get_selected_item().get_string() if self.row_icon_theme.get_selected_item() else self.state["icon_theme"]
        banner = self.entry_gdm_banner.get_text().strip()
        comp = self.row_compression.get_selected_item().get_string() if self.row_compression.get_selected_item() else "zstd"
        rem_pkgs, ext_pkgs = list(self.state["removed_packages"]), self.entry_extra_pkgs.get_text().strip()

        def worker():
            try:
                pcb = lambda f, s: GLib.idle_add(self._on_progress, f, s)
                lcb = lambda m: GLib.idle_add(self._log, m)
                self.nspawn.apply_desktop_customization(wpath, self.state["gtk_archive_path"], self.state["icon_archive_path"], gtheme, itheme, banner, pcb, lcb)
                self.nspawn.apply_branding(dname, dver, host, tout, gbg, plogo, pcb, lcb)
                cmds = []
                if rem_pkgs:
                    cmds += [f"DEBIAN_FRONTEND=noninteractive apt-get purge -y {' '.join(rem_pkgs)} || true", "DEBIAN_FRONTEND=noninteractive apt-get autoremove -y || true"]
                if ext_pkgs:
                    cmds.append(f"apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y {ext_pkgs}")
                if cmds:
                    self.nspawn.run_commands("Updating Guest Packages", cmds, pcb, lcb)
                self.ws.build_iso(self.output_iso, comp, pcb, lcb)
                GLib.idle_add(self._on_build_finished, True, f"ISO saved cleanly to {self.output_iso}")
            except Exception as exc:
                import traceback; traceback.print_exc(); GLib.idle_add(self._log, traceback.format_exc()); GLib.idle_add(self._on_build_finished, False, f"Build failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_build_finished(self, success: bool, msg: str):
        self.btn_build.set_sensitive(True)
        self.progress_bar.set_visible(False)
        self.lbl_bottom_status.set_text(msg)
        self._toast(msg)
        if success and os.path.isfile(self.output_iso):
            self.btn_qemu.set_sensitive(True)

    def _on_open_chroot(self, _btn):
        import shutil, subprocess
        term = next((t for t in ("gnome-terminal", "xfce4-terminal", "konsole", "x-terminal-emulator") if shutil.which(t)), None)
        if term:
            subprocess.Popen([term, "--", "pkexec", "systemd-nspawn", "-D", str(self.ws.rootfs), "/bin/bash"])

    def _on_test_qemu(self, _btn):
        if not os.path.isfile(self.output_iso):
            self._toast("Build an ISO first before launching QEMU.")
            return
        self.log_toggle.set_active(True)
        threading.Thread(target=lambda: self.qemu.launch(4096, 4, lambda f, s: GLib.idle_add(self._on_progress, f, s), lambda m: GLib.idle_add(self._log, m)), daemon=True).start()
        self._toast("Launched QEMU preview...")

    def _select_combo_str(self, combo, value: str):
        model = combo.get_model()
        if not model or not value:
            return
        for i in range(model.get_n_items()):
            if model.get_string(i) == value:
                combo.set_selected(i)
                return

    def _sync_ui_to_state(self):
        self.state["distro_name"] = self.entry_distro_name.get_text().strip() or "Custom OS"
        self.state["distro_id"] = slugify_project(self.state["distro_name"])
        self.state["version"] = self.entry_version.get_text().strip() or "1.0"
        self.state["hostname"] = self.entry_hostname.get_text().strip() or "custom-live"
        self.state["gdm_banner_text"] = self.entry_gdm_banner.get_text().strip()
        self.state["grub_timeout"] = int(self.row_timeout.get_value())
        self.state["panel_position"] = "top" if self.row_panel_pos.get_selected() == 1 else "bottom"
        self.state["extra_packages"] = self.entry_extra_pkgs.get_text().strip()
        if item := self.row_gtk_theme.get_selected_item():
            self.state["gtk_theme"] = item.get_string()
        if item := self.row_icon_theme.get_selected_item():
            self.state["icon_theme"] = item.get_string()
        if item := self.row_compression.get_selected_item():
            self.state["compression"] = item.get_string()
        self.state["workspace_slug"] = self.ws.root.name.removeprefix("isoforge-")

    def _restore_state_to_ui(self):
        self.entry_distro_name.set_text(self.state.get("distro_name", "ScaraLinux"))
        self.entry_version.set_text(self.state.get("version", "1.0"))
        self.entry_hostname.set_text(self.state.get("hostname", "scaralinux-live"))
        self.entry_gdm_banner.set_text(self.state.get("gdm_banner_text", ""))
        self.row_timeout.set_value(float(self.state.get("grub_timeout", 5)))
        self.row_panel_pos.set_selected(1 if self.state.get("panel_position") == "top" else 0)
        self.entry_extra_pkgs.set_text(self.state.get("extra_packages", ""))
        self._select_combo_str(self.row_gtk_theme, self.state.get("gtk_theme", ""))
        self._select_combo_str(self.row_icon_theme, self.state.get("icon_theme", ""))
        self._select_combo_str(self.row_compression, self.state.get("compression", "zstd"))
        removed = set(self.state.get("removed_packages", []))
        row = self.apps_list_box.get_first_child()
        while row:
            pkg = Path(row.get_subtitle() or "").stem.lower()
            if pkg:
                row.set_active(pkg not in removed)
            row = row.get_next_sibling()
        self._apply_canvas_css()
        self._sync_preview_widgets()

    def _on_save_project(self, _btn):
        self._sync_ui_to_state()
        out = Path.home() / f"{self.state['distro_id']}.isoforge"
        out.write_text(json.dumps(self.state, indent=2))
        self._toast(f"Saved all customizations to {out}")

    def _on_load_project(self, _btn):
        dlg = Gtk.FileDialog(title="Open .isoforge Project")
        def done(d, r):
            try:
                if (f := d.open_finish(r)) and f.get_path():
                    self.state.update(json.loads(Path(f.get_path()).read_text()))
                    slug = self.state.get("workspace_slug") or self.state.get("distro_id", "default")
                    self.ws.switch_project(slug)
                    if not (self.ws.rootfs / "usr").is_dir():
                        pop = sorted(Path("/var/tmp").glob("isoforge-*/rootfs/usr"))
                        if pop:
                            self.ws.switch_project(pop[0].parent.parent.name.removeprefix("isoforge-"))
                    if (self.ws.rootfs / "usr").is_dir():
                        self.is_extracted = True
                        self._scan_guest_assets()
                        self._enter_studio_mode(f"Loaded project: {self.state['distro_name']} ({self.ws.root.name})")
                    self._restore_state_to_ui()
                    self._toast(f"Restored customizations for {self.state['distro_name']}")
            except Exception as exc:
                self._toast(f"Could not load project: {exc}")
        dlg.open(self, None, done)

    def _run_preflight_checks(self, iso_path: str = "") -> tuple[bool, str]:
        free_gb = get_free_space_gb("/var/tmp")
        if free_gb < 15.0:
            return False, f"Low disk space on /var/tmp ({free_gb:.1f} GB free; 15 GB recommended)."
        if iso_path and os.path.isfile(iso_path):
            info = inspect_iso_layout(iso_path)
            if not info.get("supported"):
                return False, f"Unsupported ISO layout: {info.get('error', 'Unknown')}"
            return True, f"Pre-flight OK: {info['layout']} layout detected ({free_gb:.1f} GB free)."
        return True, f"Pre-flight OK ({free_gb:.1f} GB free on /var/tmp)."

    def _on_progress(self, frac: float, status: str):
        if frac is not None:
            self.progress_bar.set_fraction(max(0.0, min(1.0, float(frac))))
        if status:
            self.lbl_bottom_status.set_text(status)

    def _log(self, text: str):
        self.log_buffer.insert(self.log_buffer.get_end_iter(), text)

    def _toast(self, msg: str):
        self.toast_overlay.add_toast(Adw.Toast(title=msg))


class IsoForgeApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self):
        win = self.props.active_window or IsoForgeVisualWindow(self)
        win.present()


if __name__ == "__main__":
    raise SystemExit(IsoForgeApplication().run(None))

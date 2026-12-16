import base64
import os
from pathlib import Path
from .workspace import SafeWorkspace

APT_FIX_SNIPPET = r"""
if [ -f /etc/apt/sources.list ]; then
    sed -i 's/^[[:space:]]*deb[[:space:]]\+cdrom:/# deb cdrom:/g' /etc/apt/sources.list
fi
for f in /etc/apt/sources.list.d/*.list; do
    [ -f "$f" ] && sed -i 's/^[[:space:]]*deb[[:space:]]\+cdrom:/# deb cdrom:/g' "$f"
done
for f in /etc/apt/sources.list.d/*.sources; do
    [ -f "$f" ] && sed -i 's/^Enabled: yes/Enabled: no/g' "$f" 2>/dev/null || true
    grep -q "cdrom:" "$f" 2>/dev/null || sed -i 's/^Enabled: no/Enabled: yes/g' "$f" 2>/dev/null || true
done
"""


class NspawnRunner:
    def __init__(self, workspace: SafeWorkspace):
        self.ws = workspace

    def run_commands(self, title: str, commands: list[str], progress_cb, log_cb):
        if not (self.ws.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Extract a base ISO first.")
            return

        raw_cmd = "#!/bin/bash\nset -e\nexport DEBIAN_FRONTEND=noninteractive\n" + APT_FIX_SNIPPET + "\n".join(commands) + "\n"
        b64_cmd = base64.b64encode(raw_cmd.encode()).decode()

        progress_cb(None, f"Running inside isolated container: {title}...")
        script = f"""
        set -e
        rm -f '{self.ws.rootfs}/etc/resolv.conf'
        printf "nameserver 1.1.1.1\\nnameserver 8.8.8.8\\n" > '{self.ws.rootfs}/etc/resolv.conf'
        echo '{b64_cmd}' | base64 -d > '{self.ws.rootfs}/var/tmp/isoforge_cmd.sh'
        chmod 755 '{self.ws.rootfs}/var/tmp/isoforge_cmd.sh'
        systemd-nspawn -D '{self.ws.rootfs}' --quiet --resolv-conf=off --pipe /var/tmp/isoforge_cmd.sh
        rm -f '{self.ws.rootfs}/var/tmp/isoforge_cmd.sh'
        echo "STATUS:Completed — {title}"
        """
        self.ws.run_stream(script, progress_cb, log_cb, indeterminate=True)

    def scan_rootfs_assets(self) -> dict:
        assets = {"gtk_themes": [], "icon_themes": [], "cursor_themes": [], "wallpapers": []}
        if not (self.ws.rootfs / "usr/share").exists():
            return assets

        themes_dir = self.ws.rootfs / "usr/share/themes"
        if themes_dir.is_dir():
            for d in sorted(themes_dir.iterdir()):
                if d.is_dir() and ((d / "gtk-3.0").exists() or (d / "gtk-4.0").exists() or (d / "cinnamon").exists() or (d / "xfwm4").exists()):
                    assets["gtk_themes"].append(d.name)

        icons_dir = self.ws.rootfs / "usr/share/icons"
        if icons_dir.is_dir():
            for d in sorted(icons_dir.iterdir()):
                if d.is_dir() and (d / "index.theme").exists():
                    if (d / "cursors").is_dir():
                        assets["cursor_themes"].append(d.name)
                    else:
                        assets["icon_themes"].append(d.name)

        for bg_root in [self.ws.rootfs / "usr/share/backgrounds", self.ws.rootfs / "usr/share/wallpapers"]:
            if bg_root.is_dir():
                for f in sorted(bg_root.rglob("*")):
                    if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                        rel = "/" + str(f.relative_to(self.ws.rootfs))
                        assets["wallpapers"].append(rel)
        return assets

    def apply_visual_config(self, cfg: dict, progress_cb, log_cb):
        if not (self.ws.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Rootfs is empty. Complete Step 1 first.")
            return

        gtk_theme = cfg.get("gtk_theme", "").strip()
        icon_theme = cfg.get("icon_theme", "").strip()
        cursor_theme = cfg.get("cursor_theme", "").strip()
        font_name = cfg.get("font_name", "").strip()
        color_scheme = cfg.get("color_scheme", "prefer-dark")
        wallpaper = cfg.get("wallpaper", "").strip()
        panel_pos = cfg.get("panel_position", "bottom")

        inner = f"""#!/bin/bash
mkdir -p /etc/dconf/profile /etc/dconf/db/local.d /usr/share/glib-2.0/schemas /etc/xdg/xfce4/xfconf/xfce-perchannel-xml

# 1. dconf defaults (GNOME, Cinnamon, MATE, Budgie)
cat << 'DCONF_EOF' > /etc/dconf/db/local.d/01-isoforge-visual
[org/gnome/desktop/interface]
color-scheme='{color_scheme}'
{f"gtk-theme='{gtk_theme}'" if gtk_theme else ""}
{f"icon-theme='{icon_theme}'" if icon_theme else ""}
{f"cursor-theme='{cursor_theme}'" if cursor_theme else ""}
{f"font-name='{font_name}'" if font_name else ""}

[org/cinnamon/desktop/interface]
{f"gtk-theme='{gtk_theme}'" if gtk_theme else ""}
{f"icon-theme='{icon_theme}'" if icon_theme else ""}
{f"cursor-theme='{cursor_theme}'" if cursor_theme else ""}
{f"font-name='{font_name}'" if font_name else ""}

[org/cinnamon/theme]
{f"name='{gtk_theme}'" if gtk_theme else ""}
DCONF_EOF

if [ -n "{wallpaper}" ]; then
    cat << 'WALL_DCONF' >> /etc/dconf/db/local.d/01-isoforge-visual

[org/gnome/desktop/background]
picture-uri='file://{wallpaper}'
picture-uri-dark='file://{wallpaper}'
picture-options='zoom'

[org/cinnamon/desktop/background]
picture-uri='file://{wallpaper}'
picture-options='zoom'
WALL_DCONF
fi

printf "user-db:user\nsystem-db:local\n" > /etc/dconf/profile/user
dconf update 2>/dev/null || true

# 2. XFCE defaults (/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml)
if [ -d /etc/xdg/xfce4 ]; then
    cat << 'XFCE_EOF' > /etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xsettings" version="1.0">
  <property name="Net" type="empty">
    <property name="ThemeName" type="string" value="{gtk_theme or 'Adwaita'}"/>
    <property name="IconThemeName" type="string" value="{icon_theme or 'Adwaita'}"/>
  </property>
  <property name="Gtk" type="empty">
    <property name="CursorThemeName" type="string" value="{cursor_theme or 'Adwaita'}"/>
    {f'<property name="FontName" type="string" value="{font_name}"/>' if font_name else ''}
  </property>
</channel>
XFCE_EOF
fi
"""
        b64 = base64.b64encode(inner.encode()).decode()
        script = f"""
        set -e
        echo '{b64}' | base64 -d > '{self.ws.rootfs}/var/tmp/isoforge_viscfg.sh'
        chmod 755 '{self.ws.rootfs}/var/tmp/isoforge_viscfg.sh'
        systemd-nspawn -D '{self.ws.rootfs}' --quiet --resolv-conf=off --pipe /var/tmp/isoforge_viscfg.sh
        rm -f '{self.ws.rootfs}/var/tmp/isoforge_viscfg.sh'
        echo "STATUS:Applied native Desktop & Appearance configuration."
        """
        self.ws.run_stream(script, progress_cb, log_cb, indeterminate=True)

    def launch_visual_editor(self, progress_cb, log_cb):
        if not (self.ws.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Rootfs is empty. Complete Step 1 first.")
            return

        host_xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        host_wayland = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        wayland_sock = f"{host_xdg}/{host_wayland}"
        host_display = os.environ.get("DISPLAY", ":0")
        host_xauth = os.environ.get("XAUTHORITY", os.path.expanduser("~/.Xauthority"))
        host_xauth = os.environ.get("XAUTHORITY", os.path.expanduser("~/.Xauthority"))
        has_wayland = Path(wayland_sock).exists()
        has_x11 = Path("/tmp/.X11-unix").exists()

        if not has_wayland and not has_x11:
            progress_cb(0.0, "Error: Neither Wayland nor X11 display socket found on host.")
            return

        inner_script = f"""#!/bin/bash
export DEBIAN_FRONTEND=noninteractive
mkdir -p /run/dbus
dbus-daemon --system --fork 2>/dev/null || true

{APT_FIX_SNIPPET}

if command -v dde-control-center >/dev/null 2>&1 || \
   command -v cinnamon-settings >/dev/null 2>&1 || \
   command -v xfce4-settings-manager >/dev/null 2>&1 || \
   command -v systemsettings >/dev/null 2>&1 || \
   command -v systemsettings5 >/dev/null 2>&1; then
    echo "Native desktop settings tool detected — skipping GNOME package install."
elif command -v gnome-shell >/dev/null 2>&1; then
    if ! command -v gnome-tweaks >/dev/null 2>&1 || ! command -v dconf >/dev/null 2>&1 || [ ! -x /usr/libexec/mutter-devkit ]; then
        echo "Installing gnome-tweaks, dconf-cli, and mutter-dev-bin inside container..."
        apt-get update -qq && apt-get install -y -qq gnome-tweaks dconf-cli mutter-dev-bin || true
    fi
fi

useradd -m -s /bin/bash customizer 2>/dev/null || true
UID_NUM=$(id -u customizer)
mkdir -p "/run/user/$UID_NUM" /home/customizer/.config
[ -S /run/isoforge-sockets/host-wayland ] && ln -sf /run/isoforge-sockets/host-wayland "/run/user/$UID_NUM/host-wayland"
[ -S /run/isoforge-sockets/pipewire-0 ] && ln -sf /run/isoforge-sockets/pipewire-0 "/run/user/$UID_NUM/pipewire-0"
if [ -f /run/isoforge-sockets/Xauthority ]; then
    cp -f /run/isoforge-sockets/Xauthority /home/customizer/.Xauthority
    chmod 600 /home/customizer/.Xauthority
fi
if [ -f /run/isoforge-sockets/Xauthority ]; then
    cp -f /run/isoforge-sockets/Xauthority /home/customizer/.Xauthority
    chmod 600 /home/customizer/.Xauthority
fi
chown -R customizer:customizer "/run/user/$UID_NUM" /home/customizer

cat << 'INNER' > /home/customizer/session.sh
#!/bin/bash
export WAYLAND_DISPLAY=host-wayland
export DISPLAY="{host_display}"
export XAUTHORITY=/home/customizer/.Xauthority
export XAUTHORITY=/home/customizer/.Xauthority
export GSETTINGS_BACKEND=dconf
export NO_AT_BRIDGE=1
export XDG_DATA_DIRS=/usr/share/ubuntu:/usr/local/share/:/usr/share/:/var/lib/snapd/desktop

if command -v dde-control-center >/dev/null 2>&1; then
    export QT_QPA_PLATFORM=wayland
    dde-control-center
elif command -v cinnamon-settings >/dev/null 2>&1; then
    export XDG_CURRENT_DESKTOP=X-Cinnamon
    [ -S /run/isoforge-sockets/host-wayland ] && export GDK_BACKEND=wayland || export GDK_BACKEND=x11
    cinnamon-settings
elif command -v xfce4-settings-manager >/dev/null 2>&1; then
    export XDG_CURRENT_DESKTOP=XFCE
    [ -S /run/isoforge-sockets/host-wayland ] && export GDK_BACKEND=wayland || export GDK_BACKEND=x11
    xfce4-settings-manager
elif command -v systemsettings >/dev/null 2>&1; then
    export QT_QPA_PLATFORM=wayland
    systemsettings
elif command -v systemsettings5 >/dev/null 2>&1; then
    export QT_QPA_PLATFORM=wayland
    systemsettings5
elif command -v gnome-shell >/dev/null 2>&1 && gnome-shell --help 2>&1 | grep -q -- "--devkit"; then
    export XDG_CURRENT_DESKTOP=ubuntu:GNOME
    export DESKTOP_SESSION=ubuntu
    export GNOME_SHELL_SESSION_MODE=ubuntu
    gnome-shell --devkit --mode=ubuntu &
    SHELL_PID=$!
    sleep 2
    gnome-tweaks &
    wait $SHELL_PID
elif command -v gnome-tweaks >/dev/null 2>&1; then
    gnome-tweaks
else
    echo "No supported visual settings tool found for this desktop environment."
fi
INNER
chmod 755 /home/customizer/session.sh
chown customizer:customizer /home/customizer/session.sh

su - customizer -c "DISPLAY='{host_display}' XDG_RUNTIME_DIR=/run/user/$UID_NUM dbus-run-session bash -c '/home/customizer/session.sh; dconf dump / > /tmp/customizer-dconf.ini 2>/dev/null || true'" || true

mkdir -p /etc/skel/.config/dconf /etc/dconf/profile /etc/dconf/db/local.d /usr/share/backgrounds/isoforge
cp -rf /home/customizer/.config/* /etc/skel/.config/ 2>/dev/null || true

if [ -s /tmp/customizer-dconf.ini ]; then
    RAW_URI=$(grep -E '^picture-uri=' /tmp/customizer-dconf.ini | head -n 1 | cut -d"'" -f2 | sed 's|^file://||')
    if [ -n "$RAW_URI" ] && [ -f "$RAW_URI" ]; then
        EXT="${{RAW_URI##*.}}"
        cp -f "$RAW_URI" "/usr/share/backgrounds/isoforge/custom-editor-bg.${{EXT}}"
        sed -i "s|file://${{RAW_URI}}|file:///usr/share/backgrounds/isoforge/custom-editor-bg.${{EXT}}|g" /tmp/customizer-dconf.ini
    fi
    cp -f /tmp/customizer-dconf.ini /etc/dconf/db/local.d/02-isoforge-visual-editor
    rm -f /tmp/customizer-dconf.ini
fi

rm -f /etc/skel/.config/dconf/user
printf "user-db:user
system-db:local
" > /etc/dconf/profile/user
dconf update 2>/dev/null || true

userdel -r customizer 2>/dev/null || true
rm -rf "/run/user/$UID_NUM" 2>/dev/null || true
"""
        b64_gui = base64.b64encode(inner_script.encode()).decode()
        host_home = os.path.expanduser("~")

        progress_cb(None, "Visual Editor active — host assets mounted at /mnt/host-branding & /mnt/host-downloads...")
        script = f"""
        set -e
        rm -f '{self.ws.rootfs}/etc/resolv.conf'
        printf "nameserver 1.1.1.1
nameserver 8.8.8.8
" > '{self.ws.rootfs}/etc/resolv.conf'
        echo '{b64_gui}' | base64 -d > '{self.ws.rootfs}/var/tmp/isoforge_gui.sh'
        chmod 755 '{self.ws.rootfs}/var/tmp/isoforge_gui.sh'
        fuser -k -9 '{self.ws.rootfs}' 2>/dev/null || true
        EXTRA_BINDS=""
        [ -S "{wayland_sock}" ] && EXTRA_BINDS="$EXTRA_BINDS --bind={wayland_sock}:/run/isoforge-sockets/host-wayland"
        [ -d "/tmp/.X11-unix" ] && EXTRA_BINDS="$EXTRA_BINDS --bind-ro=/tmp/.X11-unix --setenv=DISPLAY={host_display}"
        [ -f "{host_xauth}" ] && EXTRA_BINDS="$EXTRA_BINDS --bind-ro={host_xauth}:/run/isoforge-sockets/Xauthority"
        [ -f "{host_xauth}" ] && EXTRA_BINDS="$EXTRA_BINDS --bind-ro={host_xauth}:/run/isoforge-sockets/Xauthority"
        [ -S "{host_xdg}/pipewire-0" ] && EXTRA_BINDS="$EXTRA_BINDS --bind={host_xdg}/pipewire-0:/run/isoforge-sockets/pipewire-0"
        [ -d "{host_home}/ScaraLinux-Branding-Assets" ] && EXTRA_BINDS="$EXTRA_BINDS --bind-ro={host_home}/ScaraLinux-Branding-Assets:/mnt/host-branding"
        [ -d "{host_home}/Downloads" ] && EXTRA_BINDS="$EXTRA_BINDS --bind-ro={host_home}/Downloads:/mnt/host-downloads"
        systemd-nspawn -D '{self.ws.rootfs}' --quiet --resolv-conf=off \
            $EXTRA_BINDS \
            /var/tmp/isoforge_gui.sh
        rm -f '{self.ws.rootfs}/var/tmp/isoforge_gui.sh'
        fuser -k -9 '{self.ws.rootfs}' 2>/dev/null || true
        echo "STATUS:Desktop settings & dconf guest defaults compiled."
        """
        self.ws.run_stream(script, progress_cb, log_cb, indeterminate=True)
    def apply_branding(
        self,
        distro_name: str,
        distro_version: str,
        hostname: str,
        grub_timeout: int,
        grub_bg_path: str,
        plymouth_logo_path: str,
        progress_cb,
        log_cb,
    ):
        if not (self.ws.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Rootfs is empty. Complete Step 1 first.")
            return

        distro_name = (distro_name or "ScaraLinux").strip()
        distro_version = (distro_version or "26.04 LTS").strip()
        hostname = (hostname or distro_name.lower().replace(" ", "-")).strip()
        slug = distro_name.lower().replace(" ", "")

        progress_cb(None, f"Applying {distro_name} OS, GRUB2 & Plymouth branding...")

        inner_script = f"""#!/bin/bash
set -e

# 1. Update /etc/os-release and /etc/lsb-release
cat << OSREL > /etc/os-release
PRETTY_NAME="{distro_name} {distro_version}"
NAME="{distro_name}"
VERSION_ID="{distro_version.split()[0]}"
VERSION="{distro_version}"
ID={slug}
ID_LIKE=ubuntu
HOME_URL="https://scaralinux.org/"
OSREL

cat << LSBREL > /etc/lsb-release
DISTRIB_ID={distro_name}
DISTRIB_RELEASE={distro_version.split()[0]}
DISTRIB_CODENAME=resolute
DISTRIB_DESCRIPTION="{distro_name} {distro_version}"
LSBREL

# 2. Update Hostname & Casper Live Session Defaults
echo "{hostname}" > /etc/hostname
sed -i "s/127.0.1.1.*/127.0.1.1\t{hostname}/g" /etc/hosts 2>/dev/null || true
if [ -f /etc/casper.conf ]; then
    sed -i 's/^export HOST=.*/export HOST="{hostname}"/' /etc/casper.conf
    sed -i 's/^export FLAVOUR=.*/export FLAVOUR="{distro_name}"/' /etc/casper.conf
fi


if [ -f /usr/share/applications/ubiquity.desktop ]; then
    sed -i "s/Install Linux Mint/Install {distro_name}/g; s/Linux Mint/{distro_name}/g; s/Zorin OS/{distro_name}/g; s/Zorin/{distro_name}/g" /usr/share/applications/ubiquity.desktop
fi

# 3. Install Plymouth Splash Watermark & GDM Login Logo if provided
if [ -f /var/tmp/brand-logo.png ]; then
    mkdir -p /usr/share/plymouth/themes/spinner /usr/share/pixmaps
    cp -f /var/tmp/brand-logo.png /usr/share/plymouth/themes/spinner/watermark.png
    cp -f /var/tmp/brand-logo.png /usr/share/plymouth/ubuntu-logo.png
    cp -f /var/tmp/brand-logo.png /usr/share/pixmaps/ubuntu-logo-icon.png
    cp -f /var/tmp/brand-logo.png /usr/share/pixmaps/scaralinux-logo.png
    for d in /usr/share/plymouth/themes/zorin*; do [ -d "$d" ] && cp -f /var/tmp/brand-logo.png "$d/logo.png" && cp -f /var/tmp/brand-logo.png "$d/watermark.png"; done
    for f in /usr/share/icons/hicolor/*/apps/start-here.png /usr/share/icons/Zorin*/**/zorin-menu*; do [ -f "$f" ] && cp -f /var/tmp/brand-logo.png "$f"; done
    gtk-update-icon-cache -f /usr/share/icons/hicolor 2>/dev/null || true
    if [ -f /usr/share/cinnamon/applets/menu@cinnamon.org/metadata.json ]; then
        sed -i 's|"icon": *"[^"]*"|"icon": "/usr/share/pixmaps/scaralinux-logo.png"|g' /usr/share/cinnamon/applets/menu@cinnamon.org/metadata.json
    fi
    rm -f /var/tmp/brand-logo.png

    if command -v update-initramfs >/dev/null 2>&1; then
        echo "Rebuilding initramfs with updated Plymouth splash logo..."
        update-initramfs -u -k all 2>/dev/null || true
    fi
fi
"""
        b64_brand = base64.b64encode(inner_script.encode()).decode()

        grub_bg_cmd = ""
        if grub_bg_path and Path(grub_bg_path).is_file():
            ext = Path(grub_bg_path).suffix.lower() or ".png"
            grub_bg_cmd = f"""
            mkdir -p '{self.ws.iso_extract}/boot/grub'
            cp -f '{grub_bg_path}' '{self.ws.iso_extract}/boot/grub/splash{ext}'
            if [ -f '{self.ws.iso_extract}/boot/grub/grub.cfg' ]; then
                sed -i 's/^[[:space:]]*set theme=/#set theme=/g; /^insmod all_video$/d; /^insmod png$/d; /^insmod jpeg$/d; /^insmod gfxterm$/d; /^set gfxmode=/d; /^loadfont /d; /^terminal_output gfxterm$/d; /background_image/d' '{self.ws.iso_extract}/boot/grub/grub.cfg'
                {{
                    printf 'insmod all_video\\ninsmod png\\ninsmod jpeg\\ninsmod gfxterm\\nset gfxmode=auto\\nloadfont unicode\\nterminal_output gfxterm\\nbackground_image /boot/grub/splash{ext}\\n'
                    cat '{self.ws.iso_extract}/boot/grub/grub.cfg'
                }} > '{self.ws.iso_extract}/boot/grub/grub.cfg.tmp'
                mv '{self.ws.iso_extract}/boot/grub/grub.cfg.tmp' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            fi
            """

        logo_copy_cmd = ""
        if plymouth_logo_path and Path(plymouth_logo_path).is_file():
            logo_copy_cmd = f"cp -f '{plymouth_logo_path}' '{self.ws.rootfs}/var/tmp/brand-logo.png'"

        script = f"""
        set -e
        {logo_copy_cmd}
        echo '{b64_brand}' | base64 -d > '{self.ws.rootfs}/var/tmp/isoforge_brand.sh'
        chmod 755 '{self.ws.rootfs}/var/tmp/isoforge_brand.sh'
        systemd-nspawn -D '{self.ws.rootfs}' --quiet --resolv-conf=off --pipe /var/tmp/isoforge_brand.sh
        rm -f '{self.ws.rootfs}/var/tmp/isoforge_brand.sh'

        # Update GRUB2 menu titles and timeout inside iso_extract
        if [ -f '{self.ws.iso_extract}/boot/grub/grub.cfg' ]; then
            sed -i 's/Try or Install Ubuntu/Try or Install {distro_name}/g' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            sed -i 's/Ubuntu (safe graphics)/{distro_name} (safe graphics)/g' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            sed -i 's/Deepin Desktop 25/{distro_name}/g; s/Deepin 25/{distro_name}/g; s/Zorin OS/{distro_name}/g; s/Debian GNU\\/Linux/{distro_name}/g' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            if grep -q 'set timeout=' '{self.ws.iso_extract}/boot/grub/grub.cfg'; then
                sed -i 's/set timeout=[0-9]*/set timeout={int(grub_timeout)}/g' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            else
                sed -i '1i set timeout={int(grub_timeout)}' '{self.ws.iso_extract}/boot/grub/grub.cfg'
            fi
        fi
        {grub_bg_cmd}

        # Sync rebuilt initrd back into iso_extract/casper/initrd if Plymouth was updated
        SQUASH_SUBDIR="casper"
        [ -f '{self.ws.root}/squash_subdir.txt' ] && SQUASH_SUBDIR="$(cat '{self.ws.root}/squash_subdir.txt')"
        NEW_IRD=$(ls -1 '{self.ws.rootfs}'/boot/initrd.img-* 2>/dev/null | sort -V | tail -n 1)
        if [ -n "$NEW_IRD" ] && [ -f "{self.ws.iso_extract}/$SQUASH_SUBDIR/initrd" ]; then
            cp -L "$NEW_IRD" "{self.ws.iso_extract}/$SQUASH_SUBDIR/initrd"
        fi
        echo "STATUS:Applied {distro_name} boot, Plymouth splash & OS branding."
        """
        self.ws.run_stream(script, progress_cb, log_cb, indeterminate=True)

    def apply_desktop_customization(
        self,
        wallpaper_path: str,
        gtk_archive_path: str,
        icon_archive_path: str,
        gtk_theme_name: str,
        icon_theme_name: str,
        gdm_banner_text: str,
        progress_cb,
        log_cb,
    ):
        if not (self.ws.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Rootfs is empty. Complete Step 1 first.")
            return

        progress_cb(None, "Applying Desktop Environment, Themes & GDM customizations...")

        copy_cmds = []
        if wallpaper_path and Path(wallpaper_path).is_file():
            ext = Path(wallpaper_path).suffix.lower() or ".jpg"
            copy_cmds.append(f"mkdir -p '{self.ws.rootfs}/usr/share/backgrounds/isoforge'")
            copy_cmds.append(f"cp -f '{wallpaper_path}' '{self.ws.rootfs}/usr/share/backgrounds/isoforge/default-wallpaper{ext}'")
        if gtk_archive_path and Path(gtk_archive_path).is_file():
            copy_cmds.append(f"cp -f '{gtk_archive_path}' '{self.ws.rootfs}/var/tmp/custom-gtk-theme.tar'")
        if icon_archive_path and Path(icon_archive_path).is_file():
            copy_cmds.append(f"cp -f '{icon_archive_path}' '{self.ws.rootfs}/var/tmp/custom-icon-theme.tar'")

        gtk_theme_name = (gtk_theme_name or "").strip()
        icon_theme_name = (icon_theme_name or "").strip()
        gdm_banner_text = (gdm_banner_text or "").strip()

        inner_script = f"""#!/bin/bash
set -e
mkdir -p /usr/share/themes /usr/share/icons /etc/dconf/profile /etc/dconf/db/local.d /etc/dconf/db/gdm.d
command -v dconf >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq dconf-cli)

if [ -f /var/tmp/custom-gtk-theme.tar ]; then
    echo "Installing custom GTK theme archive..."
    tar -xf /var/tmp/custom-gtk-theme.tar -C /usr/share/themes/
    rm -f /var/tmp/custom-gtk-theme.tar
fi

if [ -f /var/tmp/custom-icon-theme.tar ]; then
    echo "Installing custom Icon theme archive..."
    tar -xf /var/tmp/custom-icon-theme.tar -C /usr/share/icons/
    rm -f /var/tmp/custom-icon-theme.tar
fi

WALL_FILE=$(ls -1 /usr/share/backgrounds/isoforge/default-wallpaper.* 2>/dev/null | head -n 1)
if [ -n "$WALL_FILE" ]; then
    cat << EOF > /usr/share/glib-2.0/schemas/99_isoforge-custom.gschema.override
[org.gnome.desktop.background]
picture-uri='file://$WALL_FILE'
picture-uri-dark='file://$WALL_FILE'
picture-options='zoom'
[org.gnome.desktop.screensaver]
picture-uri='file://$WALL_FILE'
EOF
    glib-compile-schemas /usr/share/glib-2.0/schemas/ 2>/dev/null || true
    # Deepin DDE
    [ -d /usr/share/wallpapers/deepin ] && cp -f "$WALL_FILE" /usr/share/wallpapers/deepin/desktop.jpg
    [ -d /usr/share/backgrounds/deepin ] && cp -f "$WALL_FILE" /usr/share/backgrounds/deepin/desktop.jpg

    # Universal login autostart fallback for GNOME, Cinnamon, MATE, XFCE, and KDE Plasma
    mkdir -p /usr/local/bin /etc/xdg/autostart
    cat << 'ISOFORGE_WALL_EOF' > /usr/local/bin/isoforge-apply-theme.sh
#!/bin/bash
WALL=$(ls -1 /usr/share/backgrounds/isoforge/default-wallpaper.* 2>/dev/null | head -n 1)
[ -z "$WALL" ] && exit 0

if command -v gsettings >/dev/null 2>&1; then
    # GNOME / Ubuntu / Zorin / Pop!_OS
    if gsettings list-schemas 2>/dev/null | grep -q "^org.gnome.desktop.background$"; then
        gsettings set org.gnome.desktop.background picture-uri "file://$WALL"
        gsettings set org.gnome.desktop.background picture-uri-dark "file://$WALL" 2>/dev/null || true
        gsettings set org.gnome.desktop.background picture-options "zoom"
        gsettings set org.gnome.desktop.screensaver picture-uri "file://$WALL" 2>/dev/null || true
    fi
    # Cinnamon (Linux Mint)
    if gsettings list-schemas 2>/dev/null | grep -q "^org.cinnamon.desktop.background$"; then
        gsettings set org.cinnamon.desktop.background picture-uri "file://$WALL"
        gsettings set org.cinnamon.desktop.background picture-options "zoom"
    fi
    # MATE
    if gsettings list-schemas 2>/dev/null | grep -q "^org.mate.background$"; then
        gsettings set org.mate.background picture-filename "$WALL"
    fi
fi

# XFCE (MX Linux, Xubuntu, Debian XFCE)
if command -v xfconf-query >/dev/null 2>&1; then
    for prop in $(xfconf-query -c xfce4-desktop -l 2>/dev/null | grep -E "last-image$|image-path$"); do
        xfconf-query -c xfce4-desktop -p "$prop" -s "$WALL" 2>/dev/null || true
    done
fi

# KDE Plasma (Kubuntu, Debian KDE)
if command -v plasma-apply-wallpaperimage >/dev/null 2>&1; then
    plasma-apply-wallpaperimage "$WALL" 2>/dev/null || true
fi
ISOFORGE_WALL_EOF
    chmod +x /usr/local/bin/isoforge-apply-theme.sh

    cat << 'ISOFORGE_AUTO_EOF' > /etc/xdg/autostart/isoforge-branding.desktop
[Desktop Entry]
Type=Application
Name=IsoForge Branding Apply
Exec=/usr/local/bin/isoforge-apply-theme.sh
X-GNOME-Autostart-enabled=true
OnlyShowIn=GNOME;X-Cinnamon;MATE;XFCE;KDE;
ISOFORGE_AUTO_EOF
fi
{{
    echo "[org/gnome/desktop/background]"
    if [ -n "$WALL_FILE" ]; then
        echo "picture-uri='file://$WALL_FILE'"
        echo "picture-uri-dark='file://$WALL_FILE'"
        echo "picture-options='zoom'"
    fi
    echo ""
    echo "[org/gnome/desktop/screensaver]"
    if [ -n "$WALL_FILE" ]; then
        echo "picture-uri='file://$WALL_FILE'"
    fi
    echo ""
    echo "[org/gnome/desktop/interface]"
    [ -n "{gtk_theme_name}" ] && echo "gtk-theme='{gtk_theme_name}'"
    [ -n "{icon_theme_name}" ] && echo "icon-theme='{icon_theme_name}'"
}} > /etc/dconf/db/local.d/03-isoforge-desktop-branding

if [ -n "{gdm_banner_text}" ]; then
    cat << GDM > /etc/dconf/db/gdm.d/01-isoforge-banner
[org/gnome/login-screen]
banner-message-enable=true
banner-message-text='{gdm_banner_text}'
GDM
fi

{{
    for SUFFIX in "" ":ubuntu" ":zorin" ":GNOME"; do
        if [ -n "$WALL_FILE" ]; then
            echo "[org.gnome.desktop.background${{SUFFIX}}]"
            echo "picture-uri='file://$WALL_FILE'"
            echo "picture-uri-dark='file://$WALL_FILE'"
            echo "picture-options='zoom'"
            echo ""
            echo "[org.gnome.desktop.screensaver${{SUFFIX}}]"
            echo "picture-uri='file://$WALL_FILE'"
            echo ""
        fi
        if [ -n "{gtk_theme_name}" ] || [ -n "{icon_theme_name}" ]; then
            echo "[org.gnome.desktop.interface${{SUFFIX}}]"
            [ -n "{gtk_theme_name}" ] && echo "gtk-theme='{gtk_theme_name}'"
            [ -n "{icon_theme_name}" ] && echo "icon-theme='{icon_theme_name}'"
            echo ""
        fi
    done
}} > /usr/share/glib-2.0/schemas/99_isoforge_branding.gschema.override
glib-compile-schemas /usr/share/glib-2.0/schemas/
rm -f /etc/skel/.config/dconf/user
printf "user-db:user\\nsystem-db:local\\n" > /etc/dconf/profile/user
printf "user-db:user\\nsystem-db:gdm\\n" > /etc/dconf/profile/gdm
dconf update
"""
        b64_desk = base64.b64encode(inner_script.encode()).decode()
        pre_copy = "\n        ".join(copy_cmds)

        script = f"""
        set -e
        {pre_copy}
        echo '{b64_desk}' | base64 -d > '{self.ws.rootfs}/var/tmp/isoforge_desk.sh'
        chmod 755 '{self.ws.rootfs}/var/tmp/isoforge_desk.sh'
        systemd-nspawn -D '{self.ws.rootfs}' --quiet --resolv-conf=off --pipe /var/tmp/isoforge_desk.sh
        rm -f '{self.ws.rootfs}/var/tmp/isoforge_desk.sh'
        echo "STATUS:Desktop Environment, Themes & GDM settings applied."
        """
        self.ws.run_stream(script, progress_cb, log_cb, indeterminate=True)
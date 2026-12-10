A native GTK4 / Libadwaita desktop studio for extracting, customizing, branding, mastering, and testing Ubuntu- and Debian-based Linux ISOs (such as Linux Mint and Ubuntu Desktop) using `systemd-nspawn`, `xorriso`, and QEMU/KVM.

## Features

* **Guided 6-Step ISO Pipeline:**
  1. **Base System:** Safely extracts official base ISOs into an isolated `/var/tmp/isoforge-*` workspace without touching host system files.
  2. **Desktop & Appearance Configurator:** Scans the extracted guest `rootfs` for installed GTK/Cinnamon themes, icon packs, cursors, and wallpapers, compiling defaults directly into system-wide `dconf` databases and XFCE `xsettings.xml`.
  3. **Custom Themes & Assets:** Import custom wallpapers, GTK archives, icon packs, and login banners.
  4. **Packages & Shell:** Install or remove `.deb` packages and run maintenance commands inside an isolated `systemd-nspawn` container.
  5. **OS Branding & Boot:** Customize `/etc/os-release`, `casper.conf`, hostname, GRUB timeout/background, Plymouth splash watermark, Cinnamon menu emblem, and Ubiquity desktop installer labels.
  6. **Build & QEMU Preview:** Masters a hybrid UEFI/BIOS bootable ISO via `xorriso` (preserving single-layer `casper` `initrd.lz` integrity) and launches an instant UEFI (`OVMF`) + VirtIO QEMU/KVM test VM.
* **Project Persistence (`.isoforge`):** Save and reopen `.isoforge` project files with automatic workspace rehydration if temporary files were cleaned between sessions.

## Tester Installation (Linux Mint 22+, Ubuntu 24.04+, Debian 12+)

1. Download **`isoforge-studio_1.0.0_all.deb`** from the [Releases page]({repo_url}/releases/latest).
2. Install it via `apt` so all system dependencies (`xorriso`, `squashfs-tools`, `systemd-container`, `qemu-system-x86`, `ovmf`) are installed automatically:
   ```bash
   sudo apt update
   sudo apt install ./isoforge-studio_1.0.0_all.deb
Launch IsoForge Studio from your application menu or run isoforge-studio in a terminal.

Building from Source & Packaging
Bash
git clone {repo_url}.git
cd isoforge-studio
./launch-isoforge.sh   # Run directly from source
./build-deb.sh         # Build dist/isoforge-studio_1.0.0_all.deb
Reporting Feedback & Issues
If you encounter a bug or want to test a new base distribution:

Open Menu → About IsoForge Studio → Troubleshooting → System Information inside the app to copy isoforge-system-info.txt.

Open an issue on the Issue Tracker with your base ISO filename, desktop environment, and system info.
"""

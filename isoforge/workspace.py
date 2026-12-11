import re
import shutil
import subprocess


def slugify_project(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
    return slug[:40] or "default"


def get_free_space_gb(path: str = "/var/tmp") -> float:
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    usage = shutil.disk_usage(str(target))
    return usage.free / (1024 ** 3)


def inspect_iso_layout(iso_path: str) -> dict:
    """Inspect ISO entries with xorriso before unpacking to detect casper vs live layouts."""
    try:
        out = subprocess.check_output(
            ["xorriso", "-indev", iso_path, "-find", "/", "-maxdepth", "2"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception as exc:
        return {"supported": False, "layout": "unknown", "error": str(exc)}

    entries = {line.strip().strip("'") for line in out.splitlines() if line.strip()}
    if "/casper" in entries:
        return {"supported": True, "layout": "casper", "error": ""}
    if "/live" in entries:
        return {"supported": True, "layout": "live", "error": ""}
    return {
        "supported": False,
        "layout": "unsupported",
        "error": "No /casper (Ubuntu/Mint) or /live (Debian) directory found inside ISO.",
    }


import os
import re
import signal
import subprocess
from pathlib import Path

BASE_WORKDIR = Path("/var/tmp/isoforge-default")

class SafeWorkspace:
    def switch_project(self, project_name: str):
        slug = slugify_project(project_name)
        self.root = Path(f"/var/tmp/isoforge-{slug}")
        self.iso_extract = self.root / "iso_extract"
        self.rootfs = self.root / "rootfs"
        self.work = self.root / "work"
        return self.root

    def __init__(self, project_dir: Path = BASE_WORKDIR):
        resolved = project_dir.resolve()
        if not str(resolved).startswith("/var/tmp/isoforge-"):
            raise ValueError(f"Safety violation: workspace must reside inside /var/tmp/isoforge-*, got {resolved}")
        self.root = resolved
        self.iso_mount = self.root / "iso_mount"
        self.iso_extract = self.root / "iso_extract"
        self.rootfs = self.root / "rootfs"
        self.stage = self.root / "stage"
        self.active_proc = None
        self._cancelled = False

    def init_dirs(self):
        script = f"""
        set -e
        mkdir -p '{self.iso_mount}' '{self.iso_extract}' '{self.rootfs}' '{self.stage}'
        chown {os.getuid()}:{os.getgid()} '{self.root}'
        """
        subprocess.run(["pkexec", "bash", "-c", script], check=True)

    def stop_active(self, progress_cb=None):
        self._cancelled = True
        if self.active_proc and self.active_proc.poll() is None:
            if progress_cb:
                progress_cb(0.0, "Halting active process...")
            try:
                os.killpg(os.getpgid(self.active_proc.pid), signal.SIGTERM)
            except Exception:
                self.active_proc.terminate()
        subprocess.run(["pkexec", "bash", "-c", f"umount -lf '{self.iso_mount}' 2>/dev/null || true"])
        if progress_cb:
            progress_cb(0.0, "Process halted cleanly.")

    def extract_iso(self, iso_path: str, progress_cb, log_cb):
        self.init_dirs()
        progress_cb(0.05, f"Mounting {Path(iso_path).name}...")
        script = f"""
        set -e
        cleanup() {{
            umount -lf '{self.stage}/merged' '{self.iso_mount}' 2>/dev/null || true
            rm -rf '{self.stage}'/*
        }}
        trap cleanup EXIT

        umount -lf '{self.iso_mount}' 2>/dev/null || true
        rm -rf '{self.iso_extract}'/* '{self.rootfs}'/* '{self.stage}'/*
        mount -o loop,ro '{iso_path}' '{self.iso_mount}'

        echo "STATUS:Detecting primary SquashFS layers..."
        SQUASH_FILES=()
        if [ -f '{self.iso_mount}/casper/minimal.squashfs' ]; then
            for f in minimal.squashfs minimal.standard.squashfs minimal.standard.live.squashfs minimal.standard.en.squashfs; do
                [ -f "{self.iso_mount}/casper/$f" ] && SQUASH_FILES+=("{self.iso_mount}/casper/$f")
            done
        else
            mapfile -t SQUASH_FILES < <(find '{self.iso_mount}' -maxdepth 3 -type f -type f | grep -E "/(linuxfs|.*\\.(squashfs|sfs|sqfs))$"| sort)
        fi

        if [ ${{#SQUASH_FILES[@]}} -eq 0 ]; then
            echo "STATUS:Error — No .squashfs root filesystem found inside this ISO."
            exit 1
        fi

        echo "STATUS:Copying ISO boot structure..."
        rsync -a --exclude='*.squashfs' '{self.iso_mount}/' '{self.iso_extract}/'

        FIRST_REL="${{SQUASH_FILES[0]#{self.iso_mount}/}}"
        dirname "$FIRST_REL" > '{self.root}/squash_subdir.txt'

        TOTAL=${{#SQUASH_FILES[@]}}
        IDX=0
        LOWER_DIRS=()
        for SQ in "${{SQUASH_FILES[@]}}"; do
            IDX=$((IDX + 1))
            BASENAME="$(basename "$SQ")"
            LAYER_DIR="{self.stage}/layer_$IDX"
            echo "STATUS:Unpacking layer $IDX/$TOTAL ($BASENAME)..."
            mkdir -p "$LAYER_DIR"
            unsquashfs -f -percentage -d "$LAYER_DIR" "$SQ"
            LOWER_DIRS=("$LAYER_DIR" "${{LOWER_DIRS[@]}}")
        done

        if [ "$TOTAL" -eq 1 ]; then
            echo "STATUS:Single SquashFS layer detected — copying directly to rootfs..."
            rsync -aHAX --info=progress2 "{self.stage}/layer_1/" '{self.rootfs}/'
        else
            echo "STATUS:Merging $TOTAL SquashFS layers via OverlayFS..."
            MERGED_DIR="{self.stage}/merged"
            mkdir -p "$MERGED_DIR"
            LOWER_STR=$(IFS=:; echo "${{LOWER_DIRS[*]}}")
            mount -t overlay overlay -o "lowerdir=$LOWER_STR" "$MERGED_DIR"
            rsync -aHAX --info=progress2 "$MERGED_DIR/" '{self.rootfs}/'
            umount -lf "$MERGED_DIR"
        fi
        rm -rf '{self.stage}'/*

        chmod -R a+rX '{self.rootfs}/boot' 2>/dev/null || true
        echo "STATUS:Base ISO extracted ($TOTAL core layer(s) merged cleanly)."
        """
        self.run_stream(script, progress_cb, log_cb, scale=(0.10, 1.0))


    def build_iso(self, output_iso: str, compression: str, progress_cb, log_cb):
        if not (self.rootfs / "bin/bash").exists():
            progress_cb(0.0, "Error: Root filesystem is empty. Extract a base ISO first.")
            return
        comp_flags = "-comp zstd -Xcompression-level 15" if compression == "zstd" else "-comp xz -Xbcj x86"
        progress_cb(0.02, f"Compressing rootfs ({compression})...")
        script = f"""
        set -e
        SQUASH_SUBDIR="casper"
        if [ -f '{self.root}/squash_subdir.txt' ]; then
            SQUASH_SUBDIR="$(cat '{self.root}/squash_subdir.txt')"
        fi
        mkdir -p "{self.iso_extract}/$SQUASH_SUBDIR"
        SQUASH_FILENAME="filesystem.squashfs"
        if [ -f '{self.root}/squash_filename.txt' ]; then
            SQUASH_FILENAME="$(cat '{self.root}/squash_filename.txt')"
        fi
        rm -f "{self.iso_extract}/$SQUASH_SUBDIR"/*.squashfs "{self.iso_extract}/$SQUASH_SUBDIR"/*.sfs "{self.iso_extract}/$SQUASH_SUBDIR"/*.sqfs "{self.iso_extract}/$SQUASH_SUBDIR/linuxfs"
        rm -f "{self.iso_extract}/$SQUASH_SUBDIR"/*.squashfs.gpg "{self.iso_extract}/$SQUASH_SUBDIR"/*.manifest*
        echo "STATUS:Compressing $SQUASH_FILENAME ({compression})..."
        mksquashfs '{self.rootfs}' "{self.iso_extract}/$SQUASH_SUBDIR/$SQUASH_FILENAME" {comp_flags} -percentage -noappend
        printf $(du -sx --block-size=1 '{self.rootfs}' | cut -f1) > "{self.iso_extract}/$SQUASH_SUBDIR/filesystem.size"
        if [ -f "{self.iso_extract}/$SQUASH_SUBDIR/linuxfs.md5" ]; then
            (cd "{self.iso_extract}/$SQUASH_SUBDIR" && md5sum "$SQUASH_FILENAME" > linuxfs.md5)
        fi

        # Strip multi-layer default-layer.conf ONLY if present (Ubuntu 24.04+ multi-layer ISOs; leave Mint initrd.lz untouched)
        if [ "$SQUASH_SUBDIR" = "casper" ]; then
        for IRD in "{self.iso_extract}/$SQUASH_SUBDIR/initrd" "{self.iso_extract}/$SQUASH_SUBDIR/initrd.lz" "{self.iso_extract}/$SQUASH_SUBDIR/initrd.gz"; do
            if [ -f "$IRD" ]; then
                TMP_IRD=$(mktemp -d)
                unmkinitramfs "$IRD" "$TMP_IRD" 2>/dev/null || (cd "$TMP_IRD" && zstdcat "$IRD" 2>/dev/null | cpio -idmu 2>/dev/null || gzip -dc "$IRD" 2>/dev/null | cpio -idmu 2>/dev/null)
                if [ -n "$(find "$TMP_IRD" -name 'default-layer.conf' 2>/dev/null)" ]; then
                    echo "STATUS:Configuring casper initrd for single-layer filesystem.squashfs..."
                    find "$TMP_IRD" -name "default-layer.conf" -delete
                    if [ -d "$TMP_IRD/main" ]; then
                        (cd "$TMP_IRD/early" 2>/dev/null && find . | cpio -o -H newc --quiet > "$IRD.new") || : > "$IRD.new"
                        (cd "$TMP_IRD/early2" 2>/dev/null && find . | cpio -o -H newc --quiet >> "$IRD.new") || true
                        (cd "$TMP_IRD/main" && find . | cpio -o -H newc --quiet | zstd -1 >> "$IRD.new")
                        mv "$IRD.new" "$IRD"
                    elif [ -d "$TMP_IRD/etc" ] || [ -d "$TMP_IRD/usr" ]; then
                        (cd "$TMP_IRD" && find . | cpio -o -H newc --quiet | zstd -1 > "$IRD.new")
                        mv "$IRD.new" "$IRD"
                    fi
                fi
                rm -rf "$TMP_IRD"
            fi
        done
        fi

        echo "STATUS:Building hybrid UEFI/BIOS ISO..."
        cd '{self.iso_extract}'
        if [ -f isolinux/isolinux.bin ]; then
            xorriso -as mkisofs -r -iso-level 3 -V "ISOFORGE_CUSTOM" -o '{output_iso}' \
                -J -l -b isolinux/isolinux.bin -c isolinux/boot.cat \
                -no-emul-boot -boot-load-size 4 -boot-info-table \
                -eltorito-alt-boot -e boot/grub/efi.img -no-emul-boot \
                -isohybrid-gpt-basdat .
        else
            mkdir -p boot/grub
            rm -f boot/grub/efi.img
            dd if=/dev/zero of=boot/grub/efi.img bs=1M count=8 status=none
            mkfs.vfat -F 12 -n "EFI" boot/grub/efi.img >/dev/null
            mmd -i boot/grub/efi.img ::/EFI ::/EFI/boot
            mcopy -i boot/grub/efi.img EFI/boot/* ::/EFI/boot/ 2>/dev/null || true

            GRUB_HYBRID_MBR=""
            for mbr in /usr/lib/grub/i386-pc/boot_hybrid.img '{self.rootfs}/usr/lib/grub/i386-pc/boot_hybrid.img'; do
                if [ -f "$mbr" ]; then
                    GRUB_HYBRID_MBR="--grub2-mbr $mbr"
                    break
                fi
            done

            xorriso -as mkisofs -r -iso-level 3 -V "ISOFORGE_CUSTOM" -o '{output_iso}' \
                -J -joliet-long -l \
                $GRUB_HYBRID_MBR \
                -b boot/grub/i386-pc/eltorito.img -c boot.catalog \
                -no-emul-boot -boot-load-size 4 -boot-info-table --grub2-boot-info \
                -eltorito-alt-boot -e boot/grub/efi.img -no-emul-boot \
                -append_partition 2 0xef boot/grub/efi.img \
                -isohybrid-gpt-basdat .
        fi
        chown {os.getuid()}:{os.getgid()} '{output_iso}'
        echo "STATUS:Custom ISO ready at {output_iso}"
        """
        self.run_stream(script, progress_cb, log_cb, scale=(0.05, 0.95))

    def run_stream(self, bash_script: str, progress_cb, log_cb, scale=(0.0, 1.0), indeterminate=False):
        self._cancelled = False
        self.active_proc = subprocess.Popen(
            ["pkexec", "bash", "-c", bash_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True
        )
        pct_re = re.compile(r"^\s*(\d{1,3})%?\s*$")
        rsync_re = re.compile(r"\s+(\d{1,3})%\s+")
        status = "Working..."

        for raw in self.active_proc.stdout:
            if self._cancelled:
                break
            line = raw.strip()
            if not line:
                continue
            if line.startswith("STATUS:"):
                status = line.split("STATUS:", 1)[1]
                progress_cb(None if indeterminate else scale[0], status)
                log_cb(status)
                continue
            m = pct_re.match(line) or rsync_re.search(line)
            if m:
                pct = min(int(m.group(1)), 100)
                frac = scale[0] + (pct / 100.0) * (scale[1] - scale[0])
                progress_cb(frac, f"{status} ({pct}%)")
            else:
                if indeterminate:
                    progress_cb(None, status)
                log_cb(line)

        self.active_proc.wait()
        if self._cancelled:
            progress_cb(0.0, "Operation halted.")
        elif self.active_proc.returncode == 0:
            progress_cb(1.0, status)
        else:
            progress_cb(0.0, f"Stopped or failed (exit code {self.active_proc.returncode}).")

    def get_disk_usage(self) -> str:
        import subprocess
        try:
            out = subprocess.check_output(
                "du -shc /var/tmp/isoforge-* 2>/dev/null | tail -n 1 | awk '{print $1}'",
                shell=True,
                text=True,
            ).strip()
            return out if out else '0B'
        except Exception:
            return 'Unknown'

    def cleanup(self, progress_cb=None, log_cb=None):
        if progress_cb:
            progress_cb(None, 'Unmounting active layers and flushing temporary files...')
        script = (
            'set -e\n'
            f'pkill -9 -f "[q]emu-system-x86_64.*{self.root}" 2>/dev/null || true\n'
            f'pkill -9 -f "[s]ystemd-nspawn.*{self.root}" 2>/dev/null || true\n'
            'machinectl terminate rootfs 2>/dev/null || true\n'
            'for ws_dir in /var/tmp/isoforge-*; do\n'
            '    [ -d "$ws_dir" ] || continue\n'
            '    mount | awk -v p="$ws_dir" \'$3 ~ "^"p {print $3}\' | sort -r | while read -r mnt; do\n'
            '        umount -R "$mnt" 2>/dev/null || umount -l "$mnt" 2>/dev/null || true\n'
            '    done\n'
            '    rm -rf "$ws_dir"\n'
            'done\n'
            f'mkdir -p "{self.iso_mount}" "{self.iso_extract}" "{self.rootfs}" "{self.stage}"\n'
            f'chmod 755 "{self.root}"\n'
            'echo "STATUS:All temporary workspace files flushed cleanly."\n'
        )
        if progress_cb and log_cb:
            self.run_stream(script, progress_cb, log_cb, indeterminate=True)
        else:
            import subprocess
            subprocess.run(['pkexec', 'bash', '-c', script], check=True)

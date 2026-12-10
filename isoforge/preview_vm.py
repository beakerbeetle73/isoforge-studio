import os
import signal
import subprocess
from pathlib import Path
from .workspace import SafeWorkspace

class QemuPreviewRunner:
    def __init__(self, workspace: SafeWorkspace):
        self.ws = workspace
        self.vm_proc = None

    def stop(self):
        if self.vm_proc and self.vm_proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.vm_proc.pid), signal.SIGTERM)
            except Exception:
                self.vm_proc.terminate()

    def launch(self, ram_mb: int, cpus: int, progress_cb, log_cb):
        built_iso = Path.home() / "IsoForge-Custom.iso"
        if not built_iso.exists() or built_iso.stat().st_size < 100_000_000:
            progress_cb(0.0, "Build the final ISO first (Step 1 above), then test it in QEMU.")
            log_cb(f"No built ISO found at {built_iso}. Click 'Build Final ISO' first.")
            return

        accel_args = (
            ["-machine", "q35", "-enable-kvm", "-cpu", "host"]
            if os.access("/dev/kvm", os.R_OK | os.W_OK)
            else ["-machine", "q35", "-accel", "tcg"]
        )

        progress_cb(None, f"Booting {built_iso.name} in QEMU ({ram_mb} MB RAM, {cpus} vCPUs)...")
        log_cb(f"Launching QEMU CD-ROM boot for {built_iso} ({built_iso.stat().st_size / (1024**3):.2f} GB)...")

        ovmf_candidates = [
            "/usr/share/OVMF/OVMF_CODE_4M.fd",
            "/usr/share/OVMF/OVMF_CODE.fd",
            "/usr/share/edk2/ovmf/OVMF_CODE.fd",
            "/usr/share/qemu/OVMF.fd",
        ]
        ovmf_args = []
        for fw in ovmf_candidates:
            if os.path.exists(fw):
                ovmf_args = ["-drive", f"if=pflash,format=raw,readonly=on,file={fw}"]
                log_cb(f"Using UEFI firmware: {fw}")
                break

        cmd = [
            "qemu-system-x86_64",
            *accel_args,
            *ovmf_args,
            "-m", str(ram_mb),
            "-smp", str(cpus),
            "-device", "virtio-vga",
            "-display", "gtk",
            "-serial", "stdio",
            "-netdev", "user,id=net0",
            "-device", "virtio-net-pci,netdev=net0",
            "-drive", f"file={built_iso},media=cdrom,readonly=on",
            "-boot", "order=d"
        ]
        self._run_qemu(cmd, progress_cb, log_cb)

    def _run_qemu(self, cmd: list[str], progress_cb, log_cb):
        try:
            self.vm_proc = subprocess.Popen(
                cmd,
                start_new_session=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True
            )
            if self.vm_proc.stdout:
                for line in self.vm_proc.stdout:
                    log_cb(line.rstrip())
            rc = self.vm_proc.wait()
            if rc != 0:
                progress_cb(0.0, f"QEMU exited with code {rc}. Check Technical Output Details.")
            else:
                progress_cb(1.0, "QEMU ISO test closed.")
        except FileNotFoundError:
            progress_cb(0.0, "Error: qemu-system-x86_64 is not installed on the host.")

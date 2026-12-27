"""Video converts on the machine's graphics chip: Quick Sync on Intel and VA-API on AMD. host-check.sh
finds the chip's render node, and Jellyfin's settings follow the chip behind QSV_DEVICE."""
import re
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST_CHECK = (ROOT / "scripts/host-check.sh").read_text()
HELPERS = "".join(re.search(rf"^{name}\(\) .*\n", HOST_CHECK, re.M).group(0) for name in ("ok", "warn", "info"))
FIND = HOST_CHECK[HOST_CHECK.index('render="" chip=""'):HOST_CHECK.index("if [[ -f /etc/modprobe.d/homeserver-i915.conf ]]")]
media = runpy.run_path(str(ROOT / "scripts/media-init.py"))
INTEL, AMD, NVIDIA = "0x8086", "0x1002", "0x10de"


class Machine:
    """A folder that stands for /dev/dri and /sys: one render node per (PCI address, vendor)."""
    def __init__(self, test, *chips):
        self.root = Path(tempfile.mkdtemp()).resolve()
        test.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        (self.root / "dri/by-path").mkdir(parents=True)
        for number, (address, vendor) in enumerate(chips, 128):
            (self.root / f"dri/renderD{number}").touch()
            (self.root / f"dri/by-path/pci-{address}-render").symlink_to(f"../renderD{number}")
            for folder in (f"pci/{address}", f"drm/renderD{number}/device"):
                (self.root / folder).mkdir(parents=True)
                (self.root / folder / "vendor").write_text(vendor + "\n")

    def node(self, address):
        return str(self.root / f"dri/by-path/pci-{address}-render")


class FindTheChipTests(unittest.TestCase):
    def found(self, *chips):
        machine = Machine(self, *chips)
        script = (f"set -uo pipefail\n{HELPERS}getent() {{ echo render:x:993:; }}\n"
                  f"dri={machine.root}/dri/by-path pci={machine.root}/pci\n{FIND}")
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return re.sub(r"\x1b\[\d+m", "", r.stdout).replace(str(machine.root), ""), machine

    def test_an_intel_chip_is_named_with_quick_sync(self):
        out, _ = self.found(("0000:00:02.0", INTEL))
        self.assertEqual(out, "  ok    Intel (Quick Sync) render node: /dri/by-path/pci-0000:00:02.0-render\n"
                              "        QSV_DEVICE=/dri/by-path/pci-0000:00:02.0-render\n        RENDER_GID=993\n")

    def test_an_amd_chip_is_named_with_va_api(self):
        out, _ = self.found(("0000:c6:00.0", AMD))
        self.assertEqual(out, "  ok    AMD (VA-API) render node: /dri/by-path/pci-0000:c6:00.0-render\n"
                              "        QSV_DEVICE=/dri/by-path/pci-0000:c6:00.0-render\n        RENDER_GID=993\n")

    def test_an_nvidia_card_is_passed_over_for_the_chip_beside_it(self):
        out, _ = self.found(("0000:01:00.0", NVIDIA), ("0000:c6:00.0", AMD))
        self.assertIn("QSV_DEVICE=/dri/by-path/pci-0000:c6:00.0-render\n", out)
        out, _ = self.found(("0000:00:02.0", INTEL), ("0000:01:00.0", NVIDIA))
        self.assertIn("QSV_DEVICE=/dri/by-path/pci-0000:00:02.0-render\n", out)

    def test_no_chip_or_only_nvidia_says_videos_convert_on_the_cpu(self):
        for chips in ((), (("0000:01:00.0", NVIDIA),)):
            with self.subTest(chips=chips):
                out, _ = self.found(*chips)
                self.assertEqual(out, "  warn  No Intel or AMD graphics chip: videos convert on the CPU "
                                      "(check the BIOS, or the CPU is an 'F' model)\n")


class JellyfinSettingsTests(unittest.TestCase):
    SHARED = {"EnableHardwareEncoding": True, "EnableDecodingColorDepth10Hevc": True, "EnableDecodingColorDepth10Vp9": True,
              "EnableTonemapping": True, "EnableThrottling": True, "EnableSegmentDeletion": True}

    def settings(self, address, vendor):
        machine = Machine(self, (address, vendor))
        return media["transcoding"]({"QSV_DEVICE": machine.node(address)}, str(machine.root / "drm")), machine.node(address)

    def test_intel_keeps_quick_sync_as_it_was(self):
        done, node = self.settings("0000:00:02.0", INTEL)
        self.assertEqual(done, self.SHARED | {
            "HardwareAccelerationType": "qsv", "QsvDevice": node, "VaapiDevice": node,
            "EnableIntelLowPowerH264HwEncoder": True, "EnableIntelLowPowerHevcHwEncoder": True,
            "HardwareDecodingCodecs": ["h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9", "av1"],
            "EnableDecodingColorDepth10HevcRext": True, "EnableDecodingColorDepth12HevcRext": True})

    def test_amd_uses_va_api_with_no_intel_only_setting(self):
        done, node = self.settings("0000:c6:00.0", AMD)
        self.assertEqual(done, self.SHARED | {"HardwareAccelerationType": "vaapi", "VaapiDevice": node,
                                              "HardwareDecodingCodecs": ["h264", "hevc", "vp9", "av1"]})
        self.assertFalse([key for key in done if "Intel" in key or "Qsv" in key or "Av1Encoding" in key])

    def test_a_node_whose_chip_cannot_be_read_is_intel_as_before(self):
        machine = Machine(self, ("0000:00:02.0", INTEL))
        done = media["transcoding"]({"QSV_DEVICE": machine.node("0000:00:02.0")}, str(machine.root / "missing"))
        self.assertEqual(done["HardwareAccelerationType"], "qsv")

    def test_without_the_device_jellyfin_is_left_alone(self):
        for env in ({}, {"QSV_DEVICE": ""}, {"QSV_DEVICE": "/nowhere/renderD128"}):
            self.assertEqual(media["transcoding"](env), {})

    def test_a_jellyfin_moved_from_another_machine_follows_the_new_chip(self):
        moved, here = media["moved_chip"], str(ROOT)
        intel, amd = {"HardwareAccelerationType": "qsv"}, {"HardwareAccelerationType": "vaapi"}
        self.assertTrue(moved({"HardwareAccelerationType": "qsv", "QsvDevice": "/nowhere/renderD128"}, amd))
        self.assertTrue(moved({"HardwareAccelerationType": "qsv", "QsvDevice": here}, amd))
        self.assertTrue(moved({"HardwareAccelerationType": "vaapi", "VaapiDevice": "/nowhere/renderD128"}, intel))
        # The same machine, a choice of the owner's (VA-API on Intel, no hardware) and no chip: left alone.
        self.assertFalse(moved({"HardwareAccelerationType": "qsv", "QsvDevice": here}, intel))
        self.assertFalse(moved({"HardwareAccelerationType": "vaapi", "VaapiDevice": here}, intel))
        self.assertFalse(moved({"HardwareAccelerationType": "none"}, amd))
        self.assertFalse(moved({"HardwareAccelerationType": "qsv", "QsvDevice": "/nowhere/renderD128"}, {}))


if __name__ == "__main__":
    unittest.main()

"""Video converts on the machine's graphics chip: Quick Sync on Intel and VA-API on AMD. host-check.sh
finds the chip's render node, and Jellyfin's settings follow the chip behind QSV_DEVICE."""
import contextlib
import io
import re
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOST_CHECK = (ROOT / "scripts/host-check.sh").read_text()
HELPERS = "".join(re.search(rf"^{name}\(\) .*\n", HOST_CHECK, re.M).group(0) for name in ("ok", "warn", "info"))
FIND = HOST_CHECK[HOST_CHECK.index('render="" chip=""'):HOST_CHECK.index("if [[ -f /etc/modprobe.d/homeserver-i915.conf ]]")]
media = runpy.run_path(str(ROOT / "scripts/media-init.py"))
# What vainfo says each chip decodes, shortened: an 8th generation Intel has no AV1 and no HEVC range extensions.
COFFEE_LAKE = ["MPEG2Main", "H264High", "VC1Advanced", "VP8Version0_3", "HEVCMain", "HEVCMain10", "VP9Profile0", "VP9Profile2"]
RAPTOR_LAKE = COFFEE_LAKE + ["HEVCMain422_10", "HEVCMain444", "HEVCMain444_10",
                             "HEVCMain12", "HEVCMain422_12", "HEVCMain444_12", "AV1Profile0"]
RADEON = ["H264High", "HEVCMain", "HEVCMain10", "VP9Profile0", "VP9Profile2", "AV1Profile0"]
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
    SHARED = {"EnableHardwareEncoding": True, "EnableTonemapping": True, "EnableThrottling": True, "EnableSegmentDeletion": True,
              "EnableDecodingColorDepth10Hevc": True, "EnableDecodingColorDepth10Vp9": True}

    def chip(self, *profiles):
        """Stand in for the chip's answer: it decodes profiles, and encodes H.264 and AV1."""
        lines = [f"      VAProfile{name:<16}:\tVAEntrypointVLD" for name in profiles]
        lines += [f"      VAProfile{name:<16}:\tVAEntrypointEncSliceLP" for name in ("H264High", "AV1Profile0")] if profiles else []
        run = mock.patch.object(media["decodes"].__globals__["subprocess"], "run", return_value=subprocess.CompletedProcess(
            [], 0 if profiles else 3, "\n".join(lines), ""))
        self.addCleanup(run.stop)
        return run.start()

    def settings(self, address, vendor, profiles):
        machine = Machine(self, (address, vendor))
        self.chip(*profiles)
        done = media["transcoding"]({"QSV_DEVICE": machine.node(address)}, str(machine.root / "drm"))
        mock.patch.stopall()
        return done, machine.node(address)

    def test_an_intel_chip_uses_quick_sync_for_what_it_decodes(self):
        for profiles, more, deep in ((COFFEE_LAKE, [], False), (RAPTOR_LAKE, ["av1"], True)):
            with self.subTest(av1=deep):
                done, node = self.settings("0000:00:02.0", INTEL, profiles)
                self.assertEqual(done, self.SHARED | {
                    "HardwareAccelerationType": "qsv", "QsvDevice": node, "VaapiDevice": node,
                    "EnableIntelLowPowerH264HwEncoder": True, "EnableIntelLowPowerHevcHwEncoder": True,
                    "HardwareDecodingCodecs": ["h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9", *more],
                    "EnableDecodingColorDepth10HevcRext": deep, "EnableDecodingColorDepth12HevcRext": deep})

    def test_amd_uses_va_api_with_no_intel_only_setting(self):
        done, node = self.settings("0000:c6:00.0", AMD, RADEON)
        self.assertEqual(done, self.SHARED | {"HardwareAccelerationType": "vaapi", "VaapiDevice": node,
                                              "HardwareDecodingCodecs": ["h264", "hevc", "vp9", "av1"],
                                              "EnableDecodingColorDepth10HevcRext": False,
                                              "EnableDecodingColorDepth12HevcRext": False})
        self.assertFalse([key for key in done if "Intel" in key or "Qsv" in key or "Av1Encoding" in key])

    def test_half_of_the_hevc_range_extensions_is_not_enough(self):
        # Jellyfin has one switch for 4:2:2 and 4:4:4: on, it sends the chip both.
        done, _ = self.settings("0000:c6:00.0", AMD, RADEON + ["HEVCMain422_10", "HEVCMain12"])
        self.assertFalse(done["EnableDecodingColorDepth10HevcRext"] or done["EnableDecodingColorDepth12HevcRext"])

    def test_a_chip_that_does_not_answer_gets_the_common_formats_and_says_so(self):
        for address, vendor in (("0000:00:02.0", INTEL), ("0000:c6:00.0", AMD)):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                done, node = self.settings(address, vendor, [])
            self.assertEqual(done, done | self.SHARED | {
                "HardwareDecodingCodecs": ["h264", "hevc", "vp9"],
                "EnableDecodingColorDepth10HevcRext": False, "EnableDecodingColorDepth12HevcRext": False})
            self.assertIn(f"vainfo --display drm --device {node}", said.getvalue())

    def follow(self, profiles, saved):
        """What follow_chip saves in a Jellyfin with these settings, on an Intel that decodes profiles."""
        machine = Machine(self, ("0000:00:02.0", INTEL))
        node = machine.node("0000:00:02.0")
        saved = {"HardwareAccelerationType": "qsv", "QsvDevice": node, "EncoderPreset": "veryfast"} | saved
        asked, sent = self.chip(*profiles), []

        def request(method, url, body=None, headers=None):
            if method == "POST":
                sent.append(body)
            return dict(saved)
        with mock.patch.dict(media["follow_chip"].__globals__, request=request), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            media["follow_chip"]("http://jellyfin", {"JELLYFIN_API_KEY": "k", "QSV_DEVICE": node})
        self.assertEqual(asked.call_args.args[0], ["docker", "exec", "jellyfin", "/usr/lib/jellyfin-ffmpeg/vainfo",
                                                   "--display", "drm", "--device", node])
        mock.patch.stopall()
        return saved, sent

    def test_running_it_again_puts_an_old_install_right(self):
        old = {"HardwareDecodingCodecs": ["h264", "hevc", "av1"], "EnableDecodingColorDepth10HevcRext": True}
        saved, sent = self.follow(COFFEE_LAKE, old)
        self.assertEqual(sent, [saved | {"HardwareDecodingCodecs": ["h264", "hevc"], "EnableDecodingColorDepth10HevcRext": False}])
        self.assertEqual(self.follow(COFFEE_LAKE, sent[0])[1], [])
        self.assertEqual(self.follow([], old)[1], [])  # no answer: nothing is taken away

    def test_a_moved_jellyfin_does_not_keep_the_other_chips_formats(self):
        old = {"QsvDevice": "/nowhere/renderD128", "HardwareDecodingCodecs": ["vc1", "av1"], "EnableDecodingColorDepth12HevcRext": True}
        for profiles, codecs in ((COFFEE_LAKE, ["h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9"]), ([], ["h264", "hevc", "vp9"])):
            _, sent = self.follow(profiles, old)
            self.assertEqual([(s["HardwareDecodingCodecs"], s["EnableDecodingColorDepth12HevcRext"]) for s in sent], [(codecs, False)])

    def test_a_node_whose_chip_cannot_be_read_is_intel_as_before(self):
        machine = Machine(self, ("0000:00:02.0", INTEL))
        self.chip(*COFFEE_LAKE)
        done = media["transcoding"]({"QSV_DEVICE": machine.node("0000:00:02.0")}, str(machine.root / "missing"))
        mock.patch.stopall()
        self.assertEqual(done["HardwareAccelerationType"], "qsv")

    def test_a_jellyfin_already_set_up_drops_only_what_the_chip_lacks(self):
        wanted, _ = self.settings("0000:00:02.0", INTEL, COFFEE_LAKE)
        before = {"HardwareAccelerationType": "qsv", "HardwareDecodingCodecs": ["h264", "vp9", "av1"],
                  "EnableDecodingColorDepth10Hevc": False, "EnableDecodingColorDepth12HevcRext": True}
        fixed = media["beyond_chip"](before, wanted)
        # HEVC and its 10 bits were the owner's to turn off: they stay off.
        self.assertEqual(fixed, {"HardwareDecodingCodecs": ["h264", "vp9"], "EnableDecodingColorDepth12HevcRext": False})
        self.assertEqual(media["beyond_chip"](before | fixed, wanted), {})
        for saved, now in ((before, {}), (before | {"HardwareAccelerationType": "none"}, wanted)):
            self.assertEqual(media["beyond_chip"](saved, now), {})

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

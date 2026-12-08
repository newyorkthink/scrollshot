#!/usr/bin/env python3
"""Tests for lazy startup optimization and universal X11 clipboard modes."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import clipboard_export
import scrollshot
import scrollshot_app


class StartupOptimizationTests(unittest.TestCase):
    """Verify selection startup stays free of cv2 and matches baseline pixel output."""

    def test_importing_scrollshot_app_does_not_load_cv2(self) -> None:
        code = (
            f"import sys; sys.path.insert(0, {str(SRC)!r}); "
            "import scrollshot_app; "
            "parser = scrollshot_app.core.build_parser(); "
            "args = parser.parse_args(['--copy-only', '--scroll-up']); "
            "assert args.clipboard_mode == 'copy-only'; "
            "assert args.scroll_up is True; "
            "assert 'cv2' not in sys.modules, 'cv2 should stay lazily loaded'"
        )
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            msg=f"stdout={completed.stdout}\nstderr={completed.stderr}",
        )

    def test_lut_selection_preview_matches_float_formula_for_all_bytes(self) -> None:
        ramp = np.arange(256, dtype=np.uint8).reshape(16, 16, 1)
        frame = np.repeat(ramp, 3, axis=2)
        expected = np.clip(
            frame.astype(np.float32) * scrollshot.SELECTION_PREVIEW_BRIGHTNESS,
            0,
            255,
        ).astype(np.uint8)
        actual = scrollshot.build_selection_preview(frame)
        np.testing.assert_array_equal(actual, expected)

    def test_pure_numpy_frame_to_ppm_matches_opencv_rgb(self) -> None:
        rng = np.random.default_rng(42)
        frame = rng.integers(0, 256, size=(24, 32, 3), dtype=np.uint8)
        expected_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        expected_ppm = b"P6\n32 24\n255\n" + expected_rgb.tobytes()
        self.assertEqual(scrollshot.frame_to_ppm(frame), expected_ppm)


class ClipboardCliAndExportTests(unittest.TestCase):
    """Verify --no-copy / --copy / --copy-only CLI semantics and X11 export."""

    def test_clipboard_cli_modes_and_conflicts(self) -> None:
        parser = scrollshot_app.core.build_parser()

        default_args = parser.parse_args([])
        self.assertEqual(default_args.clipboard_mode, "none")

        no_copy_args = parser.parse_args(["--no-copy"])
        self.assertEqual(no_copy_args.clipboard_mode, "none")

        copy_args = parser.parse_args(["--copy"])
        self.assertEqual(copy_args.clipboard_mode, "copy")

        copy_only_args = parser.parse_args(["--scroll-up", "--copy-only"])
        self.assertEqual(copy_only_args.clipboard_mode, "copy-only")
        self.assertTrue(copy_only_args.scroll_up)

        with self.assertRaises(SystemExit):
            parser.parse_args(["--copy", "--copy-only"])

        bad_args = parser.parse_args(["--copy-only", "--output", "/tmp/a.png"])
        with self.assertRaises(SystemExit):
            scrollshot_app.core.validate_arguments(parser, bad_args)

    def test_xclip_primary_uses_devnull_streams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\n")

            fake_run = mock.Mock(return_value=subprocess.CompletedProcess([], 0))
            with (
                mock.patch.object(
                    clipboard_export,
                    "_find_executable",
                    side_effect=lambda name, *_args: "/usr/bin/xclip"
                    if name == "xclip"
                    else None,
                ),
                mock.patch.object(clipboard_export.subprocess, "run", fake_run),
            ):
                ok = clipboard_export.copy_png_to_clipboard(
                    png,
                    environment={"DISPLAY": ":0", "PATH": "/usr/bin"},
                )

            self.assertTrue(ok)
            fake_run.assert_called_once()
            cmd = fake_run.call_args.args[0]
            self.assertEqual(
                cmd,
                [
                    "/usr/bin/xclip",
                    "-selection",
                    "clipboard",
                    "-t",
                    "image/png",
                    "-i",
                    str(png),
                ],
            )
            self.assertEqual(fake_run.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(fake_run.call_args.kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(fake_run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_copyq_fallback_when_xclip_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            png.write_bytes(b"\x89PNG-test")

            fake_run = mock.Mock(return_value=subprocess.CompletedProcess([], 0))
            with (
                mock.patch.object(
                    clipboard_export,
                    "_find_executable",
                    side_effect=lambda name, *_args: "/usr/bin/copyq"
                    if name == "copyq"
                    else None,
                ),
                mock.patch.object(clipboard_export.subprocess, "run", fake_run),
            ):
                ok = clipboard_export.copy_png_to_clipboard(
                    png,
                    environment={"DISPLAY": ":0", "PATH": "/usr/bin"},
                )

            self.assertTrue(ok)
            self.assertEqual(fake_run.call_count, 2)
            self.assertEqual(
                fake_run.call_args_list[0].args[0],
                ["/usr/bin/copyq", "write", "image/png", "-"],
            )
            self.assertEqual(fake_run.call_args_list[0].kwargs["input"], b"\x89PNG-test")
            self.assertEqual(
                fake_run.call_args_list[1].args[0],
                ["/usr/bin/copyq", "select", "0"],
            )

    def test_copy_only_deletes_temp_file_on_success(self) -> None:
        parser = scrollshot_app.core.build_parser()
        args = parser.parse_args(["--geometry", "0,0,100,100", "--copy-only"])

        captured_paths: list[Path] = []

        def fake_runner(run_args):
            out = Path(run_args.output)
            out.write_bytes(b"fake-png")
            captured_paths.append(out)
            return out, 2, 200

        notifications: list[str] = []
        with (
            mock.patch.object(
                scrollshot_app, "_ensure_capture_pipeline", return_value=fake_runner
            ),
            mock.patch.object(scrollshot_app, "copy_png_to_clipboard", return_value=True),
            mock.patch.object(
                scrollshot_app,
                "_send_notification",
                side_effect=lambda msg, **_kw: notifications.append(msg),
            ),
        ):
            output, frames, height = scrollshot_app._run_capture_with_notification(args)

        self.assertIsNone(output)
        self.assertEqual((frames, height), (2, 200))
        self.assertEqual(notifications, ["Copied to clipboard"])
        self.assertEqual(len(captured_paths), 1)
        self.assertFalse(captured_paths[0].exists())

    def test_copy_only_falls_back_to_saving_when_clipboard_fails(self) -> None:
        parser = scrollshot_app.core.build_parser()
        args = parser.parse_args(["--geometry", "0,0,100,100", "--copy-only"])

        with tempfile.TemporaryDirectory() as tmp:
            fallback_target = Path(tmp) / "Pictures" / "scrollshot-fallback.png"

            def fake_runner(run_args):
                out = Path(run_args.output)
                out.write_bytes(b"fake-png-fallback")
                return out, 3, 300

            notifications: list[str] = []
            with (
                mock.patch.object(
                    scrollshot_app, "_ensure_capture_pipeline", return_value=fake_runner
                ),
                mock.patch.object(
                    scrollshot_app, "copy_png_to_clipboard", return_value=False
                ),
                mock.patch.object(
                    scrollshot_app.core,
                    "default_output_path",
                    return_value=fallback_target,
                ),
                mock.patch.object(
                    scrollshot_app,
                    "_send_notification",
                    side_effect=lambda msg, **_kw: notifications.append(msg),
                ),
            ):
                output, frames, height = scrollshot_app._run_capture_with_notification(
                    args
                )

            self.assertEqual(output, fallback_target.resolve())
            self.assertEqual((frames, height), (3, 300))
            self.assertTrue(fallback_target.is_file())
            self.assertEqual(fallback_target.read_bytes(), b"fake-png-fallback")
            self.assertIn("Clipboard unavailable; saved:", notifications[0])


if __name__ == "__main__":
    unittest.main()

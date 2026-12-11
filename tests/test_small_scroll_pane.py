#!/usr/bin/env python3
"""Regression tests for small embedded scroll panes with static headers/footers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import capture_runtime
import scrollshot
from fallback_match import create_fallback_estimator
from resilient_stitch import create_resilient_stitcher
from structural_match import create_structural_estimator


def _build_small_list_frames(
    shifts: list[int],
    *,
    width: int = 300,
    header_height: int = 50,
    box_height: int = 108,
    footer_height: int = 30,
) -> list[np.ndarray]:
    """Build synthetic frames mimicking a short list box above a colorful taskbar."""

    total_content = box_height + sum(shifts) + 40
    content = np.full((total_content, width, 3), 24, dtype=np.uint8)
    labels = [
        "WeCom",
        "CrossOver HTML Engine",
        "Rich Edit 2.0",
        "Rich Edit 4.1 (Msftedit.dll)",
        "msls31",
        "Source Han Sans SC",
        "TrueType: Andale Mono",
        "TrueType: Arial",
        "TrueType: Arial Black",
        "TrueType: Comic Sans MS",
        "TrueType: Courier New",
        "TrueType: Georgia",
        "TrueType: Impact",
        "TrueType: Times New Roman",
        "TrueType: Trebuchet MS",
        "TrueType: Verdana",
        "TrueType: Webdings",
        "Wine Mono",
    ]
    for index, label in enumerate(labels):
        y = 18 + index * 22
        if y >= total_content - 4:
            break
        cv2.putText(
            content,
            label,
            (18, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (225, 225, 225),
            1,
            cv2.LINE_AA,
        )

    header = np.full((header_height, width, 3), 18, dtype=np.uint8)
    cv2.putText(
        header,
        "Installed Software",
        (16, 34),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (235, 235, 235),
        1,
        cv2.LINE_AA,
    )

    footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
    for icon_index in range(10):
        x = 8 + icon_index * 28
        color = (
            (icon_index * 67) % 255,
            (icon_index * 113 + 80) % 255,
            (icon_index * 151 + 40) % 255,
        )
        cv2.rectangle(footer, (x, 6), (x + 20, footer_height - 4), color, -1)

    frames: list[np.ndarray] = []
    offset = 0
    for step in [0, *shifts]:
        offset += step
        frame = np.vstack(
            [
                header,
                content[offset : offset + box_height],
                footer,
            ]
        )
        frames.append(frame)
    return frames


class SmallScrollPaneTests(unittest.TestCase):
    def test_matches_and_stitches_small_pane_above_static_footer(self) -> None:
        shifts = [66, 66, 44]
        frames = _build_small_list_frames(shifts)
        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)

        matches = []
        for previous, current, expected_shift in zip(frames, frames[1:], shifts):
            match = estimator(previous, current, min_overlap=80)
            self.assertIsNotNone(match)
            assert match is not None
            self.assertLessEqual(abs(match.shift - expected_shift), 2)
            matches.append(match)

        stitched = stitcher(frames, matches)
        expected_height = frames[0].shape[0] + sum(match.shift for match in matches)
        self.assertEqual(stitched.shape[0], expected_height)
        self.assertEqual(stitched.shape[1], frames[0].shape[1])

    def test_effective_scroll_ticks_adapts_to_short_regions(self) -> None:
        self.assertEqual(capture_runtime._effective_scroll_ticks(3, 188), 1)
        self.assertEqual(capture_runtime._effective_scroll_ticks(5, 279), 1)
        self.assertEqual(capture_runtime._effective_scroll_ticks(3, 320), 2)
        self.assertEqual(capture_runtime._effective_scroll_ticks(1, 320), 1)
        self.assertEqual(capture_runtime._effective_scroll_ticks(3, 600), 3)

    def test_runtime_drops_to_single_tick_when_detected_band_is_small(self) -> None:
        sequence = [
            np.zeros((500, 300, 3), dtype=np.uint8),
            np.ones((500, 300, 3), dtype=np.uint8),
            np.full((500, 300, 3), 2, dtype=np.uint8),
            np.full((500, 300, 3), 2, dtype=np.uint8),
            np.full((500, 300, 3), 2, dtype=np.uint8),
            np.full((500, 300, 3), 2, dtype=np.uint8),
        ]
        recorded_ticks: list[int] = []

        class Controller:
            def __init__(self) -> None:
                self.index = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                recorded_ticks.append(int(ticks))

            def capture(self, _region):
                frame = sequence[min(self.index, len(sequence) - 1)]
                self.index += 1
                return frame

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        small_band_match = SimpleNamespace(shift=24, content_top=350, content_bottom=458)
        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-small-band.png"),
            X11Controller=Controller,
            frames_are_stable=lambda a, b: np.array_equal(a, b),
            estimate_vertical_shift=lambda a, b, **_kwargs: (
                small_band_match if not np.array_equal(a, b) else None
            ),
            stitch_frames=lambda frames, _matches: np.zeros(
                (frames[0].shape[0] + 48, frames[0].shape[1], 3),
                dtype=np.uint8,
            ),
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=300, height=500),
            min_overlap=80,
            output=Path("/tmp/scrollshot-small-band.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=10,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            runner(args)

        self.assertGreaterEqual(len(recorded_ticks), 2)
        self.assertEqual(recorded_ticks[0], 3)
        self.assertEqual(recorded_ticks[1], 1)


    def test_tall_region_with_small_pane_rewinds_after_first_step_overshoot(self) -> None:
        """500px selection containing a 108px pane scrolling 66px/tick must rewind and stitch."""

        width = 300
        header_height = 350
        box_height = 108
        footer_height = 42
        tick_pixels = 66
        max_offset = tick_pixels * 4
        total_content = box_height + max_offset + 40

        content = np.full((total_content, width, 3), 24, dtype=np.uint8)
        distinct_labels = [
            "WeCom",
            "CrossOver HTML Engine",
            "Rich Edit 2.0",
            "Msftedit.dll 4.1",
            "msls31",
            "Source Han Sans SC",
            "Andale Mono",
            "Arial",
            "Arial Black",
            "Comic Sans MS",
            "Courier New",
            "Georgia",
            "Impact",
            "Times New Roman",
            "Trebuchet MS",
            "Verdana",
            "Webdings",
            "Wine Mono",
        ]
        rng = np.random.default_rng(7)
        y_cursor = 14
        for index, label in enumerate(distinct_labels):
            row_h = 18 + int(rng.integers(0, 12))
            if y_cursor + row_h >= total_content:
                break
            bar_x = 12 + int(rng.integers(0, 140))
            bar_w = 40 + int(rng.integers(20, 110))
            color = tuple(int(v) for v in rng.integers(80, 240, size=3))
            cv2.rectangle(
                content,
                (bar_x, y_cursor),
                (min(width - 12, bar_x + bar_w), y_cursor + row_h - 4),
                color,
                -1,
            )
            cv2.putText(
                content,
                label,
                (16, y_cursor + 12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.44,
                (20, 20, 20),
                1,
                cv2.LINE_AA,
            )
            y_cursor += row_h

        header = np.full((header_height, width, 3), 18, dtype=np.uint8)
        cv2.putText(
            header,
            "Bottle Details",
            (16, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (235, 235, 235),
            1,
            cv2.LINE_AA,
        )
        footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
        for icon_index in range(10):
            x = 8 + icon_index * 28
            cv2.rectangle(
                footer,
                (x, 8),
                (x + 20, footer_height - 6),
                ((icon_index * 67) % 255, (icon_index * 113 + 80) % 255, 190),
                -1,
            )

        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.offset = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))
                self.offset = min(max_offset, self.offset + int(ticks) * tick_pixels)

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))
                self.offset = max(0, self.offset - int(ticks) * tick_pixels)

            def capture(self, _region):
                return np.vstack(
                    [
                        header,
                        content[self.offset : self.offset + box_height],
                        footer,
                    ]
                )

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)
        captured: dict[str, int] = {}

        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-overshoot.png"),
            X11Controller=Controller,
            frames_are_stable=scrollshot.frames_are_stable,
            detect_motion_band=scrollshot.detect_motion_band,
            estimate_vertical_shift=estimator,
            stitch_frames=stitcher,
            save_png=lambda _path, image: captured.update(height=int(image.shape[0])),
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=width, height=500),
            min_overlap=80,
            output=Path("/tmp/scrollshot-overshoot.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=12,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, stitched_height = runner(args)

        self.assertEqual(scroll_log[0], ("down", 3))
        self.assertIn(("up", 3), scroll_log)
        self.assertEqual(frame_count, 5)
        self.assertLessEqual(abs(stitched_height - (500 + max_offset)), 6)
        self.assertEqual(captured["height"], stitched_height)

    def test_800px_region_with_108px_pane_detects_and_rewinds(self) -> None:
        """800px selection containing a 108px pane must still detect band, rewind, and stitch."""

        width = 300
        header_height = 650
        box_height = 108
        footer_height = 42
        tick_pixels = 66
        max_offset = tick_pixels * 4
        total_content = box_height + max_offset + 40

        content = np.full((total_content, width, 3), 24, dtype=np.uint8)
        distinct_labels = [
            "WeCom",
            "CrossOver HTML Engine",
            "Rich Edit 2.0",
            "Msftedit.dll 4.1",
            "msls31",
            "Source Han Sans SC",
            "Andale Mono",
            "Arial",
            "Arial Black",
            "Comic Sans MS",
            "Courier New",
            "Georgia",
            "Impact",
            "Times New Roman",
            "Trebuchet MS",
            "Verdana",
            "Webdings",
            "Wine Mono",
        ]
        rng = np.random.default_rng(7)
        y_cursor = 14
        for label in distinct_labels:
            row_h = 18 + int(rng.integers(0, 12))
            if y_cursor + row_h >= total_content:
                break
            bar_x = 12 + int(rng.integers(0, 140))
            bar_w = 40 + int(rng.integers(20, 110))
            color = tuple(int(v) for v in rng.integers(80, 240, size=3))
            cv2.rectangle(
                content,
                (bar_x, y_cursor),
                (min(width - 12, bar_x + bar_w), y_cursor + row_h - 4),
                color,
                -1,
            )
            cv2.putText(
                content,
                label,
                (16, y_cursor + 12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.44,
                (20, 20, 20),
                1,
                cv2.LINE_AA,
            )
            y_cursor += row_h

        header = np.full((header_height, width, 3), 18, dtype=np.uint8)
        footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.offset = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))
                self.offset = min(max_offset, self.offset + int(ticks) * tick_pixels)

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))
                self.offset = max(0, self.offset - int(ticks) * tick_pixels)

            def capture(self, _region):
                return np.vstack(
                    [
                        header,
                        content[self.offset : self.offset + box_height],
                        footer,
                    ]
                )

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)

        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-800px.png"),
            X11Controller=Controller,
            frames_are_stable=scrollshot.frames_are_stable,
            detect_motion_band=scrollshot.detect_motion_band,
            estimate_vertical_shift=estimator,
            stitch_frames=stitcher,
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=width, height=800),
            min_overlap=80,
            output=Path("/tmp/scrollshot-800px.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=12,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, stitched_height = runner(args)

        self.assertEqual(scroll_log[0], ("down", 3))
        self.assertIn(("up", 3), scroll_log)
        self.assertEqual(frame_count, 5)
        self.assertLessEqual(abs(stitched_height - (800 + max_offset)), 6)

    def test_scroll_up_mode_preserves_original_single_tick_recovery(self) -> None:
        """--scroll-up must not suppress baseline recovery when a short band misses once."""

        frame0 = np.zeros((500, 300, 3), dtype=np.uint8)
        frame1 = np.ones((500, 300, 3), dtype=np.uint8)
        frame2 = np.full((500, 300, 3), 2, dtype=np.uint8)
        sequence = [frame0, frame1, frame1, frame1, frame2, frame2, frame2, frame2]
        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.index = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))

            def capture(self, _region):
                frame = sequence[min(self.index, len(sequence) - 1)]
                self.index += 1
                return frame

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        recovered_match = SimpleNamespace(shift=24, content_top=350, content_bottom=458)
        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-up-recovery.png"),
            X11Controller=Controller,
            frames_are_stable=lambda a, b: np.array_equal(a, b),
            detect_motion_band=lambda _a, _b: (350, 458),
            estimate_vertical_shift=lambda _a, b, **_kwargs: (
                recovered_match if np.array_equal(b, frame2) else None
            ),
            stitch_frames=lambda frames, _matches: np.zeros(
                (frames[0].shape[0] + 24, frames[0].shape[1], 3),
                dtype=np.uint8,
            ),
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=300, height=500),
            min_overlap=80,
            output=Path("/tmp/scrollshot-up-recovery.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=10,
            stable_rounds=2,
            match_threshold=0.68,
            scroll_up=True,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, _height = runner(args)

        self.assertNotIn(("up", 3), scroll_log)
        self.assertIn(("down", 1), scroll_log)
        self.assertEqual(frame_count, 2)

    def test_800px_sparse_text_list_rewinds_past_periodic_false_match(self) -> None:
        """800px selection with a 108px sparse text list must rewind even if structural match fires."""

        width = 300
        header_height = 650
        box_height = 108
        footer_height = 42
        tick_pixels = 66
        max_offset = tick_pixels * 4
        total_content = box_height + max_offset + 40

        content = np.full((total_content, width, 3), 24, dtype=np.uint8)
        sparse_labels = [
            "WeCom",
            "CrossOver HTML Engine",
            "Rich Edit 2.0",
            "Msftedit.dll 4.1",
            "msls31",
            "Source Han Sans SC",
            "Andale Mono",
            "Arial",
            "Arial Black",
            "Comic Sans MS",
            "Courier New",
            "Georgia",
            "Impact",
            "Times New Roman",
            "Trebuchet MS",
            "Verdana",
            "Webdings",
            "Wine Mono",
        ]
        for index, label in enumerate(sparse_labels):
            y = 18 + index * 22
            if y >= total_content - 4:
                break
            x = 16 + (index % 3) * 14
            cv2.putText(
                content,
                label,
                (x, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.46,
                (225, 225, 225),
                1,
                cv2.LINE_AA,
            )

        header = np.full((header_height, width, 3), 18, dtype=np.uint8)
        footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.offset = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))
                self.offset = min(max_offset, self.offset + int(ticks) * tick_pixels)

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))
                self.offset = max(0, self.offset - int(ticks) * tick_pixels)

            def capture(self, _region):
                return np.vstack(
                    [
                        header,
                        content[self.offset : self.offset + box_height],
                        footer,
                    ]
                )

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)

        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-800px-sparse.png"),
            X11Controller=Controller,
            frames_are_stable=scrollshot.frames_are_stable,
            detect_motion_band=scrollshot.detect_motion_band,
            estimate_vertical_shift=estimator,
            stitch_frames=stitcher,
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=width, height=800),
            min_overlap=80,
            output=Path("/tmp/scrollshot-800px-sparse.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=12,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, stitched_height = runner(args)

        self.assertEqual(scroll_log[0], ("down", 3))
        self.assertIn(("up", 3), scroll_log)
        self.assertEqual(frame_count, 5)
        self.assertLessEqual(abs(stitched_height - (800 + max_offset)), 6)

    def test_1440px_region_with_108px_pane_detects_band_and_rewinds(self) -> None:
        """1440px selection where a 108px pane is <10% of frame height must still detect and stitch."""

        width = 300
        header_height = 1290
        box_height = 108
        footer_height = 42
        tick_pixels = 66
        max_offset = tick_pixels * 4
        total_content = box_height + max_offset + 40

        content = np.full((total_content, width, 3), 24, dtype=np.uint8)
        rng = np.random.default_rng(11)
        y_cursor = 14
        for index in range(18):
            row_h = 18 + int(rng.integers(0, 12))
            if y_cursor + row_h >= total_content:
                break
            bar_x = 12 + int(rng.integers(0, 140))
            bar_w = 40 + int(rng.integers(20, 110))
            color = tuple(int(v) for v in rng.integers(80, 240, size=3))
            cv2.rectangle(
                content,
                (bar_x, y_cursor),
                (min(width - 12, bar_x + bar_w), y_cursor + row_h - 4),
                color,
                -1,
            )
            cv2.putText(
                content,
                f"Entry {index:02d}",
                (16, y_cursor + 12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.44,
                (20, 20, 20),
                1,
                cv2.LINE_AA,
            )
            y_cursor += row_h

        header = np.full((header_height, width, 3), 18, dtype=np.uint8)
        footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.offset = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))
                self.offset = min(max_offset, self.offset + int(ticks) * tick_pixels)

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))
                self.offset = max(0, self.offset - int(ticks) * tick_pixels)

            def capture(self, _region):
                return np.vstack(
                    [
                        header,
                        content[self.offset : self.offset + box_height],
                        footer,
                    ]
                )

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)

        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-1440px.png"),
            X11Controller=Controller,
            frames_are_stable=scrollshot.frames_are_stable,
            detect_motion_band=scrollshot.detect_motion_band,
            estimate_vertical_shift=estimator,
            stitch_frames=stitcher,
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=width, height=1440),
            min_overlap=80,
            output=Path("/tmp/scrollshot-1440px.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=12,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, stitched_height = runner(args)

        self.assertEqual(scroll_log[0], ("down", 3))
        self.assertIn(("up", 3), scroll_log)
        self.assertEqual(frame_count, 5)
        self.assertLessEqual(abs(stitched_height - (1440 + max_offset)), 6)

    def test_1440px_sparse_text_list_trims_blur_edges_and_stitches_exact_height(self) -> None:
        """1440px selection with a 108px sparse text list must not include blurred static edges."""

        width = 300
        header_height = 1290
        box_height = 108
        footer_height = 42
        tick_pixels = 66
        max_offset = tick_pixels * 4
        total_content = box_height + max_offset + 40

        content = np.full((total_content, width, 3), 24, dtype=np.uint8)
        sparse_labels = [
            "WeCom",
            "CrossOver HTML Engine",
            "Rich Edit 2.0",
            "Msftedit.dll 4.1",
            "msls31",
            "Source Han Sans SC",
            "Andale Mono",
            "Arial",
            "Arial Black",
            "Comic Sans MS",
            "Courier New",
            "Georgia",
            "Impact",
            "Times New Roman",
            "Trebuchet MS",
            "Verdana",
            "Webdings",
            "Wine Mono",
        ]
        for index, label in enumerate(sparse_labels):
            y = 18 + index * 22
            if y >= total_content - 4:
                break
            x = 16 + (index % 3) * 14
            cv2.putText(
                content,
                label,
                (x, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.46,
                (225, 225, 225),
                1,
                cv2.LINE_AA,
            )

        header = np.full((header_height, width, 3), 18, dtype=np.uint8)
        footer = np.full((footer_height, width, 3), 15, dtype=np.uint8)
        scroll_log: list[tuple[str, int]] = []

        class Controller:
            def __init__(self) -> None:
                self.offset = 0

            def move_to_region(self, _region) -> None:
                return None

            def scroll_down(self, ticks: int) -> None:
                scroll_log.append(("down", int(ticks)))
                self.offset = min(max_offset, self.offset + int(ticks) * tick_pixels)

            def scroll_up(self, ticks: int) -> None:
                scroll_log.append(("up", int(ticks)))
                self.offset = max(0, self.offset - int(ticks) * tick_pixels)

            def capture(self, _region):
                return np.vstack(
                    [
                        header,
                        content[self.offset : self.offset + box_height],
                        footer,
                    ]
                )

            def restore_pointer(self) -> None:
                return None

            def close(self) -> None:
                return None

        class StubMonitor:
            requested = False

            def wait(self, _timeout) -> bool:
                return False

            def close(self) -> None:
                return None

        estimator = create_fallback_estimator(
            scrollshot,
            create_structural_estimator(scrollshot, scrollshot.estimate_vertical_shift),
        )
        stitcher = create_resilient_stitcher(scrollshot, scrollshot.stitch_frames)

        core = SimpleNamespace(
            CaptureError=RuntimeError,
            unique_output_path=lambda path: path,
            default_output_path=lambda: Path("/tmp/scrollshot-1440px-sparse.png"),
            X11Controller=Controller,
            frames_are_stable=scrollshot.frames_are_stable,
            detect_motion_band=scrollshot.detect_motion_band,
            estimate_vertical_shift=estimator,
            stitch_frames=stitcher,
            save_png=lambda _path, _image: None,
        )
        args = SimpleNamespace(
            geometry=SimpleNamespace(x=0, y=0, width=width, height=1440),
            min_overlap=80,
            output=Path("/tmp/scrollshot-1440px-sparse.png"),
            debug_dir=None,
            settle_delay=0.0,
            scroll_ticks=3,
            delay=0.05,
            max_frames=12,
            stable_rounds=2,
            match_threshold=0.68,
        )

        with mock.patch.object(
            capture_runtime, "CaptureStopMonitor", StubMonitor
        ), mock.patch.object(capture_runtime.time, "sleep", lambda _seconds: None):
            runner = capture_runtime.create_capture_runner(
                core,
                lambda requested, height: min(requested, height - 36),
            )
            _path, frame_count, stitched_height = runner(args)

        self.assertEqual(scroll_log[0], ("down", 3))
        self.assertIn(("up", 3), scroll_log)
        self.assertEqual(frame_count, 5)
        self.assertLessEqual(abs(stitched_height - (1440 + max_offset)), 6)

if __name__ == "__main__":
    unittest.main()

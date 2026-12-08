#!/usr/bin/env python3
"""ScrollShot 最终稳定启动入口（AppImage 与源码安装共用）。

2026-08-07 稳定基线：保持框选、位移匹配、稳健拼接、捕获运行控制和
Freedesktop 桌面通知的既定装配顺序。后层依赖前层的保守回退行为，
没有完整回归检查时不要重排、合并或绕过这些包装层。

优化说明：
- 框选前不提前加载 OpenCV (cv2) 及匹配/拼接/终端滚动模块，缩短冷启动弹窗延迟；
  框选完成后再按原既定顺序装配捕获链。
- 支持 --no-copy（默认）、--copy、--copy-only 三种通用 X11 剪贴板模式。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

# 本地 install.sh 会把辅助模块安装到 ~/.local/lib/scrollshot。
# AppImage / PyInstaller 环境不存在该目录时保持原有导入路径，不额外注入。
local_library = Path(__file__).resolve().parent.parent / "lib" / "scrollshot"
if local_library.is_dir():
    sys.path.insert(0, str(local_library))

import scrollshot as core
from clipboard_export import copy_png_to_clipboard
from selection_guides import create_select_region


def _notification_environment() -> dict[str, str]:
    """为宿主机通知程序构造独立于启动器/AppImage 的用户会话环境。"""

    environment = os.environ.copy()

    # notify-send 是宿主机程序，不应继承 Kando/AppImage/PyInstaller 注入的动态库路径。
    # 这里直接清理，而不是恢复 LD_LIBRARY_PATH_ORIG；后者本身也可能来自上层启动器。
    for variable in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "LD_PRELOAD"):
        environment.pop(variable, None)

    # 不信任启动器继承下来的 DBUS_SESSION_BUS_ADDRESS。
    # 优先根据有效的 XDG_RUNTIME_DIR 重新构造；如果它不存在或无 bus，
    # 再使用 Linux 用户会话常见的 /run/user/$UID/bus。
    runtime_dirs: list[Path] = []
    runtime_dir_value = environment.get("XDG_RUNTIME_DIR")
    if runtime_dir_value:
        runtime_dirs.append(Path(runtime_dir_value))

    standard_runtime_dir = Path("/run/user") / str(os.getuid())
    if standard_runtime_dir not in runtime_dirs:
        runtime_dirs.append(standard_runtime_dir)

    for runtime_dir in runtime_dirs:
        session_bus = runtime_dir / "bus"
        if not session_bus.is_socket():
            continue
        environment["XDG_RUNTIME_DIR"] = str(runtime_dir)
        environment["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={session_bus}"
        break

    return environment


def _find_notify_send(environment: dict[str, str]) -> str | None:
    """优先使用宿主机系统 notify-send，再回退到用户 PATH。"""

    # 先检查宿主机常见系统位置，避免启动器/AppImage 修改 PATH 后命中其内部程序。
    for candidate in (
        Path("/usr/bin/notify-send"),
        Path("/bin/notify-send"),
        Path("/usr/local/bin/notify-send"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    return shutil.which("notify-send", path=environment.get("PATH"))


def _send_notification(message: str, *, environment: dict[str, str] | None = None) -> None:
    """通过 Freedesktop notify-send 发送桌面通知；失败不影响截图结果。"""

    env = environment if environment is not None else _notification_environment()
    notify_send = _find_notify_send(env)
    if notify_send is None:
        return

    try:
        # 只使用 notify-send 最基础、兼容性最高的标题和正文参数。
        # 不绑定 Dunst；任何实现 org.freedesktop.Notifications 的通知服务均可接收。
        subprocess.run(
            [
                notify_send,
                "ScrollShot",
                message,
            ],
            check=False,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
    except (OSError, subprocess.SubprocessError):
        return


def _notify_capture_saved(output: Path) -> None:
    """兼容既有接口：发送默认保存完成通知。"""

    _send_notification(f"Saved: {output}")


_interactive_selector = create_select_region(core)
_core_estimate_vertical_shift = core.estimate_vertical_shift
_core_stitch_frames = core.stitch_frames
_core_build_parser = core.build_parser
_core_validate_arguments = core.validate_arguments

# 原始 X11Controller 是在框选完成后才创建，因此它看到的“原始鼠标位置”
# 实际是拖拽框选结束时的右下角。交互框选前记录真实鼠标位置，
# 下一次真正的捕获 Controller 创建时覆盖 original_pointer；截图结束后即可
# 恢复到启动框选前的位置。固定 --geometry 模式保持原有行为不变。
_original_x11_controller = core.X11Controller
_pointer_before_selection: tuple[int, int] | None = None


class _PointerRestoringController(_original_x11_controller):
    def __init__(self) -> None:
        super().__init__()
        global _pointer_before_selection
        if _pointer_before_selection is not None:
            self.original_pointer = _pointer_before_selection
            _pointer_before_selection = None


def _select_region_preserving_pointer():
    global _pointer_before_selection

    setattr(core, "_last_selection_initial_pointer", None)
    try:
        region = _interactive_selector()
    except BaseException:
        _pointer_before_selection = None
        raise

    recorded = getattr(core, "_last_selection_initial_pointer", None)
    if isinstance(recorded, tuple) and len(recorded) == 2:
        _pointer_before_selection = (int(recorded[0]), int(recorded[1]))
    else:
        probe = _original_x11_controller()
        try:
            _pointer_before_selection = probe.original_pointer
        finally:
            probe.close()
    return region


def _build_parser():
    parser = _core_build_parser()
    parser.add_argument(
        "--scroll-up",
        action="store_true",
        help="capture tmux terminal history upward and stitch top-to-bottom",
    )
    clipboard_group = parser.add_mutually_exclusive_group()
    clipboard_group.add_argument(
        "--no-copy",
        dest="clipboard_mode",
        action="store_const",
        const="none",
        help="save PNG only without copying to the X11 clipboard (default)",
    )
    clipboard_group.add_argument(
        "--copy",
        dest="clipboard_mode",
        action="store_const",
        const="copy",
        help="save PNG and copy it to the X11 clipboard",
    )
    clipboard_group.add_argument(
        "--copy-only",
        dest="clipboard_mode",
        action="store_const",
        const="copy-only",
        help="copy PNG to the X11 clipboard without saving to ~/Pictures",
    )
    parser.set_defaults(clipboard_mode="none")
    return parser


def _validate_arguments(parser, args) -> None:
    _core_validate_arguments(parser, args)
    if getattr(args, "clipboard_mode", "none") == "copy-only" and args.output is not None:
        parser.error("--copy-only cannot be combined with --output")


core.X11Controller = _PointerRestoringController
core.select_region = _select_region_preserving_pointer
core.build_parser = _build_parser
core.validate_arguments = _validate_arguments

_assembled_capture_runner = None


def _ensure_capture_pipeline():
    """按 2026-08-07 稳定基线顺序延迟装配匹配、拼接、运行控制和终端分流层。"""

    global _assembled_capture_runner
    if _assembled_capture_runner is not None:
        return _assembled_capture_runner

    from capture_options import effective_min_overlap
    from capture_runtime import create_capture_runner
    from fallback_match import create_fallback_estimator
    from resilient_stitch import create_resilient_stitcher
    from seam_cleanup import create_seam_cleaning_stitcher
    from structural_match import create_structural_estimator
    from terminal_scroll_lazygit import configure_terminal_scrolling

    # 位移检测链：
    # 原始匹配 -> 重复纹理结构校验 -> 浏览器 / PDF / 整窗 GUI 保守回退匹配。
    structural_estimator = create_structural_estimator(
        core,
        _core_estimate_vertical_shift,
    )
    core.estimate_vertical_shift = create_fallback_estimator(
        core,
        structural_estimator,
    )

    # 拼接链：
    # 原始拼接 -> 浏览器固定侧栏 / 滚动条 / PDF GUI 固定边界处理
    # -> 已知拼接点的保守黑线清理。
    resilient_stitcher = create_resilient_stitcher(
        core,
        _core_stitch_frames,
    )
    core.stitch_frames = create_seam_cleaning_stitcher(
        core,
        resilient_stitcher,
    )

    # 捕获运行层统一处理自适应重叠、Esc 提前结束、工作区切换保护、
    # 底部判定、普通重试和 PDF/重复版式的小步恢复。
    capture_runner = create_capture_runner(
        core,
        effective_min_overlap,
    )

    # 终端路径只在目标确实是 Kitty/Alacritty + tmux 时接管滚动；
    # 浏览器、Dolphin、PDF 等仍逐字保留上面的稳定 X11 捕获链。
    # configure_terminal_scrolling 也会包装 core.build_parser；这里保留启动入口的
    # 完整解析器（已含 --scroll-up 与剪贴板参数），避免重复注册参数。
    capture_runner = configure_terminal_scrolling(core, capture_runner)
    core.build_parser = _build_parser
    _assembled_capture_runner = capture_runner
    return _assembled_capture_runner


def _create_temp_png_path() -> Path:
    fd, raw_path = tempfile.mkstemp(prefix="scrollshot-", suffix=".png")
    os.close(fd)
    path = Path(raw_path)
    path.unlink(missing_ok=True)
    return path


def _move_fallback_png(temp_path: Path) -> Path:
    fallback_output = core.unique_output_path(core.default_output_path())
    fallback_output.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(temp_path), str(fallback_output))
    return fallback_output


def _run_capture_with_notification(args):
    # 交互框选优先执行：弹出十字线前不加载 cv2 及匹配/拼接模块。
    effective_args = Namespace(**vars(args))
    if effective_args.geometry is None:
        effective_args.geometry = core.select_region()

    capture_runner = _ensure_capture_pipeline()
    clipboard_mode = getattr(effective_args, "clipboard_mode", "none")

    if clipboard_mode == "copy-only":
        temp_path = _create_temp_png_path()
        effective_args.output = temp_path
        try:
            saved_path, frame_count, height = capture_runner(effective_args)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise

        environment = _notification_environment()
        copied = copy_png_to_clipboard(saved_path, environment=environment)
        if copied:
            saved_path.unlink(missing_ok=True)
            _send_notification("Copied to clipboard", environment=environment)
            return None, frame_count, height

        fallback_output = _move_fallback_png(saved_path)
        _send_notification(
            f"Clipboard unavailable; saved: {fallback_output}",
            environment=environment,
        )
        return fallback_output, frame_count, height

    output, frame_count, height = capture_runner(effective_args)
    environment = _notification_environment()
    if clipboard_mode == "copy":
        copied = copy_png_to_clipboard(output, environment=environment)
        if copied:
            _send_notification(f"Saved & copied: {output}", environment=environment)
        else:
            _send_notification(
                f"Saved (clipboard unavailable): {output}",
                environment=environment,
            )
    else:
        _send_notification(f"Saved: {output}", environment=environment)
    return output, frame_count, height


core.run_capture = _run_capture_with_notification


if __name__ == "__main__":
    raise SystemExit(core.main())

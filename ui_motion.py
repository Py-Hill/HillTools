# -*- coding: utf-8 -*-
"""界面动效的小工具：淡入上浮、主题按钮脉冲。

动效只负责“提示与节奏”，不拦截鼠标事件，也不参与业务状态。
以下情况会直接跳过动画并落到最终状态：
  · 环境变量 HILLTOOLS_REDUCE_MOTION=1
  · Windows 设置里关闭了「显示动画」
所以测试、远程桌面和低性能机器都不会被动画拖住。
"""

import os

from PyQt5.QtCore import QEasingCurve, QParallelAnimationGroup, QPropertyAnimation, QRect
from PyQt5.QtWidgets import QGraphicsOpacityEffect

REDUCE_MOTION_ENV = "HILLTOOLS_REDUCE_MOTION"


def motion_enabled():
    """是否允许播放装饰性动画。"""
    if os.environ.get(REDUCE_MOTION_ENV, "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    if os.name == "nt":
        try:
            import ctypes

            enabled = ctypes.c_int(1)
            func = ctypes.windll.user32.SystemParametersInfoW
            func.argtypes = [
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_uint,
            ]
            func.restype = ctypes.c_bool
            # SPI_GETCLIENTAREAANIMATION：Windows 的「显示动画」开关
            if func(0x1042, 0, ctypes.byref(enabled), 0):
                return bool(enabled.value)
        except Exception:
            pass
    return True


def stop_animation(widget, attr="_motion_group"):
    """停掉并释放挂在控件上的上一段动画，避免连续切页时叠在一起。"""
    animation = getattr(widget, attr, None)
    if animation is None:
        return
    try:
        animation.stop()
    except (RuntimeError, TypeError):
        pass
    setattr(widget, attr, None)
    try:
        animation.deleteLater()
    except (RuntimeError, TypeError):
        pass


def reveal(widget, delay=0, duration=360, offset=10, attr="_reveal_group"):
    """淡入并轻微上浮。offset=0 时只淡入。

    动画结束会把 QGraphicsOpacityEffect 摘掉：常驻一整套 effect 会拖慢
    列表滚动与复杂页面的重绘，动效结束就应该回到普通控件。
    """
    if not motion_enabled():
        return None

    # 同一张卡片可能在上一轮上浮还没结束时就被再次展示（快速来回切页）。
    # 先把几何位置还原到上一轮记录的终点，再开始新一轮，否则会把“半路”
    # 的坐标当成最终位置，卡片会慢慢漂走。
    previous = getattr(widget, attr, None)
    previous_end = getattr(widget, "_reveal_final_geometry", None)
    if previous is not None and previous_end is not None:
        try:
            widget.setGeometry(previous_end)
        except RuntimeError:
            pass
    stop_animation(widget, attr)
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)

    fade = QPropertyAnimation(effect, b"opacity")
    fade.setDuration(duration)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setEasingCurve(QEasingCurve.OutCubic)

    animations = [fade]
    if offset:
        final_geometry = QRect(widget.geometry())
        widget._reveal_final_geometry = QRect(final_geometry)
        start_geometry = QRect(final_geometry)
        start_geometry.translate(0, int(offset))
        slide = QPropertyAnimation(widget, b"geometry")
        slide.setDuration(duration)
        slide.setStartValue(start_geometry)
        slide.setEndValue(final_geometry)
        slide.setEasingCurve(QEasingCurve.OutCubic)
        animations.append(slide)

    group = QParallelAnimationGroup(widget)
    for animation in animations:
        group.addAnimation(animation)

    final = group
    if delay > 0:
        from PyQt5.QtCore import QSequentialAnimationGroup

        sequence = QSequentialAnimationGroup(widget)
        sequence.addPause(max(0, int(delay)))
        sequence.addAnimation(group)
        final = sequence

    def _done():
        if getattr(widget, attr, None) is final:
            setattr(widget, attr, None)
            try:
                del widget._reveal_final_geometry
            except AttributeError:
                pass
        try:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    final.finished.connect(_done)
    setattr(widget, attr, final)
    final.start()
    return final


def pulse(widget, duration=260, low=0.3):
    """短暂变淡再恢复，用于主题切换这类没有空间位移的小反馈。"""
    if not motion_enabled():
        return None
    stop_animation(widget, "_pulse_anim")
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(1.0)
    widget.setGraphicsEffect(effect)

    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(float(low))
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)

    def _done():
        if getattr(widget, "_pulse_anim", None) is anim:
            widget._pulse_anim = None
        try:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    anim.finished.connect(_done)
    widget._pulse_anim = anim
    anim.start()
    return anim

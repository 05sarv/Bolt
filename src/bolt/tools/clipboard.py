"""Clipboard get/set."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from bolt.tool import Tool
from bolt.types import Capability, ToolResult


class ClipboardGetTool(Tool):
    name = "clipboard_get"
    provider_id = "windows"
    capabilities = [Capability.CLIPBOARD_GET]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return True

    def execute(self, params: dict[str, Any]) -> ToolResult:
        try:
            text = _get_clipboard()
            return ToolResult(
                success=True,
                data={"message": text or "(empty)", "text": text},
                confidence=1.0,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


class ClipboardSetTool(Tool):
    name = "clipboard_set"
    provider_id = "windows"
    capabilities = [Capability.CLIPBOARD_SET]

    def can_execute(self, params: dict[str, Any]) -> bool:
        return "text" in params

    def execute(self, params: dict[str, Any]) -> ToolResult:
        text = str(params.get("text", ""))
        try:
            _set_clipboard(text)
            return ToolResult(
                success=True,
                data={"message": f"Clipboard set ({len(text)} chars)", "text": text},
                confidence=1.0,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=str(exc))


def _get_clipboard() -> str:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        
        CF_UNICODETEXT = 13
        
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        
        kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        
        if not user32.OpenClipboard(None):
            raise RuntimeError("Failed to open clipboard")
            
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return ""
            h_clip_mem = user32.GetClipboardData(CF_UNICODETEXT)
            if not h_clip_mem:
                return ""
            ptr = kernel32.GlobalLock(h_clip_mem)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h_clip_mem)
        finally:
            user32.CloseClipboard()
            
    r = subprocess.run(
        ["xclip", "-selection", "clipboard", "-o"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return r.stdout


def _set_clipboard(text: str) -> None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
        kernel32.GlobalFree.restype = wintypes.HANDLE
        
        if not user32.OpenClipboard(None):
            raise RuntimeError("Failed to open clipboard")
            
        try:
            user32.EmptyClipboard()
            text_bytes = (text + "\0").encode("utf-16le")
            
            h_global_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(text_bytes))
            if not h_global_mem:
                raise RuntimeError("Failed to allocate memory")
                
            ptr = kernel32.GlobalLock(h_global_mem)
            if not ptr:
                kernel32.GlobalFree(h_global_mem)
                raise RuntimeError("Failed to lock memory")
                
            try:
                ctypes.memmove(ptr, text_bytes, len(text_bytes))
            finally:
                kernel32.GlobalUnlock(h_global_mem)
                
            if not user32.SetClipboardData(CF_UNICODETEXT, h_global_mem):
                kernel32.GlobalFree(h_global_mem)
                raise RuntimeError("Failed to set clipboard data")
        finally:
            user32.CloseClipboard()
        return

    r = subprocess.run(
        ["xclip", "-selection", "clipboard"],
        input=text,
        text=True,
        timeout=5,
        check=False,
    )
    if r.returncode != 0:
        raise RuntimeError("xclip failed")

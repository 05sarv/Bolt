"""Built-in deterministic tools. Register all MVP providers here."""

from __future__ import annotations

from bolt.registry import ToolRegistry
from bolt.tools.apps import LaunchAppTool, OpenDocumentTool, OpenFolderTool, OpenUrlTool
from bolt.tools.clipboard import ClipboardGetTool, ClipboardSetTool
from bolt.tools.directory import ListDirectoryTool
from bolt.tools.disk import GetDiskSpaceTool
from bolt.tools.echo import EchoTool, ListCapabilitiesTool
from bolt.tools.files import SearchFilesTool
from bolt.tools.file_content import SearchFileContentTool
from bolt.tools.folders import OpenKnownFolderTool
from bolt.tools.media import AdjustVolumeTool, PlayMediaTool, SearchMediaTool
from bolt.tools.browser import BrowserControlTool
from bolt.tools.spotify import SpotifyControlTool
from bolt.tools.network import GetNetworkInfoTool
from bolt.tools.brightness import AdjustBrightnessTool
from bolt.tools.notify import NotifyTool
from bolt.tools.power import (
    KillProcessTool,
    LockWorkstationTool,
    RestartTool,
    RunShellTool,
    ShutdownTool,
    SleepTool,
)
from bolt.tools.recycle import EmptyRecycleBinTool
from bolt.tools.screenshot import TakeScreenshotTool
from bolt.tools.settings import OpenSettingsTool
from bolt.tools.system import (
    CloseWindowTool,
    FocusWindowTool,
    GetBatteryTool,
    GetSystemInfoTool,
    GetTimeTool,
    ListProcessesTool,
    ListWindowsTool,
    MaximizeWindowTool,
    MinimizeWindowTool,
    ShowDesktopTool,
)
from bolt.tools.web import SearchWebTool
from bolt.tools.writefile import WriteFileTool


def register_builtin_tools(registry: ToolRegistry) -> None:
    tools = [
        EchoTool(),
        ListCapabilitiesTool(registry),
        LaunchAppTool(),
        OpenUrlTool(),
        OpenFolderTool(),
        OpenDocumentTool(),
        WriteFileTool(),
        OpenKnownFolderTool(),
        OpenSettingsTool(),
        SearchWebTool(),
        SearchFilesTool(),
        SearchFileContentTool(),
        ListDirectoryTool(),
        ListWindowsTool(),
        ListProcessesTool(),
        FocusWindowTool(),
        CloseWindowTool(),
        MinimizeWindowTool(),
        MaximizeWindowTool(),
        ShowDesktopTool(),
        GetSystemInfoTool(),
        GetBatteryTool(),
        GetDiskSpaceTool(),
        GetNetworkInfoTool(),
        GetTimeTool(),
        AdjustVolumeTool(),
        AdjustBrightnessTool(),
        PlayMediaTool(),
        SearchMediaTool(),
        SpotifyControlTool(),
        BrowserControlTool(),
        ClipboardGetTool(),
        ClipboardSetTool(),
        NotifyTool(),
        EmptyRecycleBinTool(),
        KillProcessTool(),
        RunShellTool(),
        LockWorkstationTool(),
        SleepTool(),
        ShutdownTool(),
        RestartTool(),
        TakeScreenshotTool(),
    ]
    for t in tools:
        registry.register(t)

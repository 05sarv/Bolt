"""Shared types for plans, tools, verification, and traces."""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class PlannerLevel(str, Enum):
    L0 = "L0"  # direct command
    L1 = "L1"  # fixed workflow
    L2 = "L2"  # complex / optional LLM
    L3 = "L3"  # recovery


class Capability(str, Enum):
    """User goals the planner may emit (never app names)."""

    LAUNCH_APPLICATION = "LaunchApplication"
    PLAY_MEDIA = "PlayMedia"
    SEARCH_MEDIA = "SearchMedia"
    CONTROL_SPOTIFY = "ControlSpotify"  # transport, shuffle/repeat, search/play, library
    CONTROL_BROWSER = "ControlBrowser"  # CDP: tabs, navigate, search, scroll, click, type, play
    SEARCH_FILES = "SearchFiles"
    OPEN_DOCUMENT = "OpenDocument"
    WRITE_FILE = "WriteFile"  # write text to a path (desktop, etc.)
    SEARCH_WEB = "SearchWeb"
    FOCUS_WINDOW = "FocusWindow"
    CLOSE_WINDOW = "CloseWindow"
    MINIMIZE_WINDOW = "MinimizeWindow"
    MAXIMIZE_WINDOW = "MaximizeWindow"
    SHOW_DESKTOP = "ShowDesktop"
    LIST_ITEMS = "ListItems"
    LIST_WINDOWS = "ListWindows"
    LIST_PROCESSES = "ListProcesses"
    LIST_DIRECTORY = "ListDirectory"
    SELECT_ITEM = "SelectItem"  # L1: pick from conversation.last_list
    ADJUST_VOLUME = "AdjustVolume"
    GET_SYSTEM_INFO = "GetSystemInfo"
    GET_BATTERY = "GetBattery"
    GET_DISK_SPACE = "GetDiskSpace"
    GET_NETWORK_INFO = "GetNetworkInfo"
    OPEN_URL = "OpenUrl"
    OPEN_FOLDER = "OpenFolder"
    OPEN_KNOWN_FOLDER = "OpenKnownFolder"  # desktop, downloads, …
    OPEN_SETTINGS = "OpenSettings"
    RUN_SHELL = "RunShell"
    NOTIFY = "Notify"
    CLIPBOARD_GET = "ClipboardGet"
    CLIPBOARD_SET = "ClipboardSet"
    KILL_PROCESS = "KillProcess"
    SLEEP = "Sleep"
    SHUTDOWN = "Shutdown"
    RESTART = "Restart"
    LOCK_WORKSTATION = "LockWorkstation"
    TAKE_SCREENSHOT = "TakeScreenshot"
    GET_TIME = "GetTime"
    EMPTY_RECYCLE_BIN = "EmptyRecycleBin"
    ADJUST_BRIGHTNESS = "AdjustBrightness"
    SEARCH_FILE_CONTENT = "SearchFileContent"
    ECHO = "Echo"


class Intent(BaseModel):
    """Normalized understanding of user input (parser or future LLM)."""

    raw: str
    capability: Capability | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    planner_level: PlannerLevel = PlannerLevel.L0


class PlanStep(BaseModel):
    """One immutable step in an execution plan."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    capability: Capability
    params: dict[str, Any] = Field(default_factory=dict)
    provider_hint: str | None = None  # explicit user request


class ExecutionPlan(BaseModel):
    """Immutable execution plan produced by the planner."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    level: PlannerLevel
    intent: Intent
    steps: list[PlanStep]
    frozen: bool = True


class ToolRequirements(BaseModel):
    os: list[str] = Field(default_factory=lambda: ["Windows"])
    elevated: bool = False
    network: bool = False
    dangerous: bool = False


class ToolEstimate(BaseModel):
    duration_ms: float = 0.0
    cost: float = 0.0
    reliability: float = 1.0


class StateDelta(BaseModel):
    """Partial state updates applied only after verification."""

    environment: dict[str, Any] = Field(default_factory=dict)
    applications: dict[str, Any] = Field(default_factory=dict)
    windows: dict[str, Any] = Field(default_factory=dict)
    conversation: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)

    def is_empty(self) -> bool:
        return not any(
            [
                self.environment,
                self.applications,
                self.windows,
                self.conversation,
                self.preferences,
                self.memory,
            ]
        )


class ToolResult(BaseModel):
    success: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    confidence: float = 1.0
    duration_ms: float = 0.0
    state_delta: StateDelta = Field(default_factory=StateDelta)


class VerificationResult(BaseModel):
    ok: bool
    confidence: float = 1.0
    signals: list[str] = Field(default_factory=list)
    unknown: bool = False
    message: str | None = None


class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    CONFIRM = "confirm"


class PolicyVerdict(BaseModel):
    decision: PolicyDecision
    reason: str
    capability: Capability


class TraceEvent(BaseModel):
    stage: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    duration_ms: float | None = None


class ExecutionTrace(BaseModel):
    plan_id: str
    events: list[TraceEvent] = Field(default_factory=list)

    def add(
        self,
        stage: str,
        message: str,
        data: dict[str, Any] | None = None,
        duration_ms: float | None = None,
    ) -> None:
        self.events.append(
            TraceEvent(
                stage=stage,
                message=message,
                data=data or {},
                duration_ms=duration_ms,
            )
        )


class StepOutcome(BaseModel):
    step: PlanStep
    provider: str
    result: ToolResult
    verification: VerificationResult
    policy: PolicyVerdict | None = None


class RunResult(BaseModel):
    plan: ExecutionPlan
    outcomes: list[StepOutcome] = Field(default_factory=list)
    success: bool = False
    response: str = ""
    trace: ExecutionTrace | None = None

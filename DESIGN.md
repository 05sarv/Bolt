# Bolt Architecture

**Version:** 1.0\
**Status:** Frozen (Architecture)\
**Goal:** Build a reliable, extensible Windows assistant with
deterministic execution and optional AI reasoning.

> **Architecture supports implementation.** Every subsystem must justify
> itself by enabling a real user workflow. The target architecture is
> the map; the MVP is the path.

------------------------------------------------------------------------

# Philosophy

Bolt is **not** an AI that controls Windows.

Bolt is a deterministic execution runtime. The LLM is an optional
component responsible for understanding language, planning when needed,
and explaining results.

Everything that interacts with Windows is implemented as deterministic
tools.

``` text
User / Events
      │
      ▼
Understanding (Parser → Optional LLM)
      │
      ▼
Execution Plan
      │
      ▼
Capability Resolver
      │
      ▼
Tool Runtime
      │
      ▼
Verification
      │
      ▼
State Update
      │
      ▼
Response
```

# Core Principles

1.  One Tool Runtime --- every execution path uses the same tools.
2.  LLM is optional --- the runtime must function without a model.
3.  Planner produces immutable execution plans.
4.  Capabilities describe user goals; providers implement them.
5.  Resolver selects providers, never creates plans.
6.  Every action is verified.
7.  State updates only after verification.
8.  Everything produces traces.
9.  Build only what current workflows require.

# Planner Levels

  Level   Purpose
  ------- ---------------------------------------
  L0      Direct execution of simple commands
  L1      Fixed workflows (list → select → act)
  L2      Complex planning (optional LLM)
  L3      Recovery after failures

Always use the shallowest level that completes the task.

# Execution Flow

    CanExecute
        ↓
    Execute
        ↓
    Verify
        ↓
    Update State

# Capability Model

The planner emits capabilities, never application names.

Examples:

-   LaunchApplication
-   PlayMedia
-   SearchMedia
-   SearchFiles
-   OpenDocument
-   SearchWeb
-   FocusWindow
-   ListItems
-   AdjustVolume

Providers advertise which capabilities they implement.

# Resolver

Selection priority:

1.  Explicit user request
2.  CanExecute()
3.  User preferences
4.  Current context
5.  Reliability
6.  Speed
7.  Cost

# Tool Contract

Every tool exposes:

-   can_execute()
-   estimate()
-   execute()
-   verify()
-   cancel()
-   requirements()

Every tool returns structured data:

-   success
-   data
-   error
-   confidence
-   duration
-   state_delta

# State

Separate state into:

-   Environment
-   Applications
-   Windows
-   Conversation
-   Preferences
-   Persistent Memory

Conversation state contains temporary workflow data such as `last_list`
and `awaiting_selection`.

# Verification

Every action must return:

-   ok
-   confidence
-   signals
-   unknown

Never assume success.

# Policy Engine

Responsible for confirmations and permissions before execution.

Examples:

-   Delete
-   Shutdown
-   Registry changes

# Resource Manager

Responsible for:

-   Queue
-   Cancel
-   Priority

MVP uses a simple serial queue.

# Events

Events are optional and use the same execution pipeline.

Examples:

-   Battery low
-   USB inserted
-   Playback changed

# Plugins

Plugins may register:

-   Providers
-   Tools
-   Workflows
-   Event handlers

Plugins never modify the core runtime.

# Workflows

A workflow is simply a reusable execution plan composed of tools.

# Tracing

Every execution produces:

    Input
    → Intent
    → Planner
    → Resolver
    → Tool
    → Verification
    → State
    → Response

Log inputs, outputs, timings, and decisions.

# Testing

Every layer must be testable independently.

-   Intent
-   Planner
-   Resolver
-   Tool
-   Verification
-   State

# MVP

Implement only:

-   Tool Runtime
-   Tool Registry
-   15--25 Capabilities
-   Capability Resolver
-   Conversation State
-   Verification
-   Trace Logging
-   Policy Engine
-   Serial Queue

Everything else waits until these workflows are proven.

# Non-Goals

Bolt is not:

-   A desktop vision agent
-   Pixel automation framework
-   Human desktop replacement
-   Autonomous AI

Bolt is:

-   Deterministic
-   Extensible
-   Capability-oriented
-   Provider-based

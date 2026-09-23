"""Shared action schemas — single source of truth for both the MCP server side
and the Live Remote Script side.

The dispatcher (``hallucinote_mcp.dispatcher``) reads this registry to validate
requests, route to declarative ops or handler functions, and generate
``action='help'`` output. Subsequent chunks (M-1 onward) populate it; M-0
leaves it empty.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

# The unified tools. Stable surface — never rename, only alias.
TOOLS: tuple[str, ...] = (
    "ableton_session",
    "ableton_track",
    "ableton_return",
    "ableton_clip",
    "ableton_note",
    "ableton_device",
    "ableton_automation",
    "ableton_arrangement",
    "ableton_scene",
    "ableton_browser",
    "ableton_render",
    "ableton_analysis",
    "ableton_probe",
)


ParamType = Literal["str", "int", "float", "bool", "list", "dict", "any"]
LiveOpKind = Literal["property_read", "property_write", "method_call"]


@dataclass(frozen=True)
class ParamSpec:
    """One parameter on an action.

    The dispatcher uses ``type``, ``required``, ``enum``, ``minimum``,
    ``maximum`` to validate before routing. ``description`` is for
    ``action='help'`` and error responses.
    """

    name: str
    type: ParamType
    required: bool = True
    enum: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    description: str = ""


@dataclass(frozen=True)
class LiveOp:
    """Declarative description of a single Live API operation.

    ``target`` is a navigation expression with ``{param_name}`` placeholders
    that get substituted from validated params at dispatch time. Examples::

        target="song.tracks[{track_index-1}]"
        target="song.tracks[{track_index-1}].mixer_device.volume"

    For ``property_read`` and ``property_write``, ``property`` is the final
    attribute name. ``value_param`` names the validated param that holds the
    value to write (default ``"value"``) — this lets domain-specific names
    (``bpm``, ``volume``) sit in the wire request without forcing a handler.

    For ``method_call``, ``method`` is the method name and ``method_args``
    is a tuple of param-name templates resolved at call time.

    ``result_template`` OVERRIDES the op's natural return value with a
    structured dict — useful for actions where the natural value is
    ``None`` (every ``property_write`` and several ``method_call`` cases
    — ``start_playing`` / ``stop_playing`` / etc). Values starting with
    ``$`` are param references — ``"$bpm"`` means "look up the validated
    'bpm' param and use its value". Other values are literals. Example:
    ``{"is_playing": False}`` for ``stop``, ``{"tempo": "$bpm"}`` for
    ``set_tempo``. When ``result_template`` is ``None`` the executor
    returns the op's natural value (``None`` for ``property_write``;
    whatever the method returned for ``method_call``). Avoid setting
    ``result_template`` on a ``method_call`` whose natural return value
    is meaningful — the template would discard it.
    """

    kind: LiveOpKind
    target: str
    property: str = ""
    method: str = ""
    method_args: tuple[str, ...] = ()
    value_param: str = "value"
    result_template: dict[str, Any] | None = None


@dataclass(frozen=True)
class Action:
    """One action on one unified tool.

    Exactly one of ``declarative_op`` or ``handler`` must be set (validated by
    ``__post_init__``). ``help`` actions are special-cased by the dispatcher
    and do not require either.
    """

    tool: str
    name: str
    description: str
    params: tuple[ParamSpec, ...] = ()
    example: str = ""
    tips: tuple[str, ...] = ()
    declarative_op: LiveOp | None = None
    handler: Callable[..., Any] | None = None
    # W3-F: Threading discipline opt-out.
    #
    # Default (``runs_on_worker=False``): the dispatcher wraps the
    # executor in ``context.run_on_main(...)`` — the action runs entirely
    # on Live's main thread. This is correct for nearly every Live API
    # call: reads, writes, method invocations are all main-thread-only.
    #
    # ``runs_on_worker=True``: the dispatcher invokes the handler
    # DIRECTLY on the worker (TCP-listener) thread. The handler is then
    # responsible for marshaling every Live touch via
    # ``context.run_on_main(fn)`` itself. Required for handlers that
    # need to BLOCK WALL-CLOCK TIME waiting for Live's audio thread to
    # propagate a state change to the main-thread mirror — sleeping on
    # the main thread blocks the very thread that needs to pump the
    # propagation event, causing the deadlock that surfaced in the
    # 2026-05-18 push test (cue_create flaked 100% on first call).
    #
    # Worker-thread handlers MUST acquire ``context.live_state_lock``
    # before mutating shared Live state; the lock is a ``threading.RLock``
    # owned on the worker thread, and main-thread bouts inside
    # ``run_on_main`` don't try to re-acquire it.
    runs_on_worker: bool = False
    # Per-action ceiling for ONE main-thread bout, overriding the context-wide
    # default (15s). ``None`` keeps the default.
    #
    # Some Live operations legitimately run long: instantiating a Max for Live
    # device (a ~490 KB .amxd can take a minute), enumerating every parameter of
    # a large sampled rack. A timeout shorter than the real operation is not a
    # safety net — the work is NOT cancellable, so the timeout only stops us
    # waiting, and the caller then queues more work behind an operation still
    # running. Set this wherever the honest upper bound exceeds the default.
    #
    # MUST stay in step with the client-side read-timeout table
    # (``hallucinote_mcp.client._READ_TIMEOUTS``). The two ends bound the same
    # operation from opposite sides; if they disagree, whichever gives up first
    # reports a failure that has not happened. A test asserts they agree.
    main_thread_timeout: float | None = None
    # Arc 2 / B2: server-side-only execution opt-in.
    #
    # Most actions require a Live context to execute, so the server-side
    # dispatcher returns `needs_remote=True` and the caller forwards over
    # TCP to the Remote Script side. ``runs_server_side=True`` reverses
    # this: the action's handler executes DIRECTLY on the MCP server side
    # (where the agent's Python environment lives) and never forwards.
    #
    # This exists for the annotation action surface, whose handlers touch
    # the local Hallucinote SQLite DB at songs/<slug>/<slug>-<branch>.db
    # — local-filesystem state that the agent's process can reach but the
    # Live-vendored Remote Script copy cannot (the vendored copy excludes
    # the main `hallucinote` package; only `hallucinote_mcp` lives in
    # Live's User Library). Forwarding to Live would ImportError at
    # dispatch time.
    #
    # Server-side handlers receive ``context=None`` and must NOT rely on
    # Live API access. They're free to do filesystem / DB / network I/O.
    runs_server_side: bool = False
    # Arc 2 / B5: server-side actions that write to the Hallucinote DB
    # opt in to automatic provenance. When True, the dispatcher opens an
    # `M.request(kind='mutate', ...)` against the song's DB before the
    # handler runs and threads its id into the handler via the
    # ``_request_id`` keyword, so every emitted event ties back to the
    # MCP call that produced it. The handler stays in charge of its own
    # DB connection / commits — provenance rides on a separate
    # short-lived conn (autocommit + WAL makes both writes durable
    # without coordination). Requires ``runs_server_side`` (only
    # server-side handlers touch the local Hallucinote DB today) and
    # that the action declares a ``song_slug`` param the dispatcher can
    # resolve to a per-song DB; the dispatcher degrades gracefully (no
    # request opened) when the DB or song row doesn't exist yet, so the
    # handler can still surface its own teaching error.
    db_writes: bool = False

    def __post_init__(self) -> None:
        if self.tool not in TOOLS:
            raise ValueError(
                f"Action.tool={self.tool!r} not in TOOLS; "
                f"unified tool names are stable — add to TOOLS or fix the typo"
            )
        if self.name == "help":
            # Help is dispatcher-special; it must have NEITHER executor field
            # set. A future typo could otherwise silently attach a handler to
            # a 'help' action and confuse the dispatcher's special-casing.
            if self.declarative_op is not None or self.handler is not None:
                raise ValueError(
                    f"Action {self.tool}(help): help actions must not set "
                    f"declarative_op or handler — they are dispatcher-special"
                )
            return
        has_op = self.declarative_op is not None
        has_handler = self.handler is not None
        if has_op == has_handler:
            raise ValueError(
                f"Action {self.tool}({self.name!r}): exactly one of "
                f"declarative_op or handler must be set"
            )
        # runs_on_worker is meaningful only for handler-based actions:
        # the dispatcher uses it to decide whether to wrap the handler
        # in ``run_on_main``. Declarative ops have no opportunity to
        # manage threading themselves — they ARE just a property/method
        # touch, which always belongs on the main thread.
        if self.runs_on_worker and not has_handler:
            raise ValueError(
                f"Action {self.tool}({self.name!r}): runs_on_worker=True "
                f"requires a handler (declarative_op actions run entirely "
                f"on the main thread by construction)"
            )
        if self.runs_server_side:
            if not has_handler:
                raise ValueError(
                    f"Action {self.tool}({self.name!r}): runs_server_side=True "
                    f"requires a handler (declarative_op needs a Live context "
                    f"by construction)"
                )
            if self.runs_on_worker:
                raise ValueError(
                    f"Action {self.tool}({self.name!r}): runs_server_side and "
                    f"runs_on_worker are mutually exclusive — server-side "
                    f"actions never reach the Remote Script's worker thread"
                )
        if self.db_writes:
            if not self.runs_server_side:
                raise ValueError(
                    f"Action {self.tool}({self.name!r}): db_writes=True "
                    f"requires runs_server_side=True (only server-side "
                    f"handlers reach the local Hallucinote DB)"
                )
            param_names = {p.name for p in self.params}
            if "song_slug" not in param_names:
                raise ValueError(
                    f"Action {self.tool}({self.name!r}): db_writes=True "
                    f"requires a 'song_slug' param so the dispatcher can "
                    f"resolve the per-song DB for the provenance request"
                )

    def required_params(self) -> tuple[str, ...]:
        return tuple(p.name for p in self.params if p.required)

    def optional_params(self) -> tuple[str, ...]:
        return tuple(p.name for p in self.params if not p.required)


# NODE-ADDR: the single wire shape for addressing any Live node — the frozen
# unit (design §1c). One `node` object replaces the retired flat combo
# (track_index|return_index|master + device_index + device_path) on every
# node-addressed action, and the SAME object is the as-value shape (a sidechain
# source is a track-terminal node). The dispatcher validates only `type='dict'`
# here; the nested grammar has one validation home — `handlers.device.
# validate_node_addr` — so target and value can't drift to two encodings.
_NODE_ADDR_GRAMMAR = (
    "A NodeAddr object addressing one Live node: "
    "{parent:{kind:'track'|'return'|'master', index?:int}, "
    "terminal?:'track'|'return'|'master'|'device'|'chain', "
    "device_index?:int, path?:[{chain_index:int,device_position:int},...], "
    "chain_index?:int}. "
    "parent.index is 1-based (omit for the master singleton). terminal "
    "defaults to 'device'. By terminal: track/return/master address the "
    "parent node itself (device_index/path/chain_index absent; terminal must "
    "equal parent.kind) — this is also the as-value shape; 'device' (default) "
    "needs device_index (1-based top-level device) + optional path (deeper "
    "rack descent: each step picks chain_index then device_position, 1-based); "
    "'chain' needs device_index + chain_index (which chain on that rack) + "
    "optional path (to reach a nested rack). Get path/chain_index from "
    "ableton_device(action='get_device_chains')."
)


def node_addr_spec(
    *, name: str = "node", required: bool = True, description: str = ""
) -> ParamSpec:
    """A ParamSpec for a NODE-ADDR ``node`` object — the single addressing unit.

    Shared by every node-addressed action (get_parameters / set_parameter /
    load / write_envelope / perform / clear device-param / set_sidechain) so
    the wire address shape is declared once. ``name`` lets the as-value uses
    (e.g. set_sidechain's ``source``) reuse the same grammar under a different
    key. The deep shape is validated by ``handlers.device.validate_node_addr``;
    the dispatcher only checks it's a dict.
    """
    return ParamSpec(
        name=name,
        type="dict",
        required=required,
        description=(description + " " if description else "") + _NODE_ADDR_GRAMMAR,
    )


# Module-level registry. Keyed by ``(tool, action_name)`` for O(1) dispatch.
_REGISTRY: dict[tuple[str, str], Action] = {}


def register(action: Action) -> Action:
    """Register an action. Raises if the (tool, action) pair already exists.

    Returns the action so chunks can do ``X = register(Action(...))`` if they
    want a handle, but typical usage is just ``register(Action(...))``.
    """
    key = (action.tool, action.name)
    if key in _REGISTRY:
        raise ValueError(f"Action already registered: {action.tool}({action.name!r})")
    _REGISTRY[key] = action
    return action


def register_help_actions() -> None:
    """Add a ``help`` action to every tool that doesn't have one yet.

    Idempotent — safe to call from server initialization. Help is purely
    metadata-driven, so the description is generic and the dispatcher
    generates the actual menu from the registry at call time.
    """
    for tool in TOOLS:
        if (tool, "help") in _REGISTRY:
            continue
        _REGISTRY[(tool, "help")] = Action(
            tool=tool,
            name="help",
            description=(
                f"List all actions on {tool}, with required/optional params, "
                f"examples, and tips."
            ),
            example=f"{tool}(action='help')",
        )


def get(tool: str, action: str) -> Action | None:
    """Look up an action. Returns ``None`` if not registered."""
    return _REGISTRY.get((tool, action))


def actions_for(tool: str) -> list[Action]:
    """All registered actions for a tool, sorted by name. ``help`` first."""
    actions = [a for (t, _), a in _REGISTRY.items() if t == tool]
    actions.sort(key=lambda a: (0 if a.name == "help" else 1, a.name))
    return actions


def action_names_for(tool: str) -> list[str]:
    """Just the action names (used in error responses for valid_actions)."""
    return [a.name for a in actions_for(tool)]


def all_actions() -> list[Action]:
    """Every registered action. Mostly useful for introspection / tests."""
    return list(_REGISTRY.values())


def _clear_registry_for_tests() -> None:
    """Test helper — never call from production code."""
    _REGISTRY.clear()


__all__ = [
    "TOOLS",
    "ParamType",
    "LiveOpKind",
    "ParamSpec",
    "LiveOp",
    "Action",
    "register",
    "register_help_actions",
    "get",
    "actions_for",
    "action_names_for",
    "all_actions",
]

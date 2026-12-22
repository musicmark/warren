"""Hooks for agents beyond the ones Warren supports itself (Claude Code, Antigravity / Gemini CLI, Codex). Stdlib only.

An extension: warren_activity.py loads this file when it is there. These formats belong to other projects and change
without notice, so support is best effort. An agent whose hook stops working is still covered by the file watcher,
and any MCP client can use `wrn mcp` instead.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

A = None  # the warren_activity module (set by register)
CLAUDE_EVENTS = {"pre": "PreToolUse", "post": "PostToolUse"}


def _spec() -> dict[str, dict]:
    return {
        "droid":    {"label": "Factory Droid", "style": "claude", "path": "~/.factory/hooks.json", "key": None,
                     "events": CLAUDE_EVENTS, "matcher": "*", "deny": "hso", "cli": ("droid",)},
        "qwen":     {"label": "Qwen Code", "style": "claude", "path": "~/.qwen/settings.json", "key": "hooks",
                     "events": CLAUDE_EVENTS, "matcher": "*", "deny": "hso", "cli": ("qwen",)},
        "auggie":   {"label": "Augment Auggie", "style": "claude", "path": "~/.augment/settings.json", "key": "hooks",
                     "events": CLAUDE_EVENTS, "matcher": ".*", "timeout": 10000, "deny": "hso", "cli": ("auggie",)},
        "devin":    {"label": "Devin (Windsurf successor)", "style": "claude", "path": A._appdata("devin", "config.json"), "key": "hooks",
                     "events": CLAUDE_EVENTS, "matcher": "", "deny": "block", "cli": ("devin",)},
        "copilot":  {"label": "GitHub Copilot CLI", "style": "copilot", "path": "~/.copilot/hooks/warren.json",
                     "events": {"pre": "preToolUse", "post": "postToolUse"}, "deny": "copilot", "cli": ("copilot",)},
        "cursor":   {"label": "Cursor", "style": "cursor", "path": "~/.cursor/hooks.json",
                     "events": {"pre": "preToolUse", "post": "postToolUse", "edit": "afterFileEdit"}, "deny": "cursor",
                     "cli": ("cursor-agent", "cursor")},
        "kiro":     {"label": "Kiro CLI", "style": "kiro", "path": "~/.kiro/hooks/warren.json",
                     "events": CLAUDE_EVENTS, "deny": "exit2", "cli": ("kiro-cli", "kiro")},
        "windsurf": {"label": "Windsurf (legacy Cascade)", "style": "windsurf", "path": "~/.codeium/windsurf/hooks.json",
                     "events": {"pre_run_command": "pre", "post_run_command": "post", "pre_write_code": "pre",
                                "post_write_code": "post"}, "deny": "exit2", "cli": ("windsurf",)},
        "opencode": {"label": "OpenCode", "style": "plugin", "path": "~/.config/opencode/plugins/warren.js",
                     "template": "opencode", "deny": "decision", "cli": ("opencode",)},
        "kilo":     {"label": "Kilo Code", "style": "plugin", "path": "~/.config/kilo/plugin/warren.js",
                     "template": "kilo", "deny": "decision", "cli": ("kilo", "kilocode")},
        "pi":       {"label": "Pi", "style": "plugin", "path": "~/.pi/agent/extensions/warren.ts",
                     "template": "pi", "deny": "decision", "cli": ("pi",)},
        "amp":      {"label": "Amp", "style": "plugin", "path": "~/.config/amp/plugins/warren.ts",
                     "template": "amp", "deny": "decision", "cli": ("amp",)},
    }


SPEC: dict[str, dict] = {}


def register(activity) -> None:
    """Add these agents to warren_activity's tables."""
    global A
    A = activity
    SPEC.update(_spec())
    A.SPEC.update(SPEC)
    A.INSTALLERS.update(copilot=_install_whole_file, kiro=_install_whole_file, cursor=_install_event_lists,
                        windsurf=_install_event_lists, plugin=_install_plugin)


def _install_whole_file(kind: str, path: Path, remove: bool) -> list[str]:
    if remove:
        if path.exists() and f"--kind {kind}" in path.read_text(encoding="utf-8", errors="replace"):  # only our own file
            path.unlink()
            return [path.name]
        return []
    if kind == "copilot":
        obj = {"version": 1, "hooks": {ev: [{"type": "command", "bash": A.hook_command(kind, ph, "sh"),
                                             "powershell": A.hook_command(kind, ph, "ps"), "timeoutSec": 10}]
                                       for ph, ev in SPEC[kind]["events"].items()}}
    else:  # kiro
        obj = {"version": "v1", "hooks": [{"name": f"warren-{ph}", "trigger": ev,
                                           "action": {"type": "command", "command": A.hook_command(kind, ph)}}
                                          for ph, ev in SPEC[kind]["events"].items()]}
    old = A.W._read_json(path, None)
    if old == obj:
        return []
    A._save(path, obj)
    return list(SPEC[kind]["events"].values())


def _install_event_lists(kind: str, path: Path, remove: bool) -> list[str]:
    """Cursor ({"version":1,"hooks":{ev:[{command}]}}) and old Windsurf ({"hooks":{ev:[{command,powershell}]}})."""
    s = A._load_obj(path, "hooks")
    if kind == "cursor":
        s.setdefault("version", 1)
    hooks = s.setdefault("hooks", {})
    changed = []
    items = SPEC[kind]["events"].items()
    pairs = [(ev, "post" if ph == "edit" else ph) for ph, ev in items] if kind == "cursor" else [(ev, ph) for ev, ph in items]
    flavor = "ps" if kind == "cursor" else "sh"
    for ev, ph in pairs:
        lst = hooks.get(ev, [])
        mine = [h for h in lst if A._ours(h.get("command"))]
        if remove:
            if mine:
                hooks[ev] = [h for h in lst if h not in mine]
                if not hooks[ev]:
                    hooks.pop(ev)
                changed.append(ev)
            continue
        if mine:
            continue
        h = {"command": A.hook_command(kind, ph, flavor)}
        if kind == "windsurf":
            h["show_output"] = False
            if os.name == "nt":
                h["powershell"] = A.hook_command(kind, ph, "ps")
        hooks.setdefault(ev, []).append(h)
        changed.append(ev)
    if changed:
        A._save(path, s)
    return changed


_JS_CORE = r"""// __MARK__ (generated by `wrn hook-install --kind __KIND__`; remove with `wrn hook-install --kind __KIND__ --remove`).
// Sends each tool call to Warren and blocks it only when Warren answers deny (for example: a file another agent locked).
import { spawnSync } from "node:child_process";
const WARREN = __ARGV__;
const KIND = "__KIND__";
function warren(event, payload) {
  try {
    const r = spawnSync(WARREN[0], [...WARREN.slice(1), "hook", "--kind", KIND, "--event", event],
      { input: JSON.stringify(payload), encoding: "utf8", timeout: 3000, windowsHide: true });
    const out = String(r.stdout || "").trim();
    if (!out) return null;
    const j = JSON.parse(out);
    return j && j.decision === "deny" ? String(j.reason || "blocked by Warren") : null;
  } catch (e) {
    return null;
  }
}
"""

_TEMPLATES = {
    "opencode": _JS_CORE + r"""
export const WarrenPlugin = async ({ directory }) => ({
  "tool.execute.before": async (input, output) => {
    const reason = warren("pre", { tool_name: input.tool, tool_input: output && output.args, session_id: input.sessionID, cwd: directory });
    if (reason) throw new Error(reason);
  },
  "tool.execute.after": async (input, output) => {
    warren("post", { tool_name: input.tool, tool_input: input.args, session_id: input.sessionID, cwd: directory });
  },
});
""",
    "kilo": _JS_CORE + r"""
const plugin = async ({ directory }) => ({
  "tool.execute.before": async (input, output) => {
    const reason = warren("pre", { tool_name: input.tool, tool_input: output && output.args, session_id: input.sessionID, cwd: directory });
    if (reason) throw new Error(reason);
  },
  "tool.execute.after": async (input, output) => {
    warren("post", { tool_name: input.tool, tool_input: input.args, session_id: input.sessionID, cwd: directory });
  },
});
export default { id: "warren", server: plugin };
""",
    "pi": _JS_CORE + r"""
function sid(ctx) {
  try { return ctx.sessionManager.getSessionId(); } catch (e) { return undefined; }
}
export default function (pi) {
  pi.on("tool_call", async (event, ctx) => {
    const reason = warren("pre", { tool_name: event.toolName, tool_input: event.input, tool_use_id: event.toolCallId,
      session_id: sid(ctx), cwd: ctx && ctx.cwd });
    if (reason) return { block: true, reason };
  });
  pi.on("tool_result", async (event, ctx) => {
    warren("post", { tool_name: event.toolName, tool_input: event.input, tool_use_id: event.toolCallId,
      tool_response: { isError: !!event.isError }, session_id: sid(ctx), cwd: ctx && ctx.cwd });
  });
}
""",
    "amp": _JS_CORE + r"""
export default function (amp) {
  amp.on("tool.call", async (event) => {
    const reason = warren("pre", { tool_name: event.tool, tool_input: event.input, tool_use_id: event.toolUseID,
      session_id: event.thread && event.thread.id, cwd: process.cwd() });
    if (reason) return { action: "reject-and-continue", message: reason };
  });
  amp.on("tool.result", async (event) => {
    warren("post", { tool_name: event.tool, tool_input: event.input, tool_use_id: event.toolUseID,
      tool_response: { success: event.status === "done" }, session_id: event.thread && event.thread.id, cwd: process.cwd() });
  });
}
""",
}


def plugin_source(kind: str) -> str:
    argv = [x.replace("\\", "/") for x in A._exe_argv()]
    return (_TEMPLATES[SPEC[kind]["template"]].replace("__MARK__", A.PLUGIN_MARK).replace("__KIND__", kind)
            .replace("__ARGV__", json.dumps(argv)))


def _install_plugin(kind: str, path: Path, remove: bool) -> list[str]:
    if remove:
        if path.exists() and A.PLUGIN_MARK in path.read_text(encoding="utf-8", errors="replace"):
            path.unlink()
            return [path.name]
        return []
    src = plugin_source(kind)
    if path.exists():
        old = path.read_text(encoding="utf-8", errors="replace")
        if old == src:
            return []
        if A.PLUGIN_MARK not in old:
            raise A.W.WarrenError(f"{path} already exists and was not made by Warren; not overwriting it")
    A.W._write_text(path, src)
    return [path.name]

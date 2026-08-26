"""Prompt contract for the bounded structured local-read Tool."""

DESCRIPTION = (
    "Run one structured, read-only PowerShell or local developer command inside the "
    "current workspace. Use it for filesystem, Git, process, service, command, version, "
    "or dependency facts when file Tools are insufficient. Supply one allowlisted executable "
    "and literal arguments; do not use scripts, pipelines, redirects, network commands, or "
    "commands that modify state. Independent read-only calls may be parallel. If the result is "
    "truncated, narrow the command; if it is unavailable, report that fact rather than trying "
    "a shell-string workaround."
)

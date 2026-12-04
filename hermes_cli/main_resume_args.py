"""``hermes chat`` session-argument steps split out of ``hermes_cli.main``: ``--in DIR``, ``--resume
@claude/@codex`` imports, and recreating a removed ``--tui -w`` worktree a resumed session needs (N8)."""

import os
import sys


def select_compatible_resume(args) -> None:
    """Resolve the resume picker and strict workspace-MRU selection to an ordinary session ID."""
    from agent.session_source import CLI_FAMILY_SOURCES
    from hermes_cli.main import _resolve_workspace_key, _session_db

    explicit = getattr(args, "resume", None)
    continued = getattr(args, "continue_last", None)
    latest = getattr(args, "resume_last", False)
    if sum(bool(value) for value in (explicit, continued, latest)) > 1:
        raise SystemExit("Choose one session selector: --resume, --session, --continue, or --last.")
    if not (explicit is True or latest):
        raise SystemExit("--all requires --last or --resume without a session.")

    if not latest and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("The resume picker needs a terminal. Pass a session ID, title, or --last.")

    if getattr(args, "in_dir", None):
        apply_in_dir(args)
        args.in_dir = os.getcwd()
    workspace = None if getattr(args, "resume_all", False) else _resolve_workspace_key()
    with _session_db() as db:
        rows = db.search_sessions(
            source=sorted(CLI_FAMILY_SOURCES | {"tui"}), workspace_key=workspace,
            limit=1 if latest else 500, skip_launch_stubs=True,
        ) if db is not None else []
    if not rows:
        raise SystemExit("No saved sessions found. Use 'hermes chat --resume --all' to include other workspaces.")
    if latest:
        args.resume = rows[0]["id"]
        return
    from hermes_cli.sessions_cmd_browse import _session_browse_picker
    args.resume = _session_browse_picker(rows)
    if not args.resume:
        raise SystemExit(0)


def apply_in_dir(args) -> None:
    """--in DIR: chdir first so workspace-scoped lookups key off DIR; pins the session there."""
    in_dir = getattr(args, "in_dir", None)
    if not in_dir:
        return
    # Git Bash / MSYS hands us POSIX-style paths (`--in ~` → `/c/Users/x`);
    # translate drive-root spellings to native Windows form. No-op elsewhere.
    from terminal_backends.local import _msys_to_windows_path

    _target_dir = os.path.abspath(os.path.expanduser(_msys_to_windows_path(in_dir)))
    if not os.path.isdir(_target_dir):
        print(f"Error: --in directory not found: {in_dir}")
        sys.exit(1)
    try:
        os.chdir(_target_dir)
    except OSError as e:
        print(f"Error: cannot enter --in directory {in_dir}: {e}")
        sys.exit(1)
    # Every cwd consumer (resolve_agent_cwd -> Codex app-server thread cwd, the
    # terminal tool, context-file discovery) prefers TERMINAL_CWD over the process
    # cwd, so a value inherited from a parent surface, the shell or .env outlives
    # this chdir and re-homes the session in the old directory (#106220). Refresh
    # it. An unset variable stays unset: the backends then derive from the new
    # process cwd (local exports it at cli import, docker mounts it, ssh and
    # container backends keep their own remote/sandbox default).
    if os.environ.get("TERMINAL_CWD", "").strip():
        os.environ["TERMINAL_CWD"] = _target_dir
    args.no_restore_cwd = True


def import_foreign_resume(args) -> None:
    """--resume @claude / @codex: import a foreign session and resume it."""
    _resume_foreign = getattr(args, "resume", None)
    if not (isinstance(_resume_foreign, str) and _resume_foreign.strip().lower() in ("@claude", "@codex")):
        return
    from hermes_cli.foreign_sessions import import_foreign_session, pick_foreign_session

    _picked = pick_foreign_session(_resume_foreign.strip().lower().lstrip("@"))
    if _picked is None:
        sys.exit(1)
    try:
        _imported_id = import_foreign_session(_picked.source, _picked.path)
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)
    print(f"✓ Imported as {_imported_id} — resuming it now.")
    print(f"  (later: hermes --resume {_imported_id})")
    args.resume = _imported_id


def recreate_resumed_tui_worktree(args) -> None:
    """A resumed session whose frozen cwd is a ``-w`` / ``--tui -w`` tree that quit removed gets that
    tree back before attaching, or the owner refuses every turn ``workspace_unavailable`` (N8)."""
    if not getattr(args, "resume", None) or getattr(args, "worktree", False):
        return
    from hermes_cli.session_worktree import restore
    tree = restore(args.resume)
    if tree:
        print(f"↪ recreated the session's worktree: {tree}")

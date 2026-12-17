# Strix CI Space Cleanup

The button opens a terminal with a preview. Nothing is removed unless you
type CLEAN. Running the script without options is preview-only.
It reports available root space and the measured change after cleanup.
It does not change the runner reserve or start, stop, cancel, or rerun CI.

Eligible data: generated mypy caches in Runspindle worktrees, with the
standard cache marker; at least 72 hours old and on the root filesystem.
Git histories, source files, admission/teardown evidence, local media,
images and active toolchains are outside this tool's scope.

Optional cache locations for a specific, completed rehearsal can be set in
the local-only file ~/.config/conky/ci-space-cleanup.json. Example (dummy
names; never list an active or unique environment):

    [
      {"kind":"cargo","path":".cache/strix-rehearsal.example/target"},
      {"kind":"review-dependencies","path":".codex/example-review.Preview/stage-desktop/.cache/codex-runtimes/codex-primary-runtime/dependencies"}
    ]

Leave the list empty unless you can verify those artifacts are
reproducible, unprotected and retired. Cargo directories must have both the
standard cache marker and build lock. The tool refuses active, recent,
linked, foreign-owned, cross-device, malformed, or uninspectable paths.
It rechecks before removal and uses same-filesystem quarantine renames so
a newly created cache at the original path is never removed. After an
unexpected interruption, a hidden .ci-cleanup-* sibling may remain; inspect
it manually and restore it if needed. The tool never auto-removes one.

Install the script under ~/.local/bin and the SVG under
~/.local/share/icons; make a new Xfce launcher using the icon and a command
like:

    xfce4-terminal --hold --execute /home/USER/.local/bin/strix-ci-space-cleanup --apply

To undo, remove just that launcher from Xfce and uninstall its script and
icon. No periodic job or privilege escalation is needed.

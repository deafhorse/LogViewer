# Persistent Log Store with Auto-Saved Workspace and Stale-File Detection

Instead of wiping the **Log Store** (`logview.db`) on every launch, `logview` keeps it across restarts and auto-saves the active **Workspace** (open log sources, active filter, sort order, and future annotations) separately from the **Global Library** (saved filters, recent folders, settings). Reopening the app resumes the active **Workspace** immediately (< 0.1 s) rather than losing an in-progress investigation or forcing a full re-parse, while `logview.db` stays separate from the legacy `logp.db`.

## Considered Options

- **Wipe `logview.db` on every start (previous decision)**: solved `logp.py` stale-data bug B7, but caused any accidental close or reboot to lose an active investigation and forced re-parsing on every launch.
- **Auto-save Workspace metadata only and re-parse on startup**: avoids stale disk usage, but adds a multi-second re-parse wait every time the app is reopened.
- **Manual Save Workspace only**: starts clean on launch, but loses unsaved filters, bookmarks, or highlights if the user forgets to save before closing.

## Consequences

- On relaunch, `logview` checks each open log source's size and modification time against what was loaded into the **Log Store**: changed/rotated files trigger a non-blocking banner with one-click **Reload changed files**, and moved/deleted files are badged **Missing on disk (cached)** with an option to remove them.
- A prominent **Clear / New Workspace** action explicitly wipes the **Log Store** and resets the active **Workspace** when starting a fresh investigation.
- Multiple named **Workspaces** remain deferred to Phase 5 once bookmarks and highlights exist to store inside them.

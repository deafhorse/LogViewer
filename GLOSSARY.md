# LogViewer

A local log analysis tool for loading, searching, filtering, and investigating large operational log files on Windows and Linux.

## Language

**Log Store**:
The local indexed copy of parsed log entries backing fast search, filtering, and scrolling for the active **Workspace**.
_Avoid_: Cache, database, DB

**Workspace**:
An active troubleshooting investigation, capturing its open log sources, active filter, sort order, and investigation-specific annotations.
_Avoid_: Session, project, tab

**Global Library**:
Reusable user items shared across all **Workspaces**, such as saved filters, highlight presets, recent folders, and application settings.
_Avoid_: Config, user state, preferences

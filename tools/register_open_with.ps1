# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
<#
.SYNOPSIS
    Add "Open with LogView" to Explorer's context menu for .log, .txt, .jsonl
    and .gz files - for the current user only.

.DESCRIPTION
    Writes only under HKCU:\Software\Classes, so it needs no administrator
    rights and never changes another user's settings.  It does not steal the
    default program for an extension: it adds a menu entry (and lists LogView
    under "Open with"), so double-click keeps doing what it did before.

.PARAMETER ExePath
    Full path of LogView.exe.  Default: dist\LogView\LogView.exe beside this
    repository.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\register_open_with.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\register_open_with.ps1 -ExePath "C:\Tools\LogView\LogView.exe"
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$ExePath = ''
)

$ErrorActionPreference = 'Stop'
$progId = 'LogView.Document'
$extensions = @('.log', '.txt', '.jsonl', '.gz')
$classes = 'HKCU:\Software\Classes'
$commandLine = ''

if (-not $ExePath) {
    $ExePath = Join-Path (Split-Path -Parent $PSScriptRoot) 'dist\LogView\LogView.exe'
}

try {
    $ExePath = (Resolve-Path -LiteralPath $ExePath -ErrorAction Stop).Path
}
catch {
    Write-Error ("LogView.exe was not found at '{0}'. Build it first " +
        "(python tools\build_exe.py) or pass -ExePath." -f $ExePath)
    exit 1
}

$commandLine = '"{0}" "%1"' -f $ExePath

# One program id: kind name, icon, and the command that opens one file.
New-Item -Path "$classes\$progId\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path "$classes\$progId" -Name '(default)' -Value 'LogView log file'
New-Item -Path "$classes\$progId\DefaultIcon" -Force | Out-Null
Set-ItemProperty -Path "$classes\$progId\DefaultIcon" -Name '(default)' -Value ('"{0}",0' -f $ExePath)
Set-ItemProperty -Path "$classes\$progId\shell\open\command" -Name '(default)' -Value $commandLine

foreach ($extension in $extensions) {
    # The Explorer context-menu entry for this extension.
    $entry = "$classes\SystemFileAssociations\$extension\shell\LogView"
    New-Item -Path "$entry\command" -Force | Out-Null
    Set-ItemProperty -Path $entry -Name 'MUIVerb' -Value 'Open with LogView'
    Set-ItemProperty -Path $entry -Name 'Icon' -Value ('"{0}",0' -f $ExePath)
    Set-ItemProperty -Path "$entry\command" -Name '(default)' -Value $commandLine

    # Also offer LogView in the "Open with" chooser.
    $openWith = "$classes\$extension\OpenWithProgids"
    New-Item -Path $openWith -Force | Out-Null
    New-ItemProperty -Path $openWith -Name $progId -Value ([byte[]]@()) -PropertyType Binary -Force | Out-Null

    Write-Host ("Registered 'Open with LogView' for {0}" -f $extension)
}

Write-Host ''
Write-Host ("Program: {0}" -f $ExePath)
Write-Host 'Done. Right-click a .log, .txt, .jsonl or .gz file to try it.'
Write-Host 'No administrator rights were used; undo with tools\unregister_open_with.ps1.'

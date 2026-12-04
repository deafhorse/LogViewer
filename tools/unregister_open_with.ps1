# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
<#
.SYNOPSIS
    Remove what tools\register_open_with.ps1 added for the current user.

.DESCRIPTION
    Deletes only LogView's own keys under HKCU:\Software\Classes.  The default
    program of .log, .txt, .jsonl and .gz is left exactly as it was, and other
    entries in "Open with" are untouched.  No administrator rights needed.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\unregister_open_with.ps1
#>
#Requires -Version 5.1
[CmdletBinding()]
param()

$progId = 'LogView.Document'
$extensions = @('.log', '.txt', '.jsonl', '.gz')
$classes = 'HKCU:\Software\Classes'

foreach ($extension in $extensions) {
    $entry = "$classes\SystemFileAssociations\$extension\shell\LogView"
    Remove-Item -Path $entry -Recurse -Force -ErrorAction SilentlyContinue

    # Remove just our value; the key and other programs stay.
    $openWith = "$classes\$extension\OpenWithProgids"
    Remove-ItemProperty -Path $openWith -Name $progId -ErrorAction SilentlyContinue

    Write-Host ("Removed 'Open with LogView' for {0}" -f $extension)
}

Remove-Item -Path "$classes\$progId" -Recurse -Force -ErrorAction SilentlyContinue

Write-Host 'Done. The default programs were not changed.'

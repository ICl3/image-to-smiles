# Copy a ChemDraw CDXML document to the Windows clipboard as a native
# ChemDraw object, so PowerPoint can paste it as an editable OLE shape.
# Pure ASCII on purpose: Windows PowerShell 5.1 mis-decodes BOM-less UTF-8.
param(
    [Parameter(Mandatory = $true)]
    [string]$CdxmlPath
)

$ErrorActionPreference = 'Stop'
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $OutputEncoding

$app = $null
$doc = $null
$result = $null
$exitCode = 0

try {
    Add-Type -AssemblyName System.Windows.Forms

    if (-not (Test-Path -LiteralPath $CdxmlPath -PathType Leaf)) {
        throw "CDXML file not found: $CdxmlPath"
    }

    foreach ($progId in @('ChemDraw_x64.Application', 'ChemDraw.Application')) {
        try {
            $app = New-Object -ComObject $progId
            break
        } catch {
            $app = $null
        }
    }
    if ($null -eq $app) {
        throw 'CHEMDRAW_NOT_AVAILABLE: no ChemDraw COM automation server is registered.'
    }

    try { $app.Visible = $false } catch { }
    $doc = $app.Documents.Open($CdxmlPath)

    $count = [int]$doc.Objects.Count
    if ($count -lt 1) {
        throw 'ChemDraw opened the document but found no selectable objects.'
    }
    for ($i = 1; $i -le $count; $i++) {
        $doc.Objects.Item($i).Selected = $true
    }
    $selected = [int]$doc.Selection.Objects.Count
    if ($selected -lt 1) {
        throw 'ChemDraw selected no objects.'
    }

    $doc.Selection.Objects.Copy()
    Start-Sleep -Milliseconds 250

    $dataObject = [System.Windows.Forms.Clipboard]::GetDataObject()
    $formats = @($dataObject.GetFormats($false))
    if (($formats -notcontains 'Embed Source') -or ($formats -notcontains 'Object Descriptor')) {
        throw ('ChemDraw did not put a pasteable OLE object on the clipboard. Formats: ' + ($formats -join ', '))
    }

    $result = [ordered]@{
        ok = $true
        objects = $count
        selected = $selected
        formats = $formats
    }
}
catch {
    $exitCode = 2
    $message = $_.Exception.Message
    if ($message -match 'CHEMDRAW_NOT_AVAILABLE|80040154|Class not registered|ActiveX component') {
        $message = 'CHEMDRAW_NOT_AVAILABLE: ' + $message
    }
    $result = [ordered]@{ ok = $false; error = $message }
}
finally {
    if ($null -ne $doc) {
        try { $doc.Close() } catch { }
    }
    if ($null -ne $app) {
        try { $app.Quit() } catch { }
    }
    # Do not call ReleaseComObject here: releasing the ChemDraw app can block for
    # ~40 seconds. Quit() already tells ChemDraw to exit; the PowerShell process
    # ending releases the COM references, and the clipboard OLE data survives.
}

$result | ConvertTo-Json -Compress -Depth 5
exit $exitCode

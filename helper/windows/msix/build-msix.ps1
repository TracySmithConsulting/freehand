# Package the FreeHand app for Windows for the Microsoft Store (MSIX).
#
#   helper\windows\build.cmd                     # makes FreeHandHelper.exe
#   pwsh helper\windows\msix\build-msix.ps1      # makes helper\windows\FreeHand.msix
#
# The Store signs what it publishes, so the package is left unsigned. For a
# test install on one computer, -CertThumbprint signs it with a certificate
# from your own certificate store (Cert:\CurrentUser\My).
#
# Name, Publisher and PublisherName are FreeHand's Store identity, from
# Partner Center (Product identity, Store ID 9NHGWS0Q83Z8). A test-signed
# copy needs -Publisher set to its own certificate's subject instead.
param(
    [string]$Exe = (Join-Path $PSScriptRoot '..\FreeHandHelper.exe'),
    [string]$Out = (Join-Path $PSScriptRoot '..\FreeHand.msix'),
    [string]$Name = 'TracySmithConsulting.FreeHand',
    [string]$Publisher = 'CN=73636261-1B23-4110-9A96-7D47BC32044C',
    [string]$PublisherName = 'Tracy Smith Consulting',
    [string]$CertThumbprint = ''
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

if (-not (Test-Path $Exe)) { throw "Build the app first (helper\windows\build.cmd): $Exe isn't there." }

# The Windows SDK's packaging tools, newest first.
$kits = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
function Find-Tool($tool) {
    $found = Get-ChildItem $kits -Directory -ErrorAction SilentlyContinue | Where-Object Name -like '10.*' |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName "x64\$tool" } | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $found) { throw "Couldn't find $tool. It comes with the Windows SDK." }
    $found
}
$makeappx = Find-Tool 'makeappx.exe'

# The version comes from the app itself. The Store wants the last part to be 0.
$source = Get-Content (Join-Path $PSScriptRoot '..\FreeHandHelper.cs') -Raw
if ($source -notmatch 'AssemblyVersion\("(\d+)\.(\d+)\.(\d+)\.\d+"\)') { throw "Couldn't read the app's version." }
$version = "$($Matches[1]).$($Matches[2]).$($Matches[3]).0"

# What goes into the package.
$layout = Join-Path $PSScriptRoot 'layout'
if (Test-Path $layout) { Remove-Item $layout -Recurse -Force }
New-Item -ItemType Directory -Force (Join-Path $layout 'Assets') | Out-Null
Copy-Item $Exe (Join-Path $layout 'FreeHand.exe')

$manifest = (Get-Content (Join-Path $PSScriptRoot 'AppxManifest.xml') -Raw).
    Replace('$NAME$', $Name).Replace('$PUBLISHER$', [Security.SecurityElement]::Escape($Publisher)).
    Replace('$VERSION$', $version).Replace('$PUBLISHER_NAME$', [Security.SecurityElement]::Escape($PublisherName))
[IO.File]::WriteAllText((Join-Path $layout 'AppxManifest.xml'), $manifest, (New-Object Text.UTF8Encoding $false))

# Plain logos, drawn here so no pictures need keeping in the repository:
# white "FH" on dark blue, which has strong contrast at every size.
function New-Logo([int]$size, [string]$file) {
    $bmp = New-Object Drawing.Bitmap $size, $size
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.TextRenderingHint = 'AntiAliasGridFit'
    $g.Clear([Drawing.Color]::FromArgb(255, 0x1F, 0x3A, 0x93))
    $font = New-Object Drawing.Font 'Segoe UI', ([single]($size * 0.38)), ([Drawing.FontStyle]::Bold), ([Drawing.GraphicsUnit]::Pixel)
    $fmt = New-Object Drawing.StringFormat
    $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
    $g.DrawString('FH', $font, [Drawing.Brushes]::White, (New-Object Drawing.RectangleF 0, 0, $size, $size), $fmt)
    $bmp.Save((Join-Path $layout "Assets\$file"), [Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose(); $font.Dispose()
}
New-Logo 44 'Square44x44Logo.png'
New-Logo 150 'Square150x150Logo.png'
New-Logo 50 'StoreLogo.png'

if (Test-Path $Out) { Remove-Item $Out -Force }
& $makeappx pack /o /d $layout /p $Out
if ($LASTEXITCODE -ne 0) { throw "makeappx couldn't make the package." }

if ($CertThumbprint) {
    $signtool = Find-Tool 'signtool.exe'
    & $signtool sign /fd SHA256 /sha1 $CertThumbprint /s My $Out
    if ($LASTEXITCODE -ne 0) { throw "signtool couldn't sign the package." }
}
Write-Output "Made $Out (FreeHand $version, $Name)"

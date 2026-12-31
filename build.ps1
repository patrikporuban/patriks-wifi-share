# Zostaví samostatný program pre Windows: dist\WiFi-Share-<verzia>-windows.zip
# Treba: Python 3.13, pip install -r wifishare\requirements.txt pyinstaller
param([string]$Version = '1.0.0', [switch]$Installer, [string]$Work = (Join-Path $env:TEMP 'wifishare-build'))
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot; $dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Force $Work, $dist | Out-Null
$out = Join-Path $Work 'out'              # mimo projektu: v dlhej ceste by súbory prekročili 260 znakov

$n = (($Version -split '\.') + 0, 0, 0, 0)[0..3] -join ', '
$info = Join-Path $Work 'version.txt'
[IO.File]::WriteAllText($info, @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($n), prodvers=($n), mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', "Patrik's WiFi Share"), StringStruct('ProductName', "Patrik's WiFi Share"),
    StringStruct('FileVersion', '$Version'), StringStruct('ProductVersion', '$Version'),
    StringStruct('OriginalFilename', 'Patriks WiFi Share.exe')])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"@)

$verDir = Join-Path $Work 'app-version'; New-Item -ItemType Directory -Force $verDir | Out-Null
[IO.File]::WriteAllText((Join-Path $verDir 'version.txt'), $Version)      # ukazuje sa v Nastaveniach

python -m PyInstaller "$root\wifishare\app.py" --name 'Patriks WiFi Share' --windowed --onedir --noconfirm --clean --log-level WARN `
    --icon "$root\wifishare\ui\icon.ico" --add-data "$root\wifishare\ui;ui" --add-data "$verDir\version.txt;." --version-file $info --noupx `
    --hidden-import pystray._win32 --exclude-module tkinter --exclude-module numpy --exclude-module unittest `
    --distpath $out --workpath $Work --specpath $Work
if ($LASTEXITCODE) { throw 'PyInstaller zlyhal' }

# Súbory rozbalené zo stiahnutého zipu majú značku „z internetu“ a .NET by vlastné knižnice programu odmietol načítať.
[IO.File]::WriteAllText((Join-Path $out 'Patriks WiFi Share\Patriks WiFi Share.exe.config'),
    '<?xml version="1.0" encoding="utf-8"?><configuration><runtime><loadFromRemoteSources enabled="true"/></runtime></configuration>')

$zip = Join-Path $dist "Patriks-WiFi-Share-$Version-windows.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $out 'Patriks WiFi Share') -DestinationPath $zip
Get-Item $zip | Select-Object Name, @{ n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }

# Inštalátor (Inno Setup 6). S prepínačom -Installer je povinný, inak sa bez Inno Setupu preskočí.
$iscc = @((Get-Command iscc -ErrorAction Ignore).Source
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($iscc) {
    & $iscc /Qp "/DVersion=$Version" "/DSource=$(Join-Path $out 'Patriks WiFi Share')" "/DOut=$dist" "$root\installer\setup.iss"
    if ($LASTEXITCODE) { throw 'Inno Setup zlyhal' }
}
elseif ($Installer) { throw 'Inno Setup 6 sa nenašiel (winget install JRSoftware.InnoSetup)' }
else { Write-Warning 'Inno Setup 6 sa nenašiel, inštalátor sa nezostavil.' }

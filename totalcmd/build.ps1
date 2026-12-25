# Zostaví plugin pre Total Commander (64 aj 32 bitov) do jedného zipu, ktorý Total Commander po otvorení sám ponúkne nainštalovať.
# Treba: Zig 0.17.1 (winget install zig.zig, alebo pip install ziglang==0.17.1)
param([string]$Version = '1.0.0', [string]$Work = (Join-Path $env:TEMP 'wifishare-plugin'))
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot; $dist = Join-Path (Split-Path $root) 'dist'; $out = Join-Path $Work 'out'
New-Item -ItemType Directory -Force $out, $dist | Out-Null

$zig = Get-Command zig -ErrorAction Ignore
if (-not $zig) { $zig = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\zig.zig*" -Recurse -Filter zig.exe -ErrorAction Ignore | Select-Object -First 1 -ExpandProperty FullName }
function Invoke-Zig { if ($zig) { & $zig @args } else { python -m ziglang @args }; if ($LASTEXITCODE) { throw 'Zig zlyhal' } }

Copy-Item (Join-Path (Split-Path $root) 'wifishare\ui\icon.ico'), "$root\telefon.ico", "$root\pocitac.ico" $Work
$n = (($Version -split '\.') + 0, 0, 0, 0)[0..3] -join ','
$rc = Join-Path $Work 'version.rc'
[IO.File]::WriteAllText($rc, @"
1 ICON "icon.ico"
2 ICON "telefon.ico"
3 ICON "pocitac.ico"
1 VERSIONINFO
FILEVERSION $n
PRODUCTVERSION $n
FILEOS 0x40004
FILETYPE 2
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904B0"
    BEGIN
      VALUE "FileDescription", "Patrik's WiFi Share plugin for Total Commander"
      VALUE "ProductName", "Patrik's WiFi Share"
      VALUE "FileVersion", "$Version"
      VALUE "ProductVersion", "$Version"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
"@)

foreach ($t in @(@('x86_64', 'WiFiShare.wfx64'), @('x86', 'WiFiShare.wfx'))) {
    $dll = Join-Path $Work "$($t[0]).dll"
    Invoke-Zig cc -target "$($t[0])-windows-gnu" -shared -O2 -s -std=c11 -Wall -Wextra -Werror `
        -o $dll "$root\wifishare.c" "$root\wifishare.def" $rc -ladvapi32 -lgdi32 -luser32
    Copy-Item $dll (Join-Path $out $t[1])
}
Copy-Item "$root\pluginst.inf" $out
$zip = Join-Path $dist "Patriks-WiFi-Share-$Version-total-commander.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path "$out\*" -DestinationPath $zip
Get-Item $zip | Select-Object Name, @{ n = 'kB'; e = { [math]::Round($_.Length / 1KB) } }

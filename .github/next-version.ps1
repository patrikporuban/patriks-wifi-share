# Z existujúcich značiek (v1.2.3) určí číslo ďalšieho vydania. Bez značiek je to 1.0.0.
param([string[]]$Tags = @(), [ValidateSet('oprava', 'novinka', 'velka')][string]$Zmena = 'oprava')
$last = $Tags | Where-Object { $_ -match '^v\d+\.\d+\.\d+$' } | ForEach-Object { [version]$_.Substring(1) } | Sort-Object | Select-Object -Last 1
if (-not $last) { return '1.0.0' }
switch ($Zmena) {
    'oprava' { "$($last.Major).$($last.Minor).$($last.Build + 1)" }
    'novinka' { "$($last.Major).$($last.Minor + 1).0" }
    'velka' { "$($last.Major + 1).0.0" }
}

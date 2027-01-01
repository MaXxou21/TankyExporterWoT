# Recrée l'exécutable et le ZIP à partager. Le plus simple : double-clique sur compiler.bat.
# Résultat : dist\Tanky Exporter WoT\Tanky Exporter WoT.exe et dist\Tanky Exporter WoT.zip
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$app = Join-Path $PSScriptRoot 'dist\Tanky Exporter WoT'

# Lance un programme et renvoie $true s'il réussit. Ses messages ne sont pas pris pour des erreurs PowerShell.
function Invoke-Tool([string]$Exe, [string[]]$Arguments, [switch]$Quiet) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        if ($Quiet) { & $Exe @Arguments 2>&1 | Out-Null } else { & $Exe @Arguments | Out-Host }
        return ($LASTEXITCODE -eq 0)
    } catch { return $false } finally { $ErrorActionPreference = $old }
}

if (Get-Process | Where-Object { $_.Path -eq "$app\Tanky Exporter WoT.exe" }) { throw 'Tanky Exporter WoT est ouvert : ferme-le, puis recommence.' }

# Un dossier .venv copié depuis un autre PC ne fonctionne pas : il est alors recréé.
if (-not ((Test-Path $py) -and (Invoke-Tool $py @('-c', 'import sys') -Quiet))) {
    $check = 'import sys, struct; sys.exit(0 if sys.version_info >= (3, 12) and struct.calcsize(''P'') == 8 else 1)'
    $found = $null
    foreach ($c in @(@('py', '-3.12'), @('py', '-3.13'), @('python'), @('py', '-3'))) {
        $rest = @($c | Select-Object -Skip 1)
        if ((Get-Command $c[0] -ErrorAction SilentlyContinue) -and (Invoke-Tool $c[0] ($rest + @('-c', $check)) -Quiet)) { $found = $c; break }
    }
    if (-not $found) { throw 'Python 3.12 (64 bits) est introuvable. Installe-le depuis python.org en cochant « Add python.exe to PATH », puis recommence.' }
    Write-Host "Préparation de Python ($($found -join ' '))..."
    if (-not (Invoke-Tool $found[0] (@($found | Select-Object -Skip 1) + @('-m', 'venv', '--clear', '.venv')))) { throw 'La création du dossier .venv a échoué.' }
}
if (-not (Invoke-Tool $py @('-c', 'import numpy, PIL, webview, PyInstaller') -Quiet)) {
    Write-Host 'Téléchargement des composants...'
    if (-not (Invoke-Tool $py @('-m', 'pip', 'install', '-r', 'requirements.txt'))) { throw 'Le téléchargement des composants a échoué. Vérifie la connexion Internet. Avec une version de Python très récente, installe plutôt Python 3.12.' }
}

$ok = Invoke-Tool $py @('-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--log-level', 'WARN', '--name', 'Tanky Exporter WoT', '--icon', 'icone.ico',
    '--add-data', 'wotexporter/web;wotexporter/web', '--add-data', 'wotexporter/blender_bridge.py;wotexporter',
    '--exclude-module', 'pytest', '--exclude-module', 'tkinter', 'main.py')
if (-not $ok) { throw 'La compilation a échoué. Le détail est affiché au-dessus.' }
Copy-Item wotexporter\web\aide.html "$app\Guide.html"
Remove-Item build, 'Tanky Exporter WoT.spec' -Recurse -Force
Compress-Archive -LiteralPath $app -DestinationPath 'dist\Tanky Exporter WoT.zip' -Force
Write-Host "Terminé. À envoyer à tes amis : dist\Tanky Exporter WoT.zip"

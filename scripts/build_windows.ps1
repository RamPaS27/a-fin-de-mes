# Genera dist\AFinDeMes-<versión>-win64.zip (ejecutar en Windows, desde PowerShell).
# Uso:  .\scripts\build_windows.ps1 [-Portable]
#   -Portable  incluye un portable.txt (los datos se guardan en la carpeta «datos» junto al .exe)
param([switch]$Portable)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Test-Path .venv)) { python -m venv .venv }
$py = ".venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -e . pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Fallo al instalar dependencias" }

# Traducciones: .ts -> .qm
Get-ChildItem locales\*.ts | ForEach-Object {
    $qm = [IO.Path]::ChangeExtension($_.FullName, ".qm")
    & .venv\Scripts\pyside6-lrelease.exe $_.FullName -qm $qm
    if ($LASTEXITCODE -ne 0) { throw "Fallo al compilar $($_.Name)" }
}

if (Test-Path build) { Remove-Item -Recurse -Force build }
if (Test-Path dist\AFinDeMes) { Remove-Item -Recurse -Force dist\AFinDeMes }
& $py -m PyInstaller packaging\afm.spec --noconfirm --distpath dist --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller falló" }

$version = (& $py -c "from importlib.metadata import version; print(version('afm'))").Trim()
if ($Portable) {
    Set-Content -Path dist\AFinDeMes\portable.txt -Value "Borra este archivo para guardar los datos en el perfil de usuario." -Encoding UTF8
}
$zip = "dist\AFinDeMes-$version-win64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\AFinDeMes -DestinationPath $zip
Write-Host "Listo: $zip"

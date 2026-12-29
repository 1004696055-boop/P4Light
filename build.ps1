param([switch]$OneFile)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Create .venv and install requirements.txt first.' }
$p4 = (Get-Command p4.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
if ((Get-AuthenticodeSignature -LiteralPath $p4).Status -ne 'Valid') { throw 'A signed Perforce CLI is required.' }
New-Item -ItemType Directory -Force -Path build | Out-Null
@"
from main import application
from widgets import pix
app = application()
assert pix('brand', 128).save('build/app.ico', 'ICO')
"@ | & $python -X utf8 -
if ($LASTEXITCODE) { throw 'Icon export failed.' }
# Stage only package code and dependencies. Never copy npm shims, profiles or auth stores.
$node = (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
if ((Get-AuthenticodeSignature -LiteralPath $node).Status -ne 'Valid') { throw 'A signed Node.js runtime is required.' }
$npm = Split-Path (Get-Command popo-cli.cmd -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$runtime = Join-Path $PSScriptRoot ('build\popo-runtime-' + [guid]::NewGuid().ToString('N'))
@"
from pathlib import Path
import shutil, subprocess, sys, urllib.request
node, npm, root = map(Path, sys.argv[1:])
root.mkdir()
shutil.copy2(node, root / 'node.exe')
version = subprocess.check_output([node, '-v'], text=True).strip()
license = root.parent / f'NODE-LICENSE-{version}.txt'
if not license.exists():
    with urllib.request.urlopen(f'https://raw.githubusercontent.com/nodejs/node/{version}/LICENSE', timeout=30) as r:
        license.write_bytes(r.read())
shutil.copy2(license, root / 'LICENSE-Node.txt')
for name in ('popo', 'fabric'):
    package = Path('node_modules') / ('@' + name) / 'cli'
    src, dest = npm / package, root / package
    for part in ('bin', 'dist', 'node_modules'):
        if (src / part).is_dir():
            shutil.copytree(src / part, dest / part, ignore=shutil.ignore_patterns('.bin', '.npmrc', '.env*', '*.ts', '*.map', 'README*'))
    for file in src.iterdir():
        if file.is_file() and file.name.lower().startswith(('package.json', 'license', 'notice')):
            shutil.copy2(file, dest / file.name)
    if not (dest / 'bin' / (name + '.js')).is_file():
        raise SystemExit(f'Missing {name} CLI')
"@ | & $python -X utf8 - $node $npm $runtime
if ($LASTEXITCODE) { throw 'POPO runtime staging failed.' }
$mode = if ($OneFile) { '--onefile' } else { '--onedir' }
$name = if ($OneFile) { 'P4Light-v25-Windows-x64' } else { 'P4Light' }
& $python -X utf8 -m PyInstaller --windowed $mode --noconfirm --noupx --name $name --icon "$PSScriptRoot\build\app.ico" --specpath build --workpath build/pyinstaller --distpath dist/v25 --add-binary "$p4;p4" --add-data "$runtime;popo-runtime" --add-data "$PSScriptRoot\check.svg;." --add-data "$PSScriptRoot\send-file.ps1;." main.py
if ($LASTEXITCODE) { throw 'Build failed.' }
if (-not $OneFile) { Copy-Item -LiteralPath README.md -Destination 'dist\v25\P4Light\README.md' -Force }

$stage = Get-Item -LiteralPath $runtime
if ($stage.Parent.FullName -eq (Join-Path $PSScriptRoot 'build') -and $stage.Name -match '^popo-runtime-[0-9a-f]{32}$' -and !$stage.LinkType -and (Resolve-Path -LiteralPath $runtime).Path -eq $runtime) {
    Remove-Item -LiteralPath $stage.FullName -Recurse -Force
}

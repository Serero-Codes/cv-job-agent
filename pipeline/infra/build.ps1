# Builds the Lambda bundle into pipeline/infra/.build (code + profile.json + deps).
# Usage (from repo root):
#   .\pipeline\infra\build.ps1
#   sam deploy --guided --template-file pipeline\infra\template.yaml
$ErrorActionPreference = "Stop"
$infra = $PSScriptRoot
$pipeline = Split-Path $infra -Parent
$root = Split-Path $pipeline -Parent
$build = Join-Path $infra ".build"

Write-Host "Snapshotting CV profile from server.js + templates..."
Push-Location $root
python -m pipeline.scripts.export_profile
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "export_profile failed" }
Pop-Location

if (Test-Path $build) { Remove-Item -Recurse -Force $build }
New-Item -ItemType Directory -Force (Join-Path $build "pipeline") | Out-Null

Write-Host "Copying pipeline package..."
robocopy $pipeline (Join-Path $build "pipeline") /E /XD infra tests __pycache__ .aws-sam /XF .env proxies.txt *.pyc | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed" }

$cvs = Join-Path $root "cvs"
if (Test-Path $cvs) {
  Write-Host "Bundling CV PDFs from cvs\ ..."
  New-Item -ItemType Directory -Force (Join-Path $build "pipeline\cvs") | Out-Null
  Copy-Item (Join-Path $cvs "*.pdf") (Join-Path $build "pipeline\cvs")
}

Write-Host "Installing Linux arm64 wheels for Lambda (python3.13)..."
python -m pip install -r (Join-Path $pipeline "requirements.txt") -t $build `
  --platform manylinux2014_aarch64 --implementation cp --python-version 3.13 `
  --only-binary=:all: --upgrade --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# boto3 is already in the Lambda runtime; drop it to keep the bundle small
Get-ChildItem $build -Directory | Where-Object { $_.Name -match '^(boto3|botocore|s3transfer)' } |
  Remove-Item -Recurse -Force

Write-Host "Bundle ready at $build"

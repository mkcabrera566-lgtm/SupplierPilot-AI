$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '../..')
Push-Location $root
try {
  docker compose -f docker-compose.yml config --quiet
  if ($LASTEXITCODE -ne 0) { throw 'Base Compose validation failed' }
  docker compose -f docker-compose.yml -f compose.dev.yml --profile app --profile s3 config --quiet
  if ($LASTEXITCODE -ne 0) { throw 'Dev Compose validation failed' }
  $files = Get-ChildItem -Recurse -File | Where-Object { ($_.Extension -in '.sh', '.sql', '.yml' -or $_.Name -eq 'Dockerfile') -and $_.FullName -notmatch '[\\/]([.]git|node_modules|[.]venv)[\\/]' }
  foreach ($file in $files) {
    $bytes = [IO.File]::ReadAllBytes($file.FullName)
    for ($i = 0; $i -lt $bytes.Length - 1; $i++) {
      if ($bytes[$i] -eq 13 -and $bytes[$i + 1] -eq 10) { throw "CRLF found in $($file.FullName)" }
    }
  }
  Write-Host 'Compose and LF checks passed.'
} finally { Pop-Location }

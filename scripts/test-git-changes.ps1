$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\git-changes.ps1")

$tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
$testRoot = Join-Path $tempRoot "self-maintainer-git-changes-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $testRoot | Out-Null

try {
  Push-Location $testRoot
  try {
    git init -b main | Out-Null
    git config user.email "test@example.com"
    git config user.name "Test User"
    [System.IO.File]::WriteAllText((Join-Path $testRoot "kept.txt"), "base kept")
    [System.IO.File]::WriteAllText((Join-Path $testRoot "reverted.txt"), "base reverted")
    git add -- kept.txt reverted.txt
    git commit -m "test: create base" | Out-Null

    git switch -c review-response | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $testRoot "kept.txt"), "head kept")
    [System.IO.File]::WriteAllText((Join-Path $testRoot "reverted.txt"), "head reverted")
    git add -- kept.txt reverted.txt
    git commit -m "test: create pull request changes" | Out-Null

    [System.IO.File]::WriteAllText((Join-Path $testRoot "reverted.txt"), "base reverted")
    [System.IO.File]::WriteAllText((Join-Path $testRoot "replacement.txt"), "replacement")
  }
  finally {
    Pop-Location
  }

  $actual = @(Get-NetPullRequestChangedFiles -TargetRoot $testRoot -BaseBranch "main")
  $expected = @("kept.txt", "replacement.txt")
  if (($actual -join "|") -ne ($expected -join "|")) {
    throw "Unexpected net changed files. Expected $($expected -join ', '); got $($actual -join ', ')."
  }
  Write-Host "git change tests passed"
}
finally {
  $resolvedTestRoot = [System.IO.Path]::GetFullPath($testRoot)
  if (-not $resolvedTestRoot.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to remove test directory outside the system temp root: $resolvedTestRoot"
  }
  Remove-Item -LiteralPath $resolvedTestRoot -Recurse -Force -ErrorAction SilentlyContinue
}

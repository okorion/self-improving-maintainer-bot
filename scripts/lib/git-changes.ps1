function Get-NetPullRequestChangedFiles {
  param(
    [string]$TargetRoot,
    [string]$BaseBranch
  )

  Push-Location $TargetRoot
  try {
    $tracked = @(git diff --name-only $BaseBranch --)
    if ($LASTEXITCODE -ne 0) {
      throw "git diff --name-only $BaseBranch failed."
    }
    $untracked = @(git ls-files --others --exclude-standard --)
    if ($LASTEXITCODE -ne 0) {
      throw "git ls-files --others failed."
    }

    return @(
      @($tracked) + @($untracked) |
        Where-Object { $_ } |
        ForEach-Object { $_.Replace("\", "/") } |
        Sort-Object -Unique
    )
  }
  finally {
    Pop-Location
  }
}

<#
.SYNOPSIS
    Back up the job-agent stack into backups\<timestamp>\.

.DESCRIPTION
    1. pg_dumpall from the running postgres container into postgres.sql (the consistent copy).
    2. Stops the stack, tars each named volume into <volume>.tar.gz, and starts the stack again.

    Only creates files. It never deletes or overwrites anything, and never removes volumes.
    The backup holds all your data, including logins: keep it off shared drives and out of git
    (backups/ is git-ignored), and keep a copy off this machine.

.PARAMETER Destination
    Folder that receives the timestamped backup folder. Defaults to backups\ in the project root.
#>
[CmdletBinding()]
param(
    [string]$Destination = (Join-Path (Split-Path -Parent $PSScriptRoot) 'backups')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
# Names as used in compose.yaml; compose maps them to the real Docker volume names.
$VolumeKeys = @('pgdata', 'nocodb-data', 'hatchet-config')

function Invoke-Native {
    <# Runs a native command and throws if it exits non-zero. #>
    param([Parameter(Mandatory)][string]$FilePath, [string[]]$ArgumentList = @())
    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "'$FilePath $($ArgumentList -join ' ')' failed with exit code $LASTEXITCODE"
    }
}

function Get-ComposeModel {
    <# The resolved compose model, so image and volume names have one source of truth. #>
    $json = docker compose config --format json
    if ($LASTEXITCODE -ne 0) { throw 'docker compose config failed' }
    return ($json | Out-String | ConvertFrom-Json)
}

function New-BackupFolder {
    <# Creates a fresh timestamped folder; fails rather than reuse an existing one. #>
    param([Parameter(Mandatory)][string]$Root)
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $folder = Join-Path $Root $stamp
    if (Test-Path -LiteralPath $folder) { throw "Backup folder already exists: $folder" }
    New-Item -ItemType Directory -Path $folder | Out-Null
    return (Resolve-Path -LiteralPath $folder).Path
}

function Save-PostgresDump {
    <# pg_dumpall streamed straight to a file, so PowerShell never re-encodes the bytes. #>
    param([Parameter(Mandatory)][string]$OutFile, [Parameter(Mandatory)][string]$ErrFile)
    $arguments = 'compose exec -T postgres sh -c "pg_dumpall --clean --if-exists -U postgres"'
    $process = Start-Process -FilePath 'docker' -ArgumentList $arguments -NoNewWindow -Wait `
        -PassThru -RedirectStandardOutput $OutFile -RedirectStandardError $ErrFile
    if ($process.ExitCode -ne 0) {
        throw "pg_dumpall failed with exit code $($process.ExitCode); see $ErrFile"
    }
}

function Save-VolumeArchive {
    <# Tars one named volume, mounted read-only, using the already pinned postgres image. #>
    param(
        [Parameter(Mandatory)][string]$VolumeName,
        [Parameter(Mandatory)][string]$Image,
        [Parameter(Mandatory)][string]$Folder,
        [Parameter(Mandatory)][string]$ArchiveName
    )
    Invoke-Native 'docker' @(
        'run', '--rm', '--network', 'none',
        '--volume', "${VolumeName}:/source:ro",
        '--volume', "${Folder}:/backup",
        $Image,
        'tar', '-czf', "/backup/$ArchiveName", '-C', '/source', '.'
    )
}

Push-Location $ProjectRoot
try {
    $model = Get-ComposeModel
    $image = $model.services.postgres.image
    $folder = New-BackupFolder -Root $Destination

    Write-Host "Dumping all databases into $folder\postgres.sql"
    Save-PostgresDump -OutFile (Join-Path $folder 'postgres.sql') `
        -ErrFile (Join-Path $folder 'pg_dumpall.stderr.txt')

    # Volumes are archived with the stack stopped, so files are not changing mid-copy.
    Write-Host 'Stopping the stack to archive volumes'
    Invoke-Native 'docker' @('compose', 'stop', '--timeout', '30')
    try {
        foreach ($key in $VolumeKeys) {
            $volumeName = $model.volumes.$key.name
            Write-Host "Archiving volume $volumeName"
            Save-VolumeArchive -VolumeName $volumeName -Image $image -Folder $folder `
                -ArchiveName "$key.tar.gz"
        }
    }
    finally {
        Write-Host 'Starting the stack again'
        Invoke-Native 'docker' @('compose', 'start')
    }

    Write-Host "Backup written to $folder. Keep a copy off this machine."
}
finally {
    Pop-Location
}

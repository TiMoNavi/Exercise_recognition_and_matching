param(
    [string]$SourceRoot = '',
    [string]$ArchiveRoot = '',
    [string]$BandizipPath = '',
    [string[]]$Book = @(),
    [ValidateRange(0, 9)]
    [int]$CompressionLevel = 5,
    [switch]$ResultOnly,
    [switch]$Overwrite,
    [switch]$Execute
)

$ErrorActionPreference = 'Stop'

function Get-DefaultSourceRoot {
    $folderName = -join ([char[]](25945, 26448, 32467, 26524))
    return (Join-Path 'F:\' $folderName)
}

function Get-DefaultArchiveRoot {
    $folderName = (-join ([char[]](25945, 26448, 32467, 26524))) + '_7z'
    return (Join-Path 'F:\' $folderName)
}

function Resolve-BandizipCli {
    param(
        [string]$PreferredPath
    )

    $candidates = New-Object System.Collections.Generic.List[string]
    if ($PreferredPath) {
        $candidates.Add($PreferredPath)
    }

    foreach ($commandName in @('bz.exe', 'bz')) {
        $command = Get-Command $commandName -ErrorAction SilentlyContinue
        if ($command -and $command.Source) {
            $candidates.Add($command.Source)
        }
    }

    foreach ($path in @(
        'C:\Program Files\Bandizip\bz.exe',
        'C:\Program Files (x86)\Bandizip\bz.exe'
    )) {
        $candidates.Add($path)
    }

    foreach ($candidate in $candidates) {
        if (-not $candidate) {
            continue
        }
        if (Test-Path -LiteralPath $candidate) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }

    throw "Could not find bz.exe. Install Bandizip or pass -BandizipPath explicitly."
}

function Get-BookDirectories {
    param(
        [string]$RootPath,
        [string[]]$SelectedBooks
    )

    $dirs = Get-ChildItem -LiteralPath $RootPath -Directory | Sort-Object Name
    if (-not $SelectedBooks -or $SelectedBooks.Count -eq 0) {
        return $dirs
    }

    $selectedSet = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $SelectedBooks) {
        if ($name) {
            [void]$selectedSet.Add($name.Trim())
        }
    }

    return @(
        foreach ($dir in $dirs) {
            if ($selectedSet.Contains($dir.Name)) {
                $dir
            }
        }
    )
}

$effectiveSourceRoot = if ($SourceRoot) { $SourceRoot } else { Get-DefaultSourceRoot }
$effectiveArchiveRoot = if ($ArchiveRoot) { $ArchiveRoot } else { Get-DefaultArchiveRoot }

$sourceRootResolved = (Resolve-Path -LiteralPath $effectiveSourceRoot).Path
$bandizipCli = Resolve-BandizipCli -PreferredPath $BandizipPath
$bookDirs = Get-BookDirectories -RootPath $sourceRootResolved -SelectedBooks $Book

if (-not $bookDirs -or $bookDirs.Count -eq 0) {
    throw "No matching book directories were found under $sourceRootResolved"
}

$archiveRootResolved = if (Test-Path -LiteralPath $effectiveArchiveRoot) {
    (Resolve-Path -LiteralPath $effectiveArchiveRoot).Path
} else {
    [System.IO.Path]::GetFullPath($effectiveArchiveRoot)
}

$plan = @(
    foreach ($dir in $bookDirs) {
        $packPath = if ($ResultOnly) {
            Join-Path $dir.Name 'result'
        } else {
            $dir.Name
        }
        $sourcePath = Join-Path $sourceRootResolved $packPath
        if (-not (Test-Path -LiteralPath $sourcePath)) {
            Write-Warning ("Skipping {0} because source path does not exist: {1}" -f $dir.Name, $sourcePath)
            continue
        }

        $archivePath = Join-Path $archiveRootResolved ($dir.Name + '.7z')
        [pscustomobject]@{
            BookName      = $dir.Name
            PackPath      = $packPath
            SourcePath    = $sourcePath
            ArchivePath   = $archivePath
            ArchiveExists = Test-Path -LiteralPath $archivePath
        }
    }
)

Write-Output ("Mode: {0}" -f ($(if ($Execute) { 'EXECUTE' } else { 'DRY RUN' })))
Write-Output ("Bandizip CLI: {0}" -f $bandizipCli)
Write-Output ("Source root : {0}" -f $sourceRootResolved)
Write-Output ("Archive root: {0}" -f $archiveRootResolved)
Write-Output ("Mode detail : {0}" -f $(if ($ResultOnly) { 'result-only' } else { 'full-book' }))
Write-Output ("Book count  : {0}" -f $plan.Count)
Write-Output ''

$plan | Select-Object BookName, ArchiveExists, PackPath, SourcePath, ArchivePath | Format-Table -Wrap -AutoSize

if (-not $Execute) {
    Write-Output ''
    Write-Output 'Dry run only. Re-run with -Execute to create archives.'
    return
}

if (-not (Test-Path -LiteralPath $archiveRootResolved)) {
    New-Item -ItemType Directory -Path $archiveRootResolved | Out-Null
}

foreach ($item in $plan) {
    if ($item.ArchiveExists -and -not $Overwrite) {
        Write-Output ''
        Write-Output ("Skipping existing archive: {0}" -f $item.ArchivePath)
        continue
    }

    if ($item.ArchiveExists -and $Overwrite) {
        Remove-Item -LiteralPath $item.ArchivePath -Force
    }

    Write-Output ''
    Write-Output ("Compressing: {0}" -f $item.BookName)
    Write-Output ("  Source : {0}" -f $item.SourcePath)
    Write-Output ("  Pack   : {0}" -f $item.PackPath)
    Write-Output ("  Archive: {0}" -f $item.ArchivePath)

    Push-Location $sourceRootResolved
    try {
        & $bandizipCli 'c' "-fmt:7z" "-l:$CompressionLevel" '-y' $item.ArchivePath $item.PackPath
    } finally {
        Pop-Location
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Compression failed for $($item.BookName) with exit code $LASTEXITCODE"
    }
}

Write-Output ''
Write-Output ("Finished. Archives are under {0}" -f $archiveRootResolved)

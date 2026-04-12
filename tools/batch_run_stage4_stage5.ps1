$ErrorActionPreference = "Stop"

function Get-Keyword([int[]]$codepoints) {
    return -join ($codepoints | ForEach-Object { [char]$_ })
}

function Write-Log([string]$logPath, [string]$message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
    Write-Output $line
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$workspaceRoot = Join-Path $repoRoot "workspace"
$resultRoot = Join-Path $repoRoot "result"
$logRoot = Join-Path $repoRoot "_task\\batch_logs"
$stage4Script = Join-Path $repoRoot "code\\app\\run_stage4.py"
$stage5Script = Join-Path $repoRoot "code\\app\\run_stage5.py"

New-Item -ItemType Directory -Path $logRoot -Force | Out-Null

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logPath = Join-Path $logRoot ("stage4_stage5_batch_{0}.log" -f $timestamp)
$summaryPath = Join-Path $logRoot ("stage4_stage5_batch_{0}.json" -f $timestamp)
$latestPath = Join-Path $logRoot "stage4_stage5_batch_latest.json"

$keywordA = Get-Keyword @(0x89E3, 0x9898, 0x89C9, 0x9192)
$keywordB = Get-Keyword @(0x9AD8, 0x8003, 0x4E00, 0x904D, 0x8FC7)

$books = Get-ChildItem -LiteralPath $workspaceRoot -Directory |
    Where-Object { $_.Name.Contains($keywordA) -or $_.Name.Contains($keywordB) } |
    Sort-Object Name

if (-not $books) {
    throw "No target books found under $workspaceRoot"
}

$summary = [ordered]@{
    started_at = (Get-Date).ToString("s")
    repo_root = $repoRoot
    log_path = $logPath
    books = @()
}

Write-Log -logPath $logPath -message ("Batch start. Books={0}" -f (($books.Name) -join ", "))

foreach ($book in $books) {
    $stage3Dir = Join-Path $book.FullName "03_transcription"
    $matchDir = Join-Path $book.FullName "05_match"
    $resultDir = Join-Path $resultRoot $book.Name

    $row = [ordered]@{
        book = $book.Name
        stage3_dir = $stage3Dir
        match_dir = $matchDir
        result_dir = $resultDir
        started_at = (Get-Date).ToString("s")
        cleared_match = $false
        cleared_result = $false
        stage4_status = "pending"
        stage5_status = "pending"
        status = "running"
        error = ""
        finished_at = $null
    }

    try {
        if (-not (Test-Path -LiteralPath $stage3Dir)) {
            throw "Missing 03_transcription directory: $stage3Dir"
        }

        if (Test-Path -LiteralPath $matchDir) {
            Remove-Item -LiteralPath $matchDir -Recurse -Force
            $row.cleared_match = $true
        }
        if (Test-Path -LiteralPath $resultDir) {
            Remove-Item -LiteralPath $resultDir -Recurse -Force
            $row.cleared_result = $true
        }

        Write-Log -logPath $logPath -message ("[{0}] stage4 start" -f $book.Name)
        & python $stage4Script --output-dir $stage3Dir --no-resume *>> $logPath
        if ($LASTEXITCODE -ne 0) {
            throw "stage4 exited with code $LASTEXITCODE"
        }
        $row.stage4_status = "completed"

        Write-Log -logPath $logPath -message ("[{0}] stage5 start" -f $book.Name)
        & python $stage5Script --output-dir $stage3Dir *>> $logPath
        if ($LASTEXITCODE -ne 0) {
            throw "stage5 exited with code $LASTEXITCODE"
        }
        $row.stage5_status = "completed"
        $row.status = "completed"
        Write-Log -logPath $logPath -message ("[{0}] completed" -f $book.Name)
    } catch {
        $row.status = "failed"
        if ($row.stage4_status -eq "pending") {
            $row.stage4_status = "failed"
        } elseif ($row.stage5_status -eq "pending") {
            $row.stage5_status = "failed"
        }
        $row.error = $_.Exception.Message
        Write-Log -logPath $logPath -message ("[{0}] failed: {1}" -f $book.Name, $_.Exception.Message)
    } finally {
        $row.finished_at = (Get-Date).ToString("s")
        $summary.books += [pscustomobject]$row
        $json = $summary | ConvertTo-Json -Depth 6
        Set-Content -LiteralPath $summaryPath -Value $json -Encoding UTF8
        Set-Content -LiteralPath $latestPath -Value $json -Encoding UTF8
    }
}

$summary.finished_at = (Get-Date).ToString("s")
$summary.status = if (($summary.books | Where-Object { $_.status -eq "failed" }).Count -gt 0) { "completed_with_failures" } else { "completed" }
$json = $summary | ConvertTo-Json -Depth 6
Set-Content -LiteralPath $summaryPath -Value $json -Encoding UTF8
Set-Content -LiteralPath $latestPath -Value $json -Encoding UTF8
Write-Log -logPath $logPath -message ("Batch finished with status={0}" -f $summary.status)

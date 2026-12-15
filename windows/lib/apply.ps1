# Один запуск Juvio может включать несколько запусков игры.
# После выхода из игры лаунчер почти сразу проверяет каталог снова.

. (Join-Path $PSScriptRoot 'common.ps1')

# Если игру только что закрыли, первый экземпляр ещё прибирается: подождём его
$mutex = New-Object Threading.Mutex($false, 'Local\hon-ru-apply')
try {
    if (-not $mutex.WaitOne(15000)) {
        # Журнал не начинаем заново: в него ещё пишет первый экземпляр
        $script:HonLogFile = Join-Path $HonDataDir 'apply.log'
        Write-HonLog 'second launch: previous apply.ps1 still running, exit'
        exit 0
    }
} catch [Threading.AbandonedMutexException] {
}

Start-HonLog 'apply.log'
# Окна скрыты: без этого необработанная ошибка не оставит следа
trap { Write-HonError 'unexpected error' $_; break }

# Готовим файлы на том же диске, вне проверяемого каталога игры.
function Prepare-HonFiles($ready, $plan) {
    try {
        [void][IO.Directory]::CreateDirectory($ready)
        foreach ($file in $plan) {
            [IO.File]::WriteAllBytes((Join-Path $ready $file.Name), $file.Bytes)
        }
        return $true
    } catch {
        Write-HonError 'cannot stage translation, will write files on launch' $_
        return $false
    }
}

function Add-HonFiles($game, $plan, $ready, $prepared) {
    if ($prepared -and -not [IO.Directory]::Exists($game.Target)) {
        try {
            [IO.Directory]::Move($ready, $game.Target)
            Write-HonLog "files ready: $($plan.Count) in $($game.Target)"
            return
        } catch {
            Write-HonError 'cannot move translation directory, trying individual files' $_
        }
    }

    # В stringtables могут быть другие файлы. Сам каталог тогда не заменяем.
    [void][IO.Directory]::CreateDirectory($game.Target)
    $written = 0
    foreach ($file in $plan) {
        try {
            if ($prepared) {
                [IO.File]::Move((Join-Path $ready $file.Name), $file.Path)
            } else {
                [IO.File]::WriteAllBytes($file.Path, $file.Bytes)
            }
            $written++
        } catch {
            Write-HonError "not written $($file.Path)" $_
        }
    }
    Write-HonLog "files written: $written of $($plan.Count) to $($game.Target)"
}

# Juvio держит лог закрытым для чтения. После проверки файлов он запускает
# отдельный процесс игры и остаётся открыт для следующего нажатия Play.
function Watch-HonLauncher($game, $plan, $archiveBefore, $ready, $prepared) {
    $absent = 0
    $processCheck = [Diagnostics.Stopwatch]::StartNew()
    Write-HonLog 'waiting for heroesofnewerth.exe'
    while ($true) {
        $engine = Get-HonProcess $game.Engine
        if ($engine) {
            try {
                $item = Get-Item -LiteralPath $game.Archive
                $archiveAfter = '{0}/{1}' -f $item.Length, $item.LastWriteTimeUtc.Ticks
                if ($archiveAfter -ne $archiveBefore) {
                    Write-HonLog 'game patched, restart the launcher to load the translation'
                    return
                }
                try {
                    Add-HonFiles $game $plan $ready $prepared
                    Write-HonLog "game pid $($engine.Id)"
                    $engine.WaitForExit()
                } finally {
                    $removed = Remove-HonFiles $game
                    Write-HonLog "game closed, files removed: $removed"
                }
            } finally {
                $engine.Dispose()
            }
            $absent = 0
            $prepared = Prepare-HonFiles $ready $plan
        }
        if ($processCheck.ElapsedMilliseconds -ge 500) {
            $processCheck.Restart()
            $launcher = Get-HonProcess $game.Exe
            if ($launcher) {
                $launcher.Dispose()
                $absent = 0
            } elseif (++$absent -ge 6) {
                Write-HonLog 'launcher closed'
                return
            }
        }
        Start-Sleep -Milliseconds 10
    }
}

function Start-HonGame($game) {
    $process = Start-Process -FilePath $game.Exe -WorkingDirectory $game.Root -PassThru
    Write-HonLog "started $($game.Exe), pid $($process.Id)"
}

try {
    $game = Find-HonGame
} catch {
    Show-HonGameNotFound $_ 'запустите ярлык "HoN (RU)"'
    exit 1
}

if (Test-HonRunning $game) {
    Show-HonMessage 'Игра или лаунчер уже запущены. Закройте их и запустите ярлык ещё раз.' 'OK' 'Warning' | Out-Null
    exit 0
}

$leftover = Remove-HonFiles $game
if ($leftover) { Write-HonLog "removed files left from the last run: $leftover" }

$online = Test-HonOnline
# До подготовки перевода: игрок может уйти обновляться, и она будет не нужна
if ($online) {
    try {
        Write-HonLog "scripts: $(Invoke-HonScriptsCheck)"
    } catch {
        Write-HonError 'scripts not checked' $_
        if ($_.Exception -is [TimeoutException]) { $online = $false }
    }
    if ($script:HonScriptsChoice -eq 'update') {
        Write-HonLog 'player went to update, game not started'
        exit 0
    }
}

$plan = @()
$stage = Join-Path $env:TEMP ('hon-ru-' + [guid]::NewGuid())
$archiveBefore = $null
try {
    $unpacker = Resolve-HonUnpacker
    if (-not $unpacker) {
        if ($script:HonUnpackerChoice -eq 'manual') {
            Write-HonLog 'player went to get zstd.exe, game not started'
            exit 0
        }
        Write-HonLog 'no unpacker, playing in English'
    } else {
        Write-HonLog "unpacker: $($unpacker.Kind) $($unpacker.Path)"
        if ($online) {
            try {
                Write-HonLog "translation update: $(Update-HonBundle)"
            } catch {
                Write-HonError 'translation not updated, using the previous one' $_
            } finally {
                Close-HonProgress
            }
        }
        $bundle = Get-HonBundleDir
        Write-HonLog "translation from $bundle"
        $item = Get-Item -LiteralPath $game.Archive
        $archiveBefore = '{0}/{1}' -f $item.Length, $item.LastWriteTimeUtc.Ticks
        Expand-HonBase $game $unpacker $stage

        $sha = [Security.Cryptography.SHA256]::Create()
        foreach ($base in $HonStrBases) {
            $ru = Join-Path $bundle ($base + '_en.str')
            $orig = Join-Path $stage ($base + '_en.str')
            if (-not (Test-Path -LiteralPath $orig)) { Write-HonLog "not in game archive: $($base)_en.str"; continue }
            if (-not (Test-Path -LiteralPath $ru)) { Write-HonLog "not in bundle: $($base)_en.str"; continue }
            $merged = Merge-HonStr $orig $ru
            Write-HonLog ('{0,-16} translated {1,5}, english {2,4}, {3} bytes' -f
                $base, $merged.Translated, $merged.Kept, $merged.Bytes.Length)
            foreach ($suffix in $HonStrSuffixes) {
                $name = $base + $suffix
                $plan += [pscustomobject]@{ Name = $name; Path = Join-Path $game.Target $name; Bytes = $merged.Bytes }
            }
            [void]$sha.TransformBlock($merged.Bytes, 0, $merged.Bytes.Length, $null, 0)
        }
        [void]$sha.TransformFinalBlock((New-Object byte[] 0), 0, 0)
        $digest = [BitConverter]::ToString($sha.Hash).Replace('-', '')

        # Русский текст подменяет английский, поэтому локаль en
        $cfg = Join-Path $game.Docs 'startup.cfg'
        if (-not (Test-Path -LiteralPath $cfg)) {
            Write-HonLog "no $cfg"
        } else {
            Set-HonCfg $cfg ([ordered]@{ host_locale = 'en'; host_backuplocale = 'en' }) (Join-Path $HonDataDir 'startup.orig')
        }

        # В кеше шрифтовые атласы: чистим только при смене строк, иначе медленный старт
        $stamp = Join-Path $HonDataDir 'strings.sha'
        $previous = if (Test-Path -LiteralPath $stamp) { ([string](Get-Content -LiteralPath $stamp -Raw)).Trim() } else { '' }
        if ($previous -ne $digest) {
            Write-HonLog "strings changed: $digest"
            Clear-HonCache $game
            Set-Content -LiteralPath $stamp -Value $digest -Encoding ASCII
        }
    }
} catch {
    Write-HonError 'translation not prepared' $_
    $plan = @()
    Show-HonMessage ("Не удалось подготовить перевод:`n$_`n`nИгра запустится на английском. " +
        "Подробности в $script:HonLogFile") 'OK' 'Warning' | Out-Null
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}

if (-not $plan) {
    Start-HonGame $game
    exit 0
}

$parent = $HonDataDir
if ([IO.Path]::GetPathRoot($parent) -ne [IO.Path]::GetPathRoot($game.Target)) {
    $parent = $game.Root
}
$ready = Join-Path $parent ('hon-ru-' + [guid]::NewGuid())
try {
    $prepared = Prepare-HonFiles $ready $plan
    Start-HonGame $game
    Watch-HonLauncher $game $plan $archiveBefore $ready $prepared
} finally {
    Remove-Item -LiteralPath $ready -Recurse -Force -ErrorAction SilentlyContinue
    $mutex.ReleaseMutex()
}

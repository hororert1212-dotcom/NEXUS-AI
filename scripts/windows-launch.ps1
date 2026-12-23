# Автопроверка обновлений и запуск NEXUS AI на Windows.
# Сценарий PowerShell загружается целиком до проверки обновления, поэтому
# обновление самого start.bat или этого файла не меняет выполняемый код.
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:GIT_TERMINAL_PROMPT = '0'
$env:GCM_INTERACTIVE = 'Never'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$branch = 'arena/07405089-nexus-ai'
$python = Join-Path $root '.venv-win\Scripts\python.exe'
$requirements = Join-Path $root 'requirements.txt'
$requirementsStamp = Join-Path $root '.venv-win\requirements.sha256'

function Pause-Window {
    Write-Host ''
    Read-Host 'Нажмите Enter, чтобы закрыть окно' | Out-Null
}

function Update-Repository {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host '⚠ Git не установлен: автоматическое обновление недоступно.'
        Write-Host 'Установите Git и клонируйте проект; инструкции: docs\WINDOWS.md'
        return
    }
    if (-not (Test-Path -LiteralPath (Join-Path $root '.git'))) {
        Write-Host '⚠ Это не Git-копия проекта (например, ZIP): автообновление недоступно.'
        Write-Host 'Клонируйте проект с Git; инструкции: docs\WINDOWS.md'
        return
    }

    $current = (& git symbolic-ref --quiet --short HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or $current -ne $branch) {
        Write-Host "⚠ Автообновление пропущено: откройте Git-копию ветки $branch."
        return
    }
    Write-Host '🔄 Проверяю обновления...'
    & git fetch --quiet origin $branch
    if ($LASTEXITCODE -ne 0) {
        Write-Host '⚠ Не удалось проверить обновления. Запускается установленная версия.'
        return
    }
    $local = (& git rev-parse HEAD)
    $remote = (& git rev-parse FETCH_HEAD)
    if ($local -eq $remote) {
        Write-Host '✅ Установлена актуальная версия.'
        return
    }
    & git merge-base --is-ancestor HEAD FETCH_HEAD
    if ($LASTEXITCODE -ne 0) {
        Write-Host '⚠ Ветки разошлись или локальная версия новее. Запускается установленная версия.'
        return
    }
    $count = (& git rev-list --count HEAD..FETCH_HEAD)
    $changes = @(& git status --porcelain --untracked-files=normal)
    if ($LASTEXITCODE -ne 0) {
        Write-Host '⚠ Не удалось проверить состояние Git. Обновление пропущено.'
        return
    }
    if ($changes.Count -gt 0) {
        Write-Host '⚠ Есть обновление, но найдены локальные изменения. Файлы не изменены; запускается текущая версия.'
        return
    }
    Write-Host "📦 Доступно обновление (новых коммитов: $count)."
    $updateChoice = Read-Host 'Обновить? [Д/н] (Н — запустить текущую версию)'
    if ($updateChoice.Trim().ToLowerInvariant() -in @('н', 'нет', 'n', 'no')) {
        Write-Host 'ℹ Запускается установленная версия без обновления.'
        return
    }
    if ($updateChoice.Trim().ToLowerInvariant() -notin @('', 'д', 'да', 'y', 'yes')) {
        throw 'Неизвестный ответ. Запуск отменён; введите Д или Н.'
    }

    # Только быстрое перемещение вперёд; без сброса, stash или слияний с конфликтами.
    & git merge --ff-only --no-overwrite-ignore FETCH_HEAD
    if ($LASTEXITCODE -ne 0) {
        Write-Host '⚠ Автообновление невозможно без ручного разрешения. Файлы не сброшены.'
        return
    }
    Write-Host '✅ Проверка обновлений завершена.'
}

try {
    Write-Host '=== NEXUS AI ==='
    $setupInstalled = $false
    if (-not (Test-Path -LiteralPath $python)) {
        Write-Host 'Подготавливаю Python и зависимости...'
        & (Join-Path $root 'setup-windows.bat')
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить окружение.' }
        $setupInstalled = $true
    }
    # Запрос на снимок и выбор восстановления — до обновления кода или миграций.
    & $python (Join-Path $root 'scripts\windows_backup.py')
    if ($LASTEXITCODE -ne 0) { throw 'Резервное копирование не завершено; запуск остановлен.' }

    Update-Repository

    if (-not (Test-Path -LiteralPath $requirements)) {
        throw 'Не найден requirements.txt. Проверьте папку проекта.'
    }

    $hash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash
    $stored = if (Test-Path -LiteralPath $requirementsStamp) {
        (Get-Content -LiteralPath $requirementsStamp -Raw).Trim()
    } else { '' }
    if ($setupInstalled) {
        Set-Content -LiteralPath $requirementsStamp -Value $hash -Encoding ASCII
    } elseif ($hash -ne $stored) {
        Write-Host '📦 Устанавливаю или обновляю зависимости...'
        & $python -m pip install -r $requirements
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить зависимости. Проверьте интернет и сообщения выше.' }
        Set-Content -LiteralPath $requirementsStamp -Value $hash -Encoding ASCII
    }

    if (-not (Test-Path -LiteralPath (Join-Path $root '.env'))) {
        & (Join-Path $root 'setup-windows.bat')
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать шаблон .env.' }
    }
    & $python -c "from dotenv import dotenv_values; import sys; c=dotenv_values('.env'); t=(c.get('BOT_TOKEN') or '').strip(); o=(c.get('OWNER_ID') or '').strip(); sys.exit(0 if ':' in t and 'PUT_YOUR' not in t and o.isdigit() and int(o)>0 else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw 'Заполните BOT_TOKEN и OWNER_ID в файле .env и снова запустите start.bat. Никому не отправляйте этот файл.'
    }

    Write-Host 'Не запускайте одновременно другого бота с тем же токеном.'
    & $python (Join-Path $root 'scripts\windows_supervisor.py')
    $botExit = $LASTEXITCODE
    if ($botExit -eq 75) {
        # start.bat снова выполнит этот сценарий в том же окне консоли.
        exit 75
    }
    Write-Host "Управление ботом завершено (код $botExit)."
    if ($botExit -ne 0) { Pause-Window }
    exit $botExit
} catch {
    Write-Host "❌ $($_.Exception.Message)"
    Pause-Window
    exit 1
}

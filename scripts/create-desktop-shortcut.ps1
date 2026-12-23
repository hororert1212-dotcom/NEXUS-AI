# Создаёт ярлык, а не переносит файлы проекта и настройки.
$ErrorActionPreference = 'Stop'
try {
    $root = Split-Path -Parent $PSScriptRoot
    $target = Join-Path $root 'start.bat'
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Не найден start.bat в папке проекта.' }
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    if (-not $desktop -or -not (Test-Path -LiteralPath $desktop -PathType Container)) { throw 'Рабочий стол не найден. Проверьте настройки Windows или OneDrive.' }
    $path = Join-Path $desktop 'NEXUS AI.lnk'
    $i = 2
    while (Test-Path -LiteralPath $path) {
        $path = Join-Path $desktop ("NEXUS AI ($i).lnk")
        $i++
    }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $target
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = 'Запуск NEXUS AI'
    $shortcut.Save()
    Write-Host "Готово: $path"
    Write-Host 'Перемещать start.bat или папку проекта на рабочий стол не нужно.'
} catch {
    Write-Host "Ошибка: $($_.Exception.Message)"
    Write-Host 'Ярлык не создан. Можно создать ярлык start.bat вручную.'
}
Read-Host 'Нажмите Enter, чтобы закрыть окно' | Out-Null

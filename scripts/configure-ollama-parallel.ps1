# Явная настройка Ollama для текущей учётной записи Windows.
# Работающий сервер Ollama не перезапускается и другие настройки не меняются.
$ErrorActionPreference = 'Stop'
try {
    Write-Host '=== Параллельные запросы Ollama ==='
    Write-Host 'Независимые запросы могут обрабатываться одновременно, если хватает памяти.'
    Write-Host 'При нехватке памяти или для разных моделей Ollama может оставить очередь.'
    Write-Host 'Две одновременные генерации обычно медленнее и требуют больше RAM/VRAM.'
    $old = [Environment]::GetEnvironmentVariable('OLLAMA_NUM_PARALLEL', 'User')
    if ([string]::IsNullOrWhiteSpace($old)) { $old = '(не задано)' }
    Write-Host "Текущее значение для пользователя: $old"
    $choice = Read-Host 'Введите 2 для двух запросов, 1 для одного, или Enter для отмены'
    if ([string]::IsNullOrWhiteSpace($choice)) { Write-Host 'Отменено.'; exit 0 }
    if ($choice -notin @('1', '2')) { throw 'Допустимы только 1 или 2. Изменений нет.' }
    $confirm = Read-Host "Изменить OLLAMA_NUM_PARALLEL на $choice для этого пользователя? (да/нет)"
    if ($confirm -notin @('да', 'ДА', 'Да', 'yes', 'YES', 'Yes')) {
        Write-Host 'Отменено. Изменений нет.'
        exit 0
    }
    [Environment]::SetEnvironmentVariable('OLLAMA_NUM_PARALLEL', $choice, 'User')
    Write-Host 'Готово. Чтобы изменение применилось:'
    Write-Host '1. Завершите запросы и остановите бота.'
    Write-Host '2. Полностью закройте Ollama через значок в системном трее (Quit).'
    Write-Host '3. Запустите Ollama заново из меню Пуск, затем откройте start.bat.'
    Write-Host 'Скрипт не проверяет фактическое число параллельных слотов сервера.'
} catch {
    Write-Host "Ошибка: $($_.Exception.Message)"
    exit 1
} finally {
    Read-Host 'Нажмите Enter, чтобы закрыть окно' | Out-Null
}

# Собирает dist\Шёпот.exe
Set-Location $PSScriptRoot
.\.venv\Scripts\python -m PyInstaller --noconfirm --onefile --windowed --name "Шёпот" `
    --icon icon.ico --add-data "ui.html;." `
    --add-data "cmudict.dict;." `
    --add-data "icon.ico;." `
    --hidden-import winrt.windows.foundation `
    --hidden-import winrt.windows.foundation.collections `
    --hidden-import winrt.windows.storage.streams `
    --collect-all vosk `
    app.py

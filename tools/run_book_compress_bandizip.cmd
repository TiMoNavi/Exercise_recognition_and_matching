@echo off
setlocal

powershell -ExecutionPolicy Bypass -File "%~dp0batch_compress_book_folders_bandizip.ps1" %*

endlocal

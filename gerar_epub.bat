@echo off
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Ambiente virtual ^(.venv^) nao encontrado.
    echo Execute instalar.bat primeiro para configurar o projeto.
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0gerar_epub.py" %*

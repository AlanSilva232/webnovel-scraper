@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

echo ==================================================
echo   Instalador - Webnovel Scraper (EPUB e Audiobook)
echo ==================================================
echo.

echo [1/4] Verificando instalacao do Python...
set "PY_CMD="
py -3 --version >nul 2>&1
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    python --version >nul 2>&1
    if %errorlevel%==0 (
        set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [ERRO] Python 3 nao foi encontrado no seu computador.
    echo.
    echo Como resolver:
    echo   1. Baixe o Python 3 em: https://www.python.org/downloads/
    echo   2. Na tela inicial do instalador, marque a opcao "Add python.exe to PATH".
    echo   3. Conclua a instalacao e rode este instalar.bat novamente.
    echo.
    pause
    exit /b 1
)

echo Python encontrado (%PY_CMD%).
echo.

echo [2/4] Preparando ambiente virtual (.venv)...
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar o ambiente virtual .venv.
        pause
        exit /b 1
    )
    echo Ambiente virtual criado com sucesso.
) else (
    echo Ambiente virtual .venv ja existe. Reaproveitando...
)
echo.

echo [3/4] Atualizando pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo [AVISO] Nao foi possivel atualizar o pip. Tentando continuar...
)
echo.

echo [4/4] Instalando dependencias do projeto (requirements.txt)...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias. Verifique sua conexao com a internet e tente novamente.
    pause
    exit /b 1
)

echo.
echo ==================================================
echo   Instalacao concluida com sucesso!
echo ==================================================
echo Agora voce ja pode usar:
echo   .\baixar.bat https://site-da-novel.com/novel/exemplo
echo   .\audiobook.bat
echo.
pause
exit /b 0

@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

echo ==================================================
echo   Instalador - Webnovel Scraper (HTML, EPUB e Audio)
echo ==================================================
echo.

echo [1/4] Verificando instalacao do Python 3.10+...
set "PY_CMD="

call py -3 --version >nul 2>&1
if errorlevel 1 goto try_python
set "PY_CMD=py -3"
goto check_version

:try_python
call python --version >nul 2>&1
if errorlevel 1 goto no_python
set "PY_CMD=python"
goto check_version

:no_python
echo [ERRO] Python 3 nao foi encontrado no seu computador.
echo.
echo Como resolver:
echo   1. Baixe o Python 3.10 ou superior em: https://www.python.org/downloads/
echo   2. Na tela inicial do instalador, marque a opcao "Add python.exe to PATH".
echo   3. Conclua a instalacao e rode este instalar.bat novamente.
echo.
pause
exit /b 1

:check_version
call %PY_CMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto old_python
for /f "delims=" %%V in ('%PY_CMD% --version 2^>^&1') do set "PY_VER=%%V"
echo Python compativel encontrado: %PY_VER% (%PY_CMD%).
echo.
goto create_venv

:old_python
for /f "delims=" %%V in ('%PY_CMD% --version 2^>^&1') do set "PY_VER=%%V"
echo [ERRO] Versao do Python muito antiga: %PY_VER%
echo Este projeto exige Python 3.10 ou superior.
echo.
echo Como resolver:
echo   1. Baixe uma versao mais nova em: https://www.python.org/downloads/
echo   2. Marque a opcao "Add python.exe to PATH" na instalacao.
echo   3. Rode este instalar.bat novamente.
echo.
pause
exit /b 1

:create_venv
echo [2/4] Preparando ambiente virtual (.venv)...
if exist ".venv\Scripts\python.exe" goto venv_exists
call %PY_CMD% -m venv .venv
if errorlevel 1 goto venv_error
echo Ambiente virtual criado com sucesso.
goto upgrade_pip

:venv_exists
echo Ambiente virtual .venv ja existe. Reaproveitando...
goto upgrade_pip

:venv_error
echo [ERRO] Falha ao criar o ambiente virtual .venv.
pause
exit /b 1

:upgrade_pip
echo.
echo [3/4] Atualizando pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 echo [AVISO] Nao foi possivel atualizar o pip. Tentando continuar...

echo.
echo [4/4] Instalando dependencias do projeto (requirements.txt)...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto pip_error

echo.
echo ==================================================
echo   Instalacao concluida com sucesso!
echo ==================================================
echo Agora voce ja pode usar:
echo   .\baixar.bat https://site-da-novel.com/novel/exemplo
echo   .\leitor.bat
echo   .\gerar_epub.bat
echo.
pause
exit /b 0

:pip_error
echo [ERRO] Falha ao instalar dependencias. Verifique sua conexao com a internet e tente novamente.
pause
exit /b 1

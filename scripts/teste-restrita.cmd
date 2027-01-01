@echo off
rem Ensaio da NFS-e nacional 1.02 com o certificado da pessoa, sem enviar nada. Com --enviar, testa na Producao Restrita.
rem Manual: docs/runbooks/teste-producao-restrita.md
rem Textos sem acento: fora do UTF-8, o interpretador do Windows os embaralha.
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\src;%CD%"
set DOWNLOADS=0
set COMPLETO=

:rodar
if not exist ".venv\Scripts\python.exe" goto instalar
".venv\Scripts\python.exe" -m scripts.teste_restrita.partida %*
set RESULTADO=%ERRORLEVEL%
rem 86: faltam bibliotecas (partida.py). 103: o Python que criou a .venv saiu do computador.
if %RESULTADO%==86 goto instalar
if %RESULTADO%==103 goto instalar
pause
exit /b %RESULTADO%

:instalar
where uv >nul 2>nul
if errorlevel 1 (
  echo Falta o programa "uv". Instale com: winget install astral-sh.uv
  pause
  exit /b 1
)
if %DOWNLOADS%==3 goto desistir
set /a DOWNLOADS+=1
echo Baixando as bibliotecas do projeto. Tentativa %DOWNLOADS% de 3; pode demorar alguns minutos.
call uv sync --frozen --inexact %COMPLETO%
if not errorlevel 1 (
  rem Se ainda faltar algo depois de instalar, a tentativa seguinte refaz tudo.
  set COMPLETO=--reinstall
  goto rodar
)
if %DOWNLOADS%==3 goto desistir
echo.
echo O download falhou. Confira a internet e aperte uma tecla para tentar de novo.
pause >nul
goto instalar

:desistir
echo.
echo As bibliotecas do projeto ainda faltam. Nada foi enviado.
echo Confira a internet e rode este mesmo comando de novo: ele retoma o download.
pause
exit /b 1

@echo off
rem Ensaio da NFS-e nacional 1.02 com o certificado da pessoa, sem enviar nada. Com --enviar, testa na Producao Restrita.
rem Manual: docs/runbooks/teste-producao-restrita.md
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\src;%CD%"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m scripts.teste_restrita %*
) else (
  where uv >nul 2>nul || (
    echo Falta o programa "uv". Instale com: winget install astral-sh.uv
    pause
    exit /b 1
  )
  uv run --frozen python -m scripts.teste_restrita %*
)
set RESULTADO=%ERRORLEVEL%
pause
exit /b %RESULTADO%

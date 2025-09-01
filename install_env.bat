@echo off
REM ===============================
REM 설치 스크립트: install_env.bat
REM - Python venv 생성 및 필수 패키지 설치
REM ===============================

echo [1] 가상환경 생성 (venv)...
python -m venv .venv

echo [2] 가상환경 활성화...
call .venv\Scripts\activate

echo [3] pip 업그레이드...
python -m pip install --upgrade pip

echo [4] 필수 패키지 설치...
pip install jiwer
pip install git+https://github.com/ssut/py-hanspell.git

echo [완료] 환경 구성이 끝났습니다.
pause

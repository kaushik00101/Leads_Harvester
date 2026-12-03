@echo off
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.11+ is required. Install from python.org & pause & exit /b 1)
if not exist venv (python -m venv venv)
call venv\Scripts\activate
pip install -q -r requirements.txt
if not exist .env (copy .env.example .env >nul & echo Created .env - fill in your Apify credentials, then run start.bat again. & notepad .env & pause & exit /b 1)
findstr /C:"YOUR_APIFY" .env >nul && (findstr /C:"APIFY_MOCK=1" .env >nul || (echo .env still has placeholder credentials. Edit it and re-run. & notepad .env & pause & exit /b 1))
python -c "import database; database.init()" || (pause & exit /b 1)
start "" cmd /c "timeout /t 4 >nul & start http://127.0.0.1:5000"
python app.py
pause

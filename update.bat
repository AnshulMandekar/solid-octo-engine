@echo off
cd /d "%~dp0"
python tracker.py fetch >> update.log 2>&1
python tracker.py report >> update.log 2>&1

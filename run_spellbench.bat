@echo off
REM ===============================
REM 실행 스크립트: run_spellbench.bat
REM - Hanspell+CSV 교정 벤치 실행
REM ===============================

echo [1] 가상환경 활성화...
call .venv\Scripts\activate

echo [2] spellbench_single_txt3.py 실행...
python spellbench_single_txt3.py --hyp_txt dataset\noisy\sample_whisper.txt --ref_txt dataset\gold\sample.txt --csv_rules rules1.csv --use_hanspell --out_dir results_whisper_eval

echo [완료] 결과는 results_whisper_eval 폴더에 저장되었습니다.
pause

python spellbench_single_txt4.py --hyp_txt dataset\noisy\sample_whisper.txt --ref_txt dataset\gold\sample.txt --csv_rules rules1.csv --use_hanspell --out_dir results_whisper_eval


hyp.orig.txt

교정 전 원본 Hypothesis (AI 음성인식 결과 원문)

hyp.corrected.txt

Hanspell + CSV 규칙 적용 후 보정된 Hypothesis

hyp.orig.norm.txt

정규화(bench와 동일 규칙)된 원본 Hypothesis

hyp.corrected.norm.txt

정규화된 보정 Hypothesis

summary.json

전체 요약 (WER, CER, 편집거리, 개선치, 적용 횟수 등)

details.csv

상세 행 단위 결과 (원본 vs 보정 지표, 치환 횟수, Hanspell 변경 수 등)
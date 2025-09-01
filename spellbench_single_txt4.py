#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
spellbench_single_txt3.py

목표
- Baseline = bench_whisper3.py와 동일 '의미 중심' 정규화로 WER/CER 일치
- Corrected = Hanspell + CSV 규칙 후 성능 개선 확인
- 추가: "오류 개수"와 "고쳐진 개수"를 단어/문자 기준 편집거리(삽입/삭제/치환)로 산출
  · Baseline(원본 hyp) 대비 Corrected(보정 hyp)에서 줄어든 편집거리 = 고쳐진 개수
  · CSV 실제 치환 횟수, Hanspell로 바뀐 문자 수(추정)도 함께 리포트

산출물(--out_dir):
  - hyp.orig.txt                  : 보정 전 원본 hyp
  - hyp.corrected.txt             : 보정 후 hyp (Hanspell→CSV)
  - hyp.orig.norm.txt             : 정규화 적용된 원본 hyp
  - hyp.corrected.norm.txt        : 정규화 적용된 보정 hyp
  - summary.json                  : 요약(WER/CER/편집개수/개선치/치환횟수 등)
  - details.csv                   : 단일 샘플 상세 행
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple, Dict
import unicodedata

# jiwer
try:
    from jiwer import wer as _wer, cer as _cer
except Exception:
    print("[ERROR] jiwer 패키지가 필요합니다.  pip install jiwer", file=sys.stderr)
    raise

# ──────────────────────────────────────────────────────────────────────────────
# Hanspell 전역 임포트 (ssut/py-hanspell 권장)
# ──────────────────────────────────────────────────────────────────────────────
try:
    # ssut/py-hanspell 설치 시 동일 네임스페이스로 로드됩니다.
    from hanspell import spell_checker
    _HAS_HANSPELL = True
    _HANSPELL_IMPORT_ERR = ""
except Exception as _e:
    _HAS_HANSPELL = False
    _HANSPELL_IMPORT_ERR = str(_e)

# ──────────────────────────────────────────────────────────────────────────────
# bench_whisper3.py와 동일한 '의미 중심' 정규화
# ──────────────────────────────────────────────────────────────────────────────

KOR_NUM = {
    "영": "0", "공": "0", "일": "1", "하나": "1", "한": "1",
    "이": "2", "둘": "2", "두": "2",
    "삼": "3", "셋": "3",
    "사": "4", "넷": "4",
    "오": "5", "다섯": "5",
    "육": "6", "여섯": "6",
    "칠": "7", "일곱": "7",
    "팔": "8", "여덟": "8",
    "구": "9", "아홉": "9",
    "십": "10",
}

def normalize_bench(text: str) -> str:
    if not text:
        return ""
    t = text.strip().casefold()

    # 숫자 한글 → 아라비아
    for k, v in KOR_NUM.items():
        t = re.sub(rf"(?<!\w){k}(?!\w)", v, t)

    # 단위 표준화
    t = re.sub(r"(\d+)\s*[mM][lL]", r"\1 mL", t)
    t = re.sub(r"(\d+)\s*[kK][gG]", r"\1 kg", t)
    t = re.sub(r"(\d+)\s*[gG]"    , r"\1 g" , t)

    # filler 제거 (문장 앞/구두점 뒤)
    t = re.sub(r"(^|[.,!?]\s+)(음|어|아|저기)\b", r"\1 ", t)

    # 영어 표기 통일
    t = t.replace("k water", "kwater")
    t = t.replace("k-water", "kwater")
    t = t.replace("kwater", "kwater")
    t = t.lower()

    # 구두점/특수문자 제거 → 공백 정리
    t = re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)
    t = re.sub(r"\s+", " ", t).strip()
    return t

# ──────────────────────────────────────────────────────────────────────────────
# CSV 규칙
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class Rule:
    pattern: str
    replacement: str
    match_type: str  # 'substring' | 'exact' | 'regex'
    priority: int = 0

def load_rules(csv_path: Path) -> List[Rule]:
    rules: List[Rule] = []
    if not csv_path or not csv_path.exists():
        return rules
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"pattern", "replacement", "match_type"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise ValueError(f"CSV 헤더에 {required} 가 필요합니다. 현재 헤더: {reader.fieldnames}")
        for row in reader:
            pat = (row.get("pattern", "") or "").strip()
            rep = (row.get("replacement", "") or "").strip()
            mty = (row.get("match_type", "regex") or "regex").strip().lower()
            pr  = int((row.get("priority", "0") or "0").strip() or "0")
            if not pat:
                continue
            rules.append(Rule(pat, rep, mty, pr))
    rules.sort(key=lambda r: r.priority, reverse=True)
    return rules

def apply_rules_with_count(text: str, rules: List[Rule]) -> Tuple[str, int]:
    """규칙 적용 + 실제 치환 횟수 합계 반환"""
    s = text
    total = 0
    for r in rules:
        if r.match_type == "substring":
            cnt = s.count(r.pattern)
            if cnt > 0:
                s = s.replace(r.pattern, r.replacement)
                total += cnt
        elif r.match_type == "exact":
            if s == r.pattern:
                s = r.replacement
                total += 1
        elif r.match_type == "regex":
            s, cnt = re.subn(r.pattern, r.replacement, s)
            total += cnt
    return s, total

# ──────────────────────────────────────────────────────────────────────────────
# Hanspell 안정화: 문장 경계가 없어도 동작, 300자 청크, 결과 축소 방지
# ──────────────────────────────────────────────────────────────────────────────

def _safe_hanspell_check(chunk: str):
    """
    전역 spell_checker를 사용해 안전하게 교정.
    - 다양한 반환형 대응(.checked / .as_dict()['checked'|'result'] / str fallback)
    - 비정상 축소(응답 짧음) 시 원문 유지
    """
    if not _HAS_HANSPELL:
        raise RuntimeError(f"hanspell 미설치/임포트 실패: {_HANSPELL_IMPORT_ERR}")

    res = spell_checker.check(chunk)
    if hasattr(res, "checked"):
        fixed = res.checked
    else:
        fixed = None
        if hasattr(res, "as_dict"):
            d = res.as_dict()
            fixed = d.get("checked") or d.get("result")
        if not fixed:
            s = str(res).strip()
            fixed = s if s else chunk

    if (not fixed.strip()) or (len(fixed) < max(1, int(len(chunk) * 0.5))):
        return chunk
    return fixed

def correct_with_hanspell_stable(text: str, enable: bool) -> Tuple[str, bool, str]:
    """
    Hanspell만 적용(옵션). 문장 경계 없어도 동작하도록 300자 청크 처리.
    반환: (교정문, 사용여부, 노트)
    """
    if not enable:
        return text, False, "disabled"

    if not _HAS_HANSPELL:
        return text, False, f"hanspell 미설치/임포트 실패: {_HANSPELL_IMPORT_ERR}"

    try:
        raw = unicodedata.normalize("NFKC", text or "")
        parts = re.split(r"(\n+|[.!?]+)", raw)
        chunks: List[str] = []
        buf = ""
        for item in parts if parts else [raw]:
            buf += item
            if re.fullmatch(r"[.!?]+|\n+", item or "") or len(buf) >= 300:
                chunks.append(buf)
                buf = ""
        if buf:
            chunks.append(buf)

        fixed_chunks: List[str] = []
        for ck in chunks:
            try:
                fixed_chunks.append(_safe_hanspell_check(ck))
            except Exception:
                fixed_chunks.append(ck)

        return "".join(fixed_chunks), True, ""
    except Exception as e:
        return text, False, f"hanspell 실패: {e}"

# ──────────────────────────────────────────────────────────────────────────────
# 편집거리(삽입/삭제/치환) 카운트 유틸
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class EditOps:
    ins: int
    dele: int
    sub: int
    distance: int
    ref_len: int
    hyp_len: int

def levenshtein_ops(ref_seq: List[str], hyp_seq: List[str]) -> EditOps:
    """ref_seq/hyp_seq(단어 또는 문자 리스트) 간 삽입/삭제/치환 카운트"""
    m, n = len(ref_seq), len(hyp_seq)
    dp = [[0]*(n+1) for _ in range(m+1)]
    for i in range(1, m+1): dp[i][0] = i
    for j in range(1, n+1): dp[0][j] = j
    for i in range(1, m+1):
        r = ref_seq[i-1]
        for j in range(1, n+1):
            h = hyp_seq[j-1]
            cost = 0 if r == h else 1
            dp[i][j] = min(
                dp[i-1][j] + 1,      # deletion
                dp[i][j-1] + 1,      # insertion
                dp[i-1][j-1] + cost  # substitution
            )

    # Backtrace for counts
    i, j = m, n
    ins = dele = sub = 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref_seq[i-1] == hyp_seq[j-1]:
            i -= 1; j -= 1
        else:
            if i > 0 and dp[i][j] == dp[i-1][j] + 1:
                dele += 1; i -= 1
            elif j > 0 and dp[i][j] == dp[i][j-1] + 1:
                ins += 1; j -= 1
            else:
                sub += 1; i -= 1; j -= 1

    return EditOps(ins=ins, dele=dele, sub=sub, distance=dp[m][n], ref_len=m, hyp_len=n)

# ──────────────────────────────────────────────────────────────────────────────
# 메트릭 (벤치 동일 정규화 + 편집거리 카운트)
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class Metrics:
    WER: float
    CER: float
    word_ops: EditOps
    char_ops: EditOps
    ref_norm: str
    hyp_norm: str

def compute_all_metrics(ref_raw: str, hyp_raw: str) -> Metrics:
    ref_n = normalize_bench(ref_raw)
    hyp_n = normalize_bench(hyp_raw)
    wer_v = _wer(ref_n, hyp_n) if len(ref_n.split()) else 0.0
    cer_v = _cer(ref_n, hyp_n) if len(ref_n) else (0.0 if len(hyp_n)==0 else 1.0)
    word_ops = levenshtein_ops(ref_n.split(), hyp_n.split())
    char_ops = levenshtein_ops(list(ref_n), list(hyp_n))
    return Metrics(WER=wer_v, CER=cer_v, word_ops=word_ops, char_ops=char_ops, ref_norm=ref_n, hyp_norm=hyp_n)

# ──────────────────────────────────────────────────────────────────────────────
# IO & 리포트
# ──────────────────────────────────────────────────────────────────────────────

def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)

def read_all_text(p: Path) -> str:
    return Path(p).read_text(encoding="utf-8")

def write_all_text(p: Path, text: str):
    Path(p).write_text(text, encoding="utf-8")

def save_summary(out_dir: Path,
                 base: Metrics,
                 corr: Metrics,
                 used_hanspell: bool,
                 notes: str,
                 csv_repl_count: int,
                 hanspell_char_edits: int):
    data = {
        "used_hanspell": used_hanspell,
        "notes": notes,
        "baseline": {
            "WER": base.WER, "CER": base.CER,
            "word_edits": base.word_ops.__dict__,
            "char_edits": base.char_ops.__dict__,
        },
        "corrected": {
            "WER": corr.WER, "CER": corr.CER,
            "word_edits": corr.word_ops.__dict__,
            "char_edits": corr.char_ops.__dict__,
        },
        "delta": {
            "WER": base.WER - corr.WER,
            "CER": base.CER - corr.CER,
            "word_edits_fixed": base.word_ops.distance - corr.word_ops.distance,
            "char_edits_fixed": base.char_ops.distance - corr.char_ops.distance,
        },
        "applied": {
            "csv_replacements": csv_repl_count,
            "hanspell_char_edits": hanspell_char_edits
        }
    }
    write_all_text(out_dir / "summary.json", json.dumps(data, ensure_ascii=False, indent=2))

def save_details(out_dir: Path, row: Dict):
    f = out_dir / "details.csv"
    header = list(row.keys())
    write_header = not f.exists()
    with open(f, "a", newline="", encoding="utf-8") as w:
        writer = csv.DictWriter(w, fieldnames=header)
        if write_header:
            writer.writeheader()
        writer.writerow(row)

# ──────────────────────────────────────────────────────────────────────────────
# 메인
# ──────────────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Whisper hyp vs ref (bench-normalization): Baseline=Whisper 벤치 동일, Corrected=Hanspell+CSV, +오류개수/개선개수 보고")
    ap.add_argument("--hyp_txt", type=str, required=True, help="Whisper 결과 TXT(한 줄 = 전체 문서)")
    ap.add_argument("--ref_txt", type=str, required=True, help="정답 TXT(한 줄 = 전체 문서)")
    ap.add_argument("--csv_rules", type=str, default="", help="보정 규칙 CSV (pattern,replacement,match_type[,priority])")
    ap.add_argument("--use_hanspell", action="store_true", help="Hanspell 사용(실패 시 자동 스킵)")
    ap.add_argument("--out_dir", type=str, default="results_whisper_eval", help="출력 폴더")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    ensure_dir(out_dir)

    hyp_raw = read_all_text(Path(args.hyp_txt))
    ref_raw = read_all_text(Path(args.ref_txt))
    write_all_text(out_dir / "hyp.orig.txt", hyp_raw)

    # Baseline
    base = compute_all_metrics(ref_raw, hyp_raw)
    write_all_text(out_dir / "hyp.orig.norm.txt", base.hyp_norm)

    # Corrected: Hanspell → CSV
    used_hanspell = False
    note = ""
    corr_text_hs, used_hanspell, note = correct_with_hanspell_stable(hyp_raw, enable=args.use_hanspell)

    # Hanspell로 인해 원문(hyp_raw)에서 바뀐 "문자 수" 추정(정규화 전 기준)
    hs_char_ops = levenshtein_ops(list(hyp_raw), list(corr_text_hs))
    hanspell_char_edits = hs_char_ops.distance

    rules = load_rules(Path(args.csv_rules)) if args.csv_rules else []
    if rules:
        corr_text, csv_repl_count = apply_rules_with_count(corr_text_hs, rules)
    else:
        corr_text, csv_repl_count = corr_text_hs, 0

    write_all_text(out_dir / "hyp.corrected.txt", corr_text)

    corr = compute_all_metrics(ref_raw, corr_text)
    write_all_text(out_dir / "hyp.corrected.norm.txt", corr.hyp_norm)

    # 저장
    save_summary(out_dir, base, corr, used_hanspell, note, csv_repl_count, hanspell_char_edits)
    save_details(out_dir, {
        # WER/CER
        "WER_baseline": base.WER, "CER_baseline": base.CER,
        "WER_corrected": corr.WER, "CER_corrected": corr.CER,
        "WER_fixed": base.WER - corr.WER, "CER_fixed": base.CER - corr.CER,
        # 단어 기준 편집
        "word_edits_baseline": base.word_ops.distance,
        "word_ins_baseline": base.word_ops.ins,
        "word_del_baseline": base.word_ops.dele,
        "word_sub_baseline": base.word_ops.sub,
        "word_edits_corrected": corr.word_ops.distance,
        "word_ins_corrected": corr.word_ops.ins,
        "word_del_corrected": corr.word_ops.dele,
        "word_sub_corrected": corr.word_ops.sub,
        "word_edits_fixed": base.word_ops.distance - corr.word_ops.distance,
        # 문자 기준 편집
        "char_edits_baseline": base.char_ops.distance,
        "char_ins_baseline": base.char_ops.ins,
        "char_del_baseline": base.char_ops.dele,
        "char_sub_baseline": base.char_ops.sub,
        "char_edits_corrected": corr.char_ops.distance,
        "char_ins_corrected": corr.char_ops.ins,
        "char_del_corrected": corr.char_ops.dele,
        "char_sub_corrected": corr.char_ops.sub,
        "char_edits_fixed": base.char_ops.distance - corr.char_ops.distance,
        # 적용 정보
        "hanspell_used": used_hanspell,
        "hanspell_note": note,
        "hanspell_char_edits": hanspell_char_edits,
        "csv_replacements": csv_repl_count,
        "rules_applied": len(rules),
    })

    # 콘솔 출력
    def pct(err: float) -> str:
        return f"{(1.0 - err) * 100:.2f}%"

    print("== Summary ==")
    print(f"-   AI 음성인식 원본   : WER={base.WER:.4f} ({pct(base.WER)}),  CER={base.CER:.4f} ({pct(base.CER)}) ")
    print(f"- hanspell 및 환경사전 : WER={corr.WER:.4f} ({pct(corr.WER)}),  CER={corr.CER:.4f} ({pct(corr.CER)})")
    print(f"- Δ WER {base.WER - corr.WER:+.4f}, CER {base.CER - corr.CER:+.4f}")
    print(f"- WER: {base.word_ops.distance} → {corr.word_ops.distance}  ({base.word_ops.distance - corr.word_ops.distance:+d})")
    print(f"    · (ins/del/sub) = "
          f"{base.word_ops.ins}/{base.word_ops.dele}/{base.word_ops.sub} → "
          f"{corr.word_ops.ins}/{corr.word_ops.dele}/{corr.word_ops.sub}")
    print(f"- CER: {base.char_ops.distance} → {corr.char_ops.distance}  ({base.char_ops.distance - corr.char_ops.distance:+d})")
    print(f"    · (ins/del/sub) = "
          f"{base.char_ops.ins}/{base.char_ops.dele}/{base.char_ops.sub} → "
          f"{corr.char_ops.ins}/{corr.char_ops.dele}/{corr.char_ops.sub}")
    print("")
    print(f"- 적용 내역: CSV 치환 {csv_repl_count}회, Hanspell 문자 변경(추정) {hanspell_char_edits}자")
    if not args.use_hanspell:
        print("  (참고) --use_hanspell 미지정 → Hanspell 비사용")
    if note:
        print(f"  (메모) {note}")

if __name__ == "__main__":
    main()

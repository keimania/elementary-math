#!/usr/bin/env python3
"""
한국 초등학교 수학 교재·문제집·해설지 자동 빌드 스크립트
========================================================
모든 `<N>학년_<M>학기` 폴더의 Markdown 원고를 읽어 다음 2가지 형태로 자동 변환합니다.

  1. [웹/접근용 HTML 교재]
     - 최상위 포털 `index.html`
     - 학기별 대시보드 `<학기>/html/index.html`
     - 단원별 인터랙티브 HTML (`<학기>/html/{개념서,문제집,정답과_해설}/*.html`)
       * 완전 오프라인 동작(외부 CDN 없음), 수식·분수·도형 SVG 선명 렌더링
       * 사이드바 목차, 글자 크기 조절, 다크모드, 정답 일괄 펼치기/접기, 바로 인쇄

  2. [A4 인쇄용 교재 형태]
     - 학기별 합본 정식 교재 PDF 3권 (표지 + 차례 + 단원별 페이지 나눔 + 머리글/쪽번호)
       * `<학기>/인쇄용_교재/<학기>_개념서_합본.pdf`
       * `<학기>/인쇄용_교재/<학기>_문제집_합본.pdf`
       * `<학기>/인쇄용_교재/<학기>_정답과_해설_합본.pdf`
     - 단원별 개별 인쇄용 PDF (`<학기>/인쇄용_교재/{개념서,문제집,정답과_해설}/*.pdf`)
     - 인쇄 전용 원본 HTML (`<학기>/인쇄용_교재/print_html/...`)

사용법:
    python scripts/build_materials.py
    python scripts/build_materials.py --no-pdf   # HTML만 빠르게 재생성
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
try:
    from quiz_bank import QUIZ_BANK
except ImportError:
    QUIZ_BANK = {}

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEMESTER_RE = re.compile(r"^(\d+)학년_(\d+)학기$")
UNIT_RE = re.compile(r"^(\d+)_(.+?)(?:_(문제|해설))?\.md$")


# =============================================================================
# 1. Chrome / Edge Headless 탐색
# =============================================================================

def find_browser() -> Optional[pathlib.Path]:
    candidates = [
        pathlib.Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        pathlib.Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        pathlib.Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        pathlib.Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    for name in ("google-chrome", "chromium", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return pathlib.Path(found)
    return None


# =============================================================================
# 2. LaTeX -> 오프라인 시맨틱 HTML 수식 변환기
# =============================================================================

def _extract_brace_group(s: str, start: int) -> Tuple[str, int]:
    """start 위치의 '{'부터 짝이 맞는 '}'까지 내부 문자열과 다음 인덱스를 반환."""
    if start >= len(s) or s[start] != "{":
        return "", start
    depth = 0
    i = start
    while i < len(s):
        ch = s[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start + 1 : i], i + 1
        i += 1
    return s[start + 1 :], len(s)


def _render_latex_inner(expr: str) -> str:
    """LaTeX 수식 문자열을 시맨틱 HTML로 재귀 변환."""
    out: List[str] = []
    i = 0
    n = len(expr)

    while i < n:
        ch = expr[i]

        # 공백
        if ch.isspace():
            i += 1
            continue

        # 대분수 패턴: 숫자 바로 뒤에 \frac{...}{...}
        if ch.isdigit():
            j = i
            while j < n and (expr[j].isdigit() or expr[j] in ",."):
                j += 1
            num_str = expr[i:j]
            if expr[j:].startswith(r"\frac"):
                k = j + 5
                while k < n and expr[k].isspace():
                    k += 1
                num_raw, k = _extract_brace_group(expr, k)
                while k < n and expr[k].isspace():
                    k += 1
                den_raw, k = _extract_brace_group(expr, k)
                num_html = _render_latex_inner(num_raw)
                den_html = _render_latex_inner(den_raw)
                out.append(
                    f'<span class="math-mixed">'
                    f'<span class="mwhole">{html.escape(num_str)}</span>'
                    f'<span class="mfrac"><span class="mnum">{num_html}</span>'
                    f'<span class="mden">{den_html}</span></span></span>'
                )
                i = k
                continue
            out.append(html.escape(num_str))
            i = j
            continue

        # 백슬래시 명령어
        if ch == "\\":
            # 짧은 공백 명령 (\, \; \: \!)
            if i + 1 < n and expr[i + 1] in ",;:! ":
                cmd = expr[i + 1]
                if cmd == ",":
                    out.append('<span class="mspace-thin"></span>')
                elif cmd in (";", ":", " "):
                    out.append('<span class="mspace-med"></span>')
                i += 2
                continue

            m = re.match(r"\\([a-zA-Z]+)", expr[i:])
            if m:
                cmd = m.group(1)
                i += len(m.group(0))

                if cmd == "frac":
                    while i < n and expr[i].isspace():
                        i += 1
                    num_raw, i = _extract_brace_group(expr, i)
                    while i < n and expr[i].isspace():
                        i += 1
                    den_raw, i = _extract_brace_group(expr, i)
                    num_html = _render_latex_inner(num_raw)
                    den_html = _render_latex_inner(den_raw)
                    out.append(
                        f'<span class="mfrac"><span class="mnum">{num_html}</span>'
                        f'<span class="mden">{den_html}</span></span>'
                    )
                elif cmd in ("text", "mathrm"):
                    while i < n and expr[i].isspace():
                        i += 1
                    inner, i = _extract_brace_group(expr, i)
                    out.append(f'<span class="mtext">{html.escape(inner)}</span>')
                elif cmd in ("mathbf", "textbf"):
                    while i < n and expr[i].isspace():
                        i += 1
                    inner, i = _extract_brace_group(expr, i)
                    out.append(f'<strong class="mbold">{_render_latex_inner(inner)}</strong>')
                elif cmd == "left":
                    while i < n and expr[i].isspace():
                        i += 1
                    if i < n:
                        delim = expr[i]
                        i += 1
                        if delim != ".":
                            out.append(f'<span class="mparen-big">{html.escape(delim)}</span>')
                elif cmd == "right":
                    while i < n and expr[i].isspace():
                        i += 1
                    if i < n:
                        delim = expr[i]
                        i += 1
                        if delim != ".":
                            out.append(f'<span class="mparen-big">{html.escape(delim)}</span>')
                elif cmd == "qquad":
                    out.append('<span class="mspace-qquad"></span>')
                elif cmd == "quad":
                    out.append('<span class="mspace-quad"></span>')
                elif cmd == "times":
                    out.append('<span class="mop">×</span>')
                elif cmd == "div":
                    out.append('<span class="mop">÷</span>')
                elif cmd == "cdot":
                    out.append('<span class="mop">·</span>')
                elif cmd == "cdots":
                    out.append('<span class="mop">⋯</span>')
                elif cmd in ("dots", "ldots"):
                    out.append('…')
                elif cmd in ("rightarrow", "to"):
                    out.append('<span class="mop">→</span>')
                elif cmd in ("ge", "geq"):
                    out.append('<span class="mop">≥</span>')
                elif cmd in ("le", "leq"):
                    out.append('<span class="mop">≤</span>')
                elif cmd in ("ne", "neq"):
                    out.append('<span class="mop">≠</span>')
                elif cmd == "square":
                    out.append('<span class="msym">□</span>')
                elif cmd == "triangle":
                    out.append('<span class="msym">△</span>')
                elif cmd == "bigcirc":
                    out.append('<span class="msym">○</span>')
                elif cmd == "circ":
                    out.append('°')
                elif cmd == "pm":
                    out.append('<span class="mop">±</span>')
                else:
                    out.append(html.escape(cmd))
                continue

            i += 1
            continue

        # 위첨자 (^2, ^\circ, ^{...})
        if ch == "^":
            i += 1
            while i < n and expr[i].isspace():
                i += 1
            if i < n and expr[i] == "{":
                inner, i = _extract_brace_group(expr, i)
                out.append(f"<sup>{_render_latex_inner(inner)}</sup>")
            elif expr[i:].startswith(r"\circ"):
                out.append("°")
                i += 5
            elif i < n:
                out.append(f"<sup>{html.escape(expr[i])}</sup>")
                i += 1
            continue

        # 아래첨자 (_...)
        if ch == "_":
            i += 1
            while i < n and expr[i].isspace():
                i += 1
            if i < n and expr[i] == "{":
                inner, i = _extract_brace_group(expr, i)
                out.append(f"<sub>{_render_latex_inner(inner)}</sub>")
            elif i < n:
                out.append(f"<sub>{html.escape(expr[i])}</sub>")
                i += 1
            continue

        # 그룹 중괄호
        if ch == "{":
            inner, i = _extract_brace_group(expr, i)
            out.append(_render_latex_inner(inner))
            continue

        # 일반 연산자 / 부등호 / 등호
        if ch in "+-=<>" :
            sym = "−" if ch == "-" else html.escape(ch)
            out.append(f'<span class="mop">{sym}</span>')
            i += 1
            continue

        if ch in ",;":
            out.append(f"{html.escape(ch)} ")
            i += 1
            continue

        out.append(html.escape(ch))
        i += 1

    return "".join(out)


def render_math_html(expr: str, display: bool = False) -> str:
    inner = _render_latex_inner(expr.strip())
    cls = "math-display" if display else "math-inline"
    tag = "div" if display else "span"
    return f'<{tag} class="{cls}">{inner}</{tag}>'


# =============================================================================
# 3. Markdown -> 본문 HTML 변환 (코드블록/SVG/수식 보호)
# =============================================================================

MD_ENGINE = MarkdownIt("gfm-like", {"html": True, "breaks": False, "linkify": False})


def convert_markdown_to_html(md_text: str, link_mode: str = "web", unit_anchor_map: Optional[Dict[str, str]] = None) -> Tuple[str, str, List[Tuple[str, str, int]]]:
    """
    Markdown 문자열을 HTML 본문으로 변환하고 (본문 HTML, H1 제목, 목차 리스트)를 반환.
    link_mode: 'web' | 'print_single' | 'print_compiled'
    """
    code_store: Dict[str, str] = {}
    svg_store: Dict[str, str] = {}
    math_store: Dict[str, Tuple[str, bool]] = {}

    def _tok(prefix: str, idx: int) -> str:
        return f"XZ{prefix}{idx}XZ"

    # 1) 펜스 코드 블록 보호 (내부 $ 나 HTML이 건드려지지 않게)
    def repl_fence(m: re.Match) -> str:
        key = _tok("CODEFENCE", len(code_store))
        code_store[key] = m.group(0)
        return key

    text = re.sub(r"(?m)^```[^\n]*\n[\s\S]*?^```[ \t]*$", repl_fence, md_text)

    # 2) 인라인 코드 `...` 보호
    def repl_inline_code(m: re.Match) -> str:
        key = _tok("INLINECODE", len(code_store))
        code_store[key] = m.group(0)
        return key

    text = re.sub(r"`[^`\n]+`", repl_inline_code, text)

    # 3) <svg>...</svg> 블록 보호 및 </figure> 뒤 빈 줄 보장으로 이어지는 리스트(* ...) 정상 파싱
    text = re.sub(r"</figure>[ \t]*\n(?!\n)", "</figure>\n\n", text)

    def repl_svg(m: re.Match) -> str:
        key = _tok("SVG", len(svg_store))
        svg_store[key] = m.group(0)
        return key

    text = re.sub(r"<svg\b[\s\S]*?</svg>", repl_svg, text)

    # 4) Display math $$...$$ 보호
    def repl_display_math(m: re.Match) -> str:
        key = _tok("DMATH", len(math_store))
        math_store[key] = (m.group(1), True)
        return key

    text = re.sub(r"\$\$([\s\S]+?)\$\$", repl_display_math, text)

    # 5) Inline math $...$ 보호
    def repl_inline_math(m: re.Match) -> str:
        key = _tok("IMATH", len(math_store))
        math_store[key] = (m.group(1), False)
        return key

    text = re.sub(r"\$([^$\n]+?)\$", repl_inline_math, text)

    # 5.5) 한국어 조사/문장부호 인접 시 CommonMark 굵게(**...**) 미인식 보완
    # (코드 펜스·인라인 코드·SVG·수식은 이미 알파벳 토큰으로 보호됨)
    text = re.sub(r"\*\*([^\n*]+?)\*\*", r"<strong>\1</strong>", text)

    # 6) 펜스 코드와 인라인 코드 복원 후 Markdown 렌더링
    for k, v in code_store.items():
        text = text.replace(k, v)

    raw_html = MD_ENGINE.render(text)

    # 7) SVG 및 수식 복원
    for k, v in svg_store.items():
        raw_html = raw_html.replace(k, v)

    for k, (expr, is_disp) in math_store.items():
        rendered = render_math_html(expr, display=is_disp)
        # <p class="prob-expr">@@DMATH_0@@</p> 형태면 내부를 깔끔히 치환
        if is_disp:
            raw_html = raw_html.replace(f"<p>{k}</p>", rendered)
        raw_html = raw_html.replace(k, rendered)

    # 8) DOM 후처리 (제목 추출, 챕터 배너, 교과서 스타일 상자 자동 분류, 목차 ID 부여, 내부 링크 변환)
    soup = BeautifulSoup(raw_html, "html.parser")

    h1 = soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else "수학 교재"

    # H1을 출판 교재 스타일 챕터 오프너 배너로 업그레이드
    if h1:
        um_h1 = re.match(r"^(\d+)\s*단원(?:[.\s]*(.*))$", title)
        if um_h1:
            unit_no = int(um_h1.group(1))
            rest_title = um_h1.group(2).strip()
            banner = soup.new_tag("div", attrs={"class": "chapter-banner"})
            num_badge = soup.new_tag("div", attrs={"class": "chapter-num-box"})
            lbl = soup.new_tag("span", attrs={"class": "chapter-num-lbl"})
            lbl.string = "UNIT"
            dig = soup.new_tag("span", attrs={"class": "chapter-num-val"})
            dig.string = f"{unit_no:02d}"
            num_badge.append(lbl)
            num_badge.append(dig)
            tbox = soup.new_tag("div", attrs={"class": "chapter-title-box"})
            new_h1 = soup.new_tag("h1", attrs={"class": "chapter-h1"})
            new_h1.string = rest_title if rest_title else title
            tbox.append(new_h1)
            banner.append(num_badge)
            banner.append(tbox)
            h1.replace_with(banner)

    # 교과서 의미별 박스 자동 스타일링 (핵심 약속 / 학습 안내 / 실수 주의보 / 스스로 확인하기)
    for bq in soup.find_all("blockquote"):
        btxt = bq.get_text(" ", strip=True)
        if "핵심 약속" in btxt:
            bq["class"] = bq.get("class", []) + ["box-rule"]
        elif "[학습 안내]" in btxt:
            bq["class"] = bq.get("class", []) + ["box-guide"]
        elif "풀기 전에 확인해요" in btxt or "[채점 안내]" in btxt:
            bq["class"] = bq.get("class", []) + ["box-tip"]

    for h4 in soup.find_all("h4"):
        htxt = h4.get_text(" ", strip=True)
        if "실수 주의보" in htxt:
            h4["class"] = h4.get("class", []) + ["warn-heading"]
        elif "스스로 확인하기" in htxt:
            h4["class"] = h4.get("class", []) + ["check-heading"]

    toc: List[Tuple[str, str, int]] = []
    sec_counter = 0
    for heading in soup.find_all(["h2", "h3"]):
        sec_counter += 1
        hid = f"sec-{sec_counter}"
        heading["id"] = hid
        level = int(heading.name[1])
        htext = heading.get_text(" ", strip=True)
        if heading.name == "h2" and ("심화·경시" in htext or "한 걸음 더" in htext):
            heading["class"] = heading.get("class", []) + ["olympiad-h2"]
        toc.append((hid, htext, level))

    # 웹 문제집 자동 채점 연동용 data-qnum 부여
    if link_mode == "web":
        for card in soup.find_all("div", class_="problem-card"):
            pnum = card.find("span", class_="prob-num")
            if pnum:
                digits = re.sub(r"\D+", "", pnum.get_text(strip=True))
                if digits:
                    qnum = digits.zfill(2)
                    card["data-qnum"] = qnum
                    card["id"] = f"prob-{qnum}"

    # 표를 반응형 래퍼로 감싸기
    for table in soup.find_all("table"):
        wrapper = soup.new_tag("div", attrs={"class": "table-wrap"})
        table.wrap(wrapper)

    # 내부 .md 링크 변환
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("./") and href.endswith(".md"):
            target_name = urllib.parse.unquote(href[2:])
            if link_mode == "web":
                if target_name == "README.md":
                    a["href"] = "../index.html"
                elif target_name.startswith("문제집/") or target_name.startswith("정답과_해설/"):
                    a["href"] = "../" + target_name[:-3] + ".html"
                else:
                    a["href"] = "./" + target_name[:-3] + ".html"
            elif link_mode == "print_compiled":
                if unit_anchor_map and target_name in unit_anchor_map:
                    a["href"] = "#" + unit_anchor_map[target_name]
                else:
                    a.unwrap()
            else:
                a.unwrap()

    # 인쇄용 교재에서는 <details>를 모두 열어 종이에서도 미니 체크 정답이 보이도록 처리
    if link_mode in ("print_single", "print_compiled"):
        for det in soup.find_all("details"):
            det["open"] = ""

    return str(soup), title, toc


# =============================================================================
# 4. 데이터 모델 & 학기/단원 자동 탐색
# =============================================================================

@dataclass
class UnitBundle:
    num: str            # "01"
    slug: str           # "자연수의_혼합_계산"
    display_name: str   # "자연수의 혼합 계산"
    concept_md: Optional[pathlib.Path] = None
    workbook_md: Optional[pathlib.Path] = None
    solution_md: Optional[pathlib.Path] = None
    curriculum_note: str = ""


@dataclass
class SemesterData:
    folder_name: str    # "5학년_1학기"
    grade: int          # 5
    term: int           # 1
    label: str          # "5학년 1학기"
    path: pathlib.Path
    units: List[UnitBundle] = field(default_factory=list)


def discover_semesters() -> List[SemesterData]:
    semesters: List[SemesterData] = []
    for child in sorted(ROOT.iterdir()):
        if not child.is_dir():
            continue
        m = SEMESTER_RE.match(child.name)
        if not m:
            continue
        grade, term = int(m.group(1)), int(m.group(2))
        sem = SemesterData(
            folder_name=child.name,
            grade=grade,
            term=term,
            label=f"{grade}학년 {term}학기",
            path=child,
        )

        unit_map: Dict[str, UnitBundle] = {}

        def _register(md_path: pathlib.Path, kind: str) -> None:
            um = UNIT_RE.match(md_path.name)
            if not um:
                return
            num, slug = um.group(1), um.group(2)
            key = f"{num}_{slug}"
            if key not in unit_map:
                unit_map[key] = UnitBundle(
                    num=num,
                    slug=slug,
                    display_name=slug.replace("_", " "),
                )
            ub = unit_map[key]
            if kind == "concept":
                ub.concept_md = md_path
                # 성취기준 짧은 안내 추출
                first_lines = md_path.read_text(encoding="utf-8").splitlines()[:6]
                for ln in first_lines:
                    codes = re.findall(r"`(\[\d+수\d+-\d+\])`", ln)
                    if codes:
                        ub.curriculum_note = " · ".join(codes)
                        break
            elif kind == "workbook":
                ub.workbook_md = md_path
            elif kind == "solution":
                ub.solution_md = md_path

        for p in sorted(child.glob("*.md")):
            if p.name.lower() == "readme.md":
                continue
            _register(p, "concept")

        wb_dir = child / "문제집"
        if wb_dir.is_dir():
            for p in sorted(wb_dir.glob("*.md")):
                _register(p, "workbook")

        sol_dir = child / "정답과_해설"
        if sol_dir.is_dir():
            for p in sorted(sol_dir.glob("*.md")):
                _register(p, "solution")

        sem.units = [unit_map[k] for k in sorted(unit_map.keys())]
        semesters.append(sem)

    return semesters


# =============================================================================
# 5. 웹 HTML CSS & JS (접근성 · 오프라인 · 다크모드 · 인쇄 지원)
# =============================================================================

WEB_CSS = r"""/* 한국 초등학교 수학 웹 교재 공통 스타일 (오프라인 완전 지원) */
:root {
  color-scheme: light dark;
  --bg: #f6f8fc;
  --surface: #ffffff;
  --surface-soft: #f1f5f9;
  --text: #1e293b;
  --text-muted: #475569;
  --border: #dbe3ee;
  --accent: #2563eb;
  --accent-soft: #eff6ff;
  --accent-border: #bfdbfe;
  --warn-bg: #fff7ed;
  --warn-border: #fdba74;
  --code-bg: #f8fafc;
  --shadow: 0 4px 18px rgba(15, 23, 42, 0.06);
  --radius: 14px;
  --font-size: 16.5px;
  --font-sans: "Hancom Gothic", "Malgun Gothic", "맑은 고딕", "Apple SD Gothic Neo", system-ui, sans-serif;
  --font-serif: "KoPubBatangMedium", "KoPubBatangBold", "Batang", Georgia, serif;
  --font-mono: "Consolas", "Cascadia Mono", "D2Coding", "Malgun Gothic", monospace;
}

:root[data-theme="dark"] {
  --bg: #0f172a;
  --surface: #1e293b;
  --surface-soft: #273549;
  --text: #f1f5f9;
  --text-muted: #cbd5e1;
  --border: #334155;
  --accent: #60a5fa;
  --accent-soft: #172554;
  --accent-border: #1d4ed8;
  --warn-bg: #3b2412;
  --warn-border: #c2410c;
  --code-bg: #0f172a;
  --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
}

body.theme-concept { --accent: #2563eb; --accent-soft: #eff6ff; --accent-border: #93c5fd; }
body.theme-workbook { --accent: #059669; --accent-soft: #ecfdf5; --accent-border: #6ee7b7; }
body.theme-solution { --accent: #7c3aed; --accent-soft: #f5f3ff; --accent-border: #c4b5fd; }

:root[data-theme="dark"] body.theme-concept { --accent: #60a5fa; --accent-soft: #172554; --accent-border: #2563eb; }
:root[data-theme="dark"] body.theme-workbook { --accent: #34d399; --accent-soft: #064e3b; --accent-border: #059669; }
:root[data-theme="dark"] body.theme-solution { --accent: #a78bfa; --accent-soft: #2e1065; --accent-border: #7c3aed; }

* { box-sizing: border-box; }
html { scroll-behavior: smooth; font-size: var(--font-size); }
body {
  margin: 0;
  font-family: var(--font-sans);
  background: var(--bg);
  color: var(--text);
  line-height: 1.78;
  -webkit-font-smoothing: antialiased;
}

.skip-link {
  position: absolute;
  left: -9999px;
  top: 0;
  background: var(--accent);
  color: #fff;
  padding: 0.6rem 1rem;
  z-index: 999;
  border-radius: 0 0 8px 0;
}
.skip-link:focus { left: 0; }

/* 상단 고정 헤더 */
.topbar {
  position: sticky;
  top: 0;
  z-index: 100;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
}
.topbar-inner {
  max-width: 1220px;
  margin: 0 auto;
  padding: 0.65rem 1.2rem;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
}
.brand-nav {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
  font-size: 0.92rem;
}
.brand-nav a {
  text-decoration: none;
  color: var(--text-muted);
  font-weight: 700;
  padding: 0.28rem 0.6rem;
  border-radius: 8px;
}
.brand-nav a:hover { background: var(--surface-soft); color: var(--accent); }
.brand-sep { color: var(--border); }
.book-badge {
  display: inline-block;
  background: var(--accent);
  color: #fff;
  font-size: 0.8rem;
  font-weight: 700;
  padding: 0.18rem 0.6rem;
  border-radius: 999px;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  flex-wrap: wrap;
}
.tool-btn, .tab-link {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.32rem 0.65rem;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  font-family: inherit;
  font-size: 0.84rem;
  font-weight: 600;
  text-decoration: none;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}
.tool-btn:hover, .tab-link:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-soft);
}
.tab-link.active {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}
.tab-link.pdf-link {
  border-color: #dc2626;
  color: #b91c1c;
}
:root[data-theme="dark"] .tab-link.pdf-link { color: #fca5a5; border-color: #f87171; }
.tab-link.pdf-link:hover { background: #fef2f2; color: #991b1b; }
.tab-link.wrong-nav-btn {
  border-color: #f59e0b;
  background: #fffbeb;
  color: #b45309;
  font-weight: 800;
}
:root[data-theme="dark"] .tab-link.wrong-nav-btn {
  background: #451a03;
  border-color: #d97706;
  color: #fde68a;
}
.wrong-count-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.3rem;
  height: 1.3rem;
  padding: 0 0.3rem;
  border-radius: 999px;
  background: #dc2626;
  color: #fff;
  font-size: 0.74rem;
  font-weight: 900;
  line-height: 1;
}
.wrong-count-pill.is-zero { background: #94a3b8; }

/* 본문 + 사이드바 레이아웃 */
.page-shell {
  max-width: 1220px;
  margin: 1.5rem auto 3rem;
  padding: 0 1.2rem;
  display: grid;
  grid-template-columns: 245px minmax(0, 1fr);
  gap: 1.5rem;
  align-items: start;
}
.page-shell.no-sidebar {
  grid-template-columns: minmax(0, 1fr);
  max-width: 1080px;
}

.sidebar {
  position: sticky;
  top: 4.5rem;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 1rem;
  box-shadow: var(--shadow);
  max-height: calc(100vh - 5.5rem);
  overflow-y: auto;
}
.sidebar-title {
  margin: 0 0 0.65rem;
  font-size: 0.88rem;
  font-weight: 800;
  color: var(--accent);
  letter-spacing: 0.02em;
}
.toc-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.toc-list li { margin: 0.2rem 0; }
.toc-list a {
  display: block;
  text-decoration: none;
  color: var(--text-muted);
  font-size: 0.86rem;
  padding: 0.28rem 0.5rem;
  border-radius: 6px;
  line-height: 1.45;
}
.toc-list a:hover { background: var(--accent-soft); color: var(--accent); }
.toc-list li.lvl-3 a { padding-left: 1.15rem; font-size: 0.82rem; }
.sidebar-links {
  margin-top: 1rem;
  padding-top: 0.85rem;
  border-top: 1px dashed var(--border);
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
}

.content-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 2rem 2.3rem;
  box-shadow: var(--shadow);
  min-width: 0;
}

/* 타이포그래피 & 출판 교재 스타일 챕터 배너 */
.chapter-banner {
  display: flex;
  align-items: center;
  gap: 1.05rem;
  margin: 0 0 1.2rem;
  padding: 0.9rem 1.15rem;
  background: linear-gradient(120deg, var(--accent-soft) 0%, var(--surface) 78%);
  border: 1.5px solid var(--accent-border);
  border-left: 7px solid var(--accent);
  border-radius: 12px;
}
.chapter-num-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-width: 62px;
  height: 62px;
  border-radius: 12px;
  background: var(--accent);
  color: #fff;
  flex-shrink: 0;
  line-height: 1.05;
}
.chapter-num-lbl { font-size: 0.65rem; font-weight: 800; letter-spacing: 0.1em; opacity: 0.88; }
.chapter-num-val { font-size: 1.65rem; font-weight: 900; }
.chapter-h1 {
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  font-size: 1.65rem !important;
  color: var(--text) !important;
}
.content-card h1 {
  margin: 0 0 1rem;
  font-size: 1.75rem;
  line-height: 1.35;
  color: var(--accent);
  padding-bottom: 0.65rem;
  border-bottom: 3px solid var(--accent);
}
.content-card h2 {
  margin: 2rem 0 0.9rem;
  font-size: 1.32rem;
  color: var(--text);
  padding: 0.4rem 0.8rem;
  background: var(--accent-soft);
  border-left: 5px solid var(--accent);
  border-radius: 0 8px 8px 0;
}
.content-card h2.olympiad-h2 {
  background: linear-gradient(90deg, #fffbeb 0%, #fef3c7 100%);
  border-left: 5px solid #d97706;
  color: #92400e;
}
:root[data-theme="dark"] .content-card h2.olympiad-h2 {
  background: linear-gradient(90deg, #451a03 0%, #3b1c07 100%);
  border-left-color: #f59e0b;
  color: #fde68a;
}
.content-card h3 {
  margin: 1.55rem 0 0.6rem;
  font-size: 1.12rem;
  color: var(--accent);
}
.content-card h4 {
  margin: 1.15rem 0 0.45rem;
  font-size: 1rem;
  color: var(--text);
}
.content-card h4.warn-heading {
  display: inline-block;
  padding: 0.22rem 0.72rem;
  border-radius: 999px;
  background: #fef2f2;
  color: #b91c1c;
  border: 1px solid #fca5a5;
  font-size: 0.94rem;
}
.content-card h4.check-heading {
  display: inline-block;
  padding: 0.22rem 0.72rem;
  border-radius: 999px;
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #6ee7b7;
  font-size: 0.94rem;
}
.content-card hr {
  border: 0;
  border-top: 1px dashed var(--border);
  margin: 1.6rem 0;
}
.content-card blockquote {
  margin: 1rem 0;
  padding: 0.85rem 1.15rem;
  background: var(--accent-soft);
  border-left: 4px solid var(--accent);
  border-radius: 0 10px 10px 0;
}
.content-card blockquote.box-rule {
  background: var(--surface);
  border: 2px solid var(--accent);
  border-left-width: 7px;
  border-radius: 12px;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.08);
}
.content-card blockquote.box-guide {
  background: var(--surface-soft);
  border: 1px solid var(--border);
  border-left: 4px solid var(--text-muted);
  border-radius: 8px;
  font-size: 0.92rem;
  color: var(--text-muted);
}
.content-card blockquote.box-tip {
  background: #fffbeb;
  border: 1.5px solid #fcd34d;
  border-left: 5px solid #d97706;
  border-radius: 10px;
}
:root[data-theme="dark"] .content-card blockquote.box-tip { background: #3b260b; border-color: #b45309; }
.figure-box {
  margin: 1rem 0 1.2rem;
  padding: 0.95rem 1rem 0.75rem;
  background: #fcfdff;
  border: 1.4px solid var(--border);
  border-radius: 12px;
  text-align: center;
}
.figure-box svg { max-width: 100%; height: auto; display: inline-block; }
.figure-box figcaption {
  margin-top: 0.5rem;
  font-size: 0.87rem;
  color: #475569;
  font-weight: 600;
}
.prob-grid-2col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.85rem;
  margin: 0.6rem 0;
}
.prob-grid-2col .problem-card {
  margin: 0;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}
@media (max-width: 680px) {
  .prob-grid-2col { grid-template-columns: minmax(0, 1fr); }
}
.content-card blockquote p { margin: 0.3rem 0; }
.content-card code {
  font-family: var(--font-mono);
  background: var(--surface-soft);
  padding: 0.1rem 0.35rem;
  border-radius: 5px;
  font-size: 0.9em;
}
.content-card pre {
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 1rem 1.1rem;
  overflow-x: auto;
  line-height: 1.5;
  margin: 0.9rem 0;
}
.content-card pre code {
  background: transparent;
  padding: 0;
  font-family: var(--font-mono);
  font-size: 0.92rem;
}

/* 표 */
.table-wrap { overflow-x: auto; margin: 1rem 0; }
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.94rem;
}
th, td {
  border: 1px solid var(--border);
  padding: 0.55rem 0.75rem;
  text-align: left;
  vertical-align: middle;
}
th {
  background: var(--accent-soft);
  color: var(--text);
  font-weight: 700;
}
tr:nth-child(even) td { background: rgba(148, 163, 184, 0.06); }

/* 접기 정답 (<details>) */
details {
  margin: 0.9rem 0 1.2rem;
  border: 1px solid var(--accent-border);
  border-radius: 10px;
  background: var(--surface);
  overflow: hidden;
}
summary {
  cursor: pointer;
  padding: 0.62rem 1rem;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 700;
  user-select: none;
}
details[open] summary { border-bottom: 1px solid var(--accent-border); }
details > *:not(summary) { padding-left: 1.1rem; padding-right: 1.1rem; }
details > ol, details > ul { padding-left: 2.3rem; }

/* 수식 스타일 (오프라인 네이티브 HTML/CSS) */
.math-inline {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  font-weight: 600;
  gap: 0.08em;
  line-height: 1.2;
}
.math-inline sup, .math-display sup {
  align-self: flex-start;
  font-size: 0.7em;
  line-height: 1;
  position: relative;
  top: -0.22em;
}
.math-inline sub, .math-display sub {
  align-self: flex-end;
  font-size: 0.7em;
  line-height: 1;
  position: relative;
  bottom: -0.18em;
}
.math-display {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: center;
  gap: 0.18em;
  margin: 0.85rem 0;
  padding: 0.65rem 1rem;
  background: var(--surface-soft);
  border-radius: 10px;
  font-size: 1.12rem;
  font-weight: 700;
}
.math-mixed {
  display: inline-flex;
  align-items: center;
  gap: 0.14em;
  vertical-align: middle;
}
.mwhole { font-size: 1.05em; }
.mfrac {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  vertical-align: middle;
  margin: 0 0.12em;
  font-size: 0.88em;
  line-height: 1.12;
}
.mnum {
  padding: 0 0.25em 0.08em;
  border-bottom: 1.5px solid currentColor;
  text-align: center;
}
.mden {
  padding: 0.08em 0.25em 0;
  text-align: center;
}
.mop { padding: 0 0.18em; }
.mtext { font-weight: 600; }
.msym { font-size: 1.04em; padding: 0 0.06em; }
.mparen-big { font-size: 1.35em; font-weight: 400; padding: 0 0.08em; }
.mspace-thin { display: inline-block; width: 0.22em; }
.mspace-med { display: inline-block; width: 0.4em; }
.mspace-quad { display: inline-block; width: 1em; }
.mspace-qquad { display: inline-block; width: 2em; }

/* 문제집 전용 카드 & 풀이 공간 */
.worksheet-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.8rem 1.4rem;
  padding: 0.85rem 1.1rem;
  margin: 0.8rem 0 1.2rem;
  background: var(--surface-soft);
  border: 1.5px solid var(--border);
  border-radius: 10px;
  font-size: 0.94rem;
}
.problem-card {
  border: 1.5px solid var(--border);
  border-radius: 12px;
  padding: 1rem 1.2rem;
  margin: 0.95rem 0;
  background: var(--surface);
}
.problem-card.essay {
  border-color: var(--accent-border);
  background: linear-gradient(180deg, var(--accent-soft) 0%, var(--surface) 44px);
}
.problem-card.olympiad {
  border: 1.8px solid #f59e0b;
  background: linear-gradient(180deg, #fffbeb 0%, var(--surface) 52px);
}
:root[data-theme="dark"] .problem-card.olympiad {
  border-color: #d97706;
  background: linear-gradient(180deg, rgba(180, 83, 9, 0.24) 0%, var(--surface) 56px);
}
.problem-card.olympiad .prob-num {
  background: linear-gradient(135deg, #d97706 0%, #b45309 100%);
  color: #fff;
}
.prob-head { margin: 0 0 0.55rem; font-size: 1.02rem; }
.prob-num {
  display: inline-block;
  min-width: 2rem;
  text-align: center;
  padding: 0.1rem 0.45rem;
  margin-right: 0.45rem;
  border-radius: 8px;
  background: var(--accent);
  color: #fff;
  font-weight: 800;
  font-size: 0.9rem;
}
.prob-expr {
  text-align: center;
  font-size: 1.08rem;
  margin: 0.45rem 0;
}
.svg-box {
  display: flex;
  justify-content: center;
  margin: 0.7rem 0;
  padding: 0.6rem;
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 10px;
}
.svg-box svg { max-width: 100%; height: auto; }
.work-space {
  margin: 0.6rem 0;
  padding: 0.45rem 0.75rem;
  border: 1.5px dashed var(--border);
  border-radius: 8px;
  color: var(--text-muted);
  font-size: 0.86rem;
}
.work-space.small { min-height: 76px; }
.work-space.large {
  min-height: 155px;
  background-image: repeating-linear-gradient(
    to bottom,
    transparent,
    transparent 29px,
    rgba(148, 163, 184, 0.35) 30px
  );
}
.answer-line {
  margin-top: 0.55rem;
  padding-top: 0.45rem;
  text-align: right;
  font-weight: 700;
  color: var(--text);
}

/* 하단 이전/다음 단원 이동 */
.unit-pager {
  margin-top: 2.2rem;
  padding-top: 1.2rem;
  border-top: 2px solid var(--border);
  display: flex;
  justify-content: space-between;
  gap: 0.8rem;
  flex-wrap: wrap;
}
.pager-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.6rem 1rem;
  border-radius: 10px;
  border: 1.5px solid var(--border);
  background: var(--surface-soft);
  color: var(--text);
  text-decoration: none;
  font-weight: 700;
  font-size: 0.92rem;
}
.pager-btn:hover { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }

/* 단원 하단 학습 완료 도장 상자 (메인 포털 진도와 자동 연동) */
.complete-stamp-box {
  margin-top: 1.8rem;
  padding: 1rem 1.25rem;
  border-radius: 14px;
  border: 2px dashed var(--accent-border);
  background: var(--accent-soft);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.85rem;
  flex-wrap: wrap;
}
.complete-stamp-box p { margin: 0; font-weight: 700; font-size: 0.96rem; }
.complete-stamp-btn {
  min-height: 44px;
  padding: 0.55rem 1.15rem;
  border-radius: 12px;
  border: 2px solid var(--accent);
  background: var(--surface);
  color: var(--accent);
  font-family: inherit;
  font-size: 0.94rem;
  font-weight: 800;
  cursor: pointer;
  transition: all 0.15s;
}
.complete-stamp-btn.done {
  background: #d97706;
  border-color: #d97706;
  color: #ffffff;
}

/* 대시보드 & 포털 카드 */
.hero-box {
  background: linear-gradient(135deg, #1d4ed8 0%, #0f766e 100%);
  color: #fff;
  border-radius: 18px;
  padding: 2rem 2.2rem;
  margin-bottom: 1.6rem;
  box-shadow: var(--shadow);
}
.hero-box h1 { margin: 0 0 0.5rem; font-size: 1.9rem; color: #fff; border: 0; padding: 0; }
.hero-box p { margin: 0.25rem 0; opacity: 0.94; }

.compiled-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 1rem;
  margin: 1rem 0 2rem;
}
.compiled-card {
  background: var(--surface);
  border: 1.5px solid var(--border);
  border-radius: var(--radius);
  padding: 1.25rem;
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.75rem;
}
.compiled-card h3 { margin: 0; font-size: 1.12rem; }
.compiled-card p { margin: 0; font-size: 0.9rem; color: var(--text-muted); }
.btn-row { display: flex; flex-wrap: wrap; gap: 0.45rem; }
.pill-btn {
  display: inline-flex;
  align-items: center;
  padding: 0.36rem 0.75rem;
  border-radius: 8px;
  font-size: 0.85rem;
  font-weight: 700;
  text-decoration: none;
  border: 1px solid var(--border);
  background: var(--surface-soft);
  color: var(--text);
}
.pill-btn.blue { background: #eff6ff; border-color: #93c5fd; color: #1d4ed8; }
.pill-btn.green { background: #ecfdf5; border-color: #6ee7b7; color: #047857; }
.pill-btn.purple { background: #f5f3ff; border-color: #c4b5fd; color: #6d28d9; }
.pill-btn.red { background: #fef2f2; border-color: #fca5a5; color: #b91c1c; }
.pill-btn:hover { filter: brightness(0.95); }

.unit-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 1rem;
  margin: 1rem 0 2rem;
}
.unit-card {
  background: var(--surface);
  border: 1.5px solid var(--border);
  border-radius: var(--radius);
  padding: 1.2rem 1.3rem;
  box-shadow: var(--shadow);
}
.unit-card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.45rem;
}
.unit-num {
  display: inline-block;
  background: #2563eb;
  color: #fff;
  font-size: 0.78rem;
  font-weight: 800;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
}
.unit-code { font-size: 0.78rem; color: var(--text-muted); font-family: var(--font-mono); }
.unit-card h3 { margin: 0.2rem 0 0.7rem; font-size: 1.15rem; color: var(--text); }
.unit-group-label {
  font-size: 0.76rem;
  font-weight: 700;
  color: var(--text-muted);
  margin: 0.55rem 0 0.3rem;
}

.site-footer {
  text-align: center;
  color: var(--text-muted);
  font-size: 0.84rem;
  padding: 1.5rem 1rem 2.5rem;
}

/* 반응형 */
@media (max-width: 920px) {
  .page-shell { grid-template-columns: minmax(0, 1fr); }
  .sidebar { position: static; max-height: none; }
  .content-card { padding: 1.35rem 1.2rem; }
}

/* 웹 페이지에서 직접 Ctrl+P / 인쇄 버튼 눌렀을 때도 깔끔한 A4 출력 */
@media print {
  @page { size: A4 portrait; margin: 15mm 14mm 16mm 14mm; }
  body { background: #fff !important; color: #111 !important; font-size: 10.5pt; }
  .topbar, .sidebar, .unit-pager, .complete-stamp-box, .site-footer { display: none !important; }
  .page-shell { display: block; max-width: none; margin: 0; padding: 0; }
  .content-card { border: 0; box-shadow: none; padding: 0; }
  .problem-card, table, pre, blockquote, .svg-box, details { break-inside: avoid; }
  h1, h2, h3, h4 { break-after: avoid; }
  .work-space.small { min-height: 20mm; }
  .work-space.large { min-height: 42mm; }
}
"""

WEB_JS = r"""(function () {
  const root = document.documentElement;
  const savedTheme = localStorage.getItem("math_theme");
  if (savedTheme === "dark" || savedTheme === "light") {
    root.setAttribute("data-theme", savedTheme);
  }
  const savedSize = parseFloat(localStorage.getItem("math_font_size") || "16.5");
  if (!Number.isNaN(savedSize) && savedSize >= 13 && savedSize <= 22) {
    root.style.setProperty("--font-size", savedSize + "px");
  }

  function setSize(delta, reset) {
    const cur = parseFloat(getComputedStyle(root).getPropertyValue("--font-size")) || 16.5;
    const next = reset ? 16.5 : Math.max(13.5, Math.min(21.5, cur + delta));
    root.style.setProperty("--font-size", next + "px");
    localStorage.setItem("math_font_size", String(next));
  }

  document.querySelectorAll("[data-action]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const act = btn.getAttribute("data-action");
      if (act === "font-dec") setSize(-1.5, false);
      else if (act === "font-reset") setSize(0, true);
      else if (act === "font-inc") setSize(1.5, false);
      else if (act === "theme-toggle") {
        const cur = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", cur);
        localStorage.setItem("math_theme", cur);
      } else if (act === "toggle-details") {
        const list = Array.from(document.querySelectorAll("details"));
        const allOpen = list.length > 0 && list.every(function (d) { return d.open; });
        list.forEach(function (d) { d.open = !allOpen; });
        btn.textContent = allOpen ? "정답 모두 펼치기" : "정답 모두 접기";
      } else if (act === "print-page") {
        window.print();
      }
    });
  });

  // 최근 본 단원 자동 기록 (메인 포털 '이어서 공부하기' 연동)
  const bodyEl = document.body;
  const recentHref = bodyEl.getAttribute("data-recent-href");
  const recentLabel = bodyEl.getAttribute("data-recent-label");
  const recentTitle = bodyEl.getAttribute("data-recent-title");
  if (recentHref && recentTitle) {
    try {
      localStorage.setItem("kr_math_recent_v1", JSON.stringify({
        href: recentHref,
        label: recentLabel || "",
        title: recentTitle
      }));
    } catch (_e) {}
  }

  // 단원 페이지 하단 완료 도장 버튼 (메인 포털 진도표 연동)
  const stampBtn = document.querySelector("[data-unit-stamp]");
  if (stampBtn) {
    const key = stampBtn.getAttribute("data-unit-stamp");
    function renderStamp() {
      let data = {};
      try { data = JSON.parse(localStorage.getItem("kr_math_progress_v1") || "{}"); } catch (_e) {}
      const done = Boolean(data[key]);
      stampBtn.classList.toggle("done", done);
      stampBtn.setAttribute("aria-pressed", String(done));
      stampBtn.textContent = done ? "⭐ 학습 완료 도장 찍힘! (취소)" : "○ 학습 완료 도장 찍기";
    }
    stampBtn.addEventListener("click", function () {
      let data = {};
      try { data = JSON.parse(localStorage.getItem("kr_math_progress_v1") || "{}"); } catch (_e) {}
      data[key] = !data[key];
      try { localStorage.setItem("kr_math_progress_v1", JSON.stringify(data)); } catch (_e) {}
      renderStamp();
    });
    renderStamp();
  }

  // 오답노트 미해결 개수 배지 실시간 갱신
  function syncWrongBadge() {
    let cnt = 0;
    try {
      const m = JSON.parse(localStorage.getItem("kr_math_wrong_v1") || "{}");
      cnt = Object.keys(m).filter(function (k) { return m[k] && !m[k].solved; }).length;
    } catch (_e) {}
    document.querySelectorAll("[data-wrong-count]").forEach(function (el) {
      el.textContent = String(cnt);
      el.classList.toggle("is-zero", cnt === 0);
    });
  }
  syncWrongBadge();
  window.addEventListener("storage", syncWrongBadge);
})();
"""


# =============================================================================
# 6. A4 인쇄용 교재 전용 CSS (표지 · 차례 · 머리글/쪽번호 · 흑백 프린터 대응)
# =============================================================================

def build_print_css(header_left: str, header_right: str, theme_color: str, theme_soft: str, has_cover: bool) -> str:
    first_rule = ""
    if has_cover:
        first_rule = """
@page :first {
  margin: 0;
  @top-left { content: none; }
  @top-right { content: none; }
  @bottom-center { content: none; }
}
"""
    return f"""/* A4 인쇄용 정식 교재 스타일 */
@page {{
  size: A4 portrait;
  margin: 17mm 14mm 18mm 14mm;
  @top-left {{
    content: "{header_left}";
    font-family: "Malgun Gothic", "맑은 고딕", sans-serif;
    font-size: 8.5pt;
    color: #64748b;
    border-bottom: 0.6pt solid #cbd5e1;
    padding-bottom: 3pt;
    margin-bottom: 6pt;
  }}
  @top-right {{
    content: "{header_right}";
    font-family: "Malgun Gothic", "맑은 고딕", sans-serif;
    font-size: 8.5pt;
    color: #64748b;
    border-bottom: 0.6pt solid #cbd5e1;
    padding-bottom: 3pt;
    margin-bottom: 6pt;
  }}
  @bottom-center {{
    content: "— " counter(page) " / " counter(pages) " —";
    font-family: "Malgun Gothic", "맑은 고딕", sans-serif;
    font-size: 9pt;
    color: #475569;
  }}
}}
{first_rule}

* {{ box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
html, body {{
  margin: 0;
  padding: 0;
  background: #ffffff;
  color: #111827;
  font-family: "Hancom Gothic", "Malgun Gothic", "맑은 고딕", sans-serif;
  font-size: 10pt;
  line-height: 1.64;
}}

/* 합본 교재 표지 (출판 교재 에디토리얼 디자인) */
.book-cover {{
  position: relative;
  overflow: hidden;
  width: 210mm;
  height: 297mm;
  padding: 24mm 20mm 22mm 24mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  background: #ffffff;
  border-left: 14mm solid {theme_color};
  break-after: page;
}}
.cover-art-bg {{
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 0;
}}
.book-cover > *:not(.cover-art-bg) {{ position: relative; z-index: 1; }}
.cover-top-row {{
  display: flex;
  justify-content: space-between;
  align-items: center;
}}
.cover-grade-emblem {{
  font-size: 26pt;
  font-weight: 900;
  color: {theme_color};
  opacity: 0.9;
  letter-spacing: -0.02em;
}}
.cover-tag {{
  display: inline-block;
  background: {theme_color};
  color: #ffffff;
  font-size: 10.5pt;
  font-weight: 700;
  padding: 5pt 14pt;
  border-radius: 999px;
  letter-spacing: 0.04em;
}}
.cover-main {{ margin-top: 28mm; }}
.cover-sub {{
  font-family: "KoPubBatangBold", "Hancom Gothic", serif;
  font-size: 16pt;
  font-weight: 700;
  color: #334155;
  margin: 0 0 8pt;
}}
.cover-title {{
  font-size: 36pt;
  line-height: 1.22;
  font-weight: 900;
  color: {theme_color};
  margin: 0 0 14pt;
  letter-spacing: -0.02em;
}}
.cover-desc {{
  font-size: 11.8pt;
  color: #334155;
  max-width: 145mm;
  line-height: 1.72;
}}
.cover-info-box {{
  margin-top: 24mm;
  border: 1.6pt solid {theme_color};
  border-radius: 10pt;
  padding: 14pt 18pt;
  background: rgba(255, 255, 255, 0.94);
}}
.cover-info-row {{
  display: flex;
  justify-content: space-between;
  padding: 6.5pt 0;
  border-bottom: 0.8pt dashed #cbd5e1;
  font-size: 10.8pt;
}}
.cover-info-row:last-child {{ border-bottom: 0; }}
.cover-footer {{
  font-family: "KoPubBatangMedium", "Hancom Gothic", serif;
  font-size: 9.2pt;
  color: #64748b;
  border-top: 1pt solid #cbd5e1;
  padding-top: 9pt;
  display: flex;
  justify-content: space-between;
}}

/* 차례 페이지 */
.book-toc {{
  break-after: page;
  padding-top: 4mm;
}}
.book-toc h1 {{
  font-size: 20pt;
  color: {theme_color};
  border-bottom: 2.5pt solid {theme_color};
  padding-bottom: 6pt;
  margin: 0 0 14pt;
}}
.toc-book-list {{
  list-style: none;
  padding: 0;
  margin: 0;
}}
.toc-book-list li {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10pt 12pt;
  margin-bottom: 8pt;
  border: 1pt solid #cbd5e1;
  border-left: 5pt solid {theme_color};
  border-radius: 6pt;
  background: #ffffff;
}}
.toc-unit-title {{ font-size: 12pt; font-weight: 800; color: #1e293b; }}
.toc-unit-code {{ font-size: 9pt; color: #64748b; font-family: "Consolas", monospace; }}

/* 단원 시작 구분 */
.unit-chapter {{
  break-before: page;
}}
.unit-chapter.first-single {{
  break-before: auto;
}}

/* 본문 타이포그래피 & 챕터 배너 */
.chapter-banner {{
  display: flex;
  align-items: center;
  gap: 10pt;
  margin: 0 0 10pt;
  padding: 7pt 10pt;
  background: linear-gradient(120deg, {theme_soft} 0%, #ffffff 78%);
  border: 1.1pt solid #cbd5e1;
  border-left: 5.5pt solid {theme_color};
  border-radius: 8pt;
  break-after: avoid;
}}
.chapter-num-box {{
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-width: 38pt;
  height: 38pt;
  border-radius: 7pt;
  background: {theme_color};
  color: #ffffff;
  flex-shrink: 0;
  line-height: 1.05;
}}
.chapter-num-lbl {{ font-size: 6.5pt; font-weight: 800; letter-spacing: 0.08em; opacity: 0.9; }}
.chapter-num-val {{ font-size: 14.5pt; font-weight: 900; }}
.chapter-h1 {{
  font-size: 16pt !important;
  line-height: 1.25 !important;
  color: #0f172a !important;
  border: 0 !important;
  padding: 0 !important;
  margin: 0 !important;
}}
h1 {{
  font-size: 17pt;
  line-height: 1.3;
  color: {theme_color};
  border-bottom: 2.2pt solid {theme_color};
  padding-bottom: 5pt;
  margin: 0 0 10pt;
  break-after: avoid;
}}
h2 {{
  font-size: 12pt;
  color: #111827;
  background: {theme_soft};
  border-left: 4pt solid {theme_color};
  padding: 3.5pt 8pt;
  margin: 12pt 0 6pt;
  border-radius: 0 5pt 5pt 0;
  break-after: avoid;
}}
h2.olympiad-h2 {{
  background: #fffbeb;
  border-left: 4.5pt solid #d97706;
  color: #92400e;
}}
h3 {{
  font-size: 10.8pt;
  color: {theme_color};
  margin: 10pt 0 4.5pt;
  break-after: avoid;
}}
h4 {{
  font-size: 10pt;
  margin: 7pt 0 3.5pt;
  break-after: avoid;
}}
h4.warn-heading {{
  display: inline-block;
  padding: 1.8pt 7pt;
  border-radius: 999px;
  background: #fef2f2;
  color: #b91c1c;
  border: 0.8pt solid #fca5a5;
  font-size: 9.2pt;
}}
h4.check-heading {{
  display: inline-block;
  padding: 1.8pt 7pt;
  border-radius: 999px;
  background: #ecfdf5;
  color: #047857;
  border: 0.8pt solid #6ee7b7;
  font-size: 9.2pt;
}}
p {{ margin: 3.5pt 0 5.5pt; }}
ul, ol {{ margin: 3.5pt 0 6pt; padding-left: 17pt; }}
li {{ margin: 1.8pt 0; }}
hr {{ border: 0; border-top: 0.7pt dashed #cbd5e1; margin: 9pt 0; }}

blockquote {{
  margin: 6pt 0;
  padding: 6.5pt 9.5pt;
  background: {theme_soft};
  border-left: 3.5pt solid {theme_color};
  border-radius: 0 6pt 6pt 0;
  break-inside: avoid;
}}
blockquote.box-rule {{
  background: #ffffff;
  border: 1.4pt solid {theme_color};
  border-left-width: 5pt;
  border-radius: 7pt;
}}
blockquote.box-guide {{
  background: #f8fafc;
  border: 0.7pt solid #cbd5e1;
  border-left: 3pt solid #64748b;
  border-radius: 5pt;
  font-size: 8.8pt;
  color: #475569;
}}
blockquote.box-tip {{
  background: #fffbeb;
  border: 0.9pt solid #fcd34d;
  border-left: 4pt solid #d97706;
  border-radius: 6pt;
}}
blockquote p {{ margin: 2pt 0; }}

.figure-box {{
  margin: 6pt 0 8pt;
  padding: 6pt 8pt 5pt;
  background: #fcfdff;
  border: 0.8pt solid #cbd5e1;
  border-radius: 7pt;
  text-align: center;
  break-inside: avoid;
}}
.figure-box svg {{ max-width: 100%; height: auto; display: inline-block; }}
.figure-box figcaption {{
  margin-top: 3.5pt;
  font-size: 8.6pt;
  color: #475569;
  font-weight: 600;
}}
.prob-grid-2col {{
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6.5pt;
  margin: 5pt 0;
}}
.prob-grid-2col .problem-card {{
  margin: 0;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 28mm;
}}

code {{
  font-family: "Consolas", "Cascadia Mono", "Malgun Gothic", monospace;
  background: #f1f5f9;
  padding: 1pt 3pt;
  border-radius: 3pt;
  font-size: 9.2pt;
}}
pre {{
  background: #f8fafc;
  border: 0.8pt solid #cbd5e1;
  border-radius: 6pt;
  padding: 7pt 9pt;
  margin: 6pt 0;
  line-height: 1.45;
  overflow: hidden;
  break-inside: avoid;
}}
pre code {{
  background: transparent;
  padding: 0;
  font-family: "Consolas", "Cascadia Mono", "Malgun Gothic", monospace;
  font-size: 8.9pt;
}}

.table-wrap {{ margin: 7pt 0; break-inside: avoid; }}
table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 9.3pt;
}}
th, td {{
  border: 0.7pt solid #94a3b8;
  padding: 4.5pt 6pt;
  text-align: left;
  vertical-align: middle;
}}
th {{
  background: {theme_soft};
  font-weight: 700;
}}

details {{
  margin: 6pt 0 9pt;
  border: 0.8pt solid #cbd5e1;
  border-radius: 6pt;
  padding: 0 8pt 5pt;
  break-inside: avoid;
}}
summary {{
  font-weight: 700;
  color: {theme_color};
  padding: 4pt 0;
  list-style: none;
}}

/* 수식 */
.math-inline {{
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  font-weight: 600;
  gap: 0.07em;
  line-height: 1.15;
}}
.math-inline sup, .math-display sup {{
  align-self: flex-start;
  font-size: 0.7em;
  line-height: 1;
  position: relative;
  top: -0.22em;
}}
.math-inline sub, .math-display sub {{
  align-self: flex-end;
  font-size: 0.7em;
  line-height: 1;
  position: relative;
  bottom: -0.18em;
}}
.math-display {{
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: center;
  gap: 0.16em;
  margin: 6pt 0;
  padding: 5pt 8pt;
  background: #f8fafc;
  border: 0.6pt solid #e2e8f0;
  border-radius: 6pt;
  font-size: 11pt;
  font-weight: 700;
  break-inside: avoid;
}}
.math-mixed {{ display: inline-flex; align-items: center; gap: 0.12em; vertical-align: middle; }}
.mwhole {{ font-size: 1.04em; }}
.mfrac {{
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  vertical-align: middle;
  margin: 0 0.1em;
  font-size: 0.86em;
  line-height: 1.1;
}}
.mnum {{ padding: 0 0.22em 0.06em; border-bottom: 1.1pt solid #111827; text-align: center; }}
.mden {{ padding: 0.06em 0.22em 0; text-align: center; }}
.mop {{ padding: 0 0.15em; }}
.mtext {{ font-weight: 600; }}
.msym {{ font-size: 1.04em; padding: 0 0.05em; }}
.mparen-big {{ font-size: 1.3em; font-weight: 400; padding: 0 0.06em; }}
.mspace-thin {{ display: inline-block; width: 0.2em; }}
.mspace-med {{ display: inline-block; width: 0.36em; }}
.mspace-quad {{ display: inline-block; width: 0.9em; }}
.mspace-qquad {{ display: inline-block; width: 1.8em; }}

/* 문제집 전용 인쇄 카드 */
.worksheet-meta {{
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 6pt 12pt;
  padding: 7pt 10pt;
  margin: 6pt 0 10pt;
  border: 1.2pt solid #64748b;
  border-radius: 6pt;
  background: #f8fafc;
  font-size: 9.5pt;
}}
.problem-card {{
  border: 0.9pt solid #cbd5e1;
  border-radius: 7pt;
  padding: 8pt 10pt;
  margin: 7pt 0;
  background: #ffffff;
  break-inside: avoid;
}}
.problem-card.essay {{
  border-color: {theme_color};
}}
.problem-card.olympiad {{
  border: 1.3pt solid #d97706;
  background: #fffdf5;
}}
.problem-card.olympiad .prob-num {{
  background: #b45309;
  color: #ffffff;
}}
.prob-head {{ margin: 0 0 4pt; font-size: 10.2pt; }}
.prob-num {{
  display: inline-block;
  min-width: 19pt;
  text-align: center;
  padding: 1pt 4pt;
  margin-right: 5pt;
  border-radius: 4pt;
  background: {theme_color};
  color: #ffffff;
  font-weight: 800;
  font-size: 9pt;
}}
.prob-expr {{ text-align: center; margin: 4pt 0; font-size: 10.5pt; }}
.svg-box {{
  display: flex;
  justify-content: center;
  margin: 5pt 0;
  padding: 4pt;
  break-inside: avoid;
}}
.svg-box svg {{ max-width: 100%; height: auto; }}
.work-space {{
  margin: 5pt 0;
  padding: 4pt 7pt;
  border: 0.8pt dashed #94a3b8;
  border-radius: 5pt;
  color: #64748b;
  font-size: 8.5pt;
}}
.work-space.small {{ min-height: 20mm; }}
.work-space.large {{
  min-height: 44mm;
  background-image: repeating-linear-gradient(
    to bottom,
    transparent,
    transparent 7.8mm,
    #e2e8f0 8.1mm
  );
}}
.answer-line {{
  margin-top: 4pt;
  text-align: right;
  font-weight: 700;
  font-size: 9.8pt;
}}
"""


# =============================================================================
# 7. 웹 HTML 페이지 & 대시보드 렌더링
# =============================================================================

BOOK_META = {
    "concept": {
        "ko": "개념서",
        "dir": "개념서",
        "theme_cls": "theme-concept",
        "color": "#2563eb",
        "soft": "#eff6ff",
        "pill": "blue",
        "desc": "글과 그림만 읽어도 원리가 쏙쏙 이해되는 자기주도 예습 개념서 (심화·경시 비법 포함)",
    },
    "workbook": {
        "ko": "연습 문제집",
        "dir": "문제집",
        "theme_cls": "theme-workbook",
        "color": "#059669",
        "soft": "#ecfdf5",
        "pill": "green",
        "desc": "기초(32점) · 응용(36점) · 서술형(32점) + 심화·경시 도전(보너스 20점) 4단계 연습 문제집",
    },
    "solution": {
        "ko": "정답과 해설",
        "dir": "정답과_해설",
        "theme_cls": "theme-solution",
        "color": "#7c3aed",
        "soft": "#f5f3ff",
        "pill": "purple",
        "desc": "빠른 채점표, 단계별 상세 풀이, 서술형 채점 기준표 및 심화·경시 풀이가 담긴 해설지",
    },
}


def render_web_unit_page(
    sem: SemesterData,
    unit: UnitBundle,
    unit_idx: int,
    kind: str,
    body_html: str,
    title: str,
    toc: List[Tuple[str, str, int]],
) -> str:
    meta = BOOK_META[kind]
    has_details = "<details" in body_html

    # 형제 문서 탭 (개념서 / 문제집 / 정답과 해설 / 인쇄용 PDF)
    sibling_links = []
    for k, md_attr, suffix in [
        ("concept", unit.concept_md, ""),
        ("workbook", unit.workbook_md, "_문제"),
        ("solution", unit.solution_md, "_해설"),
    ]:
        if md_attr:
            fname = f"{unit.num}_{unit.slug}{suffix}.html"
            href = f"../{BOOK_META[k]['dir']}/{fname}"
            active = " active" if k == kind else ""
            sibling_links.append(f'<a class="tab-link{active}" href="{href}">{BOOK_META[k]["ko"]}</a>')

    cur_suffix = "" if kind == "concept" else ("_문제" if kind == "workbook" else "_해설")
    pdf_href = f"../../인쇄용_교재/{meta['dir']}/{unit.num}_{unit.slug}{cur_suffix}.pdf"
    sibling_links.append(f'<a class="tab-link pdf-link" href="{pdf_href}" target="_blank" rel="noopener">📄 인쇄용 PDF</a>')
    sibling_links.append('<a class="tab-link wrong-nav-btn" href="../../../wrong_notes.html">📒 오답노트 <span class="wrong-count-pill is-zero" data-wrong-count>0</span></a>')

    # 웹 문제집 자동 채점 데이터 & 위젯 주입
    unit_quiz_key = f"{sem.folder_name}:{unit.num}"
    has_quiz = kind == "workbook" and unit_quiz_key in QUIZ_BANK
    quiz_head_css = '\n  <link rel="stylesheet" href="../../../assets/quiz.css" />' if has_quiz else ""
    quiz_top_banner = ""
    quiz_bottom_panel = ""
    quiz_scripts = ""
    if has_quiz:
        quiz_payload = {
            "semFolder": sem.folder_name,
            "semLabel": sem.label,
            "unitNum": unit.num,
            "unitName": unit.display_name,
            "conceptHref": f"./{sem.folder_name}/html/개념서/{unit.num}_{unit.slug}.html",
            "workbookHref": f"./{sem.folder_name}/html/문제집/{unit.num}_{unit.slug}_문제.html",
            "questions": QUIZ_BANK[unit_quiz_key],
        }
        quiz_json = json.dumps(quiz_payload, ensure_ascii=False).replace("</", "<\\/")
        quiz_top_banner = (
            '<div class="quiz-top-banner" role="region" aria-label="자동 채점 안내">'
            '<div class="quiz-top-info">'
            '<span>⚡ <strong>태블릿·노트북 자동 채점</strong>: 답을 입력하거나 눌러 바로 채점해 보세요! 틀린 문제는 <strong>오답노트</strong>에 자동 저장됩니다.</span>'
            '</div>'
            '<div class="quiz-top-actions">'
            '<span id="quiz-live-progress" class="quiz-mini-pill">맞힌 문항: 0 / 20</span>'
            '<a class="quiz-mini-pill" href="../../../wrong_notes.html" style="text-decoration:none;">📒 오답노트 (<span data-wrong-count>0</span>)</a>'
            '</div>'
            '</div>'
        )
        quiz_bottom_panel = (
            '<section class="quiz-submit-panel" aria-label="단원 전체 채점">'
            '<div class="quiz-submit-row">'
            '<div>'
            '<p class="quiz-submit-title">📝 문제를 다 풀었나요? 한 번에 자동 채점해 보세요!</p>'
            '<p class="quiz-submit-sub">기본 100점 + 심화·경시 보너스 20점 자동 계산 · 틀린 문제는 오답노트에 자동 저장</p>'
            '</div>'
            '<div class="quiz-submit-btns">'
            '<button id="quiz-grade-all" class="quiz-grade-all-btn" type="button">✅ 전체 채점하기</button>'
            '<button id="quiz-reset-all" class="q-btn" type="button">🔄 답 지우고 다시 풀기</button>'
            '<a class="q-btn warn" href="../../../wrong_notes.html" style="text-decoration:none;">📒 오답노트 보기 (<span data-wrong-count>0</span>)</a>'
            '</div>'
            '</div>'
            '<div id="quiz-score-card" class="quiz-score-card" aria-live="polite"></div>'
            '</section>'
        )
        quiz_scripts = (
            f'\n  <script id="quiz-data" type="application/json">{quiz_json}</script>'
            '\n  <script src="../../../assets/quiz.js"></script>'
        )

    # 사이드바 목차
    toc_items = "\n".join(
        f'<li class="lvl-{lvl}"><a href="#{hid}">{html.escape(htext)}</a></li>'
        for hid, htext, lvl in toc
    )

    # 이전/다음 단원 링크
    pager_html = []
    if unit_idx > 0:
        prev_u = sem.units[unit_idx - 1]
        prev_fname = f"{prev_u.num}_{prev_u.slug}{cur_suffix}.html"
        pager_html.append(f'<a class="pager-btn" href="./{prev_fname}">← {int(prev_u.num)}단원: {html.escape(prev_u.display_name)}</a>')
    else:
        pager_html.append('<a class="pager-btn" href="../index.html">← 학기 목차로 돌아가기</a>')

    if unit_idx < len(sem.units) - 1:
        next_u = sem.units[unit_idx + 1]
        next_fname = f"{next_u.num}_{next_u.slug}{cur_suffix}.html"
        pager_html.append(f'<a class="pager-btn" href="./{next_fname}">{int(next_u.num)}단원: {html.escape(next_u.display_name)} →</a>')
    else:
        pager_html.append('<a class="pager-btn" href="../index.html">학기 목차로 돌아가기 →</a>')

    toggle_btn = '<button class="tool-btn" type="button" data-action="toggle-details">정답 모두 펼치기</button>' if has_details else ""
    stamp_key = f"{sem.folder_name}:{unit.num}:{kind}"
    recent_href = f"./{sem.folder_name}/html/{meta['dir']}/{unit.num}_{unit.slug}{cur_suffix}.html"
    recent_title = f"{int(unit.num)}단원 {unit.display_name} ({meta['ko']})"

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} | 초등 {html.escape(sem.label)} 수학</title>
  <link rel="icon" type="image/svg+xml" href="../../../assets/icon.svg" />
  <link rel="stylesheet" href="../assets/style.css" />{quiz_head_css}
</head>
<body class="{meta['theme_cls']}" data-recent-href="{html.escape(recent_href)}" data-recent-label="{html.escape(sem.label)}" data-recent-title="{html.escape(recent_title)}">
  <a class="skip-link" href="#main-content">본문으로 바로가기</a>
  <header class="topbar">
    <div class="topbar-inner">
      <nav class="brand-nav" aria-label="위치 경로">
        <a href="../../../index.html">🏠 전체 교재</a>
        <span class="brand-sep">/</span>
        <a href="../index.html">{html.escape(sem.label)}</a>
        <span class="brand-sep">/</span>
        <span class="book-badge">{meta['ko']}</span>
      </nav>
      <div class="toolbar" role="toolbar" aria-label="보기 및 인쇄 도구">
        {"".join(sibling_links)}
        <button class="tool-btn" type="button" data-action="font-dec" aria-label="글자 작게">가-</button>
        <button class="tool-btn" type="button" data-action="font-reset" aria-label="기본 글자 크기">가</button>
        <button class="tool-btn" type="button" data-action="font-inc" aria-label="글자 크게">가+</button>
        <button class="tool-btn" type="button" data-action="theme-toggle" aria-label="화면 테마 전환">🌙</button>
        {toggle_btn}
        <button class="tool-btn" type="button" data-action="print-page">🖨️ 바로 인쇄</button>
      </div>
    </div>
  </header>

  <div class="page-shell">
    <aside class="sidebar" aria-label="이 페이지 목차">
      <p class="sidebar-title">이 단원 차례</p>
      <ul class="toc-list">
        {toc_items}
      </ul>
      <div class="sidebar-links">
        <a class="pill-btn {meta['pill']}" href="../index.html">📚 {html.escape(sem.label)} 전체 보기</a>
        <a class="pill-btn" href="../../../wrong_notes.html" style="border-color:#f59e0b; background:#fffbeb; color:#b45309;">📒 오답노트 (<span data-wrong-count>0</span>)</a>
        <a class="pill-btn red" href="{pdf_href}" target="_blank" rel="noopener">📄 이 단원 인쇄용 PDF</a>
      </div>
    </aside>

    <main id="main-content" class="content-card">
      {quiz_top_banner}
      <article>
        {body_html}
      </article>
      {quiz_bottom_panel}
      <div class="complete-stamp-box">
        <p>🎉 <strong>{int(unit.num)}단원 {html.escape(unit.display_name)} ({meta['ko']})</strong> 공부를 마쳤나요? 도장을 찍어 진도를 기록해 보세요!</p>
        <button class="complete-stamp-btn" type="button" data-unit-stamp="{html.escape(stamp_key)}" aria-pressed="false">○ 학습 완료 도장 찍기</button>
      </div>
      <nav class="unit-pager" aria-label="단원 이동">
        {"".join(pager_html)}
      </nav>
    </main>
  </div>

  <footer class="site-footer">
    2022 개정 교육과정 기준 · 초등학교 {html.escape(sem.label)} 수학 스스로 학습 교재
  </footer>
  <script src="../assets/app.js"></script>{quiz_scripts}
</body>
</html>
"""


def render_semester_dashboard(sem: SemesterData) -> str:
    compiled_cards = []
    for k, file_label in [
        ("concept", f"{sem.folder_name}_개념서_합본.pdf"),
        ("workbook", f"{sem.folder_name}_문제집_합본.pdf"),
        ("solution", f"{sem.folder_name}_정답과_해설_합본.pdf"),
    ]:
        meta = BOOK_META[k]
        compiled_cards.append(f"""
        <div class="compiled-card">
          <div>
            <span class="book-badge" style="background:{meta['color']}">합본 인쇄용 교재</span>
            <h3 style="margin-top:0.55rem;">{html.escape(sem.label)} {meta['ko']} 합본</h3>
            <p>{meta['desc']}</p>
          </div>
          <div class="btn-row">
            <a class="pill-btn red" href="../인쇄용_교재/{file_label}" target="_blank" rel="noopener">📄 A4 합본 PDF 열기</a>
            <a class="pill-btn {meta['pill']}" href="../인쇄용_교재/print_html/{file_label[:-4]}.html" target="_blank" rel="noopener">🖨️ 인쇄용 HTML</a>
          </div>
        </div>""")

    unit_cards = []
    for u in sem.units:
        web_btns = []
        pdf_btns = []
        if u.concept_md:
            web_btns.append(f'<a class="pill-btn blue" href="./개념서/{u.num}_{u.slug}.html">📖 개념서</a>')
            pdf_btns.append(f'<a class="pill-btn red" href="../인쇄용_교재/개념서/{u.num}_{u.slug}.pdf" target="_blank" rel="noopener">개념 PDF</a>')
        if u.workbook_md:
            web_btns.append(f'<a class="pill-btn green" href="./문제집/{u.num}_{u.slug}_문제.html">✏️ 문제집</a>')
            pdf_btns.append(f'<a class="pill-btn red" href="../인쇄용_교재/문제집/{u.num}_{u.slug}_문제.pdf" target="_blank" rel="noopener">문제 PDF</a>')
        if u.solution_md:
            web_btns.append(f'<a class="pill-btn purple" href="./정답과_해설/{u.num}_{u.slug}_해설.html">✅ 정답·해설</a>')
            pdf_btns.append(f'<a class="pill-btn red" href="../인쇄용_교재/정답과_해설/{u.num}_{u.slug}_해설.pdf" target="_blank" rel="noopener">해설 PDF</a>')

        unit_cards.append(f"""
        <section class="unit-card">
          <div class="unit-card-head">
            <span class="unit-num">{int(u.num)}단원</span>
            <span class="unit-code">{html.escape(u.curriculum_note)}</span>
          </div>
          <h3>{html.escape(u.display_name)}</h3>
          <p class="unit-group-label">웹 교재 (화면 읽기 · 인터랙티브)</p>
          <div class="btn-row">{"".join(web_btns)}</div>
          <p class="unit-group-label">인쇄용 교재 (A4 출력용 PDF)</p>
          <div class="btn-row">{"".join(pdf_btns)}</div>
        </section>""")

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>초등학교 {html.escape(sem.label)} 수학 교재 &amp; 문제집</title>
  <link rel="icon" type="image/svg+xml" href="../../assets/icon.svg" />
  <link rel="stylesheet" href="./assets/style.css" />
</head>
<body class="theme-concept">
  <a class="skip-link" href="#main-content">본문으로 바로가기</a>
  <header class="topbar">
    <div class="topbar-inner">
      <nav class="brand-nav" aria-label="위치 경로">
        <a href="../../index.html">🏠 전체 수학 교재</a>
        <span class="brand-sep">/</span>
        <span class="book-badge">{html.escape(sem.label)}</span>
      </nav>
      <div class="toolbar">
        <a class="tab-link wrong-nav-btn" href="../../wrong_notes.html">📒 오답노트 <span class="wrong-count-pill is-zero" data-wrong-count>0</span></a>
        <button class="tool-btn" type="button" data-action="font-dec">가-</button>
        <button class="tool-btn" type="button" data-action="font-reset">가</button>
        <button class="tool-btn" type="button" data-action="font-inc">가+</button>
        <button class="tool-btn" type="button" data-action="theme-toggle">🌙</button>
      </div>
    </div>
  </header>

  <div class="page-shell no-sidebar">
    <main id="main-content">
      <section class="hero-box">
        <h1>초등학교 {html.escape(sem.label)} 수학 교재 포털</h1>
        <p>2022 개정 교육과정(2026년 초등 5·6학년 적용) 기준 · 예습 개념서 · 난이도별 연습 문제집 · 정답과 해설</p>
        <p style="font-size:0.9rem;">화면에서 바로 읽는 <strong>웹 HTML 교재</strong>와 A4 용지로 출력하는 <strong>인쇄용 PDF 교재</strong> 2가지 형태로 모두 준비되어 있습니다.</p>
      </section>

      <section>
        <h2 style="margin:0 0 0.7rem; font-size:1.28rem;">📚 한 번에 인쇄하는 합본 교재 (A4 PDF 3권)</h2>
        <div class="compiled-grid">
          {"".join(compiled_cards)}
        </div>
      </section>

      <section>
        <h2 style="margin:0 0 0.7rem; font-size:1.28rem;">🗂️ 단원별 학습하기 (총 {len(sem.units)}단원)</h2>
        <div class="unit-grid">
          {"".join(unit_cards)}
        </div>
      </section>
    </main>
  </div>

  <footer class="site-footer">
    2022 개정 교육과정 기준 · 한국 초등학교 수학 자기주도 학습 교재
  </footer>
  <script src="./assets/app.js"></script>
</body>
</html>
"""


def render_root_portal(semesters: List[SemesterData]) -> str:
    total_units = sum(len(s.units) for s in semesters)

    # 학기 선택 탭
    sem_tabs = [
        f'<button class="sem-tab active" type="button" role="tab" aria-selected="true" data-sem-filter="all">🌟 전체 보기 ({total_units}단원)</button>'
    ]
    for s_idx, sem in enumerate(semesters, 1):
        icon = "📘" if sem.term == 1 else "📗"
        sem_tabs.append(
            f'<button class="sem-tab" type="button" role="tab" aria-selected="false" data-sem-filter="{html.escape(sem.folder_name)}">{icon} {html.escape(sem.label)} ({len(sem.units)}단원)</button>'
        )

    # 합본 PDF 인쇄 서가 카드
    shelf_cards = []
    for sem in semesters:
        pill_cls = "sem-1" if sem.term == 1 else "sem-2"
        shelf_cards.append(f"""
        <div class="shelf-card" data-sem="{html.escape(sem.folder_name)}">
          <div class="shelf-top">
            <span class="sem-pill {pill_cls}">{html.escape(sem.label)}</span>
            <a href="./{sem.folder_name}/html/index.html" style="font-size:0.82rem; font-weight:700; color:var(--blue); text-decoration:none;">학기 대시보드 →</a>
          </div>
          <h3>A4 정식 합본 교재 (한 번에 인쇄)</h3>
          <div class="shelf-actions">
            <a class="pdf-chip" href="./{sem.folder_name}/인쇄용_교재/{sem.folder_name}_개념서_합본.pdf" target="_blank" rel="noopener">📖 개념서<small>합본 PDF</small></a>
            <a class="pdf-chip" href="./{sem.folder_name}/인쇄용_교재/{sem.folder_name}_문제집_합본.pdf" target="_blank" rel="noopener">✏️ 문제집<small>합본 PDF</small></a>
            <a class="pdf-chip" href="./{sem.folder_name}/인쇄용_교재/{sem.folder_name}_정답과_해설_합본.pdf" target="_blank" rel="noopener">✅ 정답·해설<small>합본 PDF</small></a>
          </div>
        </div>""")

    # 전체 단원 인터랙티브 학습 카드
    unit_cards = []
    for sem in semesters:
        pill_cls = "sem-1" if sem.term == 1 else "sem-2"
        for u in sem.units:
            search_blob = f"{sem.label} {sem.grade}-{sem.term} {int(u.num)}단원 {u.display_name} {u.curriculum_note}"
            web_btns = []
            pdf_links = []
            stamps = []

            if u.concept_md:
                href = f"./{sem.folder_name}/html/개념서/{u.num}_{u.slug}.html"
                web_btns.append(
                    f'<a class="study-btn concept" href="{href}" data-sem="{html.escape(sem.label)}" data-title="{int(u.num)}단원 {html.escape(u.display_name)} (개념서)">'
                    f'<span class="emoji">📖</span>개념서</a>'
                )
                pdf_links.append(f'<a href="./{sem.folder_name}/인쇄용_교재/개념서/{u.num}_{u.slug}.pdf" target="_blank" rel="noopener">개념</a>')
                stamps.append(f'<button class="stamp-btn" type="button" data-stamp="{sem.folder_name}:{u.num}:concept" data-label="개념" aria-pressed="false">○ 개념</button>')

            if u.workbook_md:
                href = f"./{sem.folder_name}/html/문제집/{u.num}_{u.slug}_문제.html"
                web_btns.append(
                    f'<a class="study-btn workbook" href="{href}" data-sem="{html.escape(sem.label)}" data-title="{int(u.num)}단원 {html.escape(u.display_name)} (연습 문제집)">'
                    f'<span class="emoji">✏️</span>문제집</a>'
                )
                pdf_links.append(f'<a href="./{sem.folder_name}/인쇄용_교재/문제집/{u.num}_{u.slug}_문제.pdf" target="_blank" rel="noopener">문제</a>')
                stamps.append(f'<button class="stamp-btn" type="button" data-stamp="{sem.folder_name}:{u.num}:workbook" data-label="문제" aria-pressed="false">○ 문제</button>')

            if u.solution_md:
                href = f"./{sem.folder_name}/html/정답과_해설/{u.num}_{u.slug}_해설.html"
                web_btns.append(
                    f'<a class="study-btn solution" href="{href}" data-sem="{html.escape(sem.label)}" data-title="{int(u.num)}단원 {html.escape(u.display_name)} (정답과 해설)">'
                    f'<span class="emoji">✅</span>정답·해설</a>'
                )
                pdf_links.append(f'<a href="./{sem.folder_name}/인쇄용_교재/정답과_해설/{u.num}_{u.slug}_해설.pdf" target="_blank" rel="noopener">해설</a>')
                stamps.append(f'<button class="stamp-btn" type="button" data-stamp="{sem.folder_name}:{u.num}:solution" data-label="채점" aria-pressed="false">○ 채점</button>')

            unit_cards.append(f"""
        <article class="u-card" data-sem="{html.escape(sem.folder_name)}" data-search="{html.escape(search_blob)}">
          <div class="u-head">
            <div class="u-badges">
              <span class="sem-pill {pill_cls}">{sem.grade}-{sem.term} · {int(u.num)}단원</span>
              <span class="u-score-pill" data-unit-score="{html.escape(sem.folder_name)}:{u.num}" style="display:none;"></span>
              <span class="u-master-tag">🏆 마스터!</span>
            </div>
            <span class="u-code">{html.escape(u.curriculum_note)}</span>
          </div>
          <h3 class="u-title">{html.escape(u.display_name)}</h3>
          <div class="u-web-grid">{"".join(web_btns)}</div>
          <div class="u-pdf-row">
            <span class="u-pdf-label">🖨️ A4 인쇄 PDF</span>
            <div class="u-pdf-links">{"".join(pdf_links)}</div>
          </div>
          <div class="stamp-row" aria-label="학습 완료 도장">{"".join(stamps)}</div>
        </article>""")

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="theme-color" content="#2563eb" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-title" content="초등수학" />
  <title>초등 수학 스스로 교실 — 2022 개정 교육과정</title>
  <link rel="manifest" href="./manifest.json" />
  <link rel="icon" type="image/svg+xml" href="./assets/icon.svg" />
  <link rel="apple-touch-icon" href="./assets/icon.svg" />
  <link rel="stylesheet" href="./assets/portal.css" />
</head>
<body>
  <a class="skip-link" href="#main-content">본문으로 바로가기</a>

  <header class="portal-header">
    <div class="header-inner">
      <a class="logo-wrap" href="./index.html">
        <img class="logo-icon" src="./assets/icon.svg" alt="" width="40" height="40" />
        <span class="logo-text">
          <span class="logo-title">초등 수학 스스로 교실</span>
          <span class="logo-sub">2022 개정 교육과정 · 태블릿 &amp; 노트북 학습 포털</span>
        </span>
      </a>
      <div class="header-tools" role="toolbar" aria-label="화면 설정 및 안내">
        <a class="icon-btn wrong-btn" href="./wrong_notes.html">📒 오답노트 <span class="wrong-count-pill is-zero" data-wrong-count>0</span></a>
        <button class="icon-btn accent" type="button" data-action="open-install">📱 태블릿에 앱 추가</button>
        <button class="icon-btn" type="button" data-action="font-dec" aria-label="글자 작게">가-</button>
        <button class="icon-btn" type="button" data-action="font-reset" aria-label="기본 글자 크기">가</button>
        <button class="icon-btn" type="button" data-action="font-inc" aria-label="글자 크게">가+</button>
        <button class="icon-btn" type="button" data-action="theme-toggle" aria-label="다크 모드 전환">🌙</button>
      </div>
    </div>
  </header>

  <main id="main-content" class="portal-main">
    <section class="hero-panel">
      <div class="hero-grid">
        <div>
          <span class="hero-kicker">2022 개정 교육과정 (2026년 5·6학년 전면 적용)</span>
          <h1>글과 그림으로 혼자 이해하는<br />초등학교 수학 교재실</h1>
          <p class="hero-desc">
            개념서(심화·경시 비법 포함)부터 <strong>태블릿 자동 채점 문제집 · 오답노트</strong>, 가정용 <strong>A4 인쇄용 PDF 교재</strong>까지 한곳에 모았습니다.
          </p>
        </div>
        <div class="progress-widget" aria-live="polite">
          <div class="progress-top">
            <span class="progress-label">⭐ 나의 학습 도장 진도</span>
            <span id="progress-pct" class="progress-pct">0%</span>
          </div>
          <div class="progress-track">
            <div id="progress-fill" class="progress-fill"></div>
          </div>
          <div class="progress-meta">
            <span id="progress-count">도장 0 / {total_units * 3}개 완료</span>
            <button class="reset-btn" type="button" data-action="reset-progress">초기화</button>
          </div>
        </div>
      </div>
    </section>

    <section id="resume-banner" class="resume-banner" aria-label="최근 학습 이어하기">
      <div class="resume-info">
        <span class="resume-icon">✨</span>
        <div>
          <p class="resume-kicker">방금 공부하던 곳 이어서 하기</p>
          <p id="resume-title" class="resume-title"></p>
        </div>
      </div>
      <a id="resume-link" class="resume-go" href="#">바로 이어보기 →</a>
    </section>

    <div class="control-bar">
      <div class="semester-tabs" role="tablist" aria-label="학기 선택">
        {"".join(sem_tabs)}
      </div>
      <div class="search-box">
        <span class="search-icon" aria-hidden="true">🔍</span>
        <input id="unit-search" class="search-input" type="search" placeholder="단원명 검색 (예: 분수, 약수, 직육면체, 넓이)" aria-label="단원 검색" />
      </div>
    </div>

    <section aria-labelledby="shelf-title">
      <div class="section-heading">
        <h2 id="shelf-title">📚 한 번에 인쇄하는 합본 교재 (A4 PDF)</h2>
        <span class="section-hint">표지 · 차례 · 단원별 페이지 나눔 · 쪽번호 포함</span>
      </div>
      <div class="shelf-grid">
        {"".join(shelf_cards)}
      </div>
    </section>

    <section aria-labelledby="units-title">
      <div class="section-heading">
        <h2 id="units-title">🗂️ 단원별 바로 공부하기</h2>
        <span class="section-hint">공부를 마치면 카드 아래 <strong>도장 버튼</strong>을 눌러 체크해 보세요!</span>
      </div>
      <div class="unit-cards-grid">
        {"".join(unit_cards)}
      </div>
      <div id="empty-state" class="empty-state">
        검색어와 일치하는 단원이 없어요. 다른 단어로 검색해 보세요!
      </div>
    </section>
  </main>

  <dialog id="install-dialog" class="install-dialog" aria-labelledby="install-title">
    <div class="dialog-head">
      <h3 id="install-title">📱 태블릿·스마트폰 홈 화면에 앱처럼 추가하기</h3>
      <button class="icon-btn" type="button" data-action="close-install" aria-label="닫기">✕</button>
    </div>
    <p style="margin-top:0; font-size:0.9rem; color:var(--text-muted);">
      아이들이 브라우저 주소를 매번 입력하지 않고, 홈 화면 아이콘을 한 번만 눌러 바로 공부할 수 있어요!
    </p>
    <div class="dialog-step">
      <strong>🍎 아이패드 / 아이폰 (Safari)</strong>
      1. Safari로 이 사이트 주소를 엽니다.<br />
      2. 화면 위쪽 <strong>공유 버튼(⬆️)</strong>을 누릅니다.<br />
      3. <strong>「홈 화면에 추가」</strong> → 오른쪽 위 <strong>「추가」</strong>를 누르면 완료!
    </div>
    <div class="dialog-step">
      <strong>🤖 갤럭시 탭 / 안드로이드 (Chrome · 삼성 인터넷)</strong>
      1. Chrome 또는 삼성 인터넷으로 이 사이트를 엽니다.<br />
      2. 오른쪽 위 <strong>메뉴(⋮ 또는 ≡)</strong>를 누릅니다.<br />
      3. <strong>「홈 화면에 추가」</strong>(또는 앱 설치)를 누르면 아이콘이 생깁니다!
    </div>
    <div class="dialog-step">
      <strong>💻 노트북 (Chrome · Edge)</strong>
      주소창 오른쪽 끝 <strong>별표(⭐ 북마크)</strong>를 누르거나, 메뉴 → <strong>「바로가기 만들기」</strong>로 바탕화면에 놓아두세요.
    </div>
  </dialog>

  <footer class="portal-footer">
    2022 개정 교육과정 기준 · 한국 초등학교 수학 자기주도 학습 교재실 (학습 도장과 최근 본 단원, 자동 채점 점수와 오답노트는 현재 기기 브라우저에 자동 저장됩니다)
  </footer>
  <script src="./assets/portal.js"></script>
</body>
</html>
"""


def render_wrong_notes_page(semesters: List[SemesterData]) -> str:
    sem_options = ['<option value="all">전체 학기</option>'] + [
        f'<option value="{html.escape(s.folder_name)}">{html.escape(s.label)}</option>'
        for s in semesters
    ]
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="theme-color" content="#b45309" />
  <title>나의 오답노트 — 초등 수학 스스로 교실</title>
  <link rel="icon" type="image/svg+xml" href="./assets/icon.svg" />
  <link rel="stylesheet" href="./assets/portal.css" />
  <link rel="stylesheet" href="./assets/quiz.css" />
</head>
<body class="wrong-notes-page">
  <a class="skip-link" href="#main-content">본문으로 바로가기</a>

  <header class="portal-header">
    <div class="header-inner">
      <a class="logo-wrap" href="./index.html">
        <img class="logo-icon" src="./assets/icon.svg" alt="" width="40" height="40" />
        <span class="logo-text">
          <span class="logo-title">초등 수학 스스로 교실</span>
          <span class="logo-sub">📒 나만의 맞춤 오답노트 &amp; 재도전 교실</span>
        </span>
      </a>
      <div class="header-tools" role="toolbar" aria-label="화면 설정 및 이동">
        <a class="icon-btn accent" href="./index.html" style="text-decoration:none;">🏠 전체 교재실</a>
        <button class="icon-btn" type="button" data-action="font-dec" aria-label="글자 작게">가-</button>
        <button class="icon-btn" type="button" data-action="font-reset" aria-label="기본 글자 크기">가</button>
        <button class="icon-btn" type="button" data-action="font-inc" aria-label="글자 크게">가+</button>
        <button class="icon-btn" type="button" data-action="theme-toggle" aria-label="다크 모드 전환">🌙</button>
      </div>
    </div>
  </header>

  <main id="main-content" class="portal-main">
    <section class="wn-hero">
      <div>
        <span class="hero-kicker">틀린 문제를 다시 풀면 내 실력이 쑥쑥!</span>
        <h1>📒 나의 수학 오답노트</h1>
        <p>단원 문제집에서 틀리거나 헷갈렸던 문제가 자동으로 모입니다. 손글씨 풀이장으로 다시 풀고 맞히면 「복습 완료」로 이동해요!</p>
      </div>
      <div class="wn-stats" aria-live="polite">
        <div class="wn-stat-box">
          <span id="wn-stat-active" class="wn-stat-num">0</span>
          <span class="wn-stat-lbl">복습할 오답</span>
        </div>
        <div class="wn-stat-box">
          <span id="wn-stat-solved" class="wn-stat-num">0</span>
          <span class="wn-stat-lbl">복습 완료</span>
        </div>
        <div class="wn-stat-box">
          <span id="wn-stat-total" class="wn-stat-num">0</span>
          <span class="wn-stat-lbl">누적 오답</span>
        </div>
      </div>
    </section>

    <div class="wn-controls">
      <div class="semester-tabs" role="tablist" aria-label="오답 상태 필터">
        <button id="wn-tab-active" class="sem-tab active" type="button" role="tab" aria-selected="true" data-wn-tab="active">📌 아직 못 푼 오답 (0)</button>
        <button id="wn-tab-solved" class="sem-tab" type="button" role="tab" aria-selected="false" data-wn-tab="solved">🏆 복습 완료 (0)</button>
        <button id="wn-tab-all" class="sem-tab" type="button" role="tab" aria-selected="false" data-wn-tab="all">전체 (0)</button>
      </div>
      <div class="wn-filter-group">
        <select id="wn-sem-filter" class="wn-select" aria-label="학기 선택">
          {"".join(sem_options)}
        </select>
        <select id="wn-step-filter" class="wn-select" aria-label="난이도 선택">
          <option value="all">전체 단계</option>
          <option value="기초">STEP 1 · 기초</option>
          <option value="응용">STEP 2 · 응용</option>
          <option value="서술형">STEP 3 · 서술형</option>
          <option value="심화·경시">STEP 4 · 심화·경시</option>
        </select>
        <button id="wn-print-btn" class="icon-btn" type="button">🖨️ 오답노트 인쇄하기</button>
        <button id="wn-clear-solved" class="icon-btn" type="button">🧹 복습 완료 비우기</button>
      </div>
    </div>

    <section id="wn-list" class="wn-list" aria-live="polite"></section>
  </main>

  <footer class="portal-footer">
    오답 기록은 현재 기기 브라우저에 자동 저장됩니다 · 🖨️ 인쇄 버튼으로 나만의 A4 오답 시험지를 출력할 수도 있어요!
  </footer>
  <script src="./assets/portal.js"></script>
  <script src="./assets/quiz.js"></script>
</body>
</html>
"""


# =============================================================================
# 8. 인쇄용 HTML(단원별 & 합본 교재) 생성 + Chrome Headless PDF 출력
# =============================================================================

def render_print_single_html(sem: SemesterData, kind: str, title: str, body_html: str) -> str:
    meta = BOOK_META[kind]
    css = build_print_css(
        header_left=f"초등 {sem.label} 수학 · {meta['ko']}",
        header_right="2022 개정 교육과정",
        theme_color=meta["color"],
        theme_soft=meta["soft"],
        has_cover=False,
    )
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>{html.escape(title)} (인쇄용)</title>
  <style>{css}</style>
</head>
<body>
  <main class="unit-chapter first-single">
    {body_html}
  </main>
</body>
</html>
"""


def render_print_compiled_html(sem: SemesterData, kind: str, chapters: List[Tuple[UnitBundle, str, str]]) -> str:
    meta = BOOK_META[kind]
    css = build_print_css(
        header_left=f"초등 {sem.label} 수학 · {meta['ko']} 합본",
        header_right="2022 개정 교육과정",
        theme_color=meta["color"],
        theme_soft=meta["soft"],
        has_cover=True,
    )

    toc_rows = "\n".join(
        f'<li><span class="toc-unit-title">{int(u.num)}단원. {html.escape(u.display_name)}</span>'
        f'<span class="toc-unit-code">{html.escape(u.curriculum_note or (sem.label + " " + meta["ko"]))}</span></li>'
        for u, _title, _body in chapters
    )

    chapter_sections = "\n".join(
        f'<section id="unit-{u.num}" class="unit-chapter">\n{body}\n</section>'
        for u, _title, body in chapters
    )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <title>초등학교 {html.escape(sem.label)} 수학 {meta['ko']} 합본</title>
  <style>{css}</style>
</head>
<body>
  <section class="book-cover">
    <svg class="cover-art-bg" viewBox="0 0 595 842" preserveAspectRatio="none" aria-hidden="true">
      <defs>
        <pattern id="dotGrid" width="22" height="22" patternUnits="userSpaceOnUse">
          <circle cx="2" cy="2" r="1.1" fill="{meta['color']}" opacity="0.14"/>
        </pattern>
      </defs>
      <rect width="595" height="842" fill="url(#dotGrid)"/>
      <circle cx="525" cy="145" r="165" fill="{meta['soft']}"/>
      <circle cx="525" cy="145" r="118" fill="none" stroke="{meta['color']}" stroke-width="2" stroke-dasharray="7 5" opacity="0.26"/>
      <polygon points="410,670 570,560 570,780" fill="{meta['soft']}" opacity="0.9"/>
      <polygon points="455,675 555,606 555,744" fill="none" stroke="{meta['color']}" stroke-width="2" opacity="0.25"/>
      <text x="530" y="760" text-anchor="end" font-size="112" font-weight="900" fill="{meta['color']}" opacity="0.08">{sem.grade}-{sem.term}</text>
    </svg>
    <div>
      <div class="cover-top-row">
        <span class="cover-tag">2022 개정 교육과정 · A4 정식 인쇄 교재</span>
        <span class="cover-grade-emblem">{sem.grade}-{sem.term}</span>
      </div>
      <div class="cover-main">
        <p class="cover-sub">초등학교 {html.escape(sem.label)} 수학</p>
        <h1 class="cover-title" style="border:0; padding:0;">{meta['ko']}</h1>
        <p class="cover-desc">{meta['desc']}</p>
      </div>
      <div class="cover-info-box">
        <div class="cover-info-row"><strong>학습자 이름</strong><span>__________________________</span></div>
        <div class="cover-info-row"><strong>학습 기간</strong><span>202__년 __월 __일 ~ 202__년 __월 __일</span></div>
        <div class="cover-info-row"><strong>수록 단원</strong><span>1단원 ~ {len(chapters)}단원 (총 {len(chapters)}개 단원)</span></div>
      </div>
    </div>
    <div class="cover-footer">
      <span>대한민국 2022 개정 수학과 교육과정(교육부 고시 제2022-33호)</span>
      <span>자기주도 학습 교재 시리즈</span>
    </div>
  </section>

  <section class="book-toc">
    <h1>차례 ({html.escape(sem.label)} {meta['ko']})</h1>
    <ul class="toc-book-list">
      {toc_rows}
    </ul>
  </section>

  {chapter_sections}
</body>
</html>
"""


def html_to_pdf(browser: pathlib.Path, html_path: pathlib.Path, pdf_path: pathlib.Path) -> Tuple[pathlib.Path, bool, str]:
    with tempfile.TemporaryDirectory(prefix="math_pdf_") as profile_dir:
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-pdf-header-footer",
            f"--user-data-dir={profile_dir}",
            f"--print-to-pdf={str(pdf_path.resolve())}",
            html_path.resolve().as_uri(),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        ok = pdf_path.exists() and pdf_path.stat().st_size > 1000 and pdf_path.read_bytes()[:5] == b"%PDF-"
        err = res.stderr.strip() if not ok else ""
        return pdf_path, ok, err


# =============================================================================
# 9. 메인 빌드 파이프라인
# =============================================================================

def build_all(skip_pdf: bool = False) -> int:
    semesters = discover_semesters()
    if not semesters:
        print("변환할 학기 폴더(<N>학년_<M>학기)를 찾지 못했습니다.")
        return 1

    browser = None if skip_pdf else find_browser()
    if not skip_pdf and not browser:
        print("[경고] Chrome 또는 Edge를 찾지 못해 PDF 변환을 건너뜁니다. (--no-pdf 모드와 동일)")
        skip_pdf = True

    pdf_jobs: List[Tuple[pathlib.Path, pathlib.Path]] = []
    html_count = 0

    for sem in semesters:
        print(f"\n=== [{sem.label}] 빌드 시작 ({len(sem.units)}개 단원) ===")
        web_root = sem.path / "html"
        print_root = sem.path / "인쇄용_교재"
        print_html_root = print_root / "print_html"

        # 웹 공용 assets 작성
        assets_dir = web_root / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        (assets_dir / "style.css").write_text(WEB_CSS, encoding="utf-8")
        (assets_dir / "app.js").write_text(WEB_JS, encoding="utf-8")

        # 합본 내부 링크 앵커 매핑 (개념서용)
        concept_anchors = {
            u.concept_md.name: f"unit-{u.num}"
            for u in sem.units
            if u.concept_md
        }

        compiled_buckets: Dict[str, List[Tuple[UnitBundle, str, str]]] = {
            "concept": [],
            "workbook": [],
            "solution": [],
        }

        for idx, u in enumerate(sem.units):
            for kind, md_path, suffix in [
                ("concept", u.concept_md, ""),
                ("workbook", u.workbook_md, "_문제"),
                ("solution", u.solution_md, "_해설"),
            ]:
                if not md_path:
                    continue
                meta = BOOK_META[kind]
                md_text = md_path.read_text(encoding="utf-8")

                # 1) 웹 HTML 생성
                web_body, title, toc = convert_markdown_to_html(md_text, link_mode="web")
                web_html = render_web_unit_page(sem, u, idx, kind, web_body, title, toc)
                web_out = web_root / meta["dir"] / f"{u.num}_{u.slug}{suffix}.html"
                web_out.parent.mkdir(parents=True, exist_ok=True)
                web_out.write_text(web_html, encoding="utf-8")
                html_count += 1

                # 2) 단원별 인쇄용 HTML + PDF 예약
                p_body, p_title, _ = convert_markdown_to_html(md_text, link_mode="print_single")
                p_html = render_print_single_html(sem, kind, p_title, p_body)
                p_html_out = print_html_root / meta["dir"] / f"{u.num}_{u.slug}{suffix}.html"
                p_html_out.parent.mkdir(parents=True, exist_ok=True)
                p_html_out.write_text(p_html, encoding="utf-8")

                p_pdf_out = print_root / meta["dir"] / f"{u.num}_{u.slug}{suffix}.pdf"
                pdf_jobs.append((p_html_out, p_pdf_out))

                # 3) 합본용 본문 수집
                c_body, c_title, _ = convert_markdown_to_html(
                    md_text,
                    link_mode="print_compiled",
                    unit_anchor_map=concept_anchors if kind == "concept" else None,
                )
                compiled_buckets[kind].append((u, c_title, c_body))

        # 학기 대시보드 HTML 생성
        dash_html = render_semester_dashboard(sem)
        (web_root / "index.html").write_text(dash_html, encoding="utf-8")
        html_count += 1

        # 합본 교재 3권 인쇄용 HTML + PDF 예약
        for kind, out_stem in [
            ("concept", f"{sem.folder_name}_개념서_합본"),
            ("workbook", f"{sem.folder_name}_문제집_합본"),
            ("solution", f"{sem.folder_name}_정답과_해설_합본"),
        ]:
            chapters = compiled_buckets[kind]
            if not chapters:
                continue
            comp_html = render_print_compiled_html(sem, kind, chapters)
            comp_html_out = print_html_root / f"{out_stem}.html"
            comp_html_out.parent.mkdir(parents=True, exist_ok=True)
            comp_html_out.write_text(comp_html, encoding="utf-8")

            comp_pdf_out = print_root / f"{out_stem}.pdf"
            pdf_jobs.append((comp_html_out, comp_pdf_out))

    # 최상위 포털 index.html 및 전용 오답노트 wrong_notes.html 생성
    root_html = render_root_portal(semesters)
    (ROOT / "index.html").write_text(root_html, encoding="utf-8")
    html_count += 1

    wrong_html = render_wrong_notes_page(semesters)
    (ROOT / "wrong_notes.html").write_text(wrong_html, encoding="utf-8")
    html_count += 1

    print(f"\n[HTML 완료] 웹 HTML {html_count}개 + 인쇄용 HTML {len(pdf_jobs)}개 생성")

    # PDF 병렬 생성 (먼저 출력 폴더를 단일 스레드에서 모두 생성)
    if not skip_pdf and browser:
        for _h, p in pdf_jobs:
            p.parent.mkdir(parents=True, exist_ok=True)
        print(f"[PDF 생성 시작] 브라우저: {browser.name} (총 {len(pdf_jobs)}개 A4 PDF)")
        failed = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(html_to_pdf, browser, h, p) for h, p in pdf_jobs]
            for fut in concurrent.futures.as_completed(futs):
                pdf_path, ok, err = fut.result()
                rel = pdf_path.relative_to(ROOT)
                if ok:
                    size_kb = pdf_path.stat().st_size / 1024
                    print(f"  [OK] {rel} ({size_kb:.1f} KB)")
                else:
                    print(f"  [FAIL] {rel}: {err}")
                    failed.append(rel)
        if failed:
            print(f"\n[오류] {len(failed)}개 PDF 생성 실패!")
            return 1
        print(f"\n[모두 완료] 총 {len(pdf_jobs)}개 A4 인쇄용 PDF 정상 생성!")

    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="초등 수학 교재 HTML + A4 인쇄용 PDF 빌더")
    parser.add_argument("--no-pdf", action="store_true", help="HTML만 생성하고 PDF 생성은 건너뜀")
    args = parser.parse_args()
    sys.exit(build_all(skip_pdf=args.no_pdf))

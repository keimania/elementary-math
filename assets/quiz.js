/* 초등 수학 태블릿·노트북 자동 채점 + 손글씨 풀이장 + 오답노트 엔진 (100% 오프라인) */
(function () {
  "use strict";

  const KEY_WRONG = "kr_math_wrong_v1";
  const KEY_SCORES = "kr_math_scores_v1";
  const KEY_DRAFTS = "kr_math_drafts_v1";
  const KEY_PROGRESS = "kr_math_progress_v1";

  // ---------------------------------------------------------------------------
  // 1. Storage helpers
  // ---------------------------------------------------------------------------
  function readJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : fallback;
    } catch (_e) {
      return fallback;
    }
  }

  function writeJson(key, val) {
    try {
      localStorage.setItem(key, JSON.stringify(val));
    } catch (_e) {}
  }

  function getWrongMap() {
    return readJson(KEY_WRONG, {});
  }

  function saveWrongMap(map) {
    writeJson(KEY_WRONG, map);
    updateWrongBadges();
  }

  function getActiveWrongCount() {
    const map = getWrongMap();
    return Object.keys(map).filter(function (k) {
      return map[k] && !map[k].solved;
    }).length;
  }

  function updateWrongBadges() {
    const cnt = getActiveWrongCount();
    document.querySelectorAll("[data-wrong-count]").forEach(function (el) {
      el.textContent = String(cnt);
      el.classList.toggle("is-zero", cnt === 0);
    });
  }

  // ---------------------------------------------------------------------------
  // 2. Smart Math Answer Parser & Grader
  // ---------------------------------------------------------------------------
  function gcd(a, b) {
    a = Math.abs(a);
    b = Math.abs(b);
    while (b !== 0) {
      const t = a % b;
      a = b;
      b = t;
    }
    return a || 1;
  }

  function toHalfWidth(str) {
    return String(str || "")
      .replace(/[０-９]/g, function (c) { return String.fromCharCode(c.charCodeAt(0) - 0xfee0); })
      .replace(/[．。]/g, ".")
      .replace(/[，、]/g, ",")
      .replace(/[－−–—]/g, "-")
      .replace(/[／]/g, "/")
      .replace(/[（]/g, "(")
      .replace(/[）]/g, ")")
      .replace(/[＝]/g, "=")
      .replace(/[＞]/g, ">")
      .replace(/[＜]/g, "<");
  }

  function stripUnits(str) {
    return toHalfWidth(str)
      .replace(/,/g, "")
      .replace(/\s+/g, "")
      .replace(/(cm²|cm2|m²|m2|km²|km2|mm|cm|km|m|원|개|명|장|척|시간|분|시|쪽|점|회|가지|도|°|L|l|묶음|자루|반|살|배|골|마리|번)$/i, "");
  }

  function parseNumber(raw) {
    const cleaned = stripUnits(raw);
    if (!cleaned) return null;
    if (!/^[+-]?(\d+(\.\d+)?|\.\d+)$/.test(cleaned)) return null;
    const val = Number(cleaned);
    return Number.isFinite(val) ? val : null;
  }

  // Parses "7/12", "1 3/20", "1과 3/20", "1와 3/20", "3"
  function parseFraction(raw) {
    let s = toHalfWidth(raw).trim();
    s = s.replace(/(cm²|cm2|m²|m2|km²|km2|cm|km|m|원|개|명|장|척|시간|분|쪽|점|회|가지|도|°|L|l)$/i, "").trim();
    if (!s) return null;
    // Normalize mixed connectors: "1과 3/20", "1와 3/20", "1 3/20"
    s = s.replace(/\s*\/\s*/g, "/");
    let m = s.match(/^(\d+)\s*(?:과|와|\s+)\s*(\d+)\/(\d+)$/);
    if (m) {
      const w = parseInt(m[1], 10);
      const n = parseInt(m[2], 10);
      const d = parseInt(m[3], 10);
      if (d === 0) return null;
      return {
        isMixed: true,
        whole: w,
        numPart: n,
        den: d,
        totalNum: w * d + n,
        reduced: gcd(n, d) === 1 && n < d,
      };
    }
    m = s.match(/^(\d+)\/(\d+)$/);
    if (m) {
      const n = parseInt(m[1], 10);
      const d = parseInt(m[2], 10);
      if (d === 0) return null;
      return {
        isMixed: false,
        whole: 0,
        numPart: n,
        den: d,
        totalNum: n,
        reduced: gcd(n, d) === 1,
      };
    }
    m = s.match(/^(\d+)$/);
    if (m) {
      const w = parseInt(m[1], 10);
      return {
        isMixed: false,
        whole: w,
        numPart: 0,
        den: 1,
        totalNum: w,
        reduced: true,
      };
    }
    return null;
  }

  function normalizeExpr(raw) {
    return toHalfWidth(raw)
      .replace(/,/g, "")
      .replace(/\s+/g, "")
      .replace(/[×*xX·]/g, "×")
      .replace(/[÷/]/g, "÷")
      .replace(/네모|■|ㅁ/g, "□")
      .replace(/세모|▲/g, "△")
      .replace(/동그라미|●|ㅇ/g, "○")
      .replace(/별|★/g, "☆");
  }

  function normalizeSetItems(raw) {
    const pre = toHalfWidth(raw)
      .replace(/\s*\/\s*/g, "/")
      .trim();
    if (!pre) return [];
    const tokens = pre
      .split(/[,\s]+/)
      .map(function (t) {
        let x = t.trim().replace(/(개|번|도|°)$/g, "");
        if (/^[a-zA-Z]$/.test(x)) x = x.toUpperCase();
        if (/^\d+$/.test(x)) x = String(parseInt(x, 10));
        return x;
      })
      .filter(Boolean);
    // Deduplicate while preserving unique values
    return Array.from(new Set(tokens)).sort();
  }

  function normalizeText(raw) {
    return toHalfWidth(raw)
      .replace(/\s+/g, "")
      .replace(/[.!?。]/g, "")
      .replace(/(입니다|예요|이에요|어요|아요)$/g, "")
      .toLowerCase();
  }

  // Returns { status: "empty" | "ok" | "nudge" | "wrong", msg?: string }
  function gradeValue(userRaw, expectedList, mode) {
    const trimmed = String(userRaw || "").trim();
    if (!trimmed) return { status: "empty" };
    const list = Array.isArray(expectedList) ? expectedList : [String(expectedList)];

    if (mode === "num") {
      const uNum = parseNumber(trimmed);
      if (uNum === null) return { status: "wrong" };
      for (let i = 0; i < list.length; i++) {
        const eNum = parseNumber(list[i]);
        if (eNum !== null && Math.abs(uNum - eNum) < 1e-9) {
          return { status: "ok" };
        }
      }
      return { status: "wrong" };
    }

    if (mode === "frac") {
      const uF = parseFraction(trimmed);
      if (!uF) return { status: "wrong" };
      let equivalentHit = false;
      let expectedUnreduced = false;
      for (let i = 0; i < list.length; i++) {
        const eF = parseFraction(list[i]);
        if (!eF) continue;
        // Exact structural match (whole, numPart, den)
        if (uF.whole === eF.whole && uF.numPart === eF.numPart && uF.den === eF.den) {
          return { status: "ok" };
        }
        // Integer represented as fraction n/1
        if (eF.den === 1 && uF.den === 1 && uF.totalNum === eF.totalNum) {
          return { status: "ok" };
        }
        // Check mathematical value equality
        if (uF.totalNum * eF.den === eF.totalNum * uF.den) {
          equivalentHit = true;
          if (!eF.reduced) expectedUnreduced = true;
        }
      }
      if (equivalentHit) {
        return {
          status: "nudge",
          msg: expectedUnreduced
            ? "크기는 같은 분수예요! 문제에서 요구한 분모와 분자를 다시 확인해 볼까요?"
            : "크기는 정확해요! 기약분수나 대분수로 한 번 더 정리해 볼까요?",
        };
      }
      return { status: "wrong" };
    }

    if (mode === "set") {
      const uSet = normalizeSetItems(trimmed);
      if (uSet.length === 0) return { status: "empty" };
      for (let i = 0; i < list.length; i++) {
        const eSet = normalizeSetItems(list[i]);
        if (uSet.length === eSet.length && uSet.every(function (v, idx) { return v === eSet[idx]; })) {
          return { status: "ok" };
        }
      }
      return { status: "wrong" };
    }

    if (mode === "expr") {
      const uExpr = normalizeExpr(trimmed);
      for (let i = 0; i < list.length; i++) {
        if (uExpr === normalizeExpr(list[i])) return { status: "ok" };
      }
      return { status: "wrong" };
    }

    // Default: "text" / "choice"
    const uTxt = normalizeText(trimmed);
    for (let i = 0; i < list.length; i++) {
      const eTxt = normalizeText(list[i]);
      if (uTxt === eTxt) return { status: "ok" };
      if (eTxt.length >= 2 && !/^\d+$/.test(eTxt) && uTxt.includes(eTxt)) {
        return { status: "ok" };
      }
    }
    return { status: "wrong" };
  }

  function formatDisplayAnswer(spec) {
    if (spec.kind === "text" || spec.kind === "choice") {
      const first = Array.isArray(spec.ans) ? spec.ans[0] : String(spec.ans || "");
      return first + (spec.unit ? " " + spec.unit : "");
    }
    if (spec.kind === "multi" || (spec.kind === "essay" && spec.fields && spec.fields.length > 0)) {
      return spec.fields
        .map(function (f) {
          const first = Array.isArray(f.ans) ? f.ans[0] : String(f.ans || "");
          return f.label + ": " + first + (f.unit ? " " + f.unit : "");
        })
        .join(" / ");
    }
    return "모범 풀이 참고";
  }

  // ---------------------------------------------------------------------------
  // 3. Tablet HTML5 Canvas Scratchpad (Pointer Events: Finger, Pencil, Mouse)
  // ---------------------------------------------------------------------------
  function buildScratchpad() {
    const wrap = document.createElement("div");
    wrap.className = "scratch-wrap";

    const bar = document.createElement("div");
    bar.className = "scratch-toolbar";
    const leftLabel = document.createElement("span");
    leftLabel.textContent = "✏️ 손글씨 풀이장 (손가락 · 펜으로 자유롭게 풀어 보세요)";
    bar.appendChild(leftLabel);

    const rightTools = document.createElement("div");
    rightTools.className = "scratch-tools-right";

    const colors = [
      { hex: "#1e3a8a", name: "남색 펜" },
      { hex: "#dc2626", name: "빨간 펜" },
      { hex: "#059669", name: "초록 펜" },
    ];
    let strokeColor = colors[0].hex;

    const dots = colors.map(function (c, idx) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "pen-dot" + (idx === 0 ? " active" : "");
      b.style.backgroundColor = c.hex;
      b.setAttribute("aria-label", c.name);
      b.addEventListener("click", function () {
        strokeColor = c.hex;
        dots.forEach(function (d) { d.classList.remove("active"); });
        b.classList.add("active");
      });
      rightTools.appendChild(b);
      return b;
    });

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "scratch-clear-btn";
    clearBtn.textContent = "지우기";
    rightTools.appendChild(clearBtn);

    bar.appendChild(rightTools);
    wrap.appendChild(bar);

    const canvas = document.createElement("canvas");
    canvas.className = "scratch-canvas";
    wrap.appendChild(canvas);

    let initialized = false;
    let drawing = false;
    let lastPt = null;
    let ctx = null;

    function initCanvas() {
      if (initialized) return;
      const rect = canvas.getBoundingClientRect();
      const w = Math.max(260, Math.floor(rect.width || 520));
      const h = Math.max(170, Math.floor(rect.height || 190));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.scale(dpr, dpr);
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
      }
      initialized = true;
    }

    function getPos(ev) {
      const rect = canvas.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    }

    canvas.addEventListener("pointerdown", function (ev) {
      initCanvas();
      if (!ctx) return;
      canvas.setPointerCapture(ev.pointerId);
      drawing = true;
      lastPt = getPos(ev);
      ctx.beginPath();
      ctx.fillStyle = strokeColor;
      ctx.arc(lastPt.x, lastPt.y, 1.4, 0, Math.PI * 2);
      ctx.fill();
    });

    canvas.addEventListener("pointermove", function (ev) {
      if (!drawing || !ctx || !lastPt) return;
      const pt = getPos(ev);
      ctx.beginPath();
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = ev.pointerType === "pen" && ev.pressure ? Math.max(1.8, ev.pressure * 4) : 2.5;
      ctx.moveTo(lastPt.x, lastPt.y);
      ctx.lineTo(pt.x, pt.y);
      ctx.stroke();
      lastPt = pt;
    });

    function endDraw() {
      drawing = false;
      lastPt = null;
    }
    canvas.addEventListener("pointerup", endDraw);
    canvas.addEventListener("pointercancel", endDraw);

    clearBtn.addEventListener("click", function () {
      if (!ctx) return;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    });

    return {
      el: wrap,
      toggle: function () {
        const willOpen = !wrap.classList.contains("open");
        wrap.classList.toggle("open", willOpen);
        if (willOpen) {
          requestAnimationFrame(initCanvas);
        }
        return willOpen;
      },
    };
  }

  // ---------------------------------------------------------------------------
  // 4. Reusable Problem Widget Controller (Used in BOTH Workbooks & Wrong Notes)
  // ---------------------------------------------------------------------------
  function buildSymbolBar(inputEl, mode) {
    let syms = null;
    if (mode === "expr") {
      syms = ["□", "△", "○", "☆", "×", "÷", "+", "-", "(", ")", "="];
    } else if (mode === "frac") {
      syms = ["/", " "];
    } else {
      return null;
    }
    const bar = document.createElement("div");
    bar.className = "q-sym-bar";
    syms.forEach(function (sym) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "q-sym-btn";
      b.textContent = sym === " " ? "띄어쓰기(대분수)" : sym;
      b.addEventListener("click", function () {
        const start = inputEl.selectionStart != null ? inputEl.selectionStart : inputEl.value.length;
        const end = inputEl.selectionEnd != null ? inputEl.selectionEnd : inputEl.value.length;
        inputEl.value = inputEl.value.slice(0, start) + sym + inputEl.value.slice(end);
        const pos = start + sym.length;
        inputEl.focus();
        try { inputEl.setSelectionRange(pos, pos); } catch (_e) {}
        inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      });
      bar.appendChild(b);
    });
    return bar;
  }

  function createProblemWidget(opts) {
    // opts: { containerCard, spec, qNum, draftValue, onDraftChange, onGradeResult, onBookmarkWrong, isWrongNoteMode }
    const spec = opts.spec;
    const widget = document.createElement("div");
    widget.className = "quiz-widget";

    const getters = [];
    const clearVisuals = [];
    const setters = [];
    let selfResult = null; // "ok" | "wrong" | null (for pure self-check essays)
    let essayArea = null;

    function createTextFieldControl(cfg, draftKey) {
      const fieldBox = document.createElement("div");
      fieldBox.className = "q-field";
      if (cfg.label) {
        const lbl = document.createElement("label");
        lbl.className = "q-field-label";
        lbl.textContent = cfg.label;
        fieldBox.appendChild(lbl);
      }

      if (cfg.options && cfg.options.length > 0) {
        const grp = document.createElement("div");
        grp.className = "q-choice-group";
        let selectedVal = (opts.draftValue && opts.draftValue[draftKey]) || "";
        const btns = cfg.options.map(function (optText) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "q-choice-btn" + (selectedVal === optText ? " selected" : "");
          btn.textContent = optText;
          btn.setAttribute("aria-pressed", String(selectedVal === optText));
          btn.addEventListener("click", function () {
            selectedVal = optText;
            btns.forEach(function (other) {
              const on = other === btn;
              other.classList.toggle("selected", on);
              other.classList.remove("field-ok", "field-bad");
              other.setAttribute("aria-pressed", String(on));
            });
            if (opts.onDraftChange) opts.onDraftChange(draftKey, selectedVal);
          });
          grp.appendChild(btn);
          return btn;
        });
        fieldBox.appendChild(grp);
        getters.push(function () {
          return { val: selectedVal, cfg: cfg, mark: function (st) {
            btns.forEach(function (b) {
              b.classList.remove("field-ok", "field-bad");
              if (b.classList.contains("selected")) {
                if (st === "ok") b.classList.add("field-ok");
                else if (st === "wrong") b.classList.add("field-bad");
              }
            });
          }};
        });
        clearVisuals.push(function () {
          btns.forEach(function (b) { b.classList.remove("field-ok", "field-bad"); });
        });
        setters.push(function () {
          selectedVal = "";
          btns.forEach(function (b) {
            b.classList.remove("selected", "field-ok", "field-bad");
            b.setAttribute("aria-pressed", "false");
          });
        });
        return fieldBox;
      }

      const wrap = document.createElement("div");
      wrap.className = "q-input-wrap";
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "q-input";
      inp.autocomplete = "off";
      inp.spellcheck = false;
      if (cfg.mode === "num") inp.inputMode = "decimal";
      inp.placeholder = cfg.placeholder || (cfg.mode === "frac" ? "예: 7/12 또는 1 3/20" : "답 입력");
      if (opts.draftValue && typeof opts.draftValue[draftKey] === "string") {
        inp.value = opts.draftValue[draftKey];
      }
      inp.addEventListener("input", function () {
        inp.classList.remove("field-ok", "field-bad", "field-nudge");
        if (opts.onDraftChange) opts.onDraftChange(draftKey, inp.value);
      });
      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") {
          ev.preventDefault();
          runCheck(false);
        }
      });
      wrap.appendChild(inp);

      if (cfg.unit) {
        const u = document.createElement("span");
        u.className = "q-unit";
        u.textContent = cfg.unit;
        wrap.appendChild(u);
      }
      fieldBox.appendChild(wrap);

      const symBar = buildSymbolBar(inp, cfg.mode);
      if (symBar) fieldBox.appendChild(symBar);

      getters.push(function () {
        return {
          val: inp.value,
          cfg: cfg,
          mark: function (st) {
            inp.classList.remove("field-ok", "field-bad", "field-nudge");
            if (st === "ok") inp.classList.add("field-ok");
            else if (st === "wrong") inp.classList.add("field-bad");
            else if (st === "nudge") inp.classList.add("field-nudge");
          },
        };
      });
      clearVisuals.push(function () {
        inp.classList.remove("field-ok", "field-bad", "field-nudge");
      });
      setters.push(function () {
        inp.value = "";
        inp.classList.remove("field-ok", "field-bad", "field-nudge");
      });
      return fieldBox;
    }

    // Build controls by spec.kind
    if (spec.kind === "text") {
      const row = document.createElement("div");
      row.className = "q-fields-grid";
      row.appendChild(createTextFieldControl({
        label: "",
        ans: spec.ans,
        mode: spec.mode || "num",
        unit: spec.unit || "",
        placeholder: spec.placeholder || "",
      }, "v0"));
      widget.appendChild(row);
    } else if (spec.kind === "choice") {
      const row = document.createElement("div");
      row.className = "q-fields-grid";
      row.appendChild(createTextFieldControl({
        label: "",
        ans: spec.ans,
        mode: "choice",
        options: spec.options,
      }, "v0"));
      widget.appendChild(row);
    } else if (spec.kind === "multi") {
      const grid = document.createElement("div");
      grid.className = "q-fields-grid";
      (spec.fields || []).forEach(function (f, idx) {
        grid.appendChild(createTextFieldControl(f, "v" + idx));
      });
      widget.appendChild(grid);
    } else if (spec.kind === "essay") {
      essayArea = document.createElement("textarea");
      essayArea.className = "q-essay-input";
      essayArea.placeholder = "풀이 과정과 이유를 자유롭게 적어 보세요 (아래 '손글씨 풀이장'으로 직접 써도 좋아요!)";
      if (opts.draftValue && typeof opts.draftValue.essay === "string") {
        essayArea.value = opts.draftValue.essay;
      }
      essayArea.addEventListener("input", function () {
        if (opts.onDraftChange) opts.onDraftChange("essay", essayArea.value);
      });
      widget.appendChild(essayArea);

      if (spec.fields && spec.fields.length > 0) {
        const grid = document.createElement("div");
        grid.className = "q-fields-grid";
        spec.fields.forEach(function (f, idx) {
          grid.appendChild(createTextFieldControl(f, "v" + idx));
        });
        widget.appendChild(grid);
      }
    }

    // Scratchpad
    const scratch = buildScratchpad();

    // Action buttons row
    const actions = document.createElement("div");
    actions.className = "q-actions";

    const actLeft = document.createElement("div");
    actLeft.className = "q-actions-left";

    const checkBtn = document.createElement("button");
    checkBtn.type = "button";
    checkBtn.className = "q-btn primary";
    checkBtn.textContent = spec.self_check ? "💡 모범 풀이 확인" : (opts.isWrongNoteMode ? "✅ 다시 채점하기" : "✅ 채점하기");
    actLeft.appendChild(checkBtn);

    const scratchBtn = document.createElement("button");
    scratchBtn.type = "button";
    scratchBtn.className = "q-btn";
    scratchBtn.textContent = "✏️ 손글씨 풀이장";
    scratchBtn.addEventListener("click", function () {
      const isOpen = scratch.toggle();
      scratchBtn.textContent = isOpen ? "✏️ 풀이장 닫기" : "✏️ 손글씨 풀이장";
    });
    actLeft.appendChild(scratchBtn);

    const actRight = document.createElement("div");
    actRight.className = "q-actions-right";
    const ptsBadge = document.createElement("span");
    ptsBadge.className = "q-pts-tag";
    ptsBadge.textContent = (spec.step || "기본") + " · " + (spec.pts || 4) + "점";
    actRight.appendChild(ptsBadge);

    actions.appendChild(actLeft);
    actions.appendChild(actRight);
    widget.appendChild(actions);
    widget.appendChild(scratch.el);

    // Feedback box
    const fb = document.createElement("div");
    fb.className = "q-feedback";
    fb.setAttribute("aria-live", "polite");
    widget.appendChild(fb);

    let lastStatus = "unanswered";

    function renderFeedback(status, customMsg, showSolutionNow) {
      lastStatus = status;
      opts.containerCard.classList.remove("is-correct", "is-wrong", "is-nudge");
      fb.className = "q-feedback visible";
      fb.innerHTML = "";

      if (status === "ok") {
        opts.containerCard.classList.add("is-correct");
        fb.classList.add("ok");
      } else if (status === "wrong") {
        opts.containerCard.classList.add("is-wrong");
        fb.classList.add("wrong");
      } else if (status === "nudge") {
        opts.containerCard.classList.add("is-nudge");
        fb.classList.add("nudge");
      } else {
        fb.classList.add("info");
      }

      const head = document.createElement("div");
      head.className = "q-feedback-head";

      const msgSpan = document.createElement("span");
      msgSpan.textContent = customMsg;
      head.appendChild(msgSpan);

      const explainBox = document.createElement("div");
      explainBox.className = "q-explain-box";
      const ansLine = document.createElement("div");
      ansLine.innerHTML = "<strong>정답:</strong> ";
      ansLine.appendChild(document.createTextNode(formatDisplayAnswer(spec)));
      explainBox.appendChild(ansLine);

      if (spec.explain) {
        const expDiv = document.createElement("div");
        expDiv.style.marginTop = "0.25rem";
        expDiv.innerHTML = "<strong>풀이:</strong> ";
        expDiv.appendChild(document.createTextNode(spec.explain));
        explainBox.appendChild(expDiv);
      }
      if (spec.rubric) {
        const rubDiv = document.createElement("div");
        rubDiv.className = "q-rubric-line";
        rubDiv.innerHTML = "<strong>채점 기준:</strong> ";
        rubDiv.appendChild(document.createTextNode(spec.rubric));
        explainBox.appendChild(rubDiv);
      }

      const btnGroup = document.createElement("div");
      btnGroup.style.display = "flex";
      btnGroup.style.gap = "0.35rem";
      btnGroup.style.flexWrap = "wrap";

      if (!showSolutionNow) {
        explainBox.style.display = "none";
        const peekBtn = document.createElement("button");
        peekBtn.type = "button";
        peekBtn.className = "q-btn";
        peekBtn.style.minHeight = "34px";
        peekBtn.style.fontSize = "0.8rem";
        peekBtn.textContent = "💡 정답·풀이 보기";
        peekBtn.addEventListener("click", function () {
          const hidden = explainBox.style.display === "none";
          explainBox.style.display = hidden ? "block" : "none";
          peekBtn.textContent = hidden ? "풀이 접기" : "💡 정답·풀이 보기";
        });
        btnGroup.appendChild(peekBtn);
      }

      if (!opts.isWrongNoteMode && status === "ok" && opts.onBookmarkWrong) {
        const bmBtn = document.createElement("button");
        bmBtn.type = "button";
        bmBtn.className = "q-btn warn";
        bmBtn.style.minHeight = "34px";
        bmBtn.style.fontSize = "0.8rem";
        bmBtn.textContent = "📌 헷갈려서 오답노트에 담기";
        bmBtn.addEventListener("click", function () {
          opts.onBookmarkWrong();
          bmBtn.textContent = "✓ 오답노트에 저장됨";
          bmBtn.disabled = true;
        });
        btnGroup.appendChild(bmBtn);
      }

      if (btnGroup.childNodes.length > 0) {
        head.appendChild(btnGroup);
      }
      fb.appendChild(head);
      fb.appendChild(explainBox);

      // Self-check buttons for pure explanation essay questions
      if (spec.self_check && status === "self_pending") {
        const selfRow = document.createElement("div");
        selfRow.className = "q-self-row";

        const okSelfBtn = document.createElement("button");
        okSelfBtn.type = "button";
        okSelfBtn.className = "q-btn ok";
        okSelfBtn.textContent = "⭕ 스스로 맞았어요 (+" + (spec.pts || 8) + "점)";
        okSelfBtn.addEventListener("click", function () {
          selfResult = "ok";
          renderFeedback("ok", opts.isWrongNoteMode
            ? "🎉 오답 정복 완료! 「복습 완료」 보관함으로 옮겼어요!"
            : "⭕ 훌륭해요! 서술형 스스로 채점 완료 (+" + (spec.pts || 8) + "점)", true);
          if (opts.onGradeResult) opts.onGradeResult("ok", true);
        });

        const badSelfBtn = document.createElement("button");
        badSelfBtn.type = "button";
        badSelfBtn.className = "q-btn danger";
        badSelfBtn.textContent = opts.isWrongNoteMode ? "❌ 아직 헷갈려요 (계속 복습)" : "❌ 틀렸어요 (오답노트에 담기)";
        badSelfBtn.addEventListener("click", function () {
          selfResult = "wrong";
          renderFeedback("wrong", opts.isWrongNoteMode
            ? "❌ 괜찮아요! 모범 풀이를 읽어 보고 다음에 한 번 더 도전해 봐요."
            : "❌ 오답노트에 담았어요! 개념을 다시 보고 오답노트에서 꼭 다시 풀어 봐요.", true);
          if (opts.onGradeResult) opts.onGradeResult("wrong", true);
        });

        selfRow.appendChild(okSelfBtn);
        selfRow.appendChild(badSelfBtn);
        fb.appendChild(selfRow);
      }
    }

    function runCheck(isBatch) {
      if (spec.self_check) {
        if (selfResult === "ok") {
          renderFeedback("ok", "⭕ 서술형 스스로 채점 완료 (+" + (spec.pts || 8) + "점)", true);
          return "ok";
        }
        if (selfResult === "wrong") {
          renderFeedback("wrong", "❌ 오답노트에 저장된 서술형 문항이에요.", true);
          return "wrong";
        }
        renderFeedback("self_pending", "📝 아래 모범 풀이와 채점 기준을 보고 스스로 채점해 주세요!", true);
        return "self_pending";
      }

      const items = getters.map(function (g) { return g(); });
      let anyEmpty = false;
      let anyWrong = false;
      let anyNudge = false;
      let nudgeMsg = "";

      items.forEach(function (it) {
        const res = gradeValue(it.val, it.cfg.ans, it.cfg.mode || "num");
        if (res.status === "empty") {
          anyEmpty = true;
          it.mark(isBatch ? "wrong" : "empty");
        } else if (res.status === "ok") {
          it.mark("ok");
        } else if (res.status === "nudge") {
          anyNudge = true;
          nudgeMsg = res.msg || "크기는 맞아요! 기약분수나 대분수로 정리해 볼까요?";
          it.mark("nudge");
        } else {
          anyWrong = true;
          it.mark("wrong");
        }
      });

      if (anyEmpty && !isBatch && !anyWrong && !anyNudge) {
        renderFeedback("info", "✏️ 답을 먼저 입력하거나 선택한 뒤 채점해 보세요!", false);
        return "empty";
      }

      if (!anyEmpty && !anyWrong && !anyNudge) {
        const okText = opts.isWrongNoteMode
          ? "🎉 정답이에요! 오답 정복 완료 — 「복습 완료」 보관함으로 옮겼어요!"
          : "⭕ 정답이에요! (+" + (spec.pts || 4) + "점)" + (spec.kind === "essay" ? " — 아래 채점 기준으로 풀이 과정도 확인해 보세요!" : "");
        renderFeedback("ok", okText, spec.kind === "essay");
        if (opts.onGradeResult) opts.onGradeResult("ok", !isBatch);
        return "ok";
      }

      if (anyNudge && !anyWrong && !anyEmpty) {
        renderFeedback("nudge", "🌟 " + nudgeMsg, false);
        return "nudge";
      }

      const wrongText = opts.isWrongNoteMode
        ? "❌ 아직 아쉬워요! 다시 한 번 고쳐 보거나 풀이를 확인해 보세요."
        : (anyEmpty
            ? "❌ 빈칸이 남아 있어요! 오답노트에 자동 저장되었으니 천천히 다시 풀어 보세요."
            : "❌ 아쉬워요! 오답노트에 자동 저장되었어요. 고쳐서 다시 채점해 볼까요?");
      renderFeedback("wrong", wrongText, false);
      if (opts.onGradeResult) opts.onGradeResult("wrong", !isBatch);
      return "wrong";
    }

    checkBtn.addEventListener("click", function () {
      runCheck(false);
    });

    return {
      el: widget,
      check: function (isBatch) { return runCheck(isBatch); },
      getStatus: function () { return lastStatus; },
      reset: function () {
        selfResult = null;
        lastStatus = "unanswered";
        setters.forEach(function (fn) { fn(); });
        clearVisuals.forEach(function (fn) { fn(); });
        if (essayArea) essayArea.value = "";
        opts.containerCard.classList.remove("is-correct", "is-wrong", "is-nudge");
        fb.className = "q-feedback";
        fb.innerHTML = "";
      },
    };
  }

  // ---------------------------------------------------------------------------
  // 5. Workbook Page Initialization
  // ---------------------------------------------------------------------------
  function extractCleanPromptHtml(cardEl) {
    const clone = cardEl.cloneNode(true);
    clone.querySelectorAll(".quiz-widget, .work-space, .answer-line, .scratch-wrap").forEach(function (el) {
      el.remove();
    });
    return clone.innerHTML.trim();
  }

  function initWorkbookQuiz() {
    const dataEl = document.getElementById("quiz-data");
    if (!dataEl) return;

    let payload = null;
    try {
      payload = JSON.parse(dataEl.textContent || "{}");
    } catch (_e) {
      return;
    }
    if (!payload || !payload.questions) return;

    document.body.classList.add("quiz-active");

    const unitKey = payload.semFolder + ":" + payload.unitNum;
    const draftsAll = readJson(KEY_DRAFTS, {});
    const unitDraft = draftsAll[unitKey] || {};

    function saveDraftField(qNum, fKey, val) {
      const all = readJson(KEY_DRAFTS, {});
      if (!all[unitKey]) all[unitKey] = {};
      if (!all[unitKey][qNum]) all[unitKey][qNum] = {};
      all[unitKey][qNum][fKey] = val;
      writeJson(KEY_DRAFTS, all);
    }

    function addToWrongNotes(qNum, cardEl, spec) {
      const id = unitKey + ":" + qNum;
      const map = getWrongMap();
      const prev = map[id];
      map[id] = {
        id: id,
        semFolder: payload.semFolder,
        semLabel: payload.semLabel,
        unitNum: payload.unitNum,
        unitName: payload.unitName,
        qNum: qNum,
        step: spec.step || "기본",
        pts: spec.pts || 4,
        olympiad: cardEl.classList.contains("olympiad"),
        promptHtml: extractCleanPromptHtml(cardEl),
        spec: spec,
        conceptHref: payload.conceptHref,
        workbookHref: payload.workbookHref,
        wrongCount: (prev ? (prev.wrongCount || 0) : 0) + 1,
        solved: false,
        updatedAt: Date.now(),
      };
      saveWrongMap(map);
    }

    function markSolvedIfPresent(qNum) {
      const id = unitKey + ":" + qNum;
      const map = getWrongMap();
      if (map[id] && !map[id].solved) {
        map[id].solved = true;
        map[id].solvedAt = Date.now();
        saveWrongMap(map);
      }
    }

    const controllers = {};
    const cards = Array.from(document.querySelectorAll(".problem-card[data-qnum]"));

    cards.forEach(function (card) {
      const qNum = card.getAttribute("data-qnum");
      const spec = payload.questions[qNum];
      if (!spec) return;
      if (!card.id) card.id = "prob-" + qNum;

      const ctrl = createProblemWidget({
        containerCard: card,
        spec: spec,
        qNum: qNum,
        draftValue: unitDraft[qNum] || {},
        isWrongNoteMode: false,
        onDraftChange: function (fKey, val) {
          saveDraftField(qNum, fKey, val);
        },
        onGradeResult: function (st) {
          if (st === "wrong") {
            addToWrongNotes(qNum, card, spec);
          } else if (st === "ok") {
            markSolvedIfPresent(qNum);
          }
          refreshProgressPill();
        },
        onBookmarkWrong: function () {
          addToWrongNotes(qNum, card, spec);
        },
      });
      card.appendChild(ctrl.el);
      controllers[qNum] = { ctrl: ctrl, spec: spec, card: card };
    });

    function refreshProgressPill() {
      const pill = document.getElementById("quiz-live-progress");
      if (!pill) return;
      const keys = Object.keys(controllers);
      let okCnt = 0;
      keys.forEach(function (k) {
        if (controllers[k].ctrl.getStatus() === "ok") okCnt++;
      });
      pill.textContent = "맞힌 문항: " + okCnt + " / " + keys.length;
    }

    // Wire "전체 채점하기" & "다시 풀기" buttons
    const gradeAllBtn = document.getElementById("quiz-grade-all");
    const resetAllBtn = document.getElementById("quiz-reset-all");
    const scoreCard = document.getElementById("quiz-score-card");

    if (gradeAllBtn) {
      gradeAllBtn.addEventListener("click", function () {
        let baseScore = 0;
        let bonusScore = 0;
        const stepStats = {
          "기초": { ok: 0, total: 0 },
          "응용": { ok: 0, total: 0 },
          "서술형": { ok: 0, total: 0 },
          "심화·경시": { ok: 0, total: 0 },
        };
        const missedNums = [];
        const pendingSelf = [];

        Object.keys(controllers).sort().forEach(function (qNum) {
          const entry = controllers[qNum];
          const spec = entry.spec;
          const stKey = spec.step || "기초";
          if (!stepStats[stKey]) stepStats[stKey] = { ok: 0, total: 0 };
          stepStats[stKey].total++;

          const res = entry.ctrl.check(true);
          if (res === "ok") {
            stepStats[stKey].ok++;
            if (stKey === "심화·경시") bonusScore += spec.pts || 10;
            else baseScore += spec.pts || 4;
            markSolvedIfPresent(qNum);
          } else if (res === "self_pending") {
            pendingSelf.push(qNum);
          } else if (res === "wrong" || res === "nudge") {
            missedNums.push(qNum);
            if (res === "wrong") {
              addToWrongNotes(qNum, entry.card, spec);
            }
          }
        });

        refreshProgressPill();

        // Save best score
        const scores = readJson(KEY_SCORES, {});
        const prev = scores[unitKey];
        const total = baseScore + bonusScore;
        if (!prev || total >= (prev.total || 0)) {
          scores[unitKey] = {
            base: baseScore,
            bonus: bonusScore,
            total: total,
            maxBase: 100,
            maxBonus: 20,
            updatedAt: Date.now(),
          };
          writeJson(KEY_SCORES, scores);
        }

        // Auto-stamp workbook completion in portal progress
        const prog = readJson(KEY_PROGRESS, {});
        prog[unitKey + ":workbook"] = true;
        writeJson(KEY_PROGRESS, prog);
        const stampBtn = document.querySelector("[data-unit-stamp]");
        if (stampBtn) {
          stampBtn.classList.add("done");
          stampBtn.setAttribute("aria-pressed", "true");
          stampBtn.textContent = "⭐ 학습 완료 도장 찍힘! (취소)";
        }

        // Render summary card
        if (scoreCard) {
          let cheer = "💪 끝까지 도전한 것만으로도 정말 멋져요! 틀린 문제는 오답노트에서 다시 정복해 봐요!";
          if (baseScore >= 90 && bonusScore >= 10) cheer = "🏆 와! 심화·경시 문제까지 섭렵한 수학 박사예요!";
          else if (baseScore >= 90) cheer = "🌟 대단해요! 단원 핵심 개념을 완벽하게 이해했어요!";
          else if (baseScore >= 75) cheer = "👏 아주 잘했어요! 틀린 문제 몇 개만 오답노트에서 복습하면 100점!";

          const stepBoxes = ["기초", "응용", "서술형", "심화·경시"].map(function (sk) {
            const st = stepStats[sk] || { ok: 0, total: 0 };
            return '<div class="score-step-box"><span>' + sk + "</span><strong>" + st.ok + " / " + st.total + "</strong></div>";
          }).join("");

          let extraHtml = "";
          if (pendingSelf.length > 0) {
            extraHtml += '<div class="missed-jump-wrap">📝 스스로 채점이 필요한 서술형: ' +
              pendingSelf.map(function (n) { return '<a class="missed-chip" href="#prob-' + n + '">' + n + "번</a>"; }).join("") +
              "</div>";
          }
          if (missedNums.length > 0) {
            extraHtml += '<div class="missed-jump-wrap">📌 오답노트에 저장된 문항: ' +
              missedNums.map(function (n) { return '<a class="missed-chip" href="#prob-' + n + '">' + n + "번</a>"; }).join("") +
              ' <a class="q-btn warn" style="min-height:34px; text-decoration:none; margin-left:0.35rem;" href="../../../wrong_notes.html">📒 오답노트에서 바로 다시 풀기 →</a>' +
              "</div>";
          } else if (pendingSelf.length === 0) {
            extraHtml += '<div class="missed-jump-wrap" style="color:#059669;">🎉 모든 문제를 완벽하게 맞혔어요!</div>';
          }

          scoreCard.innerHTML =
            '<div class="score-hero">' +
              '<div><span class="score-big">기본 ' + baseScore + ' / 100점</span>' +
              '<span class="score-bonus">★ 심화 보너스 +' + bonusScore + ' / 20점</span></div>' +
              '<div class="score-msg">' + cheer + "</div>" +
            "</div>" +
            '<div class="score-steps">' + stepBoxes + "</div>" +
            extraHtml;
          scoreCard.classList.add("visible");
          scoreCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
    }

    if (resetAllBtn) {
      resetAllBtn.addEventListener("click", function () {
        if (!window.confirm("이 단원에 입력한 답을 모두 지우고 처음부터 다시 풀까요? (이미 저장된 오답노트 기록은 유지됩니다)")) {
          return;
        }
        Object.keys(controllers).forEach(function (k) {
          controllers[k].ctrl.reset();
        });
        const all = readJson(KEY_DRAFTS, {});
        delete all[unitKey];
        writeJson(KEY_DRAFTS, all);
        if (scoreCard) {
          scoreCard.classList.remove("visible");
          scoreCard.innerHTML = "";
        }
        refreshProgressPill();
      });
    }

    refreshProgressPill();
  }

  // ---------------------------------------------------------------------------
  // 6. Dedicated Wrong-Answer Notebook Page (wrong_notes.html)
  // ---------------------------------------------------------------------------
  function initWrongNotesPage() {
    const listEl = document.getElementById("wn-list");
    if (!listEl) return;

    let activeTab = "active"; // "active" | "solved" | "all"
    const semFilter = document.getElementById("wn-sem-filter");
    const stepFilter = document.getElementById("wn-step-filter");
    const clearSolvedBtn = document.getElementById("wn-clear-solved");
    const printBtn = document.getElementById("wn-print-btn");

    function render() {
      const map = getWrongMap();
      const items = Object.keys(map).map(function (k) { return map[k]; }).filter(Boolean);
      items.sort(function (a, b) {
        if (a.semFolder !== b.semFolder) return a.semFolder.localeCompare(b.semFolder);
        if (a.unitNum !== b.unitNum) return a.unitNum.localeCompare(b.unitNum);
        return a.qNum.localeCompare(b.qNum);
      });

      const activeCount = items.filter(function (x) { return !x.solved; }).length;
      const solvedCount = items.filter(function (x) { return x.solved; }).length;

      const elAct = document.getElementById("wn-stat-active");
      const elSol = document.getElementById("wn-stat-solved");
      const elTot = document.getElementById("wn-stat-total");
      if (elAct) elAct.textContent = String(activeCount);
      if (elSol) elSol.textContent = String(solvedCount);
      if (elTot) elTot.textContent = String(items.length);

      const tabAct = document.getElementById("wn-tab-active");
      const tabSol = document.getElementById("wn-tab-solved");
      const tabAll = document.getElementById("wn-tab-all");
      if (tabAct) tabAct.textContent = "📌 아직 못 푼 오답 (" + activeCount + ")";
      if (tabSol) tabSol.textContent = "🏆 복습 완료 (" + solvedCount + ")";
      if (tabAll) tabAll.textContent = "전체 (" + items.length + ")";

      const semVal = semFilter ? semFilter.value : "all";
      const stepVal = stepFilter ? stepFilter.value : "all";

      const filtered = items.filter(function (it) {
        if (activeTab === "active" && it.solved) return false;
        if (activeTab === "solved" && !it.solved) return false;
        if (semVal !== "all" && it.semFolder !== semVal) return false;
        if (stepVal !== "all" && it.step !== stepVal) return false;
        return true;
      });

      listEl.innerHTML = "";

      if (filtered.length === 0) {
        const empty = document.createElement("div");
        empty.className = "wn-empty";
        if (items.length === 0) {
          empty.innerHTML =
            '<div class="wn-empty-icon">🎉</div>' +
            "<h2>아직 틀린 문제가 없어요!</h2>" +
            "<p>단원 연습 문제집에서 문제를 풀고 채점하면, 틀린 문제가 이곳에 자동으로 차곡차곡 모입니다.</p>" +
            '<a class="resume-go" href="./index.html">🏠 단원 문제 풀러 가기 →</a>';
        } else if (activeTab === "active" && activeCount === 0) {
          empty.innerHTML =
            '<div class="wn-empty-icon">🏆</div>' +
            "<h2>모아 둔 오답을 모두 정복했어요!</h2>" +
            "<p>정말 대단해요! 「복습 완료」 탭에서 해결한 문제들을 확인하거나, 새 단원에 도전해 보세요.</p>" +
            '<a class="resume-go" href="./index.html">🏠 다음 단원 공부하기 →</a>';
        } else {
          empty.innerHTML =
            '<div class="wn-empty-icon">🔍</div>' +
            "<h2>선택한 조건에 맞는 오답이 없어요</h2>" +
            "<p>학기나 난이도 필터를 「전체」로 바꾸어 보세요.</p>";
        }
        listEl.appendChild(empty);
        return;
      }

      filtered.forEach(function (item) {
        const card = document.createElement("article");
        card.className = "wn-card" + (item.solved ? " solved-card" : "") + (item.olympiad ? " olympiad" : "");

        // Meta bar
        const meta = document.createElement("div");
        meta.className = "wn-card-meta";

        const tags = document.createElement("div");
        tags.className = "wn-tags";
        tags.innerHTML =
          '<span class="wn-tag sem">' + item.semLabel + " · " + parseInt(item.unitNum, 10) + "단원 " + item.unitName + "</span>" +
          '<span class="wn-tag ' + (item.step === "심화·경시" ? "step-olymp" : "step") + '">' + item.step + " (" + item.pts + "점)</span>" +
          (item.solved
            ? '<span class="wn-tag ok">🏆 복습 완료</span>'
            : '<span class="wn-tag miss">틀린 횟수 ' + (item.wrongCount || 1) + "회</span>");

        const links = document.createElement("div");
        links.className = "wn-links";
        if (item.conceptHref) {
          const a1 = document.createElement("a");
          a1.href = item.conceptHref;
          a1.textContent = "📖 개념서 복습";
          links.appendChild(a1);
        }
        if (item.workbookHref) {
          const a2 = document.createElement("a");
          a2.href = item.workbookHref + "#prob-" + item.qNum;
          a2.textContent = "✏️ 원래 문제집";
          links.appendChild(a2);
        }

        if (item.solved) {
          const retryAgain = document.createElement("button");
          retryAgain.type = "button";
          retryAgain.className = "q-btn";
          retryAgain.style.minHeight = "32px";
          retryAgain.style.fontSize = "0.78rem";
          retryAgain.textContent = "🔁 다시 복습 목록으로";
          retryAgain.addEventListener("click", function () {
            const m = getWrongMap();
            if (m[item.id]) {
              m[item.id].solved = false;
              saveWrongMap(m);
              render();
            }
          });
          links.appendChild(retryAgain);
        }

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "q-btn danger";
        delBtn.style.minHeight = "32px";
        delBtn.style.fontSize = "0.78rem";
        delBtn.textContent = "🗑️ 삭제";
        delBtn.addEventListener("click", function () {
          const m = getWrongMap();
          delete m[item.id];
          saveWrongMap(m);
          render();
        });
        links.appendChild(delBtn);

        meta.appendChild(tags);
        meta.appendChild(links);
        card.appendChild(meta);

        // Prompt HTML
        const promptDiv = document.createElement("div");
        promptDiv.className = "wn-prompt";
        promptDiv.innerHTML = item.promptHtml;
        card.appendChild(promptDiv);

        // Print-only answer line
        const printAns = document.createElement("div");
        printAns.className = "wn-print-answer";
        printAns.textContent = "다시 푼 답: ________________________";
        card.appendChild(printAns);

        // Interactive retry widget
        const ctrl = createProblemWidget({
          containerCard: card,
          spec: item.spec,
          qNum: item.qNum,
          draftValue: {},
          isWrongNoteMode: true,
          onGradeResult: function (st) {
            const m = getWrongMap();
            if (!m[item.id]) return;
            if (st === "ok") {
              m[item.id].solved = true;
              m[item.id].solvedAt = Date.now();
              saveWrongMap(m);
              card.classList.add("solved-card");
              // Refresh header counters smoothly without destroying the congratulatory feedback
              const itemsNow = Object.keys(m).map(function (k) { return m[k]; }).filter(Boolean);
              const ac = itemsNow.filter(function (x) { return !x.solved; }).length;
              const sc = itemsNow.filter(function (x) { return x.solved; }).length;
              if (elAct) elAct.textContent = String(ac);
              if (elSol) elSol.textContent = String(sc);
              if (tabAct) tabAct.textContent = "📌 아직 못 푼 오답 (" + ac + ")";
              if (tabSol) tabSol.textContent = "🏆 복습 완료 (" + sc + ")";
            } else if (st === "wrong") {
              m[item.id].wrongCount = (m[item.id].wrongCount || 1) + 1;
              m[item.id].solved = false;
              m[item.id].updatedAt = Date.now();
              saveWrongMap(m);
            }
          },
        });
        card.appendChild(ctrl.el);

        listEl.appendChild(card);
      });
    }

    document.querySelectorAll("[data-wn-tab]").forEach(function (tab) {
      tab.addEventListener("click", function () {
        activeTab = tab.getAttribute("data-wn-tab") || "active";
        document.querySelectorAll("[data-wn-tab]").forEach(function (t) {
          const on = t === tab;
          t.classList.toggle("active", on);
          t.setAttribute("aria-selected", String(on));
        });
        render();
      });
    });

    if (semFilter) semFilter.addEventListener("change", render);
    if (stepFilter) stepFilter.addEventListener("change", render);

    if (clearSolvedBtn) {
      clearSolvedBtn.addEventListener("click", function () {
        const m = getWrongMap();
        const solvedKeys = Object.keys(m).filter(function (k) { return m[k] && m[k].solved; });
        if (solvedKeys.length === 0) {
          window.alert("비울 「복습 완료」 문제가 없어요.");
          return;
        }
        if (!window.confirm("복습 완료한 " + solvedKeys.length + "문제를 오답노트에서 정리할까요?")) return;
        solvedKeys.forEach(function (k) { delete m[k]; });
        saveWrongMap(m);
        render();
      });
    }

    if (printBtn) {
      printBtn.addEventListener("click", function () {
        window.print();
      });
    }

    render();
  }

  // Run automatically on DOM ready
  updateWrongBadges();
  initWorkbookQuiz();
  initWrongNotesPage();

  // Keep badges in sync across browser tabs
  window.addEventListener("storage", function () {
    updateWrongBadges();
  });
})();

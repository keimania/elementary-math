(function () {
  const root = document.documentElement;
  const STORAGE_PROGRESS = "kr_math_progress_v1";
  const STORAGE_RECENT = "kr_math_recent_v1";
  const STORAGE_WRONG = "kr_math_wrong_v1";
  const STORAGE_SCORES = "kr_math_scores_v1";

  // 1) 테마 및 글자 크기 복원
  const savedTheme = localStorage.getItem("math_theme");
  if (savedTheme === "dark" || savedTheme === "light") {
    root.setAttribute("data-theme", savedTheme);
  }
  const savedSize = parseFloat(localStorage.getItem("math_font_size") || "16");
  if (!Number.isNaN(savedSize) && savedSize >= 13 && savedSize <= 22) {
    root.style.setProperty("--font-size", savedSize + "px");
  }

  function setSize(delta, reset) {
    const cur = parseFloat(getComputedStyle(root).getPropertyValue("--font-size")) || 16;
    const next = reset ? 16 : Math.max(13.5, Math.min(21, cur + delta));
    root.style.setProperty("--font-size", next + "px");
    localStorage.setItem("math_font_size", String(next));
  }

  // 2) 최근 본 단원 배너 복원
  function loadRecent() {
    try {
      const raw = localStorage.getItem(STORAGE_RECENT);
      if (!raw) return;
      const item = JSON.parse(raw);
      if (!item || !item.href || !item.title) return;
      const banner = document.getElementById("resume-banner");
      const titleEl = document.getElementById("resume-title");
      const linkEl = document.getElementById("resume-link");
      if (banner && titleEl && linkEl) {
        titleEl.textContent = item.label + " · " + item.title;
        linkEl.setAttribute("href", item.href);
        banner.classList.add("visible");
      }
    } catch (_e) {}
  }

  // 3) 학습 진도(도장 체크) 관리
  function getProgress() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_PROGRESS) || "{}");
    } catch (_e) {
      return {};
    }
  }
  function saveProgress(data) {
    try {
      localStorage.setItem(STORAGE_PROGRESS, JSON.stringify(data));
    } catch (_e) {}
  }

  function syncProgressUI() {
    const data = getProgress();
    const allStamps = Array.from(document.querySelectorAll(".stamp-btn"));
    let doneCount = 0;

    allStamps.forEach(function (btn) {
      const key = btn.getAttribute("data-stamp");
      const isDone = Boolean(data[key]);
      btn.classList.toggle("done", isDone);
      btn.setAttribute("aria-pressed", String(isDone));
      const baseLabel = btn.getAttribute("data-label") || "";
      btn.textContent = (isDone ? "⭐ " : "○ ") + baseLabel;
      if (isDone) doneCount++;
    });

    // 단원별 3개 모두 완료 시 마스터 배지
    document.querySelectorAll(".u-card").forEach(function (card) {
      const stamps = Array.from(card.querySelectorAll(".stamp-btn"));
      const mastered = stamps.length > 0 && stamps.every(function (b) { return b.classList.contains("done"); });
      card.classList.toggle("mastered", mastered);
    });

    const total = allStamps.length;
    const pct = total > 0 ? Math.round((doneCount / total) * 100) : 0;
    const fill = document.getElementById("progress-fill");
    const pctEl = document.getElementById("progress-pct");
    const countEl = document.getElementById("progress-count");
    if (fill) fill.style.width = pct + "%";
    if (pctEl) pctEl.textContent = pct + "%";
    if (countEl) countEl.textContent = "도장 " + doneCount + " / " + total + "개 완료";
  }

  document.querySelectorAll(".stamp-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const key = btn.getAttribute("data-stamp");
      const data = getProgress();
      data[key] = !data[key];
      saveProgress(data);
      syncProgressUI();
    });
  });

  // 학습 버튼 클릭 시 최근 본 단원 저장
  document.querySelectorAll(".study-btn").forEach(function (link) {
    link.addEventListener("click", function () {
      try {
        localStorage.setItem(STORAGE_RECENT, JSON.stringify({
          href: link.getAttribute("href"),
          label: link.getAttribute("data-sem") || "",
          title: link.getAttribute("data-title") || "",
        }));
      } catch (_e) {}
    });
  });

  // 4) 학기 탭 + 실시간 검색 필터
  let activeSem = "all";
  const searchInput = document.getElementById("unit-search");

  function applyFilter() {
    const q = (searchInput ? searchInput.value : "").trim().toLowerCase();
    let visibleUnits = 0;

    document.querySelectorAll(".u-card").forEach(function (card) {
      const sem = card.getAttribute("data-sem");
      const hay = (card.getAttribute("data-search") || "").toLowerCase();
      const matchSem = activeSem === "all" || sem === activeSem;
      const matchQ = !q || hay.includes(q);
      const show = matchSem && matchQ;
      card.classList.toggle("hidden", !show);
      if (show) visibleUnits++;
    });

    document.querySelectorAll(".shelf-card").forEach(function (sc) {
      const sem = sc.getAttribute("data-sem");
      sc.style.display = (activeSem === "all" || sem === activeSem) ? "" : "none";
    });

    const empty = document.getElementById("empty-state");
    if (empty) empty.classList.toggle("visible", visibleUnits === 0);
  }

  document.querySelectorAll(".sem-tab").forEach(function (tab) {
    tab.addEventListener("click", function () {
      activeSem = tab.getAttribute("data-sem-filter") || "all";
      document.querySelectorAll(".sem-tab").forEach(function (t) {
        const on = t === tab;
        t.classList.toggle("active", on);
        t.setAttribute("aria-selected", String(on));
      });
      applyFilter();
    });
  });

  if (searchInput) {
    searchInput.addEventListener("input", applyFilter);
  }

  // 5) 헤더 컨트롤 & 태블릿 앱 설치 모달
  const dialog = document.getElementById("install-dialog");
  document.querySelectorAll("[data-action]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const act = btn.getAttribute("data-action");
      if (act === "font-dec") setSize(-1.2, false);
      else if (act === "font-reset") setSize(0, true);
      else if (act === "font-inc") setSize(1.2, false);
      else if (act === "theme-toggle") {
        const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", next);
        localStorage.setItem("math_theme", next);
      } else if (act === "open-install" && dialog) {
        dialog.showModal();
      } else if (act === "close-install" && dialog) {
        dialog.close();
      } else if (act === "reset-progress") {
        if (window.confirm("찍어 둔 학습 도장을 모두 초기화할까요?")) {
          localStorage.removeItem(STORAGE_PROGRESS);
          syncProgressUI();
        }
      }
    });
  });

  if (dialog) {
    dialog.addEventListener("click", function (ev) {
      if (ev.target === dialog) dialog.close();
    });
  }

  function syncWrongAndScores() {
    // 오답노트 미해결 개수 배지 갱신
    let wrongCount = 0;
    try {
      const wmap = JSON.parse(localStorage.getItem(STORAGE_WRONG) || "{}");
      wrongCount = Object.keys(wmap).filter(function (k) {
        return wmap[k] && !wmap[k].solved;
      }).length;
    } catch (_e) {}
    document.querySelectorAll("[data-wrong-count]").forEach(function (el) {
      el.textContent = String(wrongCount);
      el.classList.toggle("is-zero", wrongCount === 0);
    });

    // 단원별 최고 자동채점 점수 배지 표시
    let scores = {};
    try {
      scores = JSON.parse(localStorage.getItem(STORAGE_SCORES) || "{}");
    } catch (_e) {}
    document.querySelectorAll("[data-unit-score]").forEach(function (el) {
      const key = el.getAttribute("data-unit-score");
      const rec = scores[key];
      if (rec && typeof rec.base === "number") {
        const bonusTxt = rec.bonus > 0 ? " (+" + rec.bonus + "★)" : "";
        el.textContent = "최고 " + rec.base + "점" + bonusTxt;
        el.style.display = "inline-block";
      } else {
        el.style.display = "none";
      }
    });
  }

  loadRecent();
  syncProgressUI();
  syncWrongAndScores();
  applyFilter();

  window.addEventListener("storage", function () {
    syncProgressUI();
    syncWrongAndScores();
  });
})();

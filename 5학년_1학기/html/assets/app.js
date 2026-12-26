(function () {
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

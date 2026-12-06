(() => {
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Same switch as the landing "Эффекты" button: the visitor's choice wins over the OS setting.
  const effectsAllowed = () => {
    let choice = null;
    try {
      choice = localStorage.getItem("hushly-landing-fx");
    } catch (e) {}
    return choice === "on" || (choice !== "off" && !reducedMotion);
  };

  // Theme switch as a circular reveal from the button. app.js does the actual switch,
  // so the click is replayed inside the view transition with a bypass flag.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-theme-toggle], [data-theme-set]");
    if (!button || !document.startViewTransition || !effectsAllowed()) return;
    if (button.dataset.vtReplay) {
      delete button.dataset.vtReplay;
      return;
    }
    event.stopPropagation();
    event.preventDefault();
    const rect = button.getBoundingClientRect();
    document.documentElement.style.setProperty("--vt-x", `${rect.left + rect.width / 2}px`);
    document.documentElement.style.setProperty("--vt-y", `${rect.top + rect.height / 2}px`);
    document.startViewTransition(() => {
      button.dataset.vtReplay = "1";
      button.click();
    });
  }, true);

  const celebrate = () => {
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:90";
    document.body.append(canvas);
    const ctx = canvas.getContext("2d");
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = window.innerWidth;
    const height = window.innerHeight;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    ctx.scale(ratio, ratio);

    const colors = ["#d7b77a", "#f3d28e", "#235b46", "#3f8c6b", "#faf3e5", "#a43a48"];
    const pieces = Array.from({ length: width < 640 ? 90 : 160 }, (_, i) => {
      const fromLeft = i % 2 === 0;
      const angle = (fromLeft ? -60 : -120) * (Math.PI / 180) + (Math.random() - 0.5) * 0.9;
      const speed = 9 + Math.random() * 9;
      return {
        x: fromLeft ? 0 : width,
        y: height * 0.75,
        vx: Math.cos(angle) * speed,
        vy: Math.sin(angle) * speed,
        size: 5 + Math.random() * 6,
        spin: Math.random() * Math.PI,
        spinSpeed: (Math.random() - 0.5) * 0.3,
        color: colors[i % colors.length],
        round: Math.random() < 0.3,
      };
    });

    const started = performance.now();
    const frame = (now) => {
      const elapsed = now - started;
      ctx.clearRect(0, 0, width, height);
      ctx.globalAlpha = Math.max(0, 1 - Math.max(0, elapsed - 2200) / 800);
      for (const p of pieces) {
        p.vy += 0.25;
        p.vx *= 0.985;
        p.vy *= 0.985;
        p.x += p.vx;
        p.y += p.vy;
        p.spin += p.spinSpeed;
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.spin);
        ctx.fillStyle = p.color;
        if (p.round) {
          ctx.beginPath();
          ctx.arc(0, 0, p.size / 2.5, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2);
        }
        ctx.restore();
      }
      if (elapsed < 3000) requestAnimationFrame(frame);
      else canvas.remove();
    };
    requestAnimationFrame(frame);
  };

  if (document.querySelector("[data-celebrate]") && effectsAllowed()) celebrate();
})();

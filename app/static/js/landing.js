(() => {
  const root = document.querySelector("[data-landing]");
  // Every effect here is decorative, so reduced motion simply skips all of them.
  if (!root || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const initReveal = () => {
    const items = root.querySelectorAll(".hl-reveal");
    root.classList.add("hl-motion");
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      });
    }, { rootMargin: "0px 0px -8% 0px" });
    items.forEach((item) => observer.observe(item));
  };

  const initSnow = () => {
    const canvas = root.querySelector("[data-snow]");
    const ctx = canvas && canvas.getContext("2d");
    if (!ctx) return;

    const finePointer = window.matchMedia("(pointer: fine)").matches;
    const pointer = { x: -1e4, y: -1e4 };
    const trail = [];
    let flakes = [];
    let width = 0;
    let height = 0;
    let snowColor = "";
    let trailColor = "";
    let frame = 0;
    let inView = true;

    // Colours come from CSS so they follow the light/dark theme.
    const readColors = () => {
      const style = getComputedStyle(canvas);
      snowColor = style.color;
      trailColor = style.borderTopColor;
    };

    const makeFlake = (y) => ({
      x: Math.random() * width,
      y: y ?? Math.random() * height,
      r: 0.8 + Math.random() * 1.9,
      speed: 0.25 + Math.random() * 0.6,
      drift: Math.random() * Math.PI * 2,
      alpha: 0.35 + Math.random() * 0.6,
      pushX: 0,
      pushY: 0,
    });

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      width = rect.width;
      height = rect.height;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      const count = width < 640 ? 26 : Math.min(80, Math.round((width * height) / 14000));
      flakes = Array.from({ length: count }, () => makeFlake());
    };

    const draw = () => {
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = snowColor;

      for (const flake of flakes) {
        const dx = flake.x - pointer.x;
        const dy = flake.y - pointer.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 110 && dist > 0) {
          const force = (1 - dist / 110) * 0.6;
          flake.pushX += (dx / dist) * force;
          flake.pushY += (dy / dist) * force;
        }
        flake.pushX *= 0.92;
        flake.pushY *= 0.92;
        flake.drift += 0.012;
        flake.x += Math.sin(flake.drift) * 0.35 + flake.pushX;
        flake.y += flake.speed + flake.pushY;

        if (flake.y > height + 4) Object.assign(flake, makeFlake(-4));
        if (flake.x < -4) flake.x = width + 4;
        if (flake.x > width + 4) flake.x = -4;

        ctx.globalAlpha = flake.alpha;
        ctx.beginPath();
        ctx.arc(flake.x, flake.y, flake.r, 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.fillStyle = trailColor;
      for (let i = trail.length - 1; i >= 0; i -= 1) {
        const dot = trail[i];
        dot.life -= 0.035;
        dot.y += 0.4;
        if (dot.life <= 0) {
          trail.splice(i, 1);
          continue;
        }
        ctx.globalAlpha = dot.life * 0.7;
        ctx.beginPath();
        ctx.arc(dot.x, dot.y, 0.6 + dot.life * 1.6, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    };

    const tick = () => {
      draw();
      frame = requestAnimationFrame(tick);
    };

    const update = () => {
      const shouldRun = inView && !document.hidden;
      if (shouldRun && !frame) frame = requestAnimationFrame(tick);
      if (!shouldRun && frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
    };

    window.addEventListener("pointermove", (event) => {
      if (!frame) return;
      const rect = canvas.getBoundingClientRect();
      pointer.x = event.clientX - rect.left;
      pointer.y = event.clientY - rect.top;
      const inside = pointer.x >= 0 && pointer.y >= 0 && pointer.x <= width && pointer.y <= height;
      if (finePointer && event.pointerType === "mouse" && inside && trail.length < 24) {
        trail.push({ x: pointer.x + (Math.random() - 0.5) * 6, y: pointer.y + (Math.random() - 0.5) * 6, life: 1 });
      }
    }, { passive: true });

    document.documentElement.addEventListener("pointerleave", () => {
      pointer.x = -1e4;
      pointer.y = -1e4;
    });

    document.addEventListener("visibilitychange", update);
    new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      update();
    }).observe(canvas);
    new ResizeObserver(resize).observe(canvas);
    new MutationObserver(readColors).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", readColors);

    readColors();
    resize();
    update();
  };

  initReveal();
  initSnow();
})();

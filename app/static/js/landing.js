(() => {
  const root = document.querySelector("[data-landing]");
  if (!root) return;

  const html = document.documentElement;
  const FX_KEY = "hushly-landing-fx";
  const toggle = root.querySelector("[data-fx-toggle]");
  const hero = root.querySelector("[data-hero]");
  const canvas = root.querySelector("[data-snow]");
  const ctx = canvas.getContext("2d");
  const cursor = root.querySelector("[data-cursor]");
  const steps = root.querySelector("[data-steps] .hl-steps-wrap");
  const finePointer = window.matchMedia("(pointer: fine)").matches;

  const pointer = { x: -1e4, y: -1e4, vx: 0, vy: 0, active: false };
  const follower = { x: 0, y: 0 };
  const tilt = { x: 0, y: 0 };
  const sparkles = [];
  let flakes = [];
  let sprites = [];
  let width = 0;
  let height = 0;
  let sparkleColor = "";
  let frame = 0;

  const fxOn = () => html.classList.contains("hl-fx");

  // Flakes are pre-rendered soft sprites: one per depth layer, in theme colours read from CSS.
  const makeSprites = () => {
    const style = getComputedStyle(canvas);
    const core = style.color;
    const rim = style.borderTopColor;
    sparkleColor = style.outlineColor;
    sprites = [6, 10, 18].map((size) => {
      const sprite = document.createElement("canvas");
      sprite.width = sprite.height = size * 2;
      const c = sprite.getContext("2d");
      const g = c.createRadialGradient(size, size, 0, size, size, size);
      g.addColorStop(0, core);
      g.addColorStop(0.3, core);
      g.addColorStop(0.6, rim);
      g.addColorStop(1, "rgba(0,0,0,0)");
      c.fillStyle = g;
      c.fillRect(0, 0, size * 2, size * 2);
      return sprite;
    });
  };

  const makeFlake = (y) => {
    const layer = Math.random() < 0.55 ? 0 : Math.random() < 0.75 ? 1 : 2;
    return {
      layer,
      x: Math.random() * width,
      y: y ?? Math.random() * height,
      size: [2.5, 4.5, 8][layer] * (0.7 + Math.random() * 0.6),
      speed: [0.45, 0.8, 1.35][layer] * (0.7 + Math.random() * 0.6),
      sway: Math.random() * Math.PI * 2,
      alpha: [0.55, 0.8, 0.9][layer],
      pushX: 0,
      pushY: 0,
    };
  };

  const resize = () => {
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    // Mobile browsers resize the viewport while scrolling: only a width change reseeds the snow.
    const reseed = window.innerWidth !== width;
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    if (!reseed) return;
    const count = width < 640 ? 70 : Math.min(190, Math.round((width * height) / 7500));
    flakes = Array.from({ length: count }, () => makeFlake());
  };

  const drawSnow = (time) => {
    ctx.clearRect(0, 0, width, height);
    const wind = Math.sin(time / 4000) * 0.35;

    for (const flake of flakes) {
      if (pointer.active) {
        const dx = flake.x - pointer.x;
        const dy = flake.y - pointer.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 150 && dist > 0) {
          // Push away from the cursor and drag along its movement, stronger for near layers.
          const force = (1 - dist / 150) * (0.5 + flake.layer * 0.35);
          flake.pushX += (dx / dist) * force + pointer.vx * 0.02 * force;
          flake.pushY += (dy / dist) * force + pointer.vy * 0.02 * force;
        }
      }
      flake.pushX *= 0.93;
      flake.pushY *= 0.93;
      flake.sway += 0.01 + flake.layer * 0.004;
      flake.x += Math.sin(flake.sway) * (0.3 + flake.layer * 0.2) + wind * (1 + flake.layer) + flake.pushX;
      flake.y += flake.speed + flake.pushY;

      if (flake.y > height + 20) Object.assign(flake, makeFlake(-20));
      if (flake.x < -20) flake.x = width + 20;
      if (flake.x > width + 20) flake.x = -20;

      ctx.globalAlpha = flake.alpha;
      ctx.drawImage(sprites[flake.layer], flake.x - flake.size, flake.y - flake.size, flake.size * 2, flake.size * 2);
    }

    ctx.fillStyle = sparkleColor;
    for (let i = sparkles.length - 1; i >= 0; i -= 1) {
      const s = sparkles[i];
      s.life -= 0.022;
      s.x += s.vx;
      s.y += s.vy;
      s.vy += 0.03;
      if (s.life <= 0) {
        sparkles.splice(i, 1);
        continue;
      }
      // Four-point star that shrinks as it fades.
      const r = s.size * s.life;
      ctx.globalAlpha = s.life;
      ctx.beginPath();
      ctx.moveTo(s.x, s.y - r);
      ctx.quadraticCurveTo(s.x, s.y, s.x + r, s.y);
      ctx.quadraticCurveTo(s.x, s.y, s.x, s.y + r);
      ctx.quadraticCurveTo(s.x, s.y, s.x - r, s.y);
      ctx.quadraticCurveTo(s.x, s.y, s.x, s.y - r);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  };

  const updateParallax = () => {
    if (!hero || !finePointer) return;
    const rect = hero.getBoundingClientRect();
    if (rect.bottom < 0) return;
    const targetX = pointer.active ? (pointer.x / width) * 2 - 1 : 0;
    const targetY = pointer.active ? ((pointer.y - rect.top) / rect.height) * 2 - 1 : 0;
    tilt.x += (targetX - tilt.x) * 0.06;
    tilt.y += (Math.max(-1, Math.min(1, targetY)) - tilt.y) * 0.06;
    hero.style.setProperty("--mx", tilt.x.toFixed(3));
    hero.style.setProperty("--my", tilt.y.toFixed(3));
  };

  const updateCursor = () => {
    if (!finePointer) return;
    follower.x += (pointer.x - follower.x) * 0.2;
    follower.y += (pointer.y - follower.y) * 0.2;
    cursor.style.transform = `translate3d(${follower.x}px, ${follower.y}px, 0)`;
  };

  const updateSteps = () => {
    if (!steps) return;
    const rect = steps.getBoundingClientRect();
    const progress = (height * 0.85 - rect.top) / (rect.height + height * 0.35);
    steps.style.setProperty("--p", Math.max(0, Math.min(1, progress)).toFixed(3));
  };

  const tick = (time) => {
    drawSnow(time);
    updateParallax();
    updateCursor();
    updateSteps();
    pointer.vx *= 0.9;
    pointer.vy *= 0.9;
    frame = requestAnimationFrame(tick);
  };

  const run = () => {
    const shouldRun = fxOn() && !document.hidden;
    if (shouldRun && !frame) frame = requestAnimationFrame(tick);
    if (!shouldRun && frame) {
      cancelAnimationFrame(frame);
      frame = 0;
    }
    if (!fxOn()) {
      hero.style.removeProperty("--mx");
      hero.style.removeProperty("--my");
      if (steps) steps.style.removeProperty("--p");
    }
  };

  const syncToggle = () => {
    toggle.setAttribute("aria-pressed", String(fxOn()));
    toggle.setAttribute("aria-label", fxOn() ? "Выключить праздничные эффекты" : "Включить праздничные эффекты");
  };

  toggle.addEventListener("click", () => {
    html.classList.toggle("hl-fx");
    try {
      localStorage.setItem(FX_KEY, fxOn() ? "on" : "off");
    } catch (e) {}
    syncToggle();
    run();
  });

  window.addEventListener("pointermove", (event) => {
    if (!frame) return;
    pointer.vx = event.clientX - pointer.x;
    pointer.vy = event.clientY - pointer.y;
    if (!pointer.active) {
      follower.x = event.clientX;
      follower.y = event.clientY;
      pointer.vx = pointer.vy = 0;
    }
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    pointer.active = true;

    if (finePointer && event.pointerType === "mouse") {
      cursor.classList.add("is-on");
      cursor.classList.toggle("is-link", Boolean(event.target.closest("a, button")));
      const speed = Math.hypot(pointer.vx, pointer.vy);
      if (speed > 4 && sparkles.length < 60) {
        sparkles.push({
          x: pointer.x,
          y: pointer.y,
          vx: (Math.random() - 0.5) * 1.2 - pointer.vx * 0.04,
          vy: (Math.random() - 0.5) * 1.2 - pointer.vy * 0.04,
          size: 3 + Math.random() * 4,
          life: 1,
        });
      }
    }
  }, { passive: true });

  html.addEventListener("pointerleave", () => {
    pointer.active = false;
    pointer.x = pointer.y = -1e4;
    cursor.classList.remove("is-on");
  });

  // Pointer-following spotlight on bento tiles.
  root.querySelectorAll("[data-spotlight] .hl-tile").forEach((tile) => {
    tile.addEventListener("pointermove", (event) => {
      const rect = tile.getBoundingClientRect();
      tile.style.setProperty("--sx", `${event.clientX - rect.left}px`);
      tile.style.setProperty("--sy", `${event.clientY - rect.top}px`);
    });
  });

  // Sections below the fold reveal on scroll; the class is added here so content stays visible without JS.
  html.classList.add("hl-observe");
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("is-visible");
      observer.unobserve(entry.target);
    });
  }, { rootMargin: "0px 0px -10% 0px" });
  root.querySelectorAll(".hl-reveal").forEach((item) => observer.observe(item));

  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", run);
  new MutationObserver(makeSprites).observe(html, { attributes: true, attributeFilter: ["data-theme"] });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", makeSprites);

  makeSprites();
  resize();
  syncToggle();
  run();
})();

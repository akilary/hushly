(() => {
  "use strict";

  const readStorage = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };

  const writeStorage = (key, value) => {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch {
      return;
    }
  };

  const getAnnouncer = () => {
    let el = document.getElementById("hush-live-announcer");
    if (!el) {
      el = document.createElement("div");
      el.id = "hush-live-announcer";
      el.setAttribute("aria-live", "polite");
      el.setAttribute("aria-atomic", "true");
      el.className = "visually-hidden";
      document.body.append(el);
    }
    return el;
  };

  let announceTimer = null;
  const announce = (message, delayMs = 120) => {
    const announcer = getAnnouncer();
    clearTimeout(announceTimer);
    announcer.textContent = "";
    announceTimer = setTimeout(() => {
      announcer.textContent = message;
    }, delayMs);
  };

  const dismissToast = (toast) => {
    if (!toast || !toast.isConnected || toast.dataset.dismissing === "true") return;
    toast.dataset.dismissing = "true";
    toast.classList.remove("is-visible");
    toast.classList.add("is-leaving");
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setTimeout(() => {
      if (toast.isConnected) toast.remove();
    }, reduced ? 130 : 240);
  };

  const showToast = (message, tone = "info") => {
    const stack = document.getElementById("n-toast-stack");
    if (!stack || !message) return;

    const active = [...stack.children].filter((item) => !item.dataset.dismissing);
    if (active.some((item) => item.dataset.message === message && item.dataset.tone === tone)) return;
    if (active.length >= 3) {
      const replaceable = active.find((item) => item.dataset.tone !== "error");
      if (replaceable) replaceable.remove();
      else if (tone !== "error") return;
    }

    const toast = document.createElement("div");
    toast.className = "n-toast";
    toast.dataset.message = message;
    toast.dataset.tone = tone;
    toast.setAttribute("role", tone === "error" ? "alert" : "status");

    const dot = document.createElement("span");
    dot.className = "n-toast-dot";
    dot.setAttribute("aria-hidden", "true");

    const text = document.createElement("span");
    text.className = "flex-1";
    text.textContent = message;

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "n-toast-close";
    closeBtn.setAttribute("aria-label", "Закрыть уведомление");
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", () => dismissToast(toast));

    toast.append(dot, text, closeBtn);
    stack.append(toast);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!toast.dataset.dismissing) toast.classList.add("is-visible");
    }));

    if (tone !== "error") {
      let timer;
      const resume = () => {
        clearTimeout(timer);
        if (!toast.matches(":hover, :focus-within")) {
          timer = setTimeout(() => dismissToast(toast), tone === "success" ? 4000 : 5000);
        }
      };
      toast.addEventListener("mouseenter", () => clearTimeout(timer));
      toast.addEventListener("focusin", () => clearTimeout(timer));
      toast.addEventListener("mouseleave", resume);
      toast.addEventListener("focusout", () => requestAnimationFrame(resume));
      resume();
    }
  };

  const showFlashToasts = () => {
    document.querySelectorAll("[data-flash-toast]").forEach((flash) => {
      const message = flash.textContent.trim();
      const tone = flash.dataset.flashToast === "success" ? "success" : "info";
      flash.remove();
      showToast(message, tone);
    });
  };

  const THEME_KEY = "hushly-color-scheme";
  const darkMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  const getStoredScheme = () => {
    const v = readStorage(THEME_KEY);
    return v === "light" || v === "dark" ? v : null;
  };

  const getSystemScheme = () => (darkMedia && darkMedia.matches ? "dark" : "light");
  const getEffectiveScheme = () => getStoredScheme() || getSystemScheme();

  const applyTheme = (storedScheme) => {
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute("content", storedScheme || "light dark");

    const effective = storedScheme || getSystemScheme();
    document.documentElement.setAttribute(
      "data-theme",
      effective === "dark" ? "hushly-dark" : "hushly-light"
    );

    const activeSetting = storedScheme || "system";
    document.querySelectorAll("[data-theme-set]").forEach((btn) => {
      btn.setAttribute(
        "aria-pressed",
        btn.getAttribute("data-theme-set") === activeSetting ? "true" : "false"
      );
    });

    document.querySelectorAll("[data-system-scheme-label]").forEach((el) => {
      el.textContent = getSystemScheme() === "dark" ? "сейчас тёмная" : "сейчас светлая";
    });
  };

  const setThemePreference = (mode) => {
    const nextStored = mode === "light" || mode === "dark" ? mode : null;
    writeStorage(THEME_KEY, nextStored);
    applyTheme(nextStored);
  };

  const toggleLightDark = () => {
    const target = getEffectiveScheme() === "dark" ? "light" : "dark";
    if (target === getSystemScheme()) setThemePreference("system");
    else setThemePreference(target);
    const msg = target === "dark" ? "Включена тёмная тема" : "Включена светлая тема";
    announce(msg);
  };

  if (darkMedia && darkMedia.addEventListener) {
    darkMedia.addEventListener("change", () => applyTheme(getStoredScheme()));
  }

  window.addEventListener("storage", (event) => {
    if (event.key === THEME_KEY) applyTheme(getStoredScheme());
  });

  const SIDEBAR_KEY = "hushly-sidebar-collapsed";

  const applySidebarState = (collapsed) => {
    if (collapsed) {
      document.documentElement.setAttribute("data-sidebar-collapsed", "true");
    } else {
      document.documentElement.removeAttribute("data-sidebar-collapsed");
    }
    document.querySelectorAll("[data-sidebar-toggle]").forEach((btn) => {
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      const label = collapsed ? "Развернуть" : "Свернуть";
      btn.setAttribute("aria-label", `${label} боковую панель`);
      btn.dataset.tooltip = `${label} панель`;
    });
  };

  const toggleSidebar = () => {
    const nextCollapsed =
      document.documentElement.getAttribute("data-sidebar-collapsed") !== "true";
    writeStorage(SIDEBAR_KEY, nextCollapsed ? "1" : null);
    applySidebarState(nextCollapsed);
    announce(nextCollapsed ? "Боковая панель свернута." : "Боковая панель развернута.");
  };

  const getCsrfToken = () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  };

  document.addEventListener("htmx:configRequest", (event) => {
    const verb = (event.detail.verb || "get").toLowerCase();
    if (verb !== "get" && verb !== "head" && verb !== "options") {
      const token = getCsrfToken();
      if (token) event.detail.headers["X-CSRFToken"] = token;
    }
  });

  document.addEventListener("htmx:beforeSwap", (event) => {
    // По умолчанию HTMX не вставляет ответы 4xx, но формы возвращают фрагменты с 409/422
    const status = event.detail.xhr ? event.detail.xhr.status : 0;
    if (status === 409 || status === 422) {
      event.detail.shouldSwap = true;
      event.detail.isError = false;
    }
  });

  document.addEventListener("htmx:responseError", (event) => {
    const xhr = event.detail.xhr;
    if (!xhr) return;
    if (xhr.status === 401) {
      const redirectUrl = xhr.getResponseHeader("HX-Redirect");
      if (redirectUrl && redirectUrl.startsWith("/") && !redirectUrl.startsWith("//")) {
        window.location.assign(redirectUrl);
        return;
      }
    }
    if (event.detail.elt?.id === "chat-poll") {
      if (xhr.status === 404) {
        event.detail.elt.remove();
        showToast("Переписка недоступна. Откройте страницу группы заново.", "error");
      }
      return;
    }
    showToast("Не удалось выполнить запрос. Повторите попытку.", "error");
  });

  const initDatepickers = (root = document) => {
    if (typeof window.flatpickr !== "function") return;
    const ruLocale =
      window.flatpickr.l10ns && window.flatpickr.l10ns.ru ? window.flatpickr.l10ns.ru : "default";

    root.querySelectorAll('[data-datepicker="datetime"]').forEach((input) => {
      if (input._flatpickr) return;

      const endSelector = input.getAttribute("data-date-end");
      const picker = window.flatpickr(input, {
        locale: ruLocale,
        monthSelectorType: "static",
        enableTime: true,
        time_24hr: true,
        dateFormat: "Y-m-d\\TH:i",
        altInput: true,
        altFormat: "d.m.Y, H:i",
        altInputClass: "n-input n-date-input",
        disableMobile: true,
        allowInput: false,
        // Стандартный расчёт Flatpickr игнорирует padding/border календаря, поэтому берём реальный offsetHeight
        position: (instance, customEl) => {
          const target = customEl || instance._positionElement;
          const cal = instance.calendarContainer;
          if (!target || !cal) return;

          const rect = target.getBoundingClientRect();
          const calH = cal.offsetHeight;
          const calW = cal.offsetWidth;
          const gap = 8;
          const safeTop = 12;
          const safeBottom = 16;
          const spaceAbove = rect.top - safeTop;
          const spaceBelow = window.innerHeight - rect.bottom - safeBottom;

          const openAbove =
            spaceAbove >= calH + gap ||
            (spaceBelow < calH + gap && spaceAbove >= spaceBelow);

          let topViewport = openAbove ? rect.top - calH - gap : rect.bottom + gap;
          const maxTop = Math.max(safeTop, window.innerHeight - calH - safeBottom);
          topViewport = Math.min(Math.max(topViewport, safeTop), maxTop);

          let leftViewport = rect.left;
          const maxLeft = Math.max(12, window.innerWidth - calW - 12);
          leftViewport = Math.min(Math.max(leftViewport, 12), maxLeft);

          cal.style.top = `${Math.round(window.scrollY + topViewport)}px`;
          cal.style.left = `${Math.round(window.scrollX + leftViewport)}px`;
          cal.style.right = "auto";
        },
        onReady: (_selectedDates, _dateStr, instance) => {
          if (instance.altInput) {
            instance.altInput.placeholder = input.getAttribute("placeholder") || "Выберите дату и время";
            const described = input.getAttribute("aria-describedby");
            if (described) instance.altInput.setAttribute("aria-describedby", described);
            if (input.hasAttribute("required")) instance.altInput.setAttribute("aria-required", "true");
          }
        },
        onChange: (selectedDates) => {
          if (endSelector && selectedDates[0]) {
            const endEl = document.querySelector(endSelector);
            if (endEl && endEl._flatpickr) {
              endEl._flatpickr.set("minDate", selectedDates[0]);
            }
          }
          syncControlAria(input, false);
        },
      });

      if (input.id && picker.altInput) {
        const label = document.querySelector(`label[for="${CSS.escape(input.id)}"]`);
        if (label) {
          label.addEventListener("click", (e) => {
            e.preventDefault();
            picker.open();
            picker.altInput.focus();
          });
        }
      }
    });
  };

  const initSteppers = (root = document) => {
    root.querySelectorAll("[data-stepper]").forEach((wrap) => {
      if (wrap.dataset.stepperReady === "true") return;
      wrap.dataset.stepperReady = "true";

      const input = wrap.querySelector("input");
      const decBtn = wrap.querySelector("[data-stepper-dec]");
      const incBtn = wrap.querySelector("[data-stepper-inc]");
      const fieldBox = wrap.closest(".n-field");
      const presetBtns = fieldBox ? fieldBox.querySelectorAll("[data-stepper-preset]") : [];
      if (!input) return;

      const parseCents = (value) => {
        const trimmed = value.trim();
        if (!/^(?:[0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[.,][0-9]{1,2})?$/.test(trimmed)) {
          return null;
        }
        const [whole, fraction = ""] = trimmed.replace(/[ \u00a0\u202f]/g, "").split(/[.,]/);
        return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
      };
      const min = parseCents(wrap.dataset.min);
      const max = parseCents(wrap.dataset.max);
      const step = parseCents(wrap.dataset.step);
      const sync = () => {
        const cents = parseCents(input.value);
        const valid = cents !== null && cents >= min && cents <= max;
        input.setCustomValidity(!input.value || valid ? "" : "Введите сумму от 0,01 до 9 999 999 999,99 ₸.");
        decBtn.disabled = input.disabled || !valid || cents <= min;
        incBtn.disabled = input.disabled || Boolean(input.value) && (!valid || cents >= max);
        presetBtns.forEach((btn) => {
          btn.setAttribute("aria-pressed", String(parseCents(btn.dataset.stepperPreset) === cents));
        });
      };
      const applyValue = (cents) => {
        const clamped = Math.max(min, Math.min(max, cents));
        input.value = clamped % 100 ? (clamped / 100).toFixed(2) : String(clamped / 100);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      };

      input.addEventListener("input", sync);
      decBtn.addEventListener("click", () => applyValue(parseCents(input.value) - step));
      incBtn.addEventListener("click", () => applyValue((parseCents(input.value) || 0) + step));
      presetBtns.forEach((btn) => {
        btn.addEventListener("click", () => applyValue(parseCents(btn.dataset.stepperPreset)));
      });
      sync();
    });
  };

  // Как len() на сервере: кодовые точки после strip. maxlength считает UTF-16 и режет эмодзи вдвое раньше
  const countChars = (field) => [...field.value.trim()].length;

  const initCharLimits = (root = document) => {
    root.querySelectorAll("[data-max-chars]").forEach((field) => {
      if (field.dataset.limitBound === "true") return;
      field.dataset.limitBound = "true";

      const max = Number(field.dataset.maxChars);
      const check = () => {
        field.setCustomValidity(countChars(field) > max ? `Не больше ${max} символов.` : "");
      };

      field.addEventListener("input", check);
      if (field.form) field.form.addEventListener("reset", () => setTimeout(check));
      check();
    });
  };

  const initCharCounters = (root = document) => {
    root.querySelectorAll("[data-char-count]").forEach((badge) => {
      const targetId = badge.getAttribute("data-char-count");
      const field = targetId ? document.getElementById(targetId) : null;
      if (!field || field.dataset.counterBound === "true") return;
      field.dataset.counterBound = "true";

      const max = parseInt(field.dataset.maxChars || field.getAttribute("maxlength") || "0", 10);
      if (!max) return;

      const update = () => {
        const len = field.dataset.maxChars ? countChars(field) : field.value.length;
        badge.textContent = `${len} / ${max}`;
        if (len >= max) badge.setAttribute("data-state", "limit");
        else if (len >= Math.floor(max * 0.85)) badge.setAttribute("data-state", "warn");
        else badge.removeAttribute("data-state");
      };

      field.addEventListener("input", update);
      if (field.form) {
        field.form.addEventListener("reset", () => setTimeout(update));
      }
      update();
    });
  };

  const initPasswordStrength = (root = document) => {
    root.querySelectorAll("[data-password-strength]").forEach((meter) => {
      if (meter.dataset.strengthBound === "true") return;
      meter.dataset.strengthBound = "true";

      const selector = meter.getAttribute("data-password-strength");
      const input = selector ? document.querySelector(selector) : null;
      if (!input) return;

      const bars = meter.querySelectorAll(".n-pw-bar");
      const labelEl = meter.querySelector("[data-pw-label]");
      const ruleLen = meter.querySelector('[data-pw-rule="len"]');
      const ruleCase = meter.querySelector('[data-pw-rule="case"]');
      const ruleNum = meter.querySelector('[data-pw-rule="num"]');

      const labels = ["Не задан", "Слабый", "Средний", "Хороший", "Надёжный"];

      const update = () => {
        const val = input.value || "";
        const hasLen = val.length >= 8;
        const hasCase = /[a-zа-яё]/.test(val) && /[A-ZА-ЯЁ]/.test(val);
        const hasNumOrSym = /[\d\W_]/.test(val);

        let score = 0;
        if (val.length > 0) {
          score = 1;
          if (hasLen) score += 1;
          if (hasLen && (hasCase || hasNumOrSym)) score += 1;
          if (hasLen && hasCase && hasNumOrSym) score = 4;
        }

        bars.forEach((bar, idx) => {
          if (idx < score) bar.setAttribute("data-level", String(score));
          else bar.removeAttribute("data-level");
        });

        if (labelEl) labelEl.textContent = labels[score] || "";
        if (ruleLen) ruleLen.setAttribute("data-met", hasLen ? "true" : "false");
        if (ruleCase) ruleCase.setAttribute("data-met", hasCase ? "true" : "false");
        if (ruleNum) ruleNum.setAttribute("data-met", hasNumOrSym ? "true" : "false");
      };

      input.addEventListener("input", update);
      update();
    });
  };

  const supportsUserInvalid = typeof CSS !== "undefined" && CSS.supports("selector(:user-invalid)");
  const dirtyMap = new WeakMap();
  const flaggedByScript = new WeakSet();
  const announcedFields = new WeakSet();

  const linkErrorDescription = (el, shown) => {
    const errorId = el.dataset.error;
    if (!errorId) return;
    const ids = (el.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter((id) => id && id !== errorId);
    if (shown) ids.push(errorId);
    if (ids.length > 0) el.setAttribute("aria-describedby", ids.join(" "));
    else el.removeAttribute("aria-describedby");
  };

  const getSpokenText = (node) => {
    const clone = node.cloneNode(true);
    clone.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove());
    return clone.textContent.replace(/\s+/g, " ").trim();
  };

  const announceFieldError = (el) => {
    const errorEl = el.dataset.error ? document.getElementById(el.dataset.error) : null;
    if (!errorEl) return;
    const labelEl = el.labels && el.labels[0];
    const prefix = labelEl ? `${getSpokenText(labelEl)}: ` : "";
    announce(prefix + getSpokenText(errorEl), 450);
  };

  const syncControlAria = (el, shouldAnnounce = false) => {
    if (!el || !el.matches || !el.matches("input, select, textarea")) return;
    if (el.type === "hidden" || el.type === "submit" || el.type === "button") return;

    const isInvalid = supportsUserInvalid
      ? el.matches(":user-invalid")
      : el.classList.contains("user-invalid-fallback");

    if (isInvalid) {
      if (shouldAnnounce && !announcedFields.has(el)) {
        announceFieldError(el);
        announcedFields.add(el);
      }
      el.setAttribute("aria-invalid", "true");
      linkErrorDescription(el, true);
      flaggedByScript.add(el);
    } else if (flaggedByScript.has(el) || el.getAttribute("aria-invalid") !== "true") {
      el.setAttribute("aria-invalid", "false");
      linkErrorDescription(el, false);
      flaggedByScript.delete(el);
      announcedFields.delete(el);
    }
  };

  const initFormControls = (root = document) => {
    root.querySelectorAll("input, select, textarea").forEach((el) => {
      if (el.type === "hidden" || el.type === "submit" || el.type === "button") return;
      if (!el.hasAttribute("aria-invalid")) el.setAttribute("aria-invalid", "false");
    });
  };

  const handleFallbackValidation = (event) => {
    if (supportsUserInvalid) return;
    const el = event.target;
    if (!el || !el.checkValidity) return;

    if (event.type === "invalid") {
      dirtyMap.set(el, { interacted: true, blurred: true });
      el.classList.toggle("user-invalid-fallback", !el.validity.valid);
      return;
    }

    const state = dirtyMap.get(el) || { interacted: false, blurred: false };
    if (event.type === "input" || event.type === "change") {
      state.interacted = true;
      dirtyMap.set(el, state);
      if (state.blurred) el.classList.toggle("user-invalid-fallback", !el.validity.valid);
    } else if (event.type === "blur") {
      state.blurred = true;
      dirtyMap.set(el, state);
      if (state.interacted) el.classList.toggle("user-invalid-fallback", !el.validity.valid);
    }
  };

  document.addEventListener("blur", (e) => {
    handleFallbackValidation(e);
    syncControlAria(e.target, true);
  }, true);

  document.addEventListener("input", (e) => {
    const el = e.target;
    if (el && el.matches && el.matches("input, select, textarea")) {
      if (el.dataset.serverInvalid === "true") {
        delete el.dataset.serverInvalid;
        flaggedByScript.add(el);
        const errorEl = el.dataset.error ? document.getElementById(el.dataset.error) : null;
        if (errorEl) errorEl.removeAttribute("data-server-error");
      }
    }
    handleFallbackValidation(e);
    syncControlAria(el, false);
  });

  document.addEventListener("change", (e) => {
    handleFallbackValidation(e);
    syncControlAria(e.target, true);
  }, true);

  document.addEventListener("invalid", (e) => {
    handleFallbackValidation(e);
    announcedFields.add(e.target);
    syncControlAria(e.target, false);
  }, true);

  document.addEventListener("reset", (e) => {
    const form = e.target;
    if (!form || !form.elements) return;
    setTimeout(() => {
      for (const el of form.elements) {
        dirtyMap.delete(el);
        el.classList.remove("user-invalid-fallback");
        flaggedByScript.add(el);
        syncControlAria(el, false);
      }
    });
  }, true);

  const initMobileDrawer = () => {
    const drawer = document.getElementById("mobile-nav-dialog");
    const openBtn = document.getElementById("mobile-nav-open");
    if (!drawer || !openBtn) return;

    const scroller = drawer.querySelector(".n-drawer-scroller");
    const sheet = drawer.querySelector(".n-drawer-sheet");
    const closeBtn = drawer.querySelector("[data-drawer-close]");
    if (!scroller || !sheet) return;

    const openDrawer = async () => {
      if (drawer.open) return;
      drawer.showModal();

      if (!CSS.supports("scroll-initial-target", "nearest")) {
        scroller.scrollTo({ left: scroller.offsetWidth, behavior: "instant" });
        await new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(resolve))
        );
      }
      scroller.scrollTo({ left: 0, behavior: "auto" });
      openBtn.setAttribute("aria-expanded", "true");
    };

    const closeDrawer = () => {
      if (!drawer.open) return;
      const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reducedMotion) {
        drawer.close();
        openBtn.setAttribute("aria-expanded", "false");
        return;
      }
      scroller.scrollTo({ left: scroller.offsetWidth, behavior: "auto" });
    };

    if (!CSS.supports("animation-timeline: scroll()")) {
      scroller.addEventListener("scroll", () => {
        const width = sheet.offsetWidth || 1;
        const ratio = Math.max(0, Math.min(1, 1 - scroller.scrollLeft / width));
        drawer.style.setProperty("--drawer-backdrop", String(ratio));
      }, { passive: true });
    }

    const visibleThreshold = 0.02;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!drawer.open) return;
        const entry = entries[entries.length - 1];
        if (entry.intersectionRatio < visibleThreshold) {
          drawer.close();
          openBtn.setAttribute("aria-expanded", "false");
        } else if (entry.intersectionRatio >= 0.99) {
          openBtn.setAttribute("aria-expanded", "true");
        }
      },
      { root: drawer, threshold: [visibleThreshold, 0.99] }
    );
    observer.observe(sheet);

    openBtn.addEventListener("click", openDrawer);
    if (closeBtn) closeBtn.addEventListener("click", closeDrawer);

    drawer.addEventListener("click", (event) => {
      if (!sheet.contains(event.target)) closeDrawer();
    });

    drawer.addEventListener("cancel", (event) => {
      if (event.cancelable) {
        event.preventDefault();
        closeDrawer();
      }
    });

    drawer.addEventListener("close", () => {
      openBtn.setAttribute("aria-expanded", "false");
    });
  };

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-sidebar-toggle]")) {
      toggleSidebar();
      hideTooltip();
      return;
    }

    if (event.target.closest("[data-theme-toggle]")) {
      toggleLightDark();
      return;
    }

    const themeBtn = event.target.closest("[data-theme-set]");
    if (themeBtn) {
      const mode = themeBtn.getAttribute("data-theme-set");
      setThemePreference(mode);
      const labels = {
        light: "Выбрана светлая тема",
        dark: "Выбрана тёмная тема",
        system: "Тема следует системным настройкам",
      };
      const msg = labels[mode] || "Тема обновлена";
      announce(msg);
      return;
    }

    const pwToggle = event.target.closest("[data-password-toggle]");
    if (pwToggle) {
      const targetId = pwToggle.getAttribute("data-password-toggle");
      const input = targetId ? document.getElementById(targetId) : null;
      if (input) {
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        pwToggle.setAttribute("aria-pressed", show ? "true" : "false");
        const label = show ? "Скрыть пароль" : "Показать пароль";
        pwToggle.setAttribute("aria-label", label);
        pwToggle.dataset.tooltip = label;
        const eyeOn = pwToggle.querySelector("[data-eye-on]");
        const eyeOff = pwToggle.querySelector("[data-eye-off]");
        if (eyeOn) eyeOn.classList.toggle("hidden", show);
        if (eyeOff) eyeOff.classList.toggle("hidden", !show);
      }
      return;
    }

    const dialogTrigger = event.target.closest("[data-dialog-open]");
    if (dialogTrigger) {
      const dialogId = dialogTrigger.getAttribute("data-dialog-open");
      const dialog = dialogId ? document.getElementById(dialogId) : null;
      if (dialog && typeof dialog.showModal === "function") dialog.showModal();
      return;
    }

    const dialogClose = event.target.closest("[data-dialog-close]");
    if (dialogClose) {
      const dialog = dialogClose.closest("dialog");
      if (dialog) dialog.close("cancel");
      return;
    }

    if (event.target instanceof HTMLDialogElement && event.target.classList.contains("n-modal")) {
      event.target.close("cancel");
      return;
    }

    const copyBtn = event.target.closest("[data-copy-target]");
    if (copyBtn) {
      const targetId = copyBtn.getAttribute("data-copy-target");
      const source = targetId ? document.getElementById(targetId) : null;
      const value = source
        ? ("value" in source ? source.value : source.textContent || "").trim()
        : "";

      if (!value) {
        showToast("Ссылка пока не сформирована", "info");
        announce("Ссылка пока не сформирована — копировать нечего.");
        return;
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(
          () => {
            const labelEl = copyBtn.querySelector("[data-copy-label]");
            const original = labelEl ? labelEl.textContent : "";
            if (labelEl) labelEl.textContent = "Скопировано";
            showToast("Ссылка скопирована в буфер обмена", "success");
            announce("Ссылка скопирована в буфер обмена.");
            setTimeout(() => {
              if (labelEl && original) labelEl.textContent = original;
            }, 2000);
          },
          () => showToast("Не удалось скопировать ссылку", "error")
        );
      }
      return;
    }

    const dismissBtn = event.target.closest("[data-dismiss-alert]");
    if (dismissBtn) {
      const alertBox = dismissBtn.closest(".n-alert");
      if (alertBox) alertBox.remove();
    }
  });

  document.addEventListener("keydown", (event) => {
    const field = event.target.closest("[data-ime-submit]");
    if (!field) return;
    if (event.isComposing || event.keyCode === 229) return; // не отправляем форму во время ввода IME
    if (event.key === "Enter" && !event.shiftKey) {
      const form = field.closest("form");
      if (form && !field.disabled) {
        event.preventDefault();
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else form.submit();
      }
    }
  });

  const getChatFeed = () => document.querySelector("[data-chat-feed]");
  let chatFromEnd = null;

  const scrollChatToEnd = () => {
    const feed = getChatFeed();
    if (feed) feed.scrollTop = feed.scrollHeight;
  };

  // Расстояние от конца сохраняется: подгрузка истории не сдвигает вид, новые сообщения ведут вниз только стоящего внизу
  document.addEventListener("htmx:beforeSwap", (event) => {
    const feed = getChatFeed();
    const target = event.detail.target;
    chatFromEnd = null;
    if (!feed || !feed.contains(target)) return;
    const fromEnd = feed.scrollHeight - feed.scrollTop;
    if (target.id === "chat-older") chatFromEnd = fromEnd;
    else if (fromEnd - feed.clientHeight < 80) chatFromEnd = feed.clientHeight;
  });

  document.addEventListener("htmx:afterSwap", () => {
    const feed = getChatFeed();
    if (feed && chatFromEnd !== null) feed.scrollTop = feed.scrollHeight - chatFromEnd;
  });

  document.addEventListener("chat:sent", scrollChatToEnd);

  const pendingRequests = new Map();
  const busyControls = new Map();

  const markBusy = (control) => {
    if (!control) return;
    busyControls.set(control, control.getAttribute("aria-disabled"));
    control.classList.add("n-request-control");
    control.setAttribute("aria-busy", "true");
    control.setAttribute("aria-disabled", "true");
  };

  const clearBusy = (control) => {
    if (!busyControls.has(control)) return;
    const previous = busyControls.get(control);
    if (previous === null) control.removeAttribute("aria-disabled");
    else control.setAttribute("aria-disabled", previous);
    control.removeAttribute("aria-busy");
    busyControls.delete(control);
  };

  const nativeForms = new Set();
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.method.toLowerCase() !== "post" || form.hasAttribute("hx-post")) return;
    if (nativeForms.has(form)) {
      event.preventDefault();
      return;
    }
    if (event.defaultPrevented) return;
    nativeForms.add(form);
    form.setAttribute("aria-busy", "true");
    markBusy(event.submitter || form.querySelector('button[type="submit"]'));
  });

  document.addEventListener("click", (event) => {
    if (event.target.closest('.n-request-control[aria-busy="true"]')) event.preventDefault();
  }, true);

  document.addEventListener("htmx:beforeRequest", (event) => {
    const { elt, target, xhr, requestConfig } = event.detail;
    const isWrite = requestConfig.verb.toLowerCase() !== "get";
    if (elt.id === "chat-poll" || (!isWrite && !elt.matches("button"))) return;
    const key = isWrite ? target : elt;
    if ([...pendingRequests.values()].some((request) => request.key === key)) {
      event.preventDefault();
      return;
    }
    const button = elt.matches("button") ? elt : elt.querySelector('button[type="submit"]');
    elt.setAttribute("aria-busy", "true");
    markBusy(button);
    pendingRequests.set(xhr, { key, elt, button });
  });

  const finishRequest = (event) => {
    const request = pendingRequests.get(event.detail.xhr);
    if (!request) return;
    request.elt.removeAttribute("aria-busy");
    clearBusy(request.button);
    pendingRequests.delete(event.detail.xhr);
  };

  for (const name of ["afterRequest", "sendAbort", "timeout", "sendError"]) {
    document.addEventListener(`htmx:${name}`, finishRequest);
  }

  for (const name of ["sendError", "timeout"]) {
    document.addEventListener(`htmx:${name}`, (event) => {
      if (event.detail.elt?.id === "chat-poll") return;
      const message = event.detail.elt?.id === "chat-composer"
        ? "Не удалось отправить сообщение. Проверьте соединение и повторите."
        : "Не удалось выполнить запрос. Проверьте соединение и повторите.";
      showToast(message, "error");
    });
  }

  window.addEventListener("pageshow", () => {
    for (const form of nativeForms) form.removeAttribute("aria-busy");
    nativeForms.clear();
    for (const control of busyControls.keys()) clearBusy(control);
    pendingRequests.clear();
  });

  const tooltipTrigger = "[data-tooltip], [data-side-tooltip]";
  let tooltipOwner;
  let tooltip;

  const hideTooltip = () => {
    tooltip?.remove();
    tooltip = tooltipOwner = null;
  };

  const showTooltip = (owner) => {
    const collapsed = document.documentElement.dataset.sidebarCollapsed === "true";
    const sidebarLabel = collapsed && owner.closest("#desktop-sidebar") ? owner.dataset.sideTooltip : "";
    const label = owner.dataset.tooltip || sidebarLabel;
    if (!label || tooltipOwner === owner) return;
    hideTooltip();
    tooltipOwner = owner;
    tooltip = document.createElement("span");
    tooltip.className = "n-tooltip";
    tooltip.setAttribute("aria-hidden", "true");
    tooltip.textContent = label;
    (owner.closest("dialog[open]") || document.body).append(tooltip);
    const rect = owner.getBoundingClientRect();
    const tip = tooltip.getBoundingClientRect();
    const right = rect.right + 8;
    const left = sidebarLabel ? right : rect.left + (rect.width - tip.width) / 2;
    const top = sidebarLabel ? rect.top + (rect.height - tip.height) / 2 : rect.bottom + 8;
    tooltip.style.left = `${Math.max(8, Math.min(left, innerWidth - tip.width - 8))}px`;
    tooltip.style.top = `${top + tip.height < innerHeight - 8 ? top : rect.top - tip.height - 8}px`;
  };

  document.addEventListener("focusin", (event) => {
    const owner = event.target.closest(tooltipTrigger);
    if (owner) showTooltip(owner);
  });
  document.addEventListener("focusout", hideTooltip);
  document.addEventListener("pointerover", (event) => {
    if (event.pointerType === "touch") return;
    const owner = event.target.closest(tooltipTrigger);
    if (owner) showTooltip(owner);
  });
  document.addEventListener("pointerout", (event) => {
    if (tooltipOwner?.contains(event.target) && !tooltipOwner.contains(event.relatedTarget)) hideTooltip();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideTooltip();
  });
  window.addEventListener("resize", hideTooltip);
  document.addEventListener("scroll", hideTooltip, true);

  const initAll = (root = document) => {
    initFormControls(root);
    initSteppers(root);
    initDatepickers(root);
    initCharLimits(root);
    initCharCounters(root);
    initPasswordStrength(root);
  };

  document.addEventListener("DOMContentLoaded", () => {
    applyTheme(getStoredScheme());
    applySidebarState(readStorage(SIDEBAR_KEY) === "1");
    initAll(document);
    showFlashToasts();
    initMobileDrawer();
    scrollChatToEnd();
  });

  // При outerHTML detail.target — уже удаленный элемент, поэтому поля нового фрагмента ищутся во всем документе
  document.addEventListener("htmx:afterSwap", () => initAll(document));
})();

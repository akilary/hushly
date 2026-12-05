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

  const showToast = (message, tone = "info", durationMs = 2000) => {
    let stack = document.getElementById("n-toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "n-toast-stack";
      stack.className = "n-toast-stack";
      stack.setAttribute("aria-live", "polite");
      document.body.append(stack);
    }

    while (stack.children.length >= 3) {
      stack.firstElementChild.remove();
    }

    const toast = document.createElement("div");
    toast.className = "n-toast";
    toast.setAttribute("role", "status");

    const dot = document.createElement("span");
    dot.setAttribute("aria-hidden", "true");
    dot.style.width = "8px";
    dot.style.height = "8px";
    dot.style.borderRadius = "9999px";
    dot.style.flexShrink = "0";
    dot.style.backgroundColor =
      tone === "success" ? "#1aae39" : tone === "error" ? "var(--error-border)" : "var(--accent-primary)";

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

    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (toast.isConnected && toast.dataset.dismissing !== "true") {
          toast.classList.add("is-visible");
        }
      });
    });

    setTimeout(() => dismissToast(toast), durationMs);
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
    showToast(msg, "info");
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
    showToast("Не удалось выполнить запрос. Повторите попытку.", "error");
    announce("Не удалось выполнить запрос. Повторите попытку позже.");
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

      const rawStep = Number.parseFloat(wrap.getAttribute("data-step") || "1000");
      const step = Number.isFinite(rawStep) && rawStep > 0 ? rawStep : 1000;
      const rawMin = Number.parseFloat(wrap.getAttribute("data-min") || "0.01");
      const minVal = Number.isFinite(rawMin) ? Math.max(0.01, rawMin) : 0.01;
      const rawMax = Number.parseFloat(wrap.getAttribute("data-max") || "9999999999.99");
      const maxVal = Number.isFinite(rawMax) ? rawMax : 9999999999.99;

      const formatBudgetValue = (num) => {
        const rounded = Math.round(num * 100) / 100;
        return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(2).replace(/0$/, "");
      };

      const syncPresets = () => {
        const currentStr = input.value.trim();
        presetBtns.forEach((btn) => {
          btn.setAttribute(
            "aria-pressed",
            btn.getAttribute("data-stepper-preset") === currentStr ? "true" : "false"
          );
        });
      };

      const applyValue = (nextVal, notifyToast = false) => {
        const clamped = Math.max(minVal, Math.min(maxVal, nextVal));
        const valueStr = formatBudgetValue(clamped);
        input.value = valueStr;
        syncPresets();
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
        if (notifyToast) {
          const [intPart, fracPart] = valueStr.split(".");
          const formatted =
            intPart.replace(/\B(?=(\d{3})+(?!\d))/g, " ") + (fracPart ? `.${fracPart}` : "");
          showToast(`Бюджет установлен: ${formatted} KZT`, "info");
        }
      };

      input.addEventListener("keydown", (event) => {
        if (["e", "E", "+", "-"].includes(event.key)) event.preventDefault();
      });

      input.addEventListener("input", () => {
        const normalized = input.value.replace(",", ".");
        const match = normalized.match(/^\d*(?:\.\d{0,2})?/);
        const sanitized = match ? match[0] : "";
        if (input.value !== sanitized) input.value = sanitized;
        syncPresets();
      });

      if (decBtn) {
        decBtn.addEventListener("click", () => {
          const current = Number.parseFloat(input.value);
          applyValue((Number.isFinite(current) ? current : 0) - step);
        });
      }

      if (incBtn) {
        incBtn.addEventListener("click", () => {
          const current = Number.parseFloat(input.value);
          applyValue((Number.isFinite(current) ? current : 0) + step);
        });
      }

      presetBtns.forEach((btn) => {
        btn.addEventListener("click", () => {
          const presetVal = Number.parseFloat(btn.getAttribute("data-stepper-preset") || "0");
          if (Number.isFinite(presetVal)) applyValue(presetVal, true);
        });
      });

      syncPresets();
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
      showToast(msg, "info");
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
        pwToggle.setAttribute("aria-label", show ? "Скрыть пароль" : "Показать пароль");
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

  // Только отправка: неудачный опрос повторится сам
  document.addEventListener("htmx:sendError", (event) => {
    if (event.detail.elt.id !== "chat-composer") return;
    const message = "Не удалось отправить сообщение. Проверьте соединение и повторите.";
    showToast(message, "error");
    announce(message);
  });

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
    initMobileDrawer();
    scrollChatToEnd();
  });

  // При outerHTML detail.target — уже удаленный элемент, поэтому поля нового фрагмента ищутся во всем документе
  document.addEventListener("htmx:afterSwap", () => initAll(document));
})();

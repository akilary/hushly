from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tests.preview.app import PREVIEW_CSRF_TOKEN, create_preview_app  # noqa: E402

ROUTES = [
    "/",
    "/login",
    "/register",
    "/profile",
    "/groups",
    "/groups/new",
    "/groups/empty",
    "/join/empty",
    "/wishlist",
    "/recipient",
    "/chat",
    "/progress",
    "/notifications",
]


class PreviewTemplatesTest(unittest.TestCase):
    """Проверяет рендер экранов, ссылки, статику и HTMX-контракт в preview"""

    @classmethod
    def setUpClass(cls) -> None:
        """Создаёт клиент предпросмотра один раз для набора тестов"""
        cls.app = create_preview_app()
        cls.client = cls.app.test_client()

    def test_no_temporary_preview_templates_remain(self) -> None:
        """Проверяет отсутствие временной папки preview-шаблонов"""
        self.assertFalse((ROOT_DIR / "tests" / "preview" / "templates").exists())

    def test_all_screens_render_200_with_k5_and_semantics(self) -> None:
        """Проверяет рендер всех экранов 200, контракт K5 и семантику разметки"""
        for route in ROUTES:
            with self.subTest(route=route):
                resp = self.client.get(route)
                self.assertEqual(resp.status_code, 200)
                html = resp.get_data(as_text=True)

                self.assertIn(f'<meta name="csrf-token" content="{PREVIEW_CSRF_TOKEN}">', html)
                self.assertIn("/static/css/app.css", html)
                self.assertIn("/static/vendor/htmx.min.js", html)
                self.assertIn("/static/vendor/flatpickr/flatpickr.min.js", html)
                self.assertIn("/static/vendor/flatpickr/ru.js", html)
                self.assertIn("/static/js/app.js", html)
                self.assertNotIn("https://cdn", html)
                self.assertNotIn("http://cdn", html)
                self.assertNotIn("unpkg.com", html)
                self.assertNotIn("jsdelivr.net", html)
                self.assertNotIn("fonts.googleapis.com", html)

                self.assertIn('<html lang="ru">', html)
                self.assertIn('<meta name="color-scheme" content="light dark">', html)
                self.assertIn("<header", html)
                self.assertIn("<nav", html)
                self.assertIn('<main id="main-content"', html)
                self.assertIn("<footer", html)
                self.assertEqual(len(re.findall(r"<h1\b", html)), 1)

                self.assertNotRegex(html, r"\sonclick=")
                self.assertNotIn("Обзор и UI-кит", html)
                self.assertNotIn("Тест HTMX 422", html)

    def test_no_empty_or_broken_links_across_all_screens(self) -> None:
        """Проверяет отсутствие пустых и битых ссылок и форм на всех экранах"""
        for route in ROUTES:
            with self.subTest(route=route):
                html = self.client.get(route).get_data(as_text=True)

                hrefs = re.findall(r'<a[^>]+href="([^"]*)"', html)
                actions = re.findall(r'<form[^>]+action="([^"]*)"', html)
                for href in hrefs:
                    self.assertNotEqual(href.strip(), "", f"Empty href on {route}")
                    self.assertNotEqual(href.strip(), "#", f"Placeholder '#' href on {route}")
                    if href.startswith("#"):
                        anchor_id = href[1:]
                        self.assertIn(f'id="{anchor_id}"', html, f"Missing anchor {href} on {route}")
                    elif href.startswith("/"):
                        target = self.client.get(href)
                        self.assertEqual(target.status_code, 200, f"Broken link {href} on {route}")

                for action in actions:
                    self.assertNotEqual(action.strip(), "", f"Empty form action on {route}")
                    self.assertNotEqual(action.strip(), "#", f"Placeholder '#' form action on {route}")

    def test_local_assets_exist_and_serve_200(self) -> None:
        """Проверяет доступность локальных файлов статики"""
        for asset in (
                "/static/css/app.css",
                "/static/js/app.js",
                "/static/vendor/htmx.min.js",
                "/static/vendor/flatpickr/flatpickr.min.js",
                "/static/vendor/flatpickr/ru.js",
                "/static/vendor/flatpickr/flatpickr.min.css",
                "/static/images/hushly-mark.svg",
        ):
            with self.subTest(asset=asset):
                with self.client.get(asset) as resp:
                    self.assertEqual(resp.status_code, 200)
                    self.assertGreater(len(resp.data), 100)

    def test_htmx_csrf_and_error_status_contract(self) -> None:
        """Проверяет тестовый эндпоинт HTMX для CSRF и статусов 401, 409, 422"""
        resp_missing = self.client.post("/preview/htmx-check", data={"mode": "422"})
        self.assertEqual(resp_missing.status_code, 422)
        self.assertIn("CSRF", resp_missing.get_data(as_text=True))

        resp_422 = self.client.post(
            "/preview/htmx-check",
            data={"mode": "422"},
            headers={"X-CSRFToken": PREVIEW_CSRF_TOKEN},
        )
        self.assertEqual(resp_422.status_code, 422)

        resp_409 = self.client.post(
            "/preview/htmx-check",
            data={"mode": "409"},
            headers={"X-CSRFToken": PREVIEW_CSRF_TOKEN},
        )
        self.assertEqual(resp_409.status_code, 409)

        resp_401 = self.client.post(
            "/preview/htmx-check",
            data={"mode": "401"},
            headers={"X-CSRFToken": PREVIEW_CSRF_TOKEN},
        )
        self.assertEqual(resp_401.status_code, 401)
        self.assertEqual(resp_401.headers.get("HX-Redirect"), "/login")

    def test_production_features_and_empty_states(self) -> None:
        """Проверяет наличие ключевых UI-виджетов и пустых состояний на экранах"""
        landing_html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Как проходит обмен", landing_html)
        self.assertIn("Конфиденциальность на уровне сервера", landing_html)
        self.assertIn("images/landing-gifts.svg", landing_html)

        new_group_html = self.client.get("/groups/new").get_data(as_text=True)
        self.assertIn("data-stepper", new_group_html)
        self.assertIn('data-stepper-preset="5000"', new_group_html)
        self.assertIn('data-stepper-preset="10000"', new_group_html)
        self.assertIn('data-datepicker="datetime"', new_group_html)

        register_html = self.client.get("/register").get_data(as_text=True)
        self.assertIn('data-password-strength="#reg-password"', register_html)
        self.assertIn('data-pw-rule="len"', register_html)

        wishlist_html = self.client.get("/wishlist").get_data(as_text=True)
        self.assertIn('data-char-count="wl-preferences"', wishlist_html)
        self.assertIn('data-char-count="wl-unwanted"', wishlist_html)
        self.assertIn('data-char-count="wl-description"', wishlist_html)

        chat_html = self.client.get("/chat").get_data(as_text=True)
        self.assertIn("n-textarea-compact", chat_html)
        self.assertIn("n-spinner", chat_html)

        groups_html = self.client.get("/groups").get_data(as_text=True)
        self.assertIn("Групп пока нет", groups_html)
        self.assertIn('aria-label="Сводка по группам"', groups_html)
        self.assertIn("n-bottom-nav", groups_html)
        self.assertIn("data-sidebar-toggle", groups_html)
        self.assertIn('id="n-toast-stack"', groups_html)
        self.assertNotIn(">Зима<", groups_html)

        detail_html = self.client.get("/groups/empty").get_data(as_text=True)
        self.assertIn("invite-loading", detail_html)
        self.assertIn("n-skeleton", detail_html)
        self.assertIn("n-spinner", detail_html)

        progress_html = self.client.get("/progress").get_data(as_text=True)
        self.assertIn("0 / 0", progress_html)
        self.assertIn("0%", progress_html)

        recipient_html = self.client.get("/recipient").get_data(as_text=True)
        self.assertIn("Действия дарителя", recipient_html)
        self.assertIn("Раскрыть себя в день вручения", recipient_html)

        js_src = (ROOT_DIR / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('monthSelectorType: "static"', js_src)


if __name__ == "__main__":
    unittest.main()

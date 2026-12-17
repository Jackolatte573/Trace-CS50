import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from google.genai._interactions import BadRequestError

import ai
from app import app, init_db


class AIServiceTests(unittest.TestCase):
    def test_formats_markdown_and_removes_unsafe_html(self):
        rendered = str(
            ai.format_markdown(
                '### Bedtime\n\n**Adults** need:\n\n* 7–9 hours\n\n'
                '<script>alert("unsafe")</script>'
            )
        )

        self.assertIn("<h3>Bedtime</h3>", rendered)
        self.assertIn("<strong>Adults</strong>", rendered)
        self.assertIn("<ul>", rendered)
        self.assertNotIn("<script", rendered)

    def test_requires_api_key(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with patch("ai.genai.Client") as client:
                with self.assertRaisesRegex(ai.AIServiceError, "GEMINI_API_KEY"):
                    ai.generate_answer("Hello")
        client.assert_not_called()

    def test_sends_prompt_without_storing_interaction(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.interactions.create.return_value = SimpleNamespace(
            output_text="  Hello from Gemini.  "
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch("ai.genai.Client", return_value=client) as client_factory:
                answer = ai.generate_answer("Say hello")

        self.assertEqual(answer, "Hello from Gemini.")
        client_factory.assert_called_once_with(api_key="test-key")
        client.interactions.create.assert_called_once_with(
            model=ai.MODEL,
            input="Say hello",
            store=False,
        )

    def test_provider_error_becomes_clear_service_error(self):
        client = MagicMock()
        client.__enter__.return_value = client
        response = httpx.Response(
            400,
            request=httpx.Request("POST", "https://example.test"),
        )
        client.interactions.create.side_effect = BadRequestError(
            "The request was rejected.",
            response=response,
            body={"error": {"message": "request rejected"}},
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch("ai.genai.Client", return_value=client):
                with self.assertRaisesRegex(ai.AIServiceError, "free-tier quota"):
                    ai.generate_answer("Hello")

    def test_network_error_becomes_clear_service_error(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.interactions.create.side_effect = httpx.ConnectError(
            "offline",
            request=httpx.Request("POST", "https://example.test"),
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch("ai.genai.Client", return_value=client):
                with self.assertRaisesRegex(ai.AIServiceError, "internet connection"):
                    ai.generate_answer("Hello")


class AIViewTests(unittest.TestCase):
    def setUp(self):
        handle, self.database = tempfile.mkstemp(suffix=".sqlite3")
        os.close(handle)
        app.config.update(
            TESTING=True,
            SECRET_KEY="test-secret",
            DATABASE=self.database,
        )
        init_db()
        self.client = app.test_client()
        self.client.post(
            "/register",
            data={"email": "test@example.com", "password": "password123"},
        )
        response = self.client.post("/workspaces", data={"name": "Test space"})
        self.workspace_url = response.location

    def tearDown(self):
        os.remove(self.database)

    def test_ask_route_shows_model_answer(self):
        markdown_answer = "### A helpful answer\n\n**A key point**, plus:\n\n* First step"
        with patch("app.generate_answer", return_value=markdown_answer) as generate:
            response = self.client.post(
                self.workspace_url + "/ask",
                data={"prompt": "Help me plan"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<h3>A helpful answer</h3>", response.data)
        self.assertIn(b"<strong>A key point</strong>", response.data)
        self.assertIn(b"<ul>", response.data)
        generate.assert_called_once_with("Help me plan")

    def test_ask_route_shows_configuration_error_and_keeps_prompt(self):
        with patch(
            "app.generate_answer",
            side_effect=ai.AIServiceError("Gemini is not configured."),
        ):
            response = self.client.post(
                self.workspace_url + "/ask",
                data={"prompt": "My test prompt"},
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn(b"Gemini is not configured.", response.data)
        self.assertIn(b"My test prompt", response.data)


if __name__ == "__main__":
    unittest.main()

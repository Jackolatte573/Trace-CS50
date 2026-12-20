import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from google.genai._interactions import BadRequestError

import ai
from app import application, initialize_database


class GeminiServiceTests(unittest.TestCase):
    def test_markdown_output_is_sanitized(self):
        rendered = str(
            ai.format_safe_markdown(
                '### Bedtime\n\n**Adults** need:\n\n* 7–9 hours\n\n'
                '<script>alert("unsafe")</script>'
            )
        )

        self.assertIn("<h3>Bedtime</h3>", rendered)
        self.assertIn("<strong>Adults</strong>", rendered)
        self.assertIn("<ul>", rendered)
        self.assertNotIn("<script", rendered)

    def test_gemini_request_requires_api_key(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with patch("ai.genai.Client") as client:
                with self.assertRaisesRegex(ai.AIRequestError, "GEMINI_API_KEY"):
                    ai.generate_gemini_response("Hello")
        client.assert_not_called()

    def test_gemini_request_does_not_store_remote_interaction(self):
        gemini_client = MagicMock()
        gemini_client.__enter__.return_value = gemini_client
        gemini_client.interactions.create.return_value = SimpleNamespace(
            output_text="  Hello from Gemini.  "
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch(
                "ai.genai.Client", return_value=gemini_client
            ) as client_factory:
                generated_response = ai.generate_gemini_response("Say hello")

        self.assertEqual(generated_response, "Hello from Gemini.")
        client_factory.assert_called_once_with(api_key="test-key")
        gemini_client.interactions.create.assert_called_once_with(
            model=ai.GEMINI_MODEL,
            input="Say hello",
            store=False,
        )

    def test_provider_error_has_clear_message(self):
        gemini_client = MagicMock()
        gemini_client.__enter__.return_value = gemini_client
        response = httpx.Response(
            400,
            request=httpx.Request("POST", "https://example.test"),
        )
        gemini_client.interactions.create.side_effect = BadRequestError(
            "The request was rejected.",
            response=response,
            body={"error": {"message": "request rejected"}},
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch("ai.genai.Client", return_value=gemini_client):
                with self.assertRaisesRegex(ai.AIRequestError, "free-tier quota"):
                    ai.generate_gemini_response("Hello")

    def test_network_error_has_clear_message(self):
        gemini_client = MagicMock()
        gemini_client.__enter__.return_value = gemini_client
        gemini_client.interactions.create.side_effect = httpx.ConnectError(
            "offline",
            request=httpx.Request("POST", "https://example.test"),
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}):
            with patch("ai.genai.Client", return_value=gemini_client):
                with self.assertRaisesRegex(ai.AIRequestError, "internet connection"):
                    ai.generate_gemini_response("Hello")


class WorkspaceRouteTests(unittest.TestCase):
    def setUp(self):
        file_descriptor, self.test_database_path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(file_descriptor)
        application.config.update(
            TESTING=True,
            SECRET_KEY="test-secret",
            DATABASE=self.test_database_path,
        )
        initialize_database()
        self.client = application.test_client()
        self.client.post(
            "/register",
            data={"email": "test@example.com", "password": "password123"},
        )
        response = self.client.post("/workspaces", data={"name": "Test space"})
        self.workspace_path = response.location

    def tearDown(self):
        os.remove(self.test_database_path)

    def fetch_database_row(self, query, parameters=()):
        database_connection = sqlite3.connect(self.test_database_path)
        try:
            return database_connection.execute(query, parameters).fetchone()
        finally:
            database_connection.close()

    def test_dashboard_lists_account_workspaces(self):
        response = self.client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Test space", response.data)
        self.assertIn(self.workspace_path.encode(), response.data)

    def test_workspace_page_saves_and_displays_gemini_answer(self):
        markdown_answer = "### A helpful answer\n\n**A key point**, plus:\n\n* First step"
        with patch(
            "app.generate_gemini_response", return_value=markdown_answer
        ) as generate_response:
            response = self.client.post(
                self.workspace_path + "/ask",
                data={"prompt": "Help me plan"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<h3>A helpful answer</h3>", response.data)
        self.assertIn(b"<strong>A key point</strong>", response.data)
        self.assertIn(b"<ul>", response.data)
        generate_response.assert_called_once_with("Help me plan")

        history = self.client.get(self.workspace_path)
        self.assertIn(b"Help me plan", history.data)
        self.assertIn(b"A helpful answer", history.data)

        conversation = self.fetch_database_row(
            "SELECT prompt, answer FROM ai_conversations"
        )
        self.assertEqual(conversation, ("Help me plan", markdown_answer))

    def test_gemini_configuration_error_keeps_prompt(self):
        with patch(
            "app.generate_gemini_response",
            side_effect=ai.AIRequestError("Gemini is not configured."),
        ):
            response = self.client.post(
                self.workspace_path + "/ask",
                data={"prompt": "My test prompt"},
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn(b"Gemini is not configured.", response.data)
        self.assertIn(b"My test prompt", response.data)
        saved_count = self.fetch_database_row(
            "SELECT COUNT(*) FROM ai_conversations"
        )[0]
        self.assertEqual(saved_count, 0)

    def test_workspace_notes_can_be_added_updated_and_removed(self):
        self.client.post(
            self.workspace_path + "/notes",
            data={"title": "First clue", "content": "Check the old station."},
        )
        note_id = self.fetch_database_row("SELECT id FROM notes")[0]

        page = self.client.get(self.workspace_path)
        self.assertIn(b"First clue", page.data)
        self.assertIn(b"Check the old station.", page.data)

        self.client.post(
            self.workspace_path + f"/notes/{note_id}/edit",
            data={"title": "Updated clue", "content": "The station is closed."},
        )
        note = self.fetch_database_row(
            "SELECT title, content FROM notes WHERE id = ?", (note_id,)
        )
        self.assertEqual(note, ("Updated clue", "The station is closed."))

        self.client.post(self.workspace_path + f"/notes/{note_id}/delete")
        note_count = self.fetch_database_row("SELECT COUNT(*) FROM notes")[0]
        self.assertEqual(note_count, 0)

    def test_pinned_notes_appear_first_and_can_be_unpinned(self):
        self.client.post(
            self.workspace_path + "/notes",
            data={"title": "First clue", "content": "The first clue."},
        )
        self.client.post(
            self.workspace_path + "/notes",
            data={"title": "Pinned clue", "content": "Keep this close."},
        )
        note_id = self.fetch_database_row(
            "SELECT id FROM notes WHERE title = ?", ("Pinned clue",)
        )[0]

        self.client.post(self.workspace_path + f"/notes/{note_id}/pin")
        page = self.client.get(self.workspace_path)
        self.assertLess(page.data.index(b"Pinned clue"), page.data.index(b"First clue"))
        self.assertEqual(
            self.fetch_database_row(
                "SELECT is_pinned FROM notes WHERE id = ?", (note_id,)
            )[0],
            1,
        )

        self.client.post(self.workspace_path + f"/notes/{note_id}/pin")
        self.assertEqual(
            self.fetch_database_row(
                "SELECT is_pinned FROM notes WHERE id = ?", (note_id,)
            )[0],
            0,
        )

    def test_database_migration_adds_pin_column_to_existing_notes(self):
        file_descriptor, legacy_database_path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(file_descriptor)
        database_connection = sqlite3.connect(legacy_database_path)
        database_connection.executescript(
            """
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE workspaces (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY,
                workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        database_connection.close()

        original_database_path = application.config["DATABASE"]
        application.config["DATABASE"] = legacy_database_path
        try:
            initialize_database()
            database_connection = sqlite3.connect(legacy_database_path)
            try:
                columns = {
                    row[1]
                    for row in database_connection.execute(
                        "PRAGMA table_info(notes)"
                    )
                }
            finally:
                database_connection.close()
        finally:
            application.config["DATABASE"] = original_database_path
            os.remove(legacy_database_path)

        self.assertIn("is_pinned", columns)

    def test_workspace_checklist_can_be_added_completed_and_removed(self):
        self.client.post(
            self.workspace_path + "/checklist",
            data={"title": "Interview the witness"},
        )
        checklist_entry_id = self.fetch_database_row(
            "SELECT id FROM checklist_items"
        )[0]

        page = self.client.get(self.workspace_path)
        self.assertIn(b"Interview the witness", page.data)

        self.client.post(
            self.workspace_path + f"/checklist/{checklist_entry_id}/toggle"
        )
        is_complete = self.fetch_database_row(
            "SELECT is_complete FROM checklist_items WHERE id = ?",
            (checklist_entry_id,),
        )[0]
        self.assertEqual(is_complete, 1)

        self.client.post(
            self.workspace_path + f"/checklist/{checklist_entry_id}/delete"
        )
        item_count = self.fetch_database_row(
            "SELECT COUNT(*) FROM checklist_items"
        )[0]
        self.assertEqual(item_count, 0)

    def test_workspace_can_be_renamed(self):
        response = self.client.post(
            self.workspace_path + "/rename",
            data={"name": "The Midnight Case"},
        )

        self.assertEqual(response.status_code, 302)
        page = self.client.get(self.workspace_path)
        self.assertIn(b"The Midnight Case", page.data)


if __name__ == "__main__":
    unittest.main()

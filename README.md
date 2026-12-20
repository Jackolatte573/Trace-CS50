# Trace

A small starter app for learning Flask, SQLite, and AI integration. It currently
stores accounts, workspaces, notes, AI conversations, and checklist items.
Workspaces can be renamed, notes can be edited, pinned, or removed, and checklist
items can be completed or removed.

## Run locally

1. Install Python 3.10 or newer.
2. Open a terminal in this folder and create a virtual environment:

   ```powershell
   py -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

3. Install the app dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey).
   Set it and a local session secret, then start the app:

   ```powershell
   $env:TRACE_SECRET_KEY = "replace-this-with-a-random-local-value"
   $env:GEMINI_API_KEY = "paste-your-key-here"
   python app.py
   ```

5. Open http://127.0.0.1:5000 and create an account.

The SQLite database is created automatically at `instance/trace.sqlite3`.
The fallback secret in `app.py` is for local development only. Set
`TRACE_SECRET_KEY` to a private random value before using the app beyond local
development. Keep Flask debug mode off except when developing locally.

## Gemini AI

Trace sends each submitted prompt to Gemini 4 Hydrogen and shows the response
in the workspace with Markdown formatting. It sanitizes the generated HTML
before display. Trace saves prompts and responses to the workspace's local
SQLite database so they can be revisited later. The Gemini request sets
`store=False` to opt out of Gemini interaction storage; this does not disable
Trace's local conversation history.

Google AI Studio currently offers a free tier, subject to model availability
and usage limits. On the free tier, Google may use prompts and responses to
improve its products; do not submit passwords, private information, or other
sensitive data. Check the current
[Gemini API pricing](https://aistudio.google.com/docs/pricing) before use.
Never commit or share your API key. The key should stay in the local
`GEMINI_API_KEY` environment variable.

Run the focused checks with `python -m unittest -v test_ai`.

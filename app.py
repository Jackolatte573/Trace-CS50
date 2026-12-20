import os
import sqlite3
from functools import wraps

from flask import Flask, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ai import AIRequestError, format_safe_markdown, generate_gemini_response

application = Flask(__name__, instance_relative_config=True)
application.config["SECRET_KEY"] = os.environ.get(
    "TRACE_SECRET_KEY", "development-only-change-before-deploy"
)
application.config["DATABASE"] = os.environ.get(
    "TRACE_DATABASE", os.path.join(application.instance_path, "trace.sqlite3")
)


def get_database_connection():
    if "database_connection" not in g:
        g.database_connection = sqlite3.connect(application.config["DATABASE"])
        g.database_connection.row_factory = sqlite3.Row
        g.database_connection.execute("PRAGMA foreign_keys = ON")
    return g.database_connection


@application.teardown_appcontext
def close_database_connection(_error=None):
    database_connection = g.pop("database_connection", None)
    if database_connection is not None:
        database_connection.close()


def initialize_database():
    os.makedirs(os.path.dirname(application.config["DATABASE"]), exist_ok=True)
    database_connection = sqlite3.connect(application.config["DATABASE"])
    try:
        database_connection.execute("PRAGMA foreign_keys = ON")
        database_connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS workspaces (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY,
                workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1))
            );

            CREATE TABLE IF NOT EXISTS ai_conversations (
                id INTEGER PRIMARY KEY,
                workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                prompt TEXT NOT NULL,
                answer TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS checklist_items (
                id INTEGER PRIMARY KEY,
                workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                is_complete INTEGER NOT NULL DEFAULT 0 CHECK (is_complete IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        note_columns = {
            row[1] for row in database_connection.execute("PRAGMA table_info(notes)")
        }
        if "is_pinned" not in note_columns:
            database_connection.execute(
                "ALTER TABLE notes ADD COLUMN is_pinned INTEGER NOT NULL "
                "DEFAULT 0 CHECK (is_pinned IN (0, 1))"
            )
        database_connection.commit()
    finally:
        database_connection.close()


def require_signed_in_account(route_handler):
    @wraps(route_handler)
    def authenticated_handler(**route_arguments):
        if "account_id" not in session:
            return redirect(url_for("sign_in"))
        return route_handler(**route_arguments)

    return authenticated_handler


def find_account_workspace(workspace_id):
    return get_database_connection().execute(
        "SELECT id, name FROM workspaces WHERE id = ? AND account_id = ?",
        (workspace_id, session["account_id"]),
    ).fetchone()


def render_workspace_page(
    workspace_record, user_prompt="", gemini_error=None, http_status=200
):
    database_connection = get_database_connection()
    saved_notes = database_connection.execute(
        "SELECT id, title, content, created_at, updated_at, is_pinned FROM notes "
        "WHERE workspace_id = ? ORDER BY is_pinned DESC, updated_at DESC, id DESC",
        (workspace_record["id"],),
    ).fetchall()
    saved_conversations = database_connection.execute(
        "SELECT id, prompt, answer, created_at FROM ai_conversations "
        "WHERE workspace_id = ? ORDER BY id DESC",
        (workspace_record["id"],),
    ).fetchall()
    checklist_entries = database_connection.execute(
        "SELECT id, title, is_complete, created_at FROM checklist_items "
        "WHERE workspace_id = ? ORDER BY is_complete, id DESC",
        (workspace_record["id"],),
    ).fetchall()

    formatted_conversations = []
    for conversation_record in saved_conversations:
        formatted_conversations.append(
            {
                **dict(conversation_record),
                "formatted_answer": format_safe_markdown(conversation_record["answer"]),
            }
        )

    return (
        render_template(
            "workspace.html",
            workspace_record=workspace_record,
            user_prompt=user_prompt,
            gemini_error=gemini_error,
            saved_notes=saved_notes,
            conversation_history=formatted_conversations,
            checklist_entries=checklist_entries,
        ),
        http_status,
    )


@application.route("/")
def home_page():
    if "account_id" in session:
        return redirect(url_for("show_dashboard"))
    return redirect(url_for("sign_in"))


@application.route("/register", methods=("GET", "POST"))
def create_account():
    if request.method == "POST":
        account_email = request.form.get("email", "").strip().lower()
        account_password = request.form.get("password", "")

        if not account_email or len(account_email) > 254 or "@" not in account_email:
            flash("Enter a valid email address.")
        elif len(account_password) < 8:
            flash("Use a password with at least 8 characters.")
        else:
            try:
                account_insert = get_database_connection().execute(
                    "INSERT INTO accounts (email, password_hash) VALUES (?, ?)",
                    (account_email, generate_password_hash(account_password)),
                )
                get_database_connection().commit()
            except sqlite3.IntegrityError:
                flash("An account with that email already exists.")
            else:
                session.clear()
                session["account_id"] = account_insert.lastrowid
                return redirect(url_for("show_dashboard"))

    return render_template("register.html")


@application.route("/login", methods=("GET", "POST"))
def sign_in():
    if request.method == "POST":
        account_email = request.form.get("email", "").strip().lower()
        account_password = request.form.get("password", "")
        account_record = get_database_connection().execute(
            "SELECT id, password_hash FROM accounts WHERE email = ?", (account_email,)
        ).fetchone()

        if account_record is None or not check_password_hash(
            account_record["password_hash"], account_password
        ):
            flash("Email or password is incorrect.")
        else:
            session.clear()
            session["account_id"] = account_record["id"]
            return redirect(url_for("show_dashboard"))

    return render_template("login.html")


@application.route("/logout", methods=("POST",))
def sign_out():
    session.clear()
    return redirect(url_for("sign_in"))


@application.route("/dashboard")
@require_signed_in_account
def show_dashboard():
    account_workspaces = get_database_connection().execute(
        "SELECT id, name, created_at FROM workspaces "
        "WHERE account_id = ? ORDER BY id DESC",
        (session["account_id"],),
    ).fetchall()
    return render_template("dashboard.html", account_workspaces=account_workspaces)


@application.route("/workspaces", methods=("POST",))
@require_signed_in_account
def add_workspace():
    workspace_name = request.form.get("name", "").strip()
    if not workspace_name or len(workspace_name) > 80:
        flash("Workspace names must be between 1 and 80 characters.")
        return redirect(url_for("show_dashboard"))

    workspace_insert = get_database_connection().execute(
        "INSERT INTO workspaces (account_id, name) VALUES (?, ?)",
        (session["account_id"], workspace_name),
    )
    get_database_connection().commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_insert.lastrowid))


@application.route("/workspaces/<int:workspace_id>")
@require_signed_in_account
def show_workspace(workspace_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404
    return render_workspace_page(workspace_record)


@application.route("/workspaces/<int:workspace_id>/rename", methods=("POST",))
@require_signed_in_account
def update_workspace_name(workspace_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    workspace_name = request.form.get("name", "").strip()
    if not workspace_name or len(workspace_name) > 80:
        flash("Workspace names must be between 1 and 80 characters.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))

    get_database_connection().execute(
        "UPDATE workspaces SET name = ? WHERE id = ? AND account_id = ?",
        (workspace_name, workspace_id, session["account_id"]),
    )
    get_database_connection().commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route("/workspaces/<int:workspace_id>/notes", methods=("POST",))
@require_signed_in_account
def add_note(workspace_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    note_title = request.form.get("title", "").strip()
    note_body = request.form.get("content", "")
    if (
        not note_title
        or len(note_title) > 100
        or not note_body.strip()
        or len(note_body) > 10000
    ):
        flash("Notes need a title and content, with a maximum of 10,000 content characters.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))

    database_connection = get_database_connection()
    database_connection.execute(
        "INSERT INTO notes (workspace_id, title, content) VALUES (?, ?, ?)",
        (workspace_id, note_title, note_body),
    )
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route("/workspaces/<int:workspace_id>/notes/<int:note_id>/edit", methods=("POST",))
@require_signed_in_account
def update_note(workspace_id, note_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    note_title = request.form.get("title", "").strip()
    note_body = request.form.get("content", "")
    if (
        not note_title
        or len(note_title) > 100
        or not note_body.strip()
        or len(note_body) > 10000
    ):
        flash("Notes need a title and content, with a maximum of 10,000 content characters.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))

    database_connection = get_database_connection()
    updated_note = database_connection.execute(
        "UPDATE notes SET title = ?, content = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND workspace_id = ?",
        (note_title, note_body, note_id, workspace_id),
    )
    if updated_note.rowcount == 0:
        return render_template("not_found.html"), 404
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route("/workspaces/<int:workspace_id>/notes/<int:note_id>/delete", methods=("POST",))
@require_signed_in_account
def remove_note(workspace_id, note_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    database_connection = get_database_connection()
    deleted_note = database_connection.execute(
        "DELETE FROM notes WHERE id = ? AND workspace_id = ?",
        (note_id, workspace_id),
    )
    if deleted_note.rowcount == 0:
        return render_template("not_found.html"), 404
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route(
    "/workspaces/<int:workspace_id>/notes/<int:note_id>/pin",
    methods=("POST",),
)
@require_signed_in_account
def toggle_note_pinned_status(workspace_id, note_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    database_connection = get_database_connection()
    updated_note = database_connection.execute(
        "UPDATE notes SET is_pinned = 1 - is_pinned "
        "WHERE id = ? AND workspace_id = ?",
        (note_id, workspace_id),
    )
    if updated_note.rowcount == 0:
        return render_template("not_found.html"), 404
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route("/workspaces/<int:workspace_id>/checklist", methods=("POST",))
@require_signed_in_account
def add_checklist_item(workspace_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    checklist_title = request.form.get("title", "").strip()
    if not checklist_title or len(checklist_title) > 160:
        flash("Checklist items must be between 1 and 160 characters.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))

    database_connection = get_database_connection()
    database_connection.execute(
        "INSERT INTO checklist_items (workspace_id, title) VALUES (?, ?)",
        (workspace_id, checklist_title),
    )
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route(
    "/workspaces/<int:workspace_id>/checklist/<int:checklist_entry_id>/toggle",
    methods=("POST",),
)
@require_signed_in_account
def toggle_checklist_completion(workspace_id, checklist_entry_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    database_connection = get_database_connection()
    updated_checklist_entry = database_connection.execute(
        "UPDATE checklist_items SET is_complete = 1 - is_complete "
        "WHERE id = ? AND workspace_id = ?",
        (checklist_entry_id, workspace_id),
    )
    if updated_checklist_entry.rowcount == 0:
        return render_template("not_found.html"), 404
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route(
    "/workspaces/<int:workspace_id>/checklist/<int:checklist_entry_id>/delete",
    methods=("POST",),
)
@require_signed_in_account
def remove_checklist_item(workspace_id, checklist_entry_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    database_connection = get_database_connection()
    deleted_checklist_entry = database_connection.execute(
        "DELETE FROM checklist_items WHERE id = ? AND workspace_id = ?",
        (checklist_entry_id, workspace_id),
    )
    if deleted_checklist_entry.rowcount == 0:
        return render_template("not_found.html"), 404
    database_connection.commit()
    return redirect(url_for("show_workspace", workspace_id=workspace_id))


@application.route("/workspaces/<int:workspace_id>/ask", methods=("POST",))
@require_signed_in_account
def ask_gemini(workspace_id):
    workspace_record = find_account_workspace(workspace_id)
    if workspace_record is None:
        return render_template("not_found.html"), 404

    user_prompt = request.form.get("prompt", "").strip()
    if not user_prompt:
        flash("Write a question or task first.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))
    if len(user_prompt) > 4000:
        flash("Keep your prompt under 4,000 characters.")
        return redirect(url_for("show_workspace", workspace_id=workspace_id))

    try:
        generated_response = generate_gemini_response(user_prompt)
    except AIRequestError as request_error:
        return render_workspace_page(
            workspace_record,
            user_prompt=user_prompt,
            gemini_error=str(request_error),
            http_status=503,
        )

    database_connection = get_database_connection()
    database_connection.execute(
        "INSERT INTO ai_conversations (workspace_id, prompt, answer) VALUES (?, ?, ?)",
        (workspace_id, user_prompt, generated_response),
    )
    database_connection.commit()
    return render_workspace_page(workspace_record, user_prompt=user_prompt)


@application.route("/workspaces/<int:workspace_id>/delete", methods=("POST",))
@require_signed_in_account
def remove_workspace(workspace_id):
    get_database_connection().execute(
        "DELETE FROM workspaces WHERE id = ? AND account_id = ?",
        (workspace_id, session["account_id"]),
    )
    get_database_connection().commit()
    return redirect(url_for("show_dashboard"))


if __name__ == "__main__":
    initialize_database()
    application.run(debug=os.environ.get("TRACE_DEBUG") == "1")

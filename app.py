import os
import sqlite3
from functools import wraps

from flask import Flask, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ai import AIServiceError, format_markdown, generate_answer

app = Flask(__name__, instance_relative_config=True)
app.config["SECRET_KEY"] = os.environ.get(
    "TRACE_SECRET_KEY", "development-only-change-before-deploy"
)
app.config["DATABASE"] = os.environ.get(
    "TRACE_DATABASE", os.path.join(app.instance_path, "trace.sqlite3")
)


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)
    db = sqlite3.connect(app.config["DATABASE"])
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(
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
            """
        )
    finally:
        db.close()


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if "account_id" not in session:
            return redirect(url_for("login"))
        return view(**kwargs)

    return wrapped_view


def get_workspace(workspace_id):
    return get_db().execute(
        "SELECT id, name FROM workspaces WHERE id = ? AND account_id = ?",
        (workspace_id, session["account_id"]),
    ).fetchone()


@app.route("/")
def index():
    if "account_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=("GET", "POST"))
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or len(email) > 254 or "@" not in email:
            flash("Enter a valid email address.")
        elif len(password) < 8:
            flash("Use a password with at least 8 characters.")
        else:
            try:
                cursor = get_db().execute(
                    "INSERT INTO accounts (email, password_hash) VALUES (?, ?)",
                    (email, generate_password_hash(password)),
                )
                get_db().commit()
            except sqlite3.IntegrityError:
                flash("An account with that email already exists.")
            else:
                session.clear()
                session["account_id"] = cursor.lastrowid
                return redirect(url_for("dashboard"))

    return render_template("register.html")


@app.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        account = get_db().execute(
            "SELECT id, password_hash FROM accounts WHERE email = ?", (email,)
        ).fetchone()

        if account is None or not check_password_hash(account["password_hash"], password):
            flash("Email or password is incorrect.")
        else:
            session.clear()
            session["account_id"] = account["id"]
            return redirect(url_for("dashboard"))

    return render_template("login.html")


@app.route("/logout", methods=("POST",))
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    workspaces = get_db().execute(
        "SELECT id, name, created_at FROM workspaces "
        "WHERE account_id = ? ORDER BY id DESC",
        (session["account_id"],),
    ).fetchall()
    return render_template("dashboard.html", workspaces=workspaces)


@app.route("/workspaces", methods=("POST",))
@login_required
def create_workspace():
    name = request.form.get("name", "").strip()
    if not name or len(name) > 80:
        flash("Workspace names must be between 1 and 80 characters.")
        return redirect(url_for("dashboard"))

    cursor = get_db().execute(
        "INSERT INTO workspaces (account_id, name) VALUES (?, ?)",
        (session["account_id"], name),
    )
    get_db().commit()
    return redirect(url_for("workspace", workspace_id=cursor.lastrowid))


@app.route("/workspaces/<int:workspace_id>")
@login_required
def workspace(workspace_id):
    item = get_workspace(workspace_id)
    if item is None:
        return render_template("not_found.html"), 404
    return render_template("workspace.html", workspace=item, answer=None)


@app.route("/workspaces/<int:workspace_id>/ask", methods=("POST",))
@login_required
def ask_ai(workspace_id):
    item = get_workspace(workspace_id)
    if item is None:
        return render_template("not_found.html"), 404

    prompt = request.form.get("prompt", "").strip()
    if not prompt:
        flash("Write a question or task first.")
        return redirect(url_for("workspace", workspace_id=workspace_id))
    if len(prompt) > 4000:
        flash("Keep your prompt under 4,000 characters.")
        return redirect(url_for("workspace", workspace_id=workspace_id))

    try:
        answer = generate_answer(prompt)
    except AIServiceError as error:
        return (
            render_template(
                "workspace.html",
                workspace=item,
                answer=None,
                prompt=prompt,
                ai_error=str(error),
            ),
            503,
        )
    return render_template(
        "workspace.html",
        workspace=item,
        answer_html=format_markdown(answer),
        prompt=prompt,
    )


@app.route("/workspaces/<int:workspace_id>/delete", methods=("POST",))
@login_required
def delete_workspace(workspace_id):
    get_db().execute(
        "DELETE FROM workspaces WHERE id = ? AND account_id = ?",
        (workspace_id, session["account_id"]),
    )
    get_db().commit()
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    init_db()
    app.run(debug=os.environ.get("TRACE_DEBUG") == "1")

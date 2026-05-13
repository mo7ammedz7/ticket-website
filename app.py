# Mohammed Alzahrani - 24052685
# bristol events app
import os
import traceback
from datetime import date, datetime
from functools import wraps
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from flask import Flask, jsonify, request, send_from_directory, redirect, url_for, session, render_template, flash
from urllib.parse import urlencode
from werkzeug.security import generate_password_hash, check_password_hash
import mysql.connector
from mysql.connector import Error as MySQLError

DB_CONFIG = {
    "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
    "port": int(os.environ.get("MYSQL_PORT", "3306")),
    "user": os.environ.get("MYSQL_USER", "root"),
    "password": os.environ.get("MYSQL_PASSWORD", ""),
    "database": os.environ.get("MYSQL_DATABASE", "bristol_events"),
    "charset": "utf8mb4",
}

app = Flask(__name__, static_folder=None)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-in-production")
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
app.template_folder = "templates"


# mysql helpers
def get_db():
    try:
        return mysql.connector.connect(**DB_CONFIG)
    except MySQLError as e:
        app.logger.exception("DB connection failed: %s", e)
        return None


def get_advance_discount_percent(event_date):
    if not event_date:
        return 0.0
    if isinstance(event_date, datetime):
        event_date = event_date.date()
    days = (event_date - date.today()).days
    if days >= 50:
        return 20.0
    if days >= 35:
        return 15.0
    if days >= 25:
        return 10.0
    if days >= 15:
        return 5.0
    return 0.0


def compute_booking_totals(unit_price, quantity, event_date):
    base_price = round(unit_price * quantity, 2)
    discount_percent = get_advance_discount_percent(event_date)
    discount_amount = round(base_price * (discount_percent / 100), 2)
    total_price = round(base_price - discount_amount, 2)
    return {
        "base_price": base_price,
        "discount_percent": discount_percent,
        "discount_amount": discount_amount,
        "total_price": total_price,
    }


def get_cancellation_charge(event_date, total_price):
    total_price = float(total_price or 0)
    if not event_date:
        return (total_price, 0.0)
    if isinstance(event_date, datetime):
        event_date = event_date.date()
    days = (event_date - date.today()).days
    if days > 40:
        return (0.0, total_price)
    if days >= 25:
        charge = round(total_price * 0.40, 2)
        return (charge, round(total_price - charge, 2))
    return (total_price, 0.0)


def _get_categories():
    conn = get_db()
    if not conn:
        return []
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT MIN(category_id) AS category_id, LOWER(TRIM(category_name)) AS category_name "
            "FROM categories WHERE category_name IS NOT NULL AND TRIM(category_name) <> '' "
            "GROUP BY LOWER(TRIM(category_name)) ORDER BY LOWER(TRIM(category_name))"
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return rows
    except MySQLError:
        if conn:
            conn.close()
        return []


def _get_events_list(category_id=None, date_from=None, date_to=None, free_only=False):
    conn = get_db()
    if not conn:
        return None
    try:
        cur = conn.cursor(dictionary=True)
        sql = (
            "SELECT e.event_id, e.category_id, e.title, e.description, e.event_date, e.price, "
            "e.available_tickets, e.image, e.created_at, c.category_name "
            "FROM events e LEFT JOIN categories c ON e.category_id = c.category_id WHERE 1=1"
        )
        params = []
        if category_id is not None:
            sql += " AND e.category_id = %s"
            params.append(category_id)
        if date_from:
            sql += " AND e.event_date >= %s"
            params.append(date_from)
        if date_to:
            sql += " AND e.event_date <= %s"
            params.append(date_to)
        if free_only:
            sql += " AND (e.price IS NULL OR e.price = 0)"
        sql += " ORDER BY e.event_date"
        cur.execute(sql, tuple(params) if params else None)
        rows = cur.fetchall()
        for r in rows:
            r["category_name"] = r.get("category_name")
        cur.close()
        conn.close()
        return rows
    except MySQLError:
        if conn:
            conn.close()
        return None


def _get_event_by_id(event_id):
    conn = get_db()
    if not conn:
        return None
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT e.event_id, e.category_id, e.title, e.description, e.event_date, e.price, "
            "e.available_tickets, e.image, e.created_at, c.category_name "
            "FROM events e LEFT JOIN categories c ON e.category_id = c.category_id WHERE e.event_id = %s",
            (event_id,),
        )
        row = cur.fetchone()
        cur.close()
        conn.close()
        return row
    except MySQLError:
        if conn:
            conn.close()
        return None


def _get_profile_user(user_id):
    conn = get_db()
    if not conn:
        return None
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT user_id, username, email FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        return row
    except MySQLError:
        if conn:
            conn.close()
        return None


def _get_booking_for_user(booking_id, user_id):
    conn = get_db()
    if not conn:
        return None
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT t.ticket_id, t.user_id, t.event_id, t.quantity, t.total_price, t.purchase_date, "
            "e.title AS event_title, e.event_date, e.available_tickets "
            "FROM tickets t JOIN events e ON t.event_id = e.event_id "
            "WHERE t.ticket_id = %s AND t.user_id = %s",
            (booking_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        conn.close()
        return row
    except MySQLError:
        if conn:
            conn.close()
        return None


def admin_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please sign in to access the admin area.", "error")
            return redirect(url_for("frontend_page", filename="SignIn.html"))
        if (session.get("usertype") or "").lower() != "admin":
            flash("Admin access required.", "error")
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return wrapped


# pages
@app.route("/")
def index():
    return render_template("index.html", categories=_get_categories())


@app.route("/favicon.ico")
def favicon():
    from flask import Response
    return Response(status=204)


# auth
@app.route("/register", methods=["POST"])
def register():
    username = (request.form.get("username") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""

    def reg_redirect(msg, is_error=True):
        q = urlencode({"error" if is_error else "success": msg})
        target = "Registration.html" if is_error else "SignIn.html"
        return redirect(url_for("frontend_page", filename=target) + "?" + q)

    if not username or not email or not password:
        return reg_redirect("Please fill in all fields.")
    if len(password) < 6:
        return reg_redirect("Password must be at least 6 characters.")
    conn = get_db()
    if not conn:
        return reg_redirect("Database connection failed.")
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE email = %s", (email,))
        if cur.fetchone():
            cur.close()
            conn.close()
            return reg_redirect("This email is already registered. Please sign in.")
        password_hash = generate_password_hash(password, method="pbkdf2:sha256")
        cur.execute(
            "INSERT INTO users (username, email, password_hash, usertype) VALUES (%s, %s, %s, %s)",
            (username, email, password_hash, "user"),
        )
        conn.commit()
        cur.close()
        conn.close()
        return reg_redirect("Registration successful. Please sign in.", is_error=False)
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        app.logger.exception("Register DB error")
        return reg_redirect("Registration failed. Please try again.")


@app.route("/login", methods=["POST"])
def login():
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""

    def login_redirect(msg, is_error=True):
        q = urlencode({"error" if is_error else "success": msg})
        return redirect(url_for("frontend_page", filename="SignIn.html") + "?" + q)

    if not email or not password:
        return login_redirect("Please enter email and password.")
    conn = get_db()
    if not conn:
        return login_redirect("Database connection failed.")
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT user_id, username, email, password_hash, usertype FROM users WHERE email = %s",
            (email,),
        )
        user = cur.fetchone()
        cur.close()
        conn.close()
        if not user or not check_password_hash(user["password_hash"], password):
            return login_redirect("Invalid email or password.")
        session.clear()
        session["user_id"] = user["user_id"]
        session["username"] = user["username"]
        session["usertype"] = user.get("usertype") or "user"
        session.permanent = True
        q = urlencode({"success": "Welcome back, " + (user["username"] or email) + "."})
        return redirect(url_for("index") + "?" + q)
    except MySQLError:
        if conn:
            conn.close()
        return login_redirect("Login failed. Please try again.")


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    q = urlencode({"info": "You have been signed out."})
    return redirect(url_for("index") + "?" + q)


@app.route("/<path:filename>")
def frontend_page(filename):
    return send_from_directory(FRONTEND_DIR, filename)


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


# browse and book
@app.route("/events")
def events_list():
    category_id = request.args.get("category_id", type=int)
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    free_only = request.args.get("free") == "1"
    events = _get_events_list(category_id=category_id, date_from=date_from, date_to=date_to, free_only=free_only)
    if events is None:
        flash("Database unavailable.", "error")
        events = []
    return render_template("events/list.html", events=events, categories=_get_categories())


@app.route("/events/<int:event_id>")
def event_detail(event_id):
    event = _get_event_by_id(event_id)
    if not event:
        flash("Event not found.", "error")
        return redirect(url_for("events_list"))
    return render_template("events/detail.html", event=event)


@app.route("/events/<int:event_id>/book", methods=["GET", "POST"])
def event_book(event_id):
    event = _get_event_by_id(event_id)
    if not event:
        flash("Event not found.", "error")
        return redirect(url_for("events_list"))
    if request.method == "GET":
        return render_template("events/book.html", event=event, preview_totals=None)

    if not session.get("user_id"):
        flash("Please sign in to book.", "error")
        return render_template("events/book.html", event=event, preview_totals=None)

    quantity = request.form.get("quantity", type=int) or 0
    if quantity < 1:
        flash("Invalid quantity.", "error")
        return render_template("events/book.html", event=event, preview_totals=None)

    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("events/book.html", event=event, preview_totals=None)
    cur = None
    write_cur = None
    try:
        cur = conn.cursor(dictionary=True, buffered=True)
        cur.execute(
            "SELECT available_tickets, price, event_date FROM events WHERE event_id = %s",
            (event_id,),
        )
        row = cur.fetchone()
        if not row or (row["available_tickets"] or 0) < quantity:
            flash("Not enough tickets available.", "error")
            cur.close()
            conn.close()
            return render_template("events/book.html", event=event, preview_totals=None)

        unit_price = float(row["price"] or 0)
        event_date = row.get("event_date")
        totals = compute_booking_totals(unit_price, quantity, event_date)

        if request.form.get("preview") == "1":
            cur.close()
            conn.close()
            return render_template("events/book.html", event=event, preview_totals=totals)

        cur.close()
        cur = None

        user_id = int(session.get("user_id"))
        write_cur = conn.cursor()
        write_cur.execute(
            "INSERT INTO tickets (user_id, event_id, quantity, total_price, purchase_date) VALUES (%s, %s, %s, %s, NOW())",
            (user_id, event_id, quantity, totals["total_price"]),
        )
        ticket_id = write_cur.lastrowid
        write_cur.execute(
            "UPDATE events SET available_tickets = available_tickets - %s WHERE event_id = %s",
            (quantity, event_id),
        )
        conn.commit()
        write_cur.close()
        conn.close()
        flash("Booking confirmed.", "success")
        return redirect(url_for("booking_receipt", booking_id=ticket_id))
    except Exception as e:
        print(f"Booking error: {e}")
        traceback.print_exc()
        if write_cur:
            try:
                write_cur.close()
            except MySQLError:
                pass
        if conn:
            try:
                conn.rollback()
            except MySQLError:
                pass
            try:
                conn.close()
            except MySQLError:
                pass
        if cur:
            try:
                cur.close()
            except MySQLError:
                pass
        app.logger.exception("Booking failed: %s", e)
        flash("Booking failed. Please try again.", "error")
        return render_template("events/book.html", event=event, preview_totals=None)


@app.route("/booking/receipt/<int:booking_id>")
def booking_receipt(booking_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("index"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT t.ticket_id, t.user_id, t.event_id, t.quantity, t.total_price, t.purchase_date, "
            "e.title AS event_title, e.event_date, e.price AS unit_price, c.category_name "
            "FROM tickets t JOIN events e ON t.event_id = e.event_id "
            "LEFT JOIN categories c ON e.category_id = c.category_id WHERE t.ticket_id = %s",
            (booking_id,),
        )
        booking = cur.fetchone()
        cur.close()
        conn.close()
        if not booking:
            flash("Booking not found.", "error")
            return redirect(url_for("index"))
        if session.get("user_id") and booking["user_id"] != session.get("user_id"):
            flash("You can only view your own receipts.", "error")
            return redirect(url_for("index"))
        return render_template("booking/receipt.html", booking=booking)
    except MySQLError:
        if conn:
            conn.close()
        flash("Error loading receipt.", "error")
        return redirect(url_for("index"))


@app.route("/cancel-booking/<int:booking_id>", methods=["GET", "POST"])
def cancel_booking(booking_id):
    user_id = session.get("user_id")
    if not user_id:
        flash("Please sign in to cancel a booking.", "error")
        return redirect(url_for("index"))

    booking = _get_booking_for_user(booking_id, user_id)
    if not booking:
        flash("Booking not found.", "error")
        return redirect(url_for("my_bookings"))

    event_date = booking.get("event_date")
    total_price = float(booking.get("total_price") or 0)
    charge_amount, refund_amount = get_cancellation_charge(event_date, total_price)

    if request.method == "GET":
        return render_template(
            "booking/cancel_confirm.html",
            booking=booking,
            charge_amount=charge_amount,
            refund_amount=refund_amount,
        )

    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("my_bookings"))
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM tickets WHERE ticket_id = %s AND user_id = %s", (booking_id, user_id))
        if cur.rowcount == 0:
            conn.rollback()
            cur.close()
            conn.close()
            flash("Booking not found.", "error")
            return redirect(url_for("my_bookings"))
        cur.execute(
            "UPDATE events SET available_tickets = available_tickets + %s WHERE event_id = %s",
            (booking["quantity"], booking["event_id"]),
        )
        cur.execute("SELECT COUNT(*) AS n FROM waiting_list WHERE event_id = %s", (booking["event_id"],))
        wait_count = cur.fetchone()[0]
        conn.commit()
        cur.close()
        conn.close()
        if wait_count and wait_count > 0:
            flash("Booking cancelled. A user on the waiting list has been notified.", "success")
        else:
            flash("Booking cancelled. Refund: £{:.2f}".format(refund_amount), "success")
        return redirect(url_for("my_bookings"))
    except MySQLError as e:
        if conn:
            conn.rollback()
            conn.close()
        app.logger.exception("Cancel booking failed: %s", e)
        flash("Cancellation failed. Please try again.", "error")
        return redirect(url_for("my_bookings"))


@app.route("/join-waiting-list/<int:event_id>", methods=["POST"])
def join_waiting_list(event_id):
    user_id = session.get("user_id")
    if not user_id:
        flash("Please sign in to join the waiting list.", "error")
        return redirect(url_for("event_detail", event_id=event_id))

    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("event_detail", event_id=event_id))
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM waiting_list WHERE user_id = %s AND event_id = %s", (user_id, event_id))
        if cur.fetchone():
            flash("You are already on the waiting list for this event.", "info")
            cur.close()
            conn.close()
            return redirect(url_for("event_detail", event_id=event_id))
        cur.execute("INSERT INTO waiting_list (user_id, event_id) VALUES (%s, %s)", (user_id, event_id))
        conn.commit()
        cur.close()
        conn.close()
        flash("You have been added to the waiting list.", "success")
        return redirect(url_for("event_detail", event_id=event_id))
    except MySQLError as e:
        if conn:
            conn.rollback()
            conn.close()
        app.logger.exception("Join waiting list failed: %s", e)
        flash("Could not join waiting list. Please try again.", "error")
        return redirect(url_for("event_detail", event_id=event_id))


@app.route("/my-bookings")
def my_bookings():
    user_id = session.get("user_id")
    if not user_id:
        flash("Please sign in to view your bookings.", "error")
        return redirect(url_for("index"))

    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("index"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT t.ticket_id, t.event_id, t.quantity, t.total_price, t.purchase_date, "
            "e.title AS event_title, e.event_date FROM tickets t "
            "JOIN events e ON t.event_id = e.event_id WHERE t.user_id = %s "
            "ORDER BY t.purchase_date DESC",
            (user_id,),
        )
        bookings = cur.fetchall()
        cur.execute(
            "SELECT w.id, w.event_id, w.created_at, e.title AS event_title, e.event_date, "
            "(SELECT COUNT(*) FROM waiting_list w2 WHERE w2.event_id = w.event_id AND w2.created_at <= w.created_at) AS position "
            "FROM waiting_list w JOIN events e ON w.event_id = e.event_id "
            "WHERE w.user_id = %s ORDER BY w.created_at DESC",
            (user_id,),
        )
        waiting = cur.fetchall()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        flash("Error loading bookings.", "error")
        return redirect(url_for("index"))
    return render_template("booking/my_bookings.html", bookings=bookings, waiting=waiting)


@app.route("/profile", methods=["GET", "POST"])
def profile():
    user_id = session.get("user_id")
    if not user_id:
        flash("Please sign in to view your profile.", "error")
        return redirect(url_for("index"))

    if request.method == "GET":
        user = _get_profile_user(user_id)
        if not user:
            flash("Profile not found.", "error")
            return redirect(url_for("index"))
        return render_template("profile.html", user=user)

    username = (request.form.get("username") or "").strip()
    if not username:
        flash("Username is required.", "error")
        return render_template("profile.html", user=_get_profile_user(user_id))
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("profile.html", user=_get_profile_user(user_id))
    try:
        cur = conn.cursor()
        cur.execute("UPDATE users SET username=%s WHERE user_id=%s", (username, user_id))
        conn.commit()
        session["username"] = username
        cur.close()
        conn.close()
        flash("Profile updated.", "success")
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to update profile.", "error")
    return redirect(url_for("profile"))


@app.route("/profile/change-password", methods=["POST"])
def profile_change_password():
    user_id = session.get("user_id")
    if not user_id:
        flash("Please sign in.", "error")
        return redirect(url_for("index"))
    current = request.form.get("current_password") or ""
    new_pwd = request.form.get("new_password") or ""
    confirm = request.form.get("new_password_confirm") or ""
    if not current or not new_pwd or not confirm:
        flash("Please fill in current password, new password and confirmation.", "error")
        return redirect(url_for("profile"))
    if new_pwd != confirm:
        flash("New password and confirmation do not match.", "error")
        return redirect(url_for("profile"))
    if len(new_pwd) < 6:
        flash("New password must be at least 6 characters.", "error")
        return redirect(url_for("profile"))
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("profile"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT password_hash FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not check_password_hash(row["password_hash"], current):
            cur.close()
            conn.close()
            flash("Current password is incorrect.", "error")
            return redirect(url_for("profile"))
        pwd_hash = generate_password_hash(new_pwd, method="pbkdf2:sha256")
        cur.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (pwd_hash, user_id))
        conn.commit()
        cur.close()
        conn.close()
        flash("Password updated.", "success")
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to update password.", "error")
    return redirect(url_for("profile"))


@app.route("/events/new", methods=["GET", "POST"])
@admin_required
def event_create():
    return redirect(url_for("admin_event_add"))


@app.route("/events/<int:event_id>/edit", methods=["GET", "POST"])
@admin_required
def event_edit(event_id):
    return redirect(url_for("admin_event_edit", event_id=event_id))


# admin
@app.route("/admin")
@admin_required
def admin_dashboard():
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("index"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COUNT(*) AS n FROM events")
        total_events = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM tickets")
        total_bookings = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM users")
        total_users = cur.fetchone()["n"]
        cur.execute("SELECT COALESCE(SUM(total_price), 0) AS rev FROM tickets")
        total_revenue = float(cur.fetchone()["rev"] or 0)
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        total_events = total_bookings = total_users = 0
        total_revenue = 0.0
    return render_template(
        "admin/dashboard.html",
        total_events=total_events,
        total_bookings=total_bookings,
        total_users=total_users,
        total_revenue=total_revenue,
    )


@app.route("/admin/events", methods=["GET"])
@admin_required
def admin_events_list():
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_dashboard"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT e.event_id, e.category_id, e.title, e.event_date, e.price, e.available_tickets, c.category_name "
            "FROM events e LEFT JOIN categories c ON e.category_id = c.category_id ORDER BY e.event_date DESC"
        )
        events = cur.fetchall()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        events = []
    return render_template("admin/events_list.html", events=events)


@app.route("/admin/events/add", methods=["GET", "POST"])
@admin_required
def admin_event_add():
    if request.method == "GET":
        return render_template("admin/event_form.html", event=None, categories=_get_categories())
    title = (request.form.get("title") or "").strip()
    description = (request.form.get("description") or "").strip()
    category_id = request.form.get("category_id", type=int)
    event_date = request.form.get("event_date") or None
    price = request.form.get("price", type=float)
    available_tickets = request.form.get("available_tickets", type=int)
    image = (request.form.get("image") or "").strip() or None
    if not category_id:
        flash("Please select a category.", "error")
        return render_template("admin/event_form.html", event=None, categories=_get_categories())
    if available_tickets is None or available_tickets < 0:
        flash("Invalid available tickets.", "error")
        return render_template("admin/event_form.html", event=None, categories=_get_categories())
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("admin/event_form.html", event=None, categories=_get_categories())
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO events (category_id, title, description, event_date, price, available_tickets, image) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (category_id, title, description, event_date, price, available_tickets, image),
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Event added.", "success")
        return redirect(url_for("admin_events_list"))
    except MySQLError as e:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to add event: " + str(e)[:200], "error")
        return render_template("admin/event_form.html", event=None, categories=_get_categories())


@app.route("/admin/events/<int:event_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_event_edit(event_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_events_list"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT event_id, category_id, title, description, event_date, price, available_tickets, image FROM events WHERE event_id = %s",
            (event_id,),
        )
        event = cur.fetchone()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        event = None
    if not event:
        flash("Event not found.", "error")
        return redirect(url_for("admin_events_list"))
    if request.method == "GET":
        return render_template("admin/event_form.html", event=event, categories=_get_categories())
    title = (request.form.get("title") or "").strip()
    description = (request.form.get("description") or "").strip()
    category_id = request.form.get("category_id", type=int)
    event_date = request.form.get("event_date") or None
    price = request.form.get("price", type=float)
    available_tickets = request.form.get("available_tickets", type=int)
    image = (request.form.get("image") or "").strip() or None
    if not category_id:
        flash("Please select a category.", "error")
        return render_template("admin/event_form.html", event=event, categories=_get_categories())
    if available_tickets is None or available_tickets < 0:
        flash("Invalid available tickets.", "error")
        return render_template("admin/event_form.html", event=event, categories=_get_categories())
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("admin/event_form.html", event=event, categories=_get_categories())
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE events SET category_id=%s, title=%s, description=%s, event_date=%s, price=%s, available_tickets=%s, image=%s WHERE event_id=%s",
            (category_id, title, description, event_date, price, available_tickets, image, event_id),
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Event updated.", "success")
        return redirect(url_for("admin_events_list"))
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to update event.", "error")
        return render_template("admin/event_form.html", event=event, categories=_get_categories())


@app.route("/admin/events/<int:event_id>/delete", methods=["POST"])
@admin_required
def admin_event_delete(event_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_events_list"))
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM events WHERE event_id = %s", (event_id,))
        conn.commit()
        cur.close()
        conn.close()
        flash("Event deleted.", "success")
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to delete event.", "error")
    return redirect(url_for("admin_events_list"))


@app.route("/admin/categories", methods=["GET"])
@admin_required
def admin_categories_list():
    return render_template("admin/categories_list.html", categories=_get_categories())


@app.route("/admin/categories/add", methods=["GET", "POST"])
@admin_required
def admin_category_add():
    if request.method == "GET":
        return render_template("admin/category_form.html", category=None)
    name = (request.form.get("category_name") or "").strip()
    if not name:
        flash("Category name is required.", "error")
        return render_template("admin/category_form.html", category=None)
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("admin/category_form.html", category=None)
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO categories (category_name) VALUES (%s)", (name,))
        conn.commit()
        cur.close()
        conn.close()
        flash("Category added.", "success")
        return redirect(url_for("admin_categories_list"))
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to add category.", "error")
        return render_template("admin/category_form.html", category=None)


@app.route("/admin/categories/<int:category_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_category_edit(category_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_categories_list"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT category_id, category_name FROM categories WHERE category_id = %s", (category_id,))
        category = cur.fetchone()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        category = None
    if not category:
        flash("Category not found.", "error")
        return redirect(url_for("admin_categories_list"))
    if request.method == "GET":
        return render_template("admin/category_form.html", category=category)
    name = (request.form.get("category_name") or "").strip()
    if not name:
        flash("Category name is required.", "error")
        return render_template("admin/category_form.html", category=category)
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("admin/category_form.html", category=category)
    try:
        cur = conn.cursor()
        cur.execute("UPDATE categories SET category_name=%s WHERE category_id=%s", (name, category_id))
        conn.commit()
        cur.close()
        conn.close()
        flash("Category updated.", "success")
        return redirect(url_for("admin_categories_list"))
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to update category.", "error")
        return render_template("admin/category_form.html", category=category)


@app.route("/admin/categories/<int:category_id>/delete", methods=["POST"])
@admin_required
def admin_category_delete(category_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_categories_list"))
    try:
        cur = conn.cursor()
        cur.execute("UPDATE events SET category_id = NULL WHERE category_id = %s", (category_id,))
        cur.execute("DELETE FROM categories WHERE category_id = %s", (category_id,))
        conn.commit()
        cur.close()
        conn.close()
        flash("Category deleted.", "success")
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to delete category.", "error")
    return redirect(url_for("admin_categories_list"))


@app.route("/admin/users")
@admin_required
def admin_users_list():
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_dashboard"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT user_id, username, email, usertype FROM users ORDER BY user_id")
        users = cur.fetchall()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        users = []
    return render_template("admin/users_list.html", users=users)


@app.route("/admin/users/<int:user_id>/reset-password", methods=["GET", "POST"])
@admin_required
def admin_user_reset_password(user_id):
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_users_list"))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT user_id, username, email FROM users WHERE user_id = %s", (user_id,))
        user = cur.fetchone()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        user = None
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("admin_users_list"))
    if request.method == "GET":
        return render_template("admin/user_reset_password.html", user=user)
    new_password = request.form.get("new_password") or ""
    if len(new_password) < 6:
        flash("Password must be at least 6 characters.", "error")
        return render_template("admin/user_reset_password.html", user=user)
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return render_template("admin/user_reset_password.html", user=user)
    try:
        cur = conn.cursor()
        pwd_hash = generate_password_hash(new_password, method="pbkdf2:sha256")
        cur.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (pwd_hash, user_id))
        conn.commit()
        cur.close()
        conn.close()
        flash("Password reset successfully.", "success")
        return redirect(url_for("admin_users_list"))
    except MySQLError:
        if conn:
            conn.rollback()
            conn.close()
        flash("Failed to reset password.", "error")
        return render_template("admin/user_reset_password.html", user=user)


@app.route("/admin/bookings")
@admin_required
def admin_bookings_list():
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_dashboard"))
    event_id_filter = request.args.get("event_id", type=int)
    user_id_filter = request.args.get("user_id", type=int)
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT event_id, title AS event_title, available_tickets FROM events ORDER BY title")
        event_options = cur.fetchall()
        q = (
            "SELECT t.ticket_id, t.user_id, t.event_id, t.quantity, t.total_price, t.purchase_date, "
            "e.title AS event_title, e.available_tickets, u.username FROM tickets t "
            "JOIN events e ON t.event_id = e.event_id LEFT JOIN users u ON t.user_id = u.user_id WHERE 1=1"
        )
        params = []
        if event_id_filter:
            q += " AND t.event_id = %s"
            params.append(event_id_filter)
        if user_id_filter:
            q += " AND t.user_id = %s"
            params.append(user_id_filter)
        q += " ORDER BY t.purchase_date DESC"
        cur.execute(q, tuple(params) if params else None)
        bookings = cur.fetchall()
        cur.execute("SELECT event_id, COUNT(*) AS cnt FROM waiting_list GROUP BY event_id")
        wait_counts = {row["event_id"]: row["cnt"] for row in cur.fetchall()}
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        bookings = []
        event_options = []
        wait_counts = {}
    return render_template(
        "admin/bookings_list.html",
        bookings=bookings,
        event_options=event_options,
        event_id_filter=event_id_filter,
        user_id_filter=user_id_filter,
        wait_counts=wait_counts,
    )


@app.route("/admin/reports")
@admin_required
def admin_reports():
    conn = get_db()
    if not conn:
        flash("Database unavailable.", "error")
        return redirect(url_for("admin_dashboard"))
    year = request.args.get("year", type=int) or date.today().year
    category_id = request.args.get("category_id", type=int)
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT e.event_id, e.title, COALESCE(SUM(t.total_price), 0) AS profit FROM events e "
            "LEFT JOIN tickets t ON e.event_id = t.event_id GROUP BY e.event_id, e.title"
        )
        profit_per_event = cur.fetchall()
        cur.execute(
            "SELECT e.event_id, e.title, COUNT(t.ticket_id) AS booking_count FROM events e "
            "LEFT JOIN tickets t ON e.event_id = t.event_id GROUP BY e.event_id, e.title"
        )
        bookings_per_event = cur.fetchall()
        cur.execute(
            "SELECT e.event_id, e.title, e.event_date FROM events e WHERE YEAR(e.event_date) = %s ORDER BY e.event_date",
            (year,),
        )
        events_in_year = cur.fetchall()
        cur.execute("SELECT event_id, title, available_tickets FROM events ORDER BY title")
        available_per_event = cur.fetchall()
        cur.execute("SELECT category_id, category_name FROM categories ORDER BY category_name")
        category_options = cur.fetchall()
        q = (
            "SELECT e.event_id, e.title, e.event_date, e.category_id, c.category_name "
            "FROM events e LEFT JOIN categories c ON e.category_id = c.category_id WHERE e.event_date >= CURDATE()"
        )
        params = []
        if category_id:
            q += " AND e.category_id = %s"
            params.append(category_id)
        q += " ORDER BY e.event_date"
        cur.execute(q, tuple(params) if params else None)
        upcoming_by_category = cur.fetchall()
        cur.close()
        conn.close()
    except MySQLError:
        if conn:
            conn.close()
        profit_per_event = bookings_per_event = events_in_year = available_per_event = upcoming_by_category = []
        category_options = []
    return render_template(
        "admin/reports.html",
        profit_per_event=profit_per_event,
        bookings_per_event=bookings_per_event,
        events_in_year=events_in_year,
        available_per_event=available_per_event,
        upcoming_by_category=upcoming_by_category,
        category_options=category_options,
        year=year,
        category_id_filter=category_id,
    )


# api
@app.route("/api/categories", methods=["GET"])
def api_categories():
    conn = get_db()
    if not conn:
        return jsonify({"error": "Database unavailable"}), 503
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT category_id, category_name FROM categories ORDER BY category_name")
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return jsonify(rows)
    except MySQLError as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/events", methods=["GET"])
def api_events():
    conn = get_db()
    if not conn:
        return jsonify({"error": "Database unavailable"}), 503
    category_id = request.args.get("category_id", type=int)
    try:
        cur = conn.cursor(dictionary=True)
        if category_id is not None:
            cur.execute(
                "SELECT e.event_id, e.category_id, e.title, e.description, e.event_date, e.price, "
                "e.available_tickets, e.image, e.created_at FROM events e WHERE e.category_id = %s ORDER BY e.event_date",
                (category_id,),
            )
        else:
            cur.execute(
                "SELECT e.event_id, e.category_id, e.title, e.description, e.event_date, e.price, "
                "e.available_tickets, e.image, e.created_at FROM events e ORDER BY e.event_date"
            )
        rows = cur.fetchall()
        for r in rows:
            if r.get("event_date"):
                r["event_date"] = r["event_date"].isoformat()
            if r.get("created_at"):
                r["created_at"] = r["created_at"].isoformat()
            if r.get("price") is not None:
                r["price"] = float(r["price"])
        cur.close()
        conn.close()
        return jsonify(rows)
    except MySQLError as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/events/<int:event_id>", methods=["GET"])
def api_event_by_id(event_id):
    conn = get_db()
    if not conn:
        return jsonify({"error": "Database unavailable"}), 503
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT e.event_id, e.category_id, e.title, e.description, e.event_date, e.price, "
            "e.available_tickets, e.image, e.created_at FROM events e WHERE e.event_id = %s",
            (event_id,),
        )
        row = cur.fetchone()
        cur.close()
        conn.close()
        if not row:
            return jsonify({"error": "Event not found"}), 404
        if row.get("event_date"):
            row["event_date"] = row["event_date"].isoformat()
        if row.get("created_at"):
            row["created_at"] = row["created_at"].isoformat()
        if row.get("price") is not None:
            row["price"] = float(row["price"])
        return jsonify(row)
    except MySQLError as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/health", methods=["GET"])
def api_health():
    conn = get_db()
    db_ok = False
    if conn:
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            db_ok = True
            cur.close()
        except Exception:
            pass
        finally:
            conn.close()
    return jsonify({"status": "ok", "database": "connected" if db_ok else "disconnected"})


# errors
@app.errorhandler(404)
def page_not_found(e):
    return render_template("404.html"), 404


@app.errorhandler(500)
def internal_error(e):
    return render_template("500.html"), 500


if __name__ == "__main__":
    app.run(debug=True, port=5000)

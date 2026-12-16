
import os
import secrets
import hmac

from datetime import datetime
from urllib.parse import quote

from dotenv import load_dotenv

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    abort
)

from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    login_required,
    logout_user,
    current_user
)

from flask_wtf.csrf import CSRFProtect
from itsdangerous import URLSafeTimedSerializer, BadSignature
from sqlalchemy import inspect, text

from database import db, SMSLink, LinkVisit


# --------------------------------------------------
# APPLICATION CONFIGURATION
# --------------------------------------------------

load_dotenv()

app = Flask(__name__)

app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")

database_url = os.getenv("DATABASE_URL")

if database_url and database_url.startswith("postgres://"):
    database_url = database_url.replace(
        "postgres://",
        "postgresql://",
        1
    )

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

if os.getenv("FLASK_ENV") == "production":
    app.config["SESSION_COOKIE_SECURE"] = True
    app.config["PREFERRED_URL_SCHEME"] = "https"

if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY environment variable is missing.")

if not app.config["SQLALCHEMY_DATABASE_URI"]:
    raise RuntimeError("DATABASE_URL environment variable is missing.")


# --------------------------------------------------
# DATABASE AND SECURITY
# --------------------------------------------------

db.init_app(app)

csrf = CSRFProtect(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

confirmation_serializer = URLSafeTimedSerializer(
    app.config["SECRET_KEY"],
    salt="sms-visit-confirmation"
)


# --------------------------------------------------
# DATABASE INITIALIZATION AND MIGRATION
# --------------------------------------------------

with app.app_context():

    db.create_all()

    columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("link_visits")
    }

    with db.engine.begin() as connection:

        if "confirmed_at" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE link_visits "
                    "ADD COLUMN confirmed_at TIMESTAMP NULL"
                )
            )

        if "reference_number" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE link_visits "
                    "ADD COLUMN reference_number VARCHAR(6) NULL"
                )
            )


# --------------------------------------------------
# GENERATE UNIQUE SIX-DIGIT REFERENCE
# --------------------------------------------------

def generate_reference_number():

    for attempt in range(100):

        reference = str(
            secrets.randbelow(900000) + 100000
        )

        existing = LinkVisit.query.filter_by(
            reference_number=reference
        ).first()

        if not existing:
            return reference

    raise RuntimeError(
        "Could not generate a unique reference number."
    )


# --------------------------------------------------
# ADMIN USER
# --------------------------------------------------

class Admin(UserMixin):

    def __init__(self, username):
        self.id = username


@login_manager.user_loader
def load_user(username):

    if username == os.getenv("ADMIN_USERNAME"):
        return Admin(username)

    return None


# --------------------------------------------------
# HOME
# --------------------------------------------------

@app.route("/")
def home():

    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    return redirect(url_for("login"))


# --------------------------------------------------
# ADMIN LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form.get("username", "")
        password = request.form.get("password", "")

        correct_username = os.getenv("ADMIN_USERNAME", "")
        correct_password = os.getenv("ADMIN_PASSWORD", "")

        valid_username = hmac.compare_digest(
            username,
            correct_username
        )

        valid_password = hmac.compare_digest(
            password,
            correct_password
        )

        if valid_username and valid_password:
            login_user(Admin(username))
            return redirect(url_for("dashboard"))

        flash("Invalid username or password.", "error")

    return render_template("login.html")


# --------------------------------------------------
# ADMIN LOGOUT
# --------------------------------------------------

@app.route("/logout", methods=["POST"])
@login_required
def logout():

    logout_user()

    flash("You have logged out successfully.", "success")

    return redirect(url_for("login"))


# --------------------------------------------------
# ADMIN DASHBOARD
# --------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():

    links = SMSLink.query.order_by(
        SMSLink.created_at.desc()
    ).all()

    return render_template(
        "dashboard.html",
        links=links,
        total_links=SMSLink.query.count(),
        total_visits=LinkVisit.query.count(),
        selected_visits=None,
        selected_link=None
    )


# --------------------------------------------------
# CREATE SMS LINK
# --------------------------------------------------

@app.route("/create", methods=["GET", "POST"])
@login_required
def create_link():

    if request.method == "POST":

        phone_number = request.form.get(
            "phone_number", ""
        ).strip()

        message = request.form.get(
            "message", ""
        ).strip()

        if not phone_number:
            flash("Please enter a phone number.", "error")
            return redirect(url_for("create_link"))

        if len(phone_number) > 255:
            flash(
                "Phone number input must be under 255 characters.",
                "error"
            )
            return redirect(url_for("create_link"))

        if not message:
            flash("Please enter a message.", "error")
            return redirect(url_for("create_link"))

        if len(message) > 1000:
            flash("Message must be under 1000 characters.", "error")
            return redirect(url_for("create_link"))

        token = secrets.token_urlsafe(18)

        new_link = SMSLink(
            token=token,
            phone_number=phone_number,
            message=message,
            created_at=datetime.utcnow(),
            active=True
        )

        db.session.add(new_link)
        db.session.commit()

        flash(
            "Your SMS draft link has been generated!",
            "success"
        )

        return redirect(url_for("dashboard"))

    return render_template("create_link.html")


# --------------------------------------------------
# PUBLIC SMS LINK
# --------------------------------------------------

@app.route("/s/<token>")
def open_link(token):

    link = SMSLink.query.filter_by(
        token=token,
        active=True
    ).first()

    if not link:
        abort(404)

    # Generate a reference for this individual visit.
    reference_number = generate_reference_number()

    visit = LinkVisit(
        link_id=link.id,
        visited_at=datetime.utcnow(),
        verification_status="Not confirmed",
        reference_number=reference_number
    )

    db.session.add(visit)
    db.session.commit()

    # Create a signed token for this individual visit.
    confirmation_token = confirmation_serializer.dumps({
        "visit_id": visit.id,
        "link_id": link.id,
        "link_token": link.token
    })

    encoded_message = quote(link.message, safe="")
    encoded_number = quote(link.phone_number, safe="")

    sms_url = (
        f"sms:{encoded_number}?body={encoded_message}"
    )

    return render_template(
        "open_link.html",
        link=link,
        sms_url=sms_url,
        confirmation_token=confirmation_token,
        reference_number=reference_number
    )


# --------------------------------------------------
# VISITOR SMS CONFIRMATION
# --------------------------------------------------

@app.route("/confirm/<token>", methods=["POST"])
def confirm_sms(token):

    signed_token = request.form.get(
        "confirmation_token",
        ""
    )

    if not signed_token:
        abort(400)

    try:

        payload = confirmation_serializer.loads(
            signed_token,
            max_age=86400
        )

    except BadSignature:
        abort(400)

    if payload.get("link_token") != token:
        abort(400)

    link = db.session.get(
        SMSLink,
        payload.get("link_id")
    )

    if not link or link.token != token:
        abort(404)

    visit = db.session.get(
        LinkVisit,
        payload.get("visit_id")
    )

    if not visit or visit.link_id != link.id:
        abort(404)

    if visit.verification_status != "SMS confirmed":

        visit.verification_status = "SMS confirmed"
        visit.confirmed_at = datetime.utcnow()

        db.session.commit()

    return render_template(
        "confirmation.html",
        reference_number=visit.reference_number
    )


# --------------------------------------------------
# ENABLE / DISABLE LINK
# --------------------------------------------------

@app.route("/toggle/<int:link_id>", methods=["POST"])
@login_required
def toggle_link(link_id):

    link = db.session.get(SMSLink, link_id)

    if not link:
        abort(404)

    link.active = not link.active

    db.session.commit()

    flash("Link status updated.", "success")

    return redirect(url_for("dashboard"))


# --------------------------------------------------
# DELETE LINK
# --------------------------------------------------

@app.route("/delete/<int:link_id>", methods=["POST"])
@login_required
def delete_link(link_id):

    link = db.session.get(SMSLink, link_id)

    if not link:
        abort(404)

    db.session.delete(link)
    db.session.commit()

    flash("Link deleted successfully.", "success")

    return redirect(url_for("dashboard"))


# --------------------------------------------------
# LINK ACTIVITY
# --------------------------------------------------

@app.route("/activity/<int:link_id>")
@login_required
def activity(link_id):

    link = db.session.get(SMSLink, link_id)

    if not link:
        abort(404)

    visits = LinkVisit.query.filter_by(
        link_id=link.id
    ).order_by(
        LinkVisit.visited_at.desc()
    ).all()

    return render_template(
        "dashboard.html",
        links=[link],
        total_links=1,
        total_visits=len(visits),
        selected_visits=visits,
        selected_link=link
    )


# --------------------------------------------------
# 404 ERROR
# --------------------------------------------------

@app.errorhandler(404)
def not_found(error):

    return "Link not found or inactive.", 404


# --------------------------------------------------
# RUN APPLICATION
# --------------------------------------------------

if __name__ == "__main__":

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )

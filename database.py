
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


# ==================================
# SMS LINK MODEL
# ==================================

class SMSLink(db.Model):

    __tablename__ = "sms_links"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    token = db.Column(
        db.String(64),
        unique=True,
        nullable=False,
        index=True
    )

    phone_number = db.Column(
        db.String(255),
        nullable=False,
        default=""
    )

    message = db.Column(
        db.Text,
        nullable=False
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False
    )

    active = db.Column(
        db.Boolean,
        default=True,
        nullable=False
    )

    # Automatically delete visits when their SMS link is deleted
    visits = db.relationship(
        "LinkVisit",
        backref="sms_link",
        lazy=True,
        cascade="all, delete-orphan",
        passive_deletes=True
    )


# ==================================
# LINK VISIT MODEL
# ==================================

class LinkVisit(db.Model):

    __tablename__ = "link_visits"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    link_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "sms_links.id",
            ondelete="CASCADE"
        ),
        nullable=False,
        index=True
    )

    visited_at = db.Column(
        db.DateTime,
        nullable=False
    )

    verification_status = db.Column(
        db.String(30),
        default="Not verified",
        nullable=False
    )

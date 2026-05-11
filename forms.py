"""WTForms with server-side validation."""
from datetime import date
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileRequired
from wtforms import (
    StringField,
    PasswordField,
    SubmitField,
    DateField,
    SelectField,
    TextAreaField,
    BooleanField,
    IntegerField,
)
from wtforms.validators import (
    DataRequired,
    Email,
    Length,
    EqualTo,
    Regexp,
    NumberRange,
    ValidationError,
)


class RegisterForm(FlaskForm):
    full_name = StringField(
        "Full Name", validators=[DataRequired(), Length(min=2, max=120)]
    )
    email = StringField(
        "Email", validators=[DataRequired(), Email(), Length(max=255)]
    )
    password = PasswordField(
        "Password",
        validators=[
            DataRequired(),
            Length(min=8, message="Password must be at least 8 characters."),
        ],
    )
    confirm_password = PasswordField(
        "Confirm Password",
        validators=[DataRequired(), EqualTo("password", message="Passwords must match.")],
    )
    submit = SubmitField("Register")


class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Email()])
    password = PasswordField("Password", validators=[DataRequired()])
    remember = BooleanField("Remember me")
    submit = SubmitField("Login")


class ForgotPasswordForm(FlaskForm):
    email = StringField(
        "Registered Email",
        validators=[DataRequired(), Email(), Length(max=255)],
    )
    submit = SubmitField("Send Reset Link")


class ResetPasswordForm(FlaskForm):
    password = PasswordField(
        "New Password",
        validators=[
            DataRequired(),
            Length(min=8, message="Password must be at least 8 characters."),
        ],
    )
    confirm_password = PasswordField(
        "Confirm New Password",
        validators=[DataRequired(), EqualTo("password", message="Passwords must match.")],
    )
    submit = SubmitField("Reset Password")


class ApplicationForm(FlaskForm):
    full_name = StringField(
        "Full Name", validators=[DataRequired(), Length(min=2, max=120)]
    )
    father_name = StringField(
        "Father's Name", validators=[DataRequired(), Length(min=2, max=120)]
    )
    dob = DateField("Date of Birth", validators=[DataRequired()])
    gender = SelectField(
        "Gender",
        choices=[("Male", "Male"), ("Female", "Female"), ("Other", "Other")],
        validators=[DataRequired()],
    )
    category = SelectField(
        "Category",
        choices=[
            ("General", "General"),
            ("OBC", "OBC"),
            ("SC", "SC"),
            ("ST", "ST"),
            ("EWS", "EWS"),
        ],
        validators=[DataRequired()],
    )
    mobile = StringField(
        "Mobile",
        validators=[
            DataRequired(),
            Regexp(r"^[6-9]\d{9}$", message="Enter a valid 10-digit mobile number."),
        ],
    )
    email = StringField(
        "Email", validators=[DataRequired(), Email(), Length(max=255)]
    )
    address = TextAreaField(
        "Address", validators=[DataRequired(), Length(min=10, max=500)]
    )
    qualification = SelectField(
        "Qualification",
        choices=[
            ("10th Pass", "10th Pass"),
            ("12th Pass", "12th Pass"),
            ("ITI", "ITI"),
            ("Diploma", "Diploma"),
            ("Graduate", "Graduate"),
            ("Post Graduate", "Post Graduate"),
        ],
        validators=[DataRequired()],
    )
    post_applied = SelectField(
        "Post Applied For",
        choices=[
            ("Supervisor (Operation)", "Supervisor (Operation)"),
            ("Maintenance Technician", "Maintenance Technician"),
            ("Ticket Checker / Host", "Ticket Checker / Host"),
        ],
        validators=[DataRequired()],
    )
    photo = FileField(
        "Passport Photo (JPG/PNG, max 2MB)",
        validators=[
            FileRequired(),
            FileAllowed(["jpg", "jpeg", "png"], "Only JPG/PNG images allowed."),
        ],
    )
    signature = FileField(
        "Signature (JPG/PNG, max 2MB)",
        validators=[
            FileRequired(),
            FileAllowed(["jpg", "jpeg", "png"], "Only JPG/PNG images allowed."),
        ],
    )
    document = FileField(
        "Education Certificate (PDF/JPG/PNG, max 5MB)",
        validators=[
            FileRequired(),
            FileAllowed(["pdf", "jpg", "jpeg", "png"], "PDF/JPG/PNG only."),
        ],
    )
    declaration = BooleanField(
        "I declare that the information provided is true.",
        validators=[DataRequired(message="You must accept the declaration.")],
    )
    submit = SubmitField("Proceed to Payment")

    def validate_dob(self, field):
        today = date.today()
        age = today.year - field.data.year - (
            (today.month, today.day) < (field.data.month, field.data.day)
        )
        if age < 18:
            raise ValidationError("Applicant must be at least 18 years old.")
        if age > 60:
            raise ValidationError("Applicant must be 60 years or younger.")


# NOTE: PaymentConfirmForm has been removed.
# The OCR / screenshot-upload verification flow is no longer used on the
# main site. After payment the candidate just clicks "I have paid", which
# hits /payment/done/<id> directly and the separate email-sender website
# handles the receipt + email.

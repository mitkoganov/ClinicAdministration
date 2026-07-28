import pytest

from app.core.notification_rendering import (
    ALLOWED_TEMPLATE_VARIABLES,
    MAX_BODY_LENGTH_SMS,
    SYNTHETIC_PREVIEW_CONTEXT,
    TemplateRenderError,
    TemplateValidationError,
    extract_template_variables,
    render_template,
    validate_template_content,
)


def test_synthetic_context_covers_every_allowlisted_variable():
    assert set(SYNTHETIC_PREVIEW_CONTEXT) == ALLOWED_TEMPLATE_VARIABLES


def test_render_with_allowlisted_variable_succeeds():
    result = render_template(
        subject="Здравейте, {{ patient_display_name }}",
        body="Часът Ви е {{ appointment_time }}.",
        context=SYNTHETIC_PREVIEW_CONTEXT,
        autoescape=False,
    )
    assert result.subject == "Здравейте, Иван Иванов"
    assert result.body == "Часът Ви е 14:30."


def test_undefined_variable_raises():
    with pytest.raises(TemplateRenderError):
        render_template(
            subject=None,
            body="{{ patient_national_id }}",
            context=SYNTHETIC_PREVIEW_CONTEXT,
            autoescape=False,
        )


def test_non_allowlisted_context_key_rejected():
    with pytest.raises(TemplateRenderError):
        render_template(
            subject=None,
            body="{{ patient_display_name }}",
            context={"patient_display_name": "x", "secret": "y"},
            autoescape=False,
        )


def test_sandboxed_environment_blocks_attribute_traversal():
    with pytest.raises(TemplateRenderError):
        render_template(
            subject=None,
            body="{{ ''.__class__.__mro__[1].__subclasses__() }}",
            context=SYNTHETIC_PREVIEW_CONTEXT,
            autoescape=False,
        )


def test_email_autoescape_enabled():
    result = render_template(
        subject=None,
        body="{{ patient_display_name }}",
        context={"patient_display_name": "<b>Иван</b>"},
        autoescape=True,
    )
    assert "&lt;b&gt;" in result.body


def test_sms_autoescape_disabled():
    result = render_template(
        subject=None,
        body="{{ patient_display_name }}",
        context={"patient_display_name": "<b>Иван</b>"},
        autoescape=False,
    )
    assert result.body == "<b>Иван</b>"


def test_syntax_error_raises_render_error():
    with pytest.raises(TemplateRenderError):
        render_template(
            subject=None,
            body="{{ unterminated",
            context=SYNTHETIC_PREVIEW_CONTEXT,
            autoescape=False,
        )


def test_extract_template_variables():
    variables = extract_template_variables(
        subject="{{ patient_display_name }}", body="{{ appointment_date }}"
    )
    assert variables == {"patient_display_name", "appointment_date"}


def test_validate_template_content_subject_too_long():
    with pytest.raises(TemplateValidationError):
        validate_template_content(
            subject="x" * 201, body="ok", channel_max_body_length=MAX_BODY_LENGTH_SMS
        )


def test_validate_template_content_body_too_long():
    with pytest.raises(TemplateValidationError):
        validate_template_content(
            subject=None,
            body="x" * (MAX_BODY_LENGTH_SMS + 1),
            channel_max_body_length=MAX_BODY_LENGTH_SMS,
        )


def test_validate_template_content_forbidden_literal():
    with pytest.raises(TemplateValidationError):
        validate_template_content(
            subject=None,
            body="your password is stored",
            channel_max_body_length=MAX_BODY_LENGTH_SMS,
        )


def test_validate_template_content_ok():
    validate_template_content(
        subject="Reminder", body="See you soon.", channel_max_body_length=MAX_BODY_LENGTH_SMS
    )

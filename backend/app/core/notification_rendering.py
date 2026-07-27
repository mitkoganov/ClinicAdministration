"""MED-007: sandboxed, allowlisted notification template rendering.

Pure/framework-free (no DB, no Settings, no models) - mirrors
`app.core.identifier_encryption`'s shape: independently unit-testable,
reusable by any service that needs to render a subject/body pair safely.

Security posture (see tasks/current/task.md "Template rendering
security"):
  * `jinja2.sandbox.SandboxedEnvironment` - blocks attribute/method access
    to unsafe/private objects, blocks `__subclasses__`-style traversal.
  * `StrictUndefined` - referencing any variable not present in the
    context raises `jinja2.UndefinedError` rather than silently rendering
    an empty string. Combined with an explicit, minimal context built ONLY
    from `ALLOWED_TEMPLATE_VARIABLES`, this makes "unknown variable" a hard
    validation error.
  * No `FileSystemLoader` - templates are rendered directly from a string
    via `Environment.from_string`, never loaded from disk.
  * No `eval`, no custom template language, no unrestricted `Environment`.
  * Autoescape is enabled for EMAIL (HTML-safety, even though this
    foundation only ever renders plain text - cheap insurance) and
    disabled for SMS/INTERNAL.
"""

from dataclasses import dataclass

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError
from jinja2.exceptions import SecurityError
from jinja2.sandbox import SandboxedEnvironment

# Explicit allowlist - see tasks/current/task.md "Template variable
# allowlist". Never arbitrary object traversal: only these keys are ever
# placed into the rendering context, and StrictUndefined rejects anything
# else referenced by a template.
ALLOWED_TEMPLATE_VARIABLES: frozenset[str] = frozenset(
    {
        "patient_display_name",
        "appointment_date",
        "appointment_time",
        "provider_display_name",
        "room_name",
        "service_type_name",
        "tenant_display_name",
        "cancellation_reason_category",
        "previous_appointment_date",
        "previous_appointment_time",
    }
)

# A fully-populated synthetic context - every allowlisted variable set to a
# safe, non-PII placeholder value. Used both for template-validation-at-
# save-time (catch undefined-variable/syntax errors immediately, never
# deferred to send time) and for the "synthetic preview" API path.
SYNTHETIC_PREVIEW_CONTEXT: dict[str, str | None] = {
    "patient_display_name": "Иван Иванов",
    "appointment_date": "21.07.2026",
    "appointment_time": "14:30",
    "provider_display_name": "Д-р Петров",
    "room_name": "Кабинет 1",
    "service_type_name": "Преглед",
    "tenant_display_name": "Клиника Пример",
    "cancellation_reason_category": "по заявка на пациента",
    "previous_appointment_date": "20.07.2026",
    "previous_appointment_time": "10:00",
}

MAX_SUBJECT_LENGTH = 200
MAX_BODY_LENGTH_EMAIL = 4000
MAX_BODY_LENGTH_SMS = 1600
# Soft-warning threshold only (not a hard rejection) - a single real SMS
# segment; real segmentation depends on encoding/provider, so this is
# advisory, not a delivery-cost guarantee.
SMS_SINGLE_SEGMENT_LENGTH = 160

# A simple, foundation-level substring/keyword check - not a full DLP scan
# (explicitly out of scope). Blocks the most obvious secret/PII leakage
# vectors from ever being saved as literal template text.
_FORBIDDEN_LITERAL_SUBSTRINGS = (
    "egn",
    "national_id",
    "password",
    "secret",
    "api_key",
    "ciphertext",
)


class TemplateRenderError(Exception):
    """A template failed to parse or render - unknown variable, syntax
    error, or any other Jinja-level failure. Deliberately generic; callers
    that need a machine-readable code wrap this into their own domain
    error (see app.services.notification_template_service)."""


class TemplateValidationError(Exception):
    """A template violates a foundation-level content/length policy
    (forbidden literal substring, subject/body too long) - distinct from
    `TemplateRenderError` (a rendering/syntax failure) so callers can
    report a more specific reason."""


@dataclass(frozen=True)
class RenderedContent:
    subject: str | None
    body: str


def _build_environment(*, autoescape: bool) -> SandboxedEnvironment:
    return SandboxedEnvironment(undefined=StrictUndefined, autoescape=autoescape)


def render_template(
    *, subject: str | None, body: str, context: dict[str, str | None], autoescape: bool
) -> RenderedContent:
    """Renders `subject`/`body` as ad-hoc Jinja template strings (never
    `FileSystemLoader`) against `context` - a dict that must contain ONLY
    allowlisted keys. Raises `TemplateRenderError` on any syntax error or
    reference to a variable absent from `context` (StrictUndefined)."""
    unknown_keys = set(context) - ALLOWED_TEMPLATE_VARIABLES
    if unknown_keys:
        raise TemplateRenderError(f"Context contains non-allowlisted keys: {sorted(unknown_keys)}")

    env = _build_environment(autoescape=autoescape)
    try:
        rendered_subject = (
            env.from_string(subject).render(**context) if subject is not None else None
        )
        rendered_body = env.from_string(body).render(**context)
    except UndefinedError as exc:
        raise TemplateRenderError(f"Template references an unknown variable: {exc}") from exc
    except TemplateSyntaxError as exc:
        raise TemplateRenderError(f"Template syntax error: {exc}") from exc
    except SecurityError as exc:
        raise TemplateRenderError(f"Template attempted an unsafe operation: {exc}") from exc
    return RenderedContent(subject=rendered_subject, body=rendered_body)


def validate_template_content(
    *, subject: str | None, body: str, channel_max_body_length: int
) -> None:
    """Foundation-level length/content checks - never a full DLP scan.
    Raises `TemplateValidationError` on violation. Callers are expected to
    call `render_template` against `SYNTHETIC_PREVIEW_CONTEXT` separately
    to catch syntax/unknown-variable errors."""
    if subject is not None and len(subject) > MAX_SUBJECT_LENGTH:
        raise TemplateValidationError(f"subject must be at most {MAX_SUBJECT_LENGTH} characters.")
    if len(body) > channel_max_body_length:
        raise TemplateValidationError(
            f"body must be at most {channel_max_body_length} characters for this channel."
        )
    haystack = f"{subject or ''}\n{body}".lower()
    for forbidden in _FORBIDDEN_LITERAL_SUBSTRINGS:
        if forbidden in haystack:
            raise TemplateValidationError(
                f"body/subject may not contain the literal text '{forbidden}'."
            )


def extract_template_variables(*, subject: str | None, body: str) -> frozenset[str]:
    """Parses `subject`/`body` and returns the set of Jinja variable names
    referenced - used to validate against the allowlist without needing a
    full render (e.g. for a static-analysis-style check)."""
    env = _build_environment(autoescape=False)
    names: set[str] = set()
    for text in (subject, body):
        if text is None:
            continue
        try:
            ast = env.parse(text)
        except TemplateSyntaxError as exc:
            raise TemplateRenderError(f"Template syntax error: {exc}") from exc
        from jinja2 import meta

        names |= meta.find_undeclared_variables(ast)
    return frozenset(names)

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.orm import Session

from app.core.patient_normalization import normalize_search_text
from app.models.patient import Patient
from app.repositories.patient import PatientRepository

# Conservative, deterministic, explicit weights - never a black-box model
# and never an external service (see tasks/current/task.md "Duplicate
# strategy"). An exact ACTIVE-identifier collision is handled entirely by
# app.services.patient_identifier_service as its own hard 409 - it never
# goes through this scoring path.
_WEIGHT_NAME_DOB = 60
_WEIGHT_PHONE = 40
_WEIGHT_EMAIL = 40
_WEIGHT_NAME_PHONE_NO_DOB = 30
_WEIGHT_NAME_EMAIL_NO_DOB = 30

PROBABLE_THRESHOLD = 30
STRONG_THRESHOLD = 60


@dataclass(frozen=True)
class DuplicateCandidate:
    patient: Patient
    score: int
    reasons: tuple[str, ...] = field(default_factory=tuple)


def score_candidate(
    candidate: Patient,
    *,
    search_name_normalized: str,
    primary_phone: str | None,
    secondary_phone: str | None,
    email: str | None,
    date_of_birth: date | None,
) -> tuple[int, tuple[str, ...]]:
    """Pure, database-free scoring - independently unit-testable. Returns
    `(score, reasons)`; a `score` of 0 means "not a candidate at all"."""
    reasons: list[str] = []
    score = 0

    name_matches = candidate.search_name_normalized == search_name_normalized
    dob_matches = date_of_birth is not None and candidate.date_of_birth == date_of_birth

    candidate_phones = {p for p in (candidate.primary_phone, candidate.secondary_phone) if p}
    new_phones = {p for p in (primary_phone, secondary_phone) if p}
    phone_matches = bool(candidate_phones & new_phones)

    email_matches = bool(email) and candidate.email == email

    if name_matches and dob_matches:
        score += _WEIGHT_NAME_DOB
        reasons.append("same_name_dob")
    if phone_matches:
        score += _WEIGHT_PHONE
        reasons.append("same_phone")
    if email_matches:
        score += _WEIGHT_EMAIL
        reasons.append("same_email")
    if name_matches and phone_matches and not dob_matches:
        score += _WEIGHT_NAME_PHONE_NO_DOB
        reasons.append("same_name_phone_no_dob")
    if name_matches and email_matches and not dob_matches:
        score += _WEIGHT_NAME_EMAIL_NO_DOB
        reasons.append("same_name_email_no_dob")

    return score, tuple(reasons)


class PatientDuplicateService:
    def __init__(self, db: Session) -> None:
        self._repo = PatientRepository(db)

    def find_candidates(
        self,
        tenant_id: uuid.UUID,
        *,
        first_name: str,
        last_name: str,
        primary_phone: str | None,
        secondary_phone: str | None,
        email: str | None,
        date_of_birth: date | None,
        exclude_patient_id: uuid.UUID | None = None,
    ) -> list[DuplicateCandidate]:
        search_name_normalized = normalize_search_text(f"{first_name} {last_name}")
        rows = self._repo.find_duplicate_candidates(
            tenant_id,
            primary_phone=primary_phone,
            secondary_phone=secondary_phone,
            email=email,
            search_name_normalized=search_name_normalized,
            date_of_birth=date_of_birth,
            exclude_patient_id=exclude_patient_id,
        )
        candidates = []
        for row in rows:
            score, reasons = score_candidate(
                row,
                search_name_normalized=search_name_normalized,
                primary_phone=primary_phone,
                secondary_phone=secondary_phone,
                email=email,
                date_of_birth=date_of_birth,
            )
            if score > 0:
                candidates.append(DuplicateCandidate(patient=row, score=score, reasons=reasons))
        candidates.sort(key=lambda c: -c.score)
        return candidates

"""Real-concurrency tests for MED-006's patient-number counter and
optimistic-locking behavior - two independent DB connections/threads,
never a sequential simulation (mirrors
test_appointment_concurrency.py's documented approach)."""

import threading
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.patient_normalization import normalize_search_text
from app.models.patient import Patient, PatientStatus
from app.models.tenant import Tenant, TenantStatus
from app.repositories.patient import PatientRepository
from app.repositories.patient_number_counter import (
    PatientNumberCounterRepository,
    format_patient_number,
)

pytestmark = pytest.mark.integration


def _make_tenant(db_engine) -> uuid.UUID:
    session = Session(bind=db_engine)
    try:
        tenant = Tenant(
            name="Concurrency Tenant",
            slug=f"conc-{uuid.uuid4().hex[:8]}",
            status=TenantStatus.ACTIVE,
        )
        session.add(tenant)
        session.commit()
        return tenant.id
    finally:
        session.close()


def _cleanup_tenant(db_engine, tenant_id: uuid.UUID) -> None:
    session = Session(bind=db_engine)
    try:
        session.execute(
            text("DELETE FROM patients WHERE tenant_id = :tid"), {"tid": str(tenant_id)}
        )
        session.execute(
            text("DELETE FROM patient_number_counters WHERE tenant_id = :tid"),
            {"tid": str(tenant_id)},
        )
        session.execute(text("DELETE FROM tenants WHERE id = :tid"), {"tid": str(tenant_id)})
        session.commit()
    finally:
        session.close()


def test_concurrent_patient_number_allocation_has_no_duplicates(db_engine):
    tenant_id = _make_tenant(db_engine)
    results_a: list[int] = []
    results_b: list[int] = []
    errors: list[Exception] = []

    def _allocate(bucket: list[int], count: int) -> None:
        session = Session(bind=db_engine)
        try:
            repo = PatientNumberCounterRepository(session)
            for _ in range(count):
                bucket.append(repo.allocate_next(tenant_id))
                session.commit()
        except Exception as exc:  # pragma: no cover - surfaced via `errors`
            errors.append(exc)
        finally:
            session.close()

    try:
        thread_a = threading.Thread(target=_allocate, args=(results_a, 10))
        thread_b = threading.Thread(target=_allocate, args=(results_b, 10))
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=30)
        thread_b.join(timeout=30)

        assert not errors
        combined = results_a + results_b
        assert len(combined) == 20
        assert len(set(combined)) == 20  # no duplicate allocation
    finally:
        _cleanup_tenant(db_engine, tenant_id)


def _make_patient(db_engine, tenant_id: uuid.UUID) -> uuid.UUID:
    session = Session(bind=db_engine)
    try:
        patient = Patient(
            tenant_id=tenant_id,
            patient_number=format_patient_number(999),
            first_name="Race",
            last_name="Condition",
            primary_phone="+359881112233",
            status=PatientStatus.ACTIVE,
            search_name_normalized=normalize_search_text("Race Condition"),
            created_by_user_id=uuid.uuid4(),
            version=1,
        )
        session.add(patient)
        session.commit()
        return patient.id
    finally:
        session.close()


def test_concurrent_update_same_expected_version_exactly_one_wins(db_engine):
    tenant_id = _make_tenant(db_engine)
    patient_id = _make_patient(db_engine, tenant_id)
    results: list[object] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2, timeout=30)

    def _update(city: str) -> None:
        session = Session(bind=db_engine)
        try:
            repo = PatientRepository(session)
            barrier.wait()
            updated = repo.update_with_version(
                tenant_id,
                patient_id,
                1,
                updated_by_user_id=uuid.uuid4(),
                values={"city": city},
            )
            session.commit()
            results.append(updated)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            session.close()

    try:
        thread_a = threading.Thread(target=_update, args=("Sofia",))
        thread_b = threading.Thread(target=_update, args=("Plovdiv",))
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=30)
        thread_b.join(timeout=30)

        assert not errors
        winners = [r for r in results if r is not None]
        losers = [r for r in results if r is None]
        assert len(winners) == 1
        assert len(losers) == 1
    finally:
        _cleanup_tenant(db_engine, tenant_id)


def test_archive_serializes_against_concurrent_patient_link_read(db_engine):
    """`get_by_id_for_update` (used when linking an appointment to a
    patient) takes a row lock that must block a concurrent archive
    `UPDATE` until the reading transaction commits/rolls back - proving
    the archive-vs-link race has a deterministic outcome rather than both
    sides observing stale "still active" state (see
    tasks/current/task.md "Archive-vs-link race")."""
    tenant_id = _make_tenant(db_engine)
    patient_id = _make_patient(db_engine, tenant_id)

    reader_session = Session(bind=db_engine)
    order: list[str] = []
    try:
        reader_repo = PatientRepository(reader_session)
        locked = reader_repo.get_by_id_for_update(tenant_id, patient_id)
        assert locked is not None
        order.append("reader_locked")

        def _archive() -> None:
            session = Session(bind=db_engine)
            try:
                repo = PatientRepository(session)
                repo.update_with_version(
                    tenant_id,
                    patient_id,
                    1,
                    updated_by_user_id=uuid.uuid4(),
                    values={"status": "archived"},
                )
                session.commit()
                order.append("archiver_committed")
            finally:
                session.close()

        archiver_thread = threading.Thread(target=_archive)
        archiver_thread.start()
        archiver_thread.join(timeout=2)
        # The archiver must still be blocked - it cannot have committed
        # while the reader holds the row lock.
        assert "archiver_committed" not in order
        assert archiver_thread.is_alive()

        reader_session.commit()  # releases the row lock
        archiver_thread.join(timeout=30)
        assert "archiver_committed" in order
    finally:
        reader_session.close()
        _cleanup_tenant(db_engine, tenant_id)

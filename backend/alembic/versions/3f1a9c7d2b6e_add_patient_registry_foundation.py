"""add patient registry foundation

Revision ID: 3f1a9c7d2b6e
Revises: 00e7f6cca017
Create Date: 2026-07-24 15:00:00.000000

MED-006: a tenant-scoped Patient Registry (`patients`, `patient_identifiers`,
`patient_number_counters`) plus a nullable `appointments.patient_id` link.
No plaintext national-identifier column exists anywhere - `patient_
identifiers` stores only an authenticated AEAD ciphertext, a keyed HMAC
lookup digest, and a pre-computed masked suffix. No data backfill: existing
`appointments` rows keep `patient_id IS NULL` permanently and validly.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "3f1a9c7d2b6e"
down_revision: str | None = "00e7f6cca017"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "patients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_number", sa.String(length=20), nullable=False),
        sa.Column("first_name", sa.String(length=200), nullable=False),
        sa.Column("middle_name", sa.String(length=200), nullable=True),
        sa.Column("last_name", sa.String(length=200), nullable=False),
        sa.Column("preferred_name", sa.String(length=200), nullable=True),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column(
            "administrative_sex",
            sa.Enum(
                "female",
                "male",
                "other",
                "unknown",
                name="patient_administrative_sex",
                native_enum=False,
                length=20,
            ),
            nullable=True,
        ),
        sa.Column("primary_phone", sa.String(length=32), nullable=True),
        sa.Column("secondary_phone", sa.String(length=32), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("address_line1", sa.String(length=200), nullable=True),
        sa.Column("address_line2", sa.String(length=200), nullable=True),
        sa.Column("city", sa.String(length=120), nullable=True),
        sa.Column("postal_code", sa.String(length=20), nullable=True),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("active", "archived", name="patient_status", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archive_reason", sa.String(length=300), nullable=True),
        sa.Column("duplicate_of_patient_id", sa.Uuid(), nullable=True),
        sa.Column("search_name_normalized", sa.String(length=400), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(btrim(first_name)) > 0", name="ck_patients_first_name_not_blank"
        ),
        sa.CheckConstraint("length(btrim(last_name)) > 0", name="ck_patients_last_name_not_blank"),
        sa.CheckConstraint(
            "notes IS NULL OR length(notes) <= 1000", name="ck_patients_notes_length"
        ),
        sa.CheckConstraint("version >= 1", name="ck_patients_version_positive"),
        sa.CheckConstraint(
            "length(btrim(patient_number)) > 0", name="ck_patients_patient_number_not_blank"
        ),
        sa.ForeignKeyConstraint(["duplicate_of_patient_id"], ["patients.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "patient_number", name="uq_patients_tenant_patient_number"
        ),
    )
    op.create_index("ix_patients_tenant_id", "patients", ["tenant_id"], unique=False)
    op.create_index(
        "ix_patients_tenant_id_status", "patients", ["tenant_id", "status"], unique=False
    )
    op.create_index(
        "ix_patients_tenant_id_search_name_normalized",
        "patients",
        ["tenant_id", "search_name_normalized"],
        unique=False,
    )

    op.create_table(
        "patient_identifiers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column(
            "identifier_type",
            sa.Enum(
                "egn",
                "lnch",
                "foreign",
                "other",
                name="patient_identifier_type",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("lookup_hash", sa.String(length=64), nullable=False),
        sa.Column("masked_suffix", sa.String(length=20), nullable=False),
        sa.Column("issuing_country", sa.String(length=2), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "superseded",
                name="patient_identifier_status",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(ciphertext) > 0", name="ck_patient_identifiers_ciphertext_not_blank"
        ),
        sa.CheckConstraint(
            "length(lookup_hash) > 0", name="ck_patient_identifiers_lookup_hash_not_blank"
        ),
        sa.CheckConstraint(
            "length(masked_suffix) > 0", name="ck_patient_identifiers_masked_suffix_not_blank"
        ),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_patient_identifiers_patient_id", "patient_identifiers", ["patient_id"], unique=False
    )
    op.create_index(
        "ix_patient_identifiers_tenant_id", "patient_identifiers", ["tenant_id"], unique=False
    )
    op.create_index(
        "uq_patient_identifiers_tenant_lookup_hash_active",
        "patient_identifiers",
        ["tenant_id", "lookup_hash"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "patient_number_counters",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("next_value", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    # Nullable, no backfill - see this migration's module docstring and
    # tasks/current/task.md "Legacy appointment compatibility".
    op.add_column("appointments", sa.Column("patient_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_appointments_patient_id_patients",
        "appointments",
        "patients",
        ["patient_id"],
        ["id"],
    )
    op.create_index(
        "ix_appointments_tenant_id_patient_id",
        "appointments",
        ["tenant_id", "patient_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_appointments_tenant_id_patient_id", table_name="appointments")
    op.drop_constraint("fk_appointments_patient_id_patients", "appointments", type_="foreignkey")
    op.drop_column("appointments", "patient_id")

    op.drop_table("patient_number_counters")

    op.drop_index(
        "uq_patient_identifiers_tenant_lookup_hash_active", table_name="patient_identifiers"
    )
    op.drop_index("ix_patient_identifiers_tenant_id", table_name="patient_identifiers")
    op.drop_index("ix_patient_identifiers_patient_id", table_name="patient_identifiers")
    op.drop_table("patient_identifiers")

    op.drop_index("ix_patients_tenant_id_search_name_normalized", table_name="patients")
    op.drop_index("ix_patients_tenant_id_status", table_name="patients")
    op.drop_index("ix_patients_tenant_id", table_name="patients")
    op.drop_table("patients")

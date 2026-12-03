"""contacts, alert lifecycle, quiet windows, notes, audit, calibration, limits, retention

Revision ID: fd84a8461518
Revises: 2f5b9025b9dc
Create Date: 2026-12-03 23:59:59.750487

Data is carried over:
- each room's primary/backup contact becomes room_contact rows 1 and 2;
- alert primary/backup timestamps become first_notified_at/last_escalated_at;
- notification contact_role becomes purpose (primary -> alert,
  backup -> escalation);
- the first login of each client may manage its colleagues;
- sensor_reading becomes a table partitioned by month on received_at (rows
  copied unchanged; raw_temperature = temperature, offset 0).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fd84a8461518'
down_revision: Union[str, Sequence[str], None] = '2f5b9025b9dc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ALL_DAYS = "'[0, 1, 2, 3, 4, 5, 6]'::json"

READING_INDEXES = [
    ("ix_sensor_reading_sensor_id_received_at", ["sensor_id", "received_at"]),
    ("ix_sensor_reading_room_number_sensor_time", ["room_number", "sensor_time"]),
    ("ix_sensor_reading_room_number_received_at", ["room_number", "received_at"]),
]


def upgrade() -> None:
    """Upgrade schema."""
    # --- New tables ---------------------------------------------------------
    op.create_table('system_status',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('checker_last_run_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('checker_last_error', sa.String(), nullable=True),
    sa.Column('send_failures_total', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('room_contact',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('room_number', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('address', sa.String(), nullable=False),
    sa.Column('days', sa.JSON(), nullable=False),
    sa.Column('on_duty_from', sa.Time(), nullable=True),
    sa.Column('on_duty_to', sa.Time(), nullable=True),
    sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['room_number'], ['room.room_number'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_room_contact_room_number'), 'room_contact', ['room_number'], unique=False)
    op.create_table('room_limit',
    sa.Column('room_number', sa.Integer(), nullable=False),
    sa.Column('type_of_sensor', sa.String(), nullable=False),
    sa.Column('min_value', sa.Double(), nullable=True),
    sa.Column('max_value', sa.Double(), nullable=True),
    sa.ForeignKeyConstraint(['room_number'], ['room.room_number'], ),
    sa.PrimaryKeyConstraint('room_number', 'type_of_sensor')
    )
    op.create_table('audit_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actor_id', sa.Integer(), nullable=True),
    sa.Column('actor_label', sa.String(), nullable=True),
    sa.Column('action', sa.String(), nullable=False),
    sa.Column('target_type', sa.String(), nullable=False),
    sa.Column('target_id', sa.String(), nullable=False),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['actor_id'], ['user_account.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_event_at'), 'audit_event', ['at'], unique=False)
    op.create_index('ix_audit_event_target', 'audit_event', ['target_type', 'target_id'], unique=False)
    op.create_table('quiet_window',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('room_number', sa.Integer(), nullable=False),
    sa.Column('sensor_id', sa.String(), nullable=True),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('repeat_daily', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('reason', sa.String(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['created_by'], ['user_account.id'], ),
    sa.ForeignKeyConstraint(['room_number'], ['room.room_number'], ),
    sa.ForeignKeyConstraint(['sensor_id'], ['sensor.sensor_id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_quiet_window_room_number'), 'quiet_window', ['room_number'], unique=False)
    op.create_table('reading_archive',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('month', sa.Date(), nullable=False),
    sa.Column('file_path', sa.String(), nullable=False),
    sa.Column('row_count', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(), nullable=False),
    sa.Column('detached_table', sa.String(), nullable=False),
    sa.Column('archived_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('archived_by', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['archived_by'], ['user_account.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('month')
    )
    op.create_table('alert_note',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('alert_id', sa.Integer(), nullable=False),
    sa.Column('author_id', sa.Integer(), nullable=False),
    sa.Column('text', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['alert_id'], ['alert.id'], ),
    sa.ForeignKeyConstraint(['author_id'], ['user_account.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_alert_note_alert_id'), 'alert_note', ['alert_id'], unique=False)

    # --- Rooms: primary/backup -> ordered contact list -------------------------
    op.add_column('room', sa.Column('alert_delay_minutes', sa.Integer(), server_default=sa.text('5'), nullable=False))
    op.execute(
        "INSERT INTO room_contact (room_number, position, name, address, days) "
        f"SELECT room_number, 1, 'Primary contact', primary_contact, {ALL_DAYS} FROM room"
    )
    op.execute(
        "INSERT INTO room_contact (room_number, position, name, address, days) "
        f"SELECT room_number, 2, 'Backup contact', backup_contact, {ALL_DAYS} FROM room"
    )
    op.drop_column('room', 'backup_contact')
    op.drop_column('room', 'primary_contact')

    # --- Alerts --------------------------------------------------------------
    op.add_column('alert', sa.Column('first_notified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('alert', sa.Column('last_escalated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('alert', sa.Column('last_reminder_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('alert', sa.Column('resolution_notified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('alert', sa.Column('acknowledged_by_contact', sa.String(), nullable=True))
    op.add_column('alert', sa.Column('worst_value', sa.Double(), nullable=True))
    op.add_column('alert', sa.Column('degree_minutes', sa.Double(), nullable=True))
    op.execute(
        "UPDATE alert SET first_notified_at = primary_notified_at, "
        "last_escalated_at = COALESCE(backup_notified_at, primary_notified_at), "
        # Alerts resolved before this release were never sent a "resolved"
        # message; don't send them one now.
        "resolution_notified_at = CASE WHEN resolved_at IS NOT NULL "
        "THEN resolved_at END"
    )
    op.drop_column('alert', 'backup_notified_at')
    op.drop_column('alert', 'primary_notified_at')

    op.add_column('alert_notification', sa.Column('purpose', sa.String(), nullable=True))
    op.add_column('alert_notification', sa.Column('room_contact_id', sa.Integer(), nullable=True))
    op.execute(
        "UPDATE alert_notification n SET "
        "purpose = CASE n.contact_role WHEN 'backup' THEN 'escalation' ELSE 'alert' END, "
        "room_contact_id = (SELECT c.id FROM room_contact c JOIN alert a "
        "ON a.room_number = c.room_number WHERE a.id = n.alert_id "
        "AND c.address = n.contact ORDER BY c.position LIMIT 1)"
    )
    op.alter_column('alert_notification', 'purpose', nullable=False)
    op.create_foreign_key('alert_notification_room_contact_id_fkey', 'alert_notification', 'room_contact', ['room_contact_id'], ['id'])
    op.drop_column('alert_notification', 'contact_role')

    # --- Sensors and logins ------------------------------------------------------
    op.add_column('sensor', sa.Column('calibration_offset_c', sa.Double(), server_default=sa.text('0'), nullable=False))
    op.add_column('sensor', sa.Column('calibrated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('sensor', sa.Column('calibration_due_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('user_account', sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False))
    op.add_column('user_account', sa.Column('can_manage_users', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.execute(
        "UPDATE user_account SET can_manage_users = true WHERE id IN "
        "(SELECT min(id) FROM user_account WHERE client_id IS NOT NULL "
        "GROUP BY client_id)"
    )

    # --- Readings: plain table -> partitioned by month --------------------------
    # Keep the id sequence (ids continue), copy every row unchanged.
    op.execute("ALTER SEQUENCE sensor_reading_id_seq OWNED BY NONE")
    op.execute("ALTER TABLE sensor_reading RENAME TO sensor_reading_old")
    op.execute("ALTER TABLE sensor_reading_old RENAME CONSTRAINT sensor_reading_pkey TO sensor_reading_old_pkey")
    for name, _ in READING_INDEXES:
        op.execute(f"DROP INDEX {name}")
    op.execute(
        """
        CREATE TABLE sensor_reading (
            id integer NOT NULL DEFAULT nextval('sensor_reading_id_seq'),
            received_at timestamptz NOT NULL DEFAULT now(),
            sensor_id varchar NOT NULL,
            type_of_sensor varchar NOT NULL,
            room_number integer NOT NULL,
            sensor_position varchar NOT NULL,
            sensor_time timestamptz NOT NULL,
            temperature double precision NOT NULL,
            raw_temperature double precision NOT NULL,
            calibration_offset_c double precision NOT NULL DEFAULT 0,
            battery_pct double precision,
            signal_dbm double precision,
            CONSTRAINT sensor_reading_pkey PRIMARY KEY (id, received_at)
        ) PARTITION BY RANGE (received_at)
        """
    )
    op.execute("CREATE TABLE sensor_reading_default PARTITION OF sensor_reading DEFAULT")
    # One partition per month (UTC) from the oldest reading to two months ahead.
    op.execute(
        """
        DO $$
        DECLARE m timestamp;
        BEGIN
          FOR m IN SELECT generate_series(
              date_trunc('month', COALESCE(
                  (SELECT min(received_at) FROM sensor_reading_old), now())
                  AT TIME ZONE 'UTC'),
              date_trunc('month', now() AT TIME ZONE 'UTC') + interval '2 months',
              interval '1 month')
          LOOP
            EXECUTE format(
              'CREATE TABLE %I PARTITION OF sensor_reading FOR VALUES FROM (%L) TO (%L)',
              'sensor_reading_y' || to_char(m, 'YYYY') || 'm' || to_char(m, 'MM'),
              m AT TIME ZONE 'UTC',
              (m + interval '1 month') AT TIME ZONE 'UTC');
          END LOOP;
        END $$
        """
    )
    op.execute(
        "INSERT INTO sensor_reading (id, received_at, sensor_id, type_of_sensor, "
        "room_number, sensor_position, sensor_time, temperature, raw_temperature) "
        "SELECT id, received_at, sensor_id, type_of_sensor, room_number, "
        "sensor_position, sensor_time, temperature, temperature FROM sensor_reading_old"
    )
    op.execute("DROP TABLE sensor_reading_old")
    op.execute("ALTER SEQUENCE sensor_reading_id_seq OWNED BY sensor_reading.id")
    for name, columns in READING_INDEXES:
        op.create_index(name, 'sensor_reading', columns, unique=False)


def downgrade() -> None:
    """Downgrade schema. Readings in archived (detached) months stay in their
    own tables; only attached partitions are copied back."""
    # --- Readings: partitioned -> plain table ----------------------------------
    op.execute("ALTER SEQUENCE sensor_reading_id_seq OWNED BY NONE")
    op.execute("ALTER TABLE sensor_reading RENAME TO sensor_reading_part")
    op.execute("ALTER TABLE sensor_reading_part RENAME CONSTRAINT sensor_reading_pkey TO sensor_reading_part_pkey")
    for name, _ in READING_INDEXES:
        op.execute(f"DROP INDEX {name}")
    op.execute(
        """
        CREATE TABLE sensor_reading (
            id integer NOT NULL DEFAULT nextval('sensor_reading_id_seq'),
            sensor_id varchar NOT NULL,
            type_of_sensor varchar NOT NULL,
            room_number integer NOT NULL,
            sensor_position varchar NOT NULL,
            sensor_time timestamptz NOT NULL,
            temperature double precision NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT sensor_reading_pkey PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        "INSERT INTO sensor_reading (id, sensor_id, type_of_sensor, room_number, "
        "sensor_position, sensor_time, temperature, received_at) "
        "SELECT id, sensor_id, type_of_sensor, room_number, sensor_position, "
        "sensor_time, temperature, received_at FROM sensor_reading_part"
    )
    op.execute("DROP TABLE sensor_reading_part")  # drops its partitions too
    op.execute("ALTER SEQUENCE sensor_reading_id_seq OWNED BY sensor_reading.id")
    for name, columns in READING_INDEXES:
        op.create_index(name, 'sensor_reading', columns, unique=False)

    # --- Sensors and logins ----------------------------------------------------
    op.drop_column('user_account', 'can_manage_users')
    op.drop_column('user_account', 'is_active')
    op.drop_column('sensor', 'calibration_due_at')
    op.drop_column('sensor', 'calibrated_at')
    op.drop_column('sensor', 'calibration_offset_c')

    # --- Alerts ------------------------------------------------------------------
    op.add_column('alert_notification', sa.Column('contact_role', sa.VARCHAR(), nullable=True))
    op.execute(
        "UPDATE alert_notification SET contact_role = "
        "CASE purpose WHEN 'alert' THEN 'primary' ELSE 'backup' END"
    )
    op.execute("DELETE FROM alert_notification WHERE purpose IN ('reminder', 'resolved')")
    op.alter_column('alert_notification', 'contact_role', nullable=False)
    op.drop_constraint('alert_notification_room_contact_id_fkey', 'alert_notification', type_='foreignkey')
    op.drop_column('alert_notification', 'room_contact_id')
    op.drop_column('alert_notification', 'purpose')

    op.add_column('alert', sa.Column('primary_notified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('alert', sa.Column('backup_notified_at', sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE alert SET primary_notified_at = first_notified_at, "
        "backup_notified_at = CASE WHEN last_escalated_at > first_notified_at "
        "THEN last_escalated_at END"
    )
    for column in ('degree_minutes', 'worst_value', 'acknowledged_by_contact',
                   'resolution_notified_at', 'last_reminder_at',
                   'last_escalated_at', 'first_notified_at'):
        op.drop_column('alert', column)

    # --- Rooms -----------------------------------------------------------------------
    op.add_column('room', sa.Column('primary_contact', sa.VARCHAR(), nullable=True))
    op.add_column('room', sa.Column('backup_contact', sa.VARCHAR(), nullable=True))
    op.execute(
        "UPDATE room r SET "
        "primary_contact = (SELECT address FROM room_contact c WHERE c.room_number = "
        "r.room_number AND c.removed_at IS NULL ORDER BY position LIMIT 1), "
        "backup_contact = (SELECT address FROM room_contact c WHERE c.room_number = "
        "r.room_number AND c.removed_at IS NULL ORDER BY position OFFSET 1 LIMIT 1)"
    )
    op.execute("UPDATE room SET backup_contact = primary_contact WHERE backup_contact IS NULL")
    op.alter_column('room', 'primary_contact', nullable=False)
    op.alter_column('room', 'backup_contact', nullable=False)
    op.drop_column('room', 'alert_delay_minutes')

    # --- New tables ------------------------------------------------------------------
    op.drop_index(op.f('ix_alert_note_alert_id'), table_name='alert_note')
    op.drop_table('alert_note')
    op.drop_table('reading_archive')
    op.drop_index(op.f('ix_quiet_window_room_number'), table_name='quiet_window')
    op.drop_table('quiet_window')
    op.drop_index('ix_audit_event_target', table_name='audit_event')
    op.drop_index(op.f('ix_audit_event_at'), table_name='audit_event')
    op.drop_table('audit_event')
    op.drop_table('room_limit')
    op.drop_index(op.f('ix_room_contact_room_number'), table_name='room_contact')
    op.drop_table('room_contact')
    op.drop_table('system_status')

"""Business logic for owner zone-wise stock audits.

No Flask request/response code here: every function takes plain arguments and
returns plain values, so it can be unit-tested without a test client.
"""

from datetime import datetime
from decimal import Decimal

from models import db, ZoneAudit, ZoneAuditEntry, Stock, Transaction, Item, User
from constants import MATERIALS, ITEM_TYPES
from validators import (
    validate_float,
    validate_micron,
    validate_stock_in_constraints,
    sanitize_input,
)

AUDIT_ADD = "AUDIT_ADD"
AUDIT_REMOVE = "AUDIT_REMOVE"

# Entry result states
PENDING = "PENDING"
VERIFIED = "VERIFIED"
REMOVED = "REMOVED"
ALREADY_OUT = "ALREADY_OUT"
ADDED = "ADDED"

OPEN = "open"
FINISHED = "finished"
CANCELLED = "cancelled"


class AuditError(Exception):
    """Raised when an audit operation is not allowed."""


def _require_open_audit(audit):
    if audit.status != OPEN:
        raise AuditError(f"Audit #{audit.id} is {audit.status} and cannot be changed")


def _item_display_name(item):
    return item.display_name if item else "Unknown item"


def start_or_resume_audit(zone_code, owner_id):
    """Return the open audit for a zone, creating one if needed.

    A newly created audit snapshots every in-stock Stock record of the zone.
    """
    audit = (
        ZoneAudit.query.filter_by(zone_code=zone_code, status=OPEN)
        .order_by(ZoneAudit.started_at.desc())
        .first()
    )
    if audit:
        return audit

    owner = db.session.get(User, owner_id)
    if owner is None or owner.role != "owner":
        raise AuditError("Only the owner can start a zone audit")

    audit = ZoneAudit(
        zone_code=zone_code,
        status=OPEN,
        owner_id=owner_id,
        started_at=datetime.utcnow(),
    )
    db.session.add(audit)
    db.session.flush()

    stocks = (
        Stock.query.filter_by(zone_code=zone_code)
        .filter(Stock.quantity_pieces > 0)
        .order_by(Stock.date_received.asc(), Stock.id.asc())
        .all()
    )

    for stock in stocks:
        db.session.add(
            ZoneAuditEntry(
                audit_id=audit.id,
                stock_id=stock.id,
                item_name=stock.item.display_name if stock.item else "Unknown item",
                quantity_kg=stock.quantity_kg,
                date_received=stock.date_received,
                zone_code=zone_code,
                checked=False,
                result=PENDING,
            )
        )

    audit.total_records = len(stocks)
    db.session.commit()
    return audit


def get_audit(audit_id):
    return db.session.get(ZoneAudit, audit_id)


def list_audits():
    return ZoneAudit.query.order_by(ZoneAudit.started_at.desc()).all()


def list_zone_audits(zone_code):
    return (
        ZoneAudit.query.filter_by(zone_code=zone_code)
        .order_by(ZoneAudit.started_at.desc())
        .all()
    )


def tick_entry(audit_id, entry_id, checked, owner_id):
    """Tick/untick one audit entry. Returns the updated entry."""
    audit = db.session.get(ZoneAudit, audit_id)
    if audit is None:
        raise AuditError("Audit not found")
    if audit.owner_id != owner_id:
        raise AuditError("Not allowed to change this audit")
    _require_open_audit(audit)

    entry = db.session.get(ZoneAuditEntry, entry_id)
    if entry is None or entry.audit_id != audit_id:
        raise AuditError("Audit entry not found")

    entry.checked = bool(checked)
    if entry.checked and entry.result == PENDING:
        entry.result = VERIFIED
    if not entry.checked and entry.result == VERIFIED:
        entry.result = PENDING

    audit.verified_count = ZoneAuditEntry.query.filter_by(
        audit_id=audit.id, checked=True
    ).count()
    db.session.commit()
    return entry


def add_found_item(audit_id, form, owner_id):
    """Add a physically-found item during an audit.

    Same fields and validation as Stock In. One piece per entry.
    Returns (entry, stock). Raises AuditError with a user-facing message on
    validation failure.
    """
    audit = db.session.get(ZoneAudit, audit_id)
    if audit is None:
        raise AuditError("Audit not found")
    if audit.owner_id != owner_id:
        raise AuditError("Not allowed to change this audit")
    _require_open_audit(audit)

    material = sanitize_input(form.get("material", ""), 20)
    item_type = sanitize_input(form.get("type", ""), 20)
    width = validate_float(form.get("width", 0), 0, 10000)
    length = validate_float(form.get("length", 0), 0, 10000)
    micron_label = sanitize_input(form.get("micron", ""), 20)
    weight = validate_float(form.get("weight"), 0.01, 100000)
    is_printed = form.get("printed") == "on"
    print_details = (
        sanitize_input(form.get("print_details", ""), 200) if is_printed else None
    )
    buyer_name = sanitize_input(form.get("buyer", ""), 100) if is_printed else None

    gusset = validate_float(form.get("gusset"), 0, 10000)
    flap = validate_float(form.get("flap"), 0, 10000)
    brand_name = sanitize_input(form.get("brand_name", ""), 100)
    handle_type = sanitize_input(form.get("handle_type", ""), 20)

    has_gusset = form.get("has_gusset") == "on"
    gusset_type = (
        sanitize_input(form.get("gusset_type", ""), 20) if has_gusset else None
    )
    gusset_length_inches = (
        validate_float(form.get("gusset_length"), 0, 10000) if has_gusset else None
    )
    color = sanitize_input(form.get("color", ""), 50)

    dimension_unit = form.get("dimension_unit", "inch")
    if item_type == "bag" and dimension_unit == "cm":
        width = width / 2.54 if width else 0
        length = length / 2.54 if length else 0

    if not all([material, item_type, micron_label, weight is not None]):
        raise AuditError("All required fields must be filled")

    if item_type not in ["roll", "sheet", "bag"]:
        raise AuditError("Invalid item type")

    if material not in MATERIALS:
        raise AuditError("Invalid material")

    if item_type in ["roll", "sheet"] and (width is None or width <= 0):
        raise AuditError("Width is required for rolls and sheets")

    if item_type == "bag":
        if length is None or length <= 0:
            raise AuditError("Length is required for bags")
        if width is None or width <= 0:
            raise AuditError("Width is required for bags")

    micron_error = validate_micron(micron_label, item_type)
    if micron_error:
        raise AuditError(micron_error)

    constraint_error = validate_stock_in_constraints(item_type, width, weight)
    if constraint_error:
        raise AuditError(constraint_error)

    item = Item.query.filter_by(
        item_type=item_type,
        material=material,
        width_inches=width,
        length_inches=length,
        micron_label=micron_label,
        is_printed=is_printed,
        buyer_name=buyer_name,
    ).first()

    if not item:
        item = Item(
            item_type=item_type,
            material=material,
            width_inches=width,
            length_inches=length,
            micron_label=micron_label,
            is_printed=is_printed,
            print_details=print_details,
            buyer_name=buyer_name,
            gusset_inches=gusset if item_type == "bag" else None,
            flap_inches=flap if item_type == "bag" else None,
            brand_name=brand_name if item_type == "bag" else None,
            handle_type=handle_type if item_type == "bag" else None,
            gusset_type=gusset_type if item_type == "roll" else None,
            gusset_length_inches=gusset_length_inches if item_type == "roll" else None,
            color=color if item_type == "roll" else None,
        )
        db.session.add(item)
        db.session.flush()

    stock = Stock(
        item_id=item.id,
        zone_code=audit.zone_code,
        quantity_pieces=1,
        quantity_kg=weight,
        date_received=datetime.utcnow().date(),
    )
    db.session.add(stock)
    db.session.flush()

    transaction = Transaction(
        transaction_type=AUDIT_ADD,
        item_type=item_type,
        material=material,
        width_inches=width,
        length_inches=length,
        micron_label=micron_label,
        is_printed=is_printed,
        buyer_name=buyer_name,
        zone_code=audit.zone_code,
        quantity_pieces=1,
        quantity_kg=weight,
        user_id=owner_id,
        notes=f"Zone Audit #{audit.id} - {audit.zone_code} - added during audit",
        gusset_inches=gusset if item_type == "bag" else None,
        flap_inches=flap if item_type == "bag" else None,
        brand_name=brand_name if item_type == "bag" else None,
        handle_type=handle_type if item_type == "bag" else None,
        gusset_type=gusset_type if item_type == "roll" else None,
        gusset_length_inches=gusset_length_inches if item_type == "roll" else None,
        color=color if item_type == "roll" else None,
    )
    db.session.add(transaction)

    entry = ZoneAuditEntry(
        audit_id=audit.id,
        stock_id=stock.id,
        item_name=item.display_name,
        quantity_kg=weight,
        date_received=stock.date_received,
        zone_code=audit.zone_code,
        checked=True,
        result=ADDED,
    )
    db.session.add(entry)

    audit.added_count = (audit.added_count or 0) + 1
    audit.added_kg = (audit.added_kg or 0) + weight

    db.session.commit()
    return entry, stock


def review_data(audit_id):
    """Return review information for an open audit.

    Dict with: audit, entries_to_review (unchecked PENDING entries),
    already_out, changed_during_audit (bool), totals.
    """
    audit = db.session.get(ZoneAudit, audit_id)
    if audit is None:
        raise AuditError("Audit not found")

    entries = (
        ZoneAuditEntry.query.filter_by(audit_id=audit.id)
        .order_by(ZoneAuditEntry.id.asc())
        .all()
    )

    entries_to_review = []
    already_out = []
    verified_count = 0
    verified_kg = Decimal("0")
    removed_count = 0
    removed_kg = Decimal("0")

    for entry in entries:
        if entry.checked:
            verified_count += 1
            verified_kg += Decimal(entry.quantity_kg or 0)
            continue

        # Unchecked entries still in stock are candidates for removal
        stock = db.session.get(Stock, entry.stock_id) if entry.stock_id else None
        in_stock = stock is not None and stock.quantity_pieces > 0
        if in_stock:
            entries_to_review.append(entry)
        else:
            already_out.append(entry)

    # Warning: stock added to the zone after the audit started
    changed_during_audit = (
        Stock.query.filter_by(zone_code=audit.zone_code)
        .filter(Stock.created_at > audit.started_at)
        .count()
        > 0
    )

    pending_kg = sum(
        (Decimal(e.quantity_kg or 0) for e in entries_to_review), Decimal("0")
    )

    return {
        "audit": audit,
        "entries": entries,
        "entries_to_review": entries_to_review,
        "already_out": already_out,
        "verified_count": verified_count,
        "verified_kg": verified_kg,
        "removed_count": removed_count,
        "removed_kg": removed_kg,
        "pending_count": len(entries_to_review),
        "pending_kg": pending_kg,
        "already_out_count": len(already_out),
        "changed_during_audit": changed_during_audit,
        "total_records": audit.total_records,
    }


def finish_audit(audit_id, owner_id):
    """Confirm finish: stock out every unchecked record still in stock as AUDIT_REMOVE.

    Records already stocked out are marked ALREADY_OUT and never removed twice.
    Records stocked in after the audit started are not touched.
    """
    audit = db.session.get(ZoneAudit, audit_id)
    if audit is None:
        raise AuditError("Audit not found")
    if audit.owner_id != owner_id:
        raise AuditError("Not allowed to finish this audit")
    _require_open_audit(audit)

    entries = (
        ZoneAuditEntry.query.filter_by(audit_id=audit.id, result=PENDING, checked=False)
        .order_by(ZoneAuditEntry.id.asc())
        .all()
    )

    removed_count = 0
    removed_kg = Decimal("0")
    already_out_count = 0

    for entry in entries:
        stock = db.session.get(Stock, entry.stock_id) if entry.stock_id else None
        if stock is None or stock.quantity_pieces <= 0:
            entry.result = ALREADY_OUT
            already_out_count += 1
            continue

        # Stock out this one piece: quantity to 0, proportional kg already 0 since 1 piece per row
        deduct_kg = Decimal(stock.quantity_kg or 0)
        stock.quantity_pieces = 0
        stock.quantity_kg = 0

        item = stock.item
        transaction = Transaction(
            transaction_type=AUDIT_REMOVE,
            item_type=item.item_type if item else "sheet",
            material=item.material if item else "",
            width_inches=item.width_inches if item else None,
            length_inches=item.length_inches if item else None,
            micron_label=item.micron_label if item else entry.item_name,
            is_printed=item.is_printed if item else False,
            buyer_name=item.buyer_name if item else None,
            zone_code=audit.zone_code,
            quantity_pieces=1,
            quantity_kg=deduct_kg,
            user_id=owner_id,
            notes=f"Zone Audit #{audit.id} - {audit.zone_code} - wrong entry removed during audit",
        )
        db.session.add(transaction)

        entry.result = REMOVED
        removed_count += 1
        removed_kg += deduct_kg

    audit.status = FINISHED
    audit.finished_at = datetime.utcnow()
    audit.verified_count = ZoneAuditEntry.query.filter_by(
        audit_id=audit.id, checked=True
    ).count()
    audit.removed_count = (audit.removed_count or 0) + removed_count
    audit.already_out_count = (audit.already_out_count or 0) + already_out_count
    audit.removed_kg = (audit.removed_kg or Decimal("0")) + removed_kg

    db.session.commit()
    return {
        "removed_count": removed_count,
        "removed_kg": removed_kg,
        "already_out_count": already_out_count,
    }


def cancel_audit(audit_id, owner_id):
    """Cancel an open audit. No stock is changed; items added during it stay."""
    audit = db.session.get(ZoneAudit, audit_id)
    if audit is None:
        raise AuditError("Audit not found")
    if audit.owner_id != owner_id:
        raise AuditError("Not allowed to cancel this audit")
    _require_open_audit(audit)

    audit.status = CANCELLED
    audit.finished_at = datetime.utcnow()
    db.session.commit()
    return audit

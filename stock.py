from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from flask import current_app
from models import db, Item, Stock, Transaction, Zone, User, ZoneAudit, ZoneAuditEntry
from datetime import datetime
from sqlalchemy import or_, func
import re
from constants import MATERIALS, ITEM_TYPES
from validators import sanitize_input, validate_float, validate_int, validate_micron, validate_stock_in_constraints
from audit_service import (
    start_or_resume_audit,
    get_audit,
    list_audits,
    list_zone_audits,
    tick_entry,
    review_data,
    finish_audit,
    cancel_audit,
    AuditError,
)

stock_bp = Blueprint("stock", __name__)


@stock_bp.route("/")
@login_required
def stock_directory():
    # Get filter parameters
    search = request.args.get("search", "")
    material = request.args.get("material", "all")
    item_type = request.args.get("type", "all")
    micron_search = request.args.get("micron_search", "")
    width_search = request.args.get("width_search", "")

    # Build query
    query = Stock.query.join(Item).join(Zone)

    # Exclude items with 0 quantity
    query = query.filter(Stock.quantity_pieces > 0)

    # --- UPDATED SEARCH LOGIC ---
    if search:
        search_term = search.lower()
        # WARNING: like('%...%') queries cannot use standard indexes and will degrade at scale.
        query = query.filter(
            or_(
                func.lower(Item.buyer_name).like(f"%{search_term}%"),
                func.lower(Item.print_details).like(f"%{search_term}%"),
                func.lower(Item.material).like(f"%{search_term}%"),
                func.lower(Item.micron_label).like(f"%{search_term}%"),
                func.lower(Zone.code).like(f"%{search_term}%"),
                # Search by width and length (cast to string for decimal search)
                db.cast(Item.width_inches, db.String).like(f"%{search_term}%"),
                db.cast(Item.length_inches, db.String).like(f"%{search_term}%"),
            )
        )
    # ----------------------------

    if micron_search:
        query = query.filter(
            func.lower(Item.micron_label).like(f"%{micron_search.lower()}%")
        )

    if width_search:
        query = query.filter(
            db.cast(Item.width_inches, db.String).like(f"%{width_search}%")
        )

    if material != "all":
        query = query.filter(Item.material == material)

    if item_type != "all":
        query = query.filter(Item.item_type == item_type)

    # Order by newest first
    stocks = query.order_by(Stock.date_received.desc()).all()

    # Get unique materials and types for filters
    # Use centralized constants for materials, DB query for types
    types = db.session.query(Item.item_type).distinct().all()

    # Calculate total stock weight (across all stock, regardless of filters)
    total_weight_kg = (
        db.session.query(func.sum(Stock.quantity_kg))
        .filter(Stock.quantity_pieces > 0)
        .scalar()
        or 0
    )

    # 1. Unprinted rolls + sheets total pieces (global, unfiltered)
    total_unprinted_qty = (
        db.session.query(func.sum(Stock.quantity_pieces))
        .join(Item)
        .filter(
            Stock.quantity_pieces > 0,
            Item.is_printed == False,
            Item.item_type.in_(["roll", "sheet"]),
        )
        .scalar()
        or 0
    )

    # 2. Weight by material (global, unfiltered)
    material_weight_totals = dict(
        db.session.query(Item.material, func.sum(Stock.quantity_kg))
        .join(Stock)
        .filter(Stock.quantity_pieces > 0)
        .group_by(Item.material)
        .all()
    )

    return render_template(
        "dashboard.html",
        stocks=stocks,
        materials=MATERIALS,
        types=[t[0] for t in types],
        selected_material=material,
        selected_type=item_type,
        search_term=search,
        micron_search=micron_search,
        width_search=width_search,
        total_weight_kg=total_weight_kg,
        total_unprinted_qty=total_unprinted_qty,
        material_weight_totals=material_weight_totals,
    )


def _is_safe_next(url):
    """Return True only for same-origin-internal paths safe to redirect to."""
    return bool(url) and url.startswith("/") and not url.startswith("//")


@stock_bp.route("/in", methods=["GET", "POST"])
@login_required
def stock_in():
    is_audit_context = request.args.get("audit") == "1"
    if current_user.role not in (["store_keeper", "owner"] if is_audit_context else ["store_keeper"]):
        flash("Unauthorized access", "error")
        return redirect(url_for("stock.stock_directory"))

    selected_zone = request.args.get("zone") or request.form.get("zone")
    next_url = request.args.get("next") or request.form.get("next")

    if request.method == "POST":
        is_audit_context = request.form.get("audit") == "1" or is_audit_context
        # Get and validate form data
        material = sanitize_input(request.form.get("material", ""), 20)
        item_type = sanitize_input(request.form.get("type", ""), 20)
        width = validate_float(request.form.get("width", 0), 0, 10000)
        length = validate_float(request.form.get("length", 0), 0, 10000)
        micron_label = sanitize_input(request.form.get("micron", ""), 20)
        weight = validate_float(request.form.get("weight"), 0.01, 100000)
        is_printed = request.form.get("printed") == "on"
        print_details = (
            sanitize_input(request.form.get("print_details", ""), 200)
            if is_printed
            else None
        )
        buyer_name = (
            sanitize_input(request.form.get("buyer", ""), 100) if is_printed else None
        )
        zone_code = sanitize_input(request.form.get("zone", ""), 10)
        date_received = datetime.now().date()

        # Quantity is always 1 piece per stock entry
        quantity = 1.0

        # Bag-specific fields
        gusset = validate_float(request.form.get("gusset"), 0, 10000)
        flap = validate_float(request.form.get("flap"), 0, 10000)
        brand_name = sanitize_input(request.form.get("brand_name", ""), 100)
        handle_type = sanitize_input(request.form.get("handle_type", ""), 20)

        # Roll-specific fields
        has_gusset = request.form.get("has_gusset") == "on"
        gusset_type = (
            sanitize_input(request.form.get("gusset_type", ""), 20)
            if has_gusset
            else None
        )
        gusset_length_inches = (
            validate_float(request.form.get("gusset_length"), 0, 10000)
            if has_gusset
            else None
        )
        color = sanitize_input(request.form.get("color", ""), 50)

        # Unit conversion for bags only
        dimension_unit = request.form.get("dimension_unit", "inch")

        # Convert cm to inches (1 inch = 2.54 cm) for bags
        if item_type == "bag":
            if dimension_unit == "cm":
                width = width / 2.54 if width else 0
                length = length / 2.54 if length else 0

        # Validate required fields
        if not all([material, item_type, micron_label, weight is not None, zone_code]):
            flash("All required fields must be filled", "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        if item_type not in ["roll", "sheet", "bag"]:
            flash("Invalid item type", "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        if material not in ["PE", "HDPE", "PP", "PE - Recycle", "HDPE - Recycle"]:
            flash("Invalid material", "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        # Validate zone exists
        if not Zone.query.get(zone_code):
            flash("Invalid zone", "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        # Validate dimensions based on item type
        if item_type in ["roll", "sheet"] and width <= 0:
            flash("Width is required for rolls and sheets", "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        if item_type == "bag":
            if length <= 0:
                flash("Length is required for bags", "error")
                zones = Zone.query.order_by(Zone.code).all()
                return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )
            if width <= 0:
                flash("Width is required for bags", "error")
                zones = Zone.query.order_by(Zone.code).all()
                return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        # Validate micron format based on item type
        micron_error = validate_micron(micron_label, item_type)
        if micron_error:
            flash(micron_error, "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        # Validate width and weight constraints for roll and sheet
        constraint_error = validate_stock_in_constraints(item_type, width, weight)
        if constraint_error:
            flash(constraint_error, "error")
            zones = Zone.query.order_by(Zone.code).all()
            return render_template(
            "stock_in.html",
            zones=zones,
            selected_zone=selected_zone,
            next_url=next_url,
            is_audit_context=is_audit_context,
        )

        # Find or create item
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
                gusset_length_inches=(
                    gusset_length_inches if item_type == "roll" else None
                ),
                color=color if item_type == "roll" else None,
            )
            db.session.add(item)
            db.session.flush()  # Get item ID

        # Always create a new stock record (no merging)
        stock = Stock(
            item_id=item.id,
            zone_code=zone_code,
            quantity_pieces=quantity,
            quantity_kg=weight,
            date_received=date_received,
        )
        db.session.add(stock)

        # If this stock-in was initiated from an open zone audit, auto-check
        # the new piece in the audit so it shows as found on return.
        if is_audit_context and selected_zone:
            db.session.flush()  # assign stock.id before creating the entry
            open_audit = (
                ZoneAudit.query.filter_by(zone_code=selected_zone, status="open")
                .order_by(ZoneAudit.started_at.desc())
                .first()
            )
            if open_audit:
                db.session.add(
                    ZoneAuditEntry(
                        audit_id=open_audit.id,
                        stock_id=stock.id,
                        item_name=item.display_name,
                        quantity_kg=weight,
                        date_received=date_received,
                        zone_code=selected_zone,
                        checked=True,
                        result="VERIFIED",
                    )
                )

        # Log transaction
        transaction = Transaction(
            transaction_type="IN",
            item_type=item_type,
            material=material,
            width_inches=width,
            length_inches=length,
            micron_label=micron_label,
            is_printed=is_printed,
            buyer_name=buyer_name,
            zone_code=zone_code,
            quantity_pieces=quantity,
            quantity_kg=weight,
            user_id=current_user.id,
            notes=f"Stock IN - {item.display_name}",
            gusset_inches=gusset if item_type == "bag" else None,
            flap_inches=flap if item_type == "bag" else None,
            brand_name=brand_name if item_type == "bag" else None,
            handle_type=handle_type if item_type == "bag" else None,
            gusset_type=gusset_type if item_type == "roll" else None,
            gusset_length_inches=gusset_length_inches if item_type == "roll" else None,
            color=color if item_type == "roll" else None,
        )
        db.session.add(transaction)

        db.session.commit()

        # Audit log
        current_app.log_audit(
            "stock",
            item.id,
            "INSERT",
            None,
            {"quantity": quantity, "weight": weight, "zone": zone_code},
        )

        flash("Stock added successfully", "success")
        if _is_safe_next(next_url):
            return redirect(next_url)
        return redirect(url_for("stock.stock_directory"))

    # GET request - show form
    zones = Zone.query.order_by(Zone.code).all()
    return render_template(
        "stock_in.html",
        zones=zones,
        selected_zone=selected_zone,
        next_url=next_url,
        is_audit_context=is_audit_context,
        materials=MATERIALS,
        item_types=ITEM_TYPES,
    )


@stock_bp.route("/direct-usage", methods=["GET", "POST"])
@login_required
def direct_usage():
    """Log direct usage (pre-stock consumption) of rolls/sheets before they reach warehouse"""
    if current_user.role != "store_keeper":
        flash("Unauthorized access", "error")
        return redirect(url_for("stock.stock_directory"))

    if request.method == "POST":
        # Get and validate form data
        material = sanitize_input(request.form.get("material", ""), 20)
        item_type = sanitize_input(request.form.get("type", ""), 20)
        width = validate_float(request.form.get("width", 0), 0, 10000)
        length = validate_float(request.form.get("length", 0), 0, 10000)
        micron_label = sanitize_input(request.form.get("micron", ""), 20)
        weight = validate_float(request.form.get("weight"), 0.01, 100000)
        given_to = sanitize_input(request.form.get("given_to", ""), 100)
        notes = sanitize_input(request.form.get("notes", ""), 500)
        date_used = datetime.now().date()

        # Roll-specific fields
        has_gusset = request.form.get("has_gusset") == "on"
        gusset_type = (
            sanitize_input(request.form.get("gusset_type", ""), 20)
            if has_gusset
            else None
        )
        gusset_length_inches = (
            validate_float(request.form.get("gusset_length"), 0, 10000)
            if has_gusset
            else None
        )
        color = sanitize_input(request.form.get("color", ""), 50)

        # Printed fields
        is_printed = request.form.get("printed") == "on"
        print_details = (
            sanitize_input(request.form.get("print_details", ""), 200)
            if is_printed
            else None
        )
        buyer_name = (
            sanitize_input(request.form.get("buyer", ""), 100) if is_printed else None
        )

        # Quantity is always 1 piece for direct usage
        quantity = 1.0

        # Validate required fields
        if not all([material, item_type, micron_label, weight is not None, given_to]):
            flash("All required fields must be filled", "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        if item_type not in ["roll", "sheet"]:
            flash("Direct usage only applies to rolls and sheets", "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        if material not in ["PE", "HDPE", "PP", "PE - Recycle", "HDPE - Recycle"]:
            flash("Invalid material", "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        # Validate dimensions based on item type
        if item_type in ["roll", "sheet"] and width <= 0:
            flash("Width is required for rolls and sheets", "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        # Validate micron format
        micron_error = validate_micron(micron_label, item_type)
        if micron_error:
            flash(micron_error, "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        # Validate width and weight constraints
        constraint_error = validate_stock_in_constraints(item_type, width, weight)
        if constraint_error:
            flash(constraint_error, "error")
            return render_template("direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES)

        # Log transaction as DIRECT_USAGE (does NOT create Stock record)
        transaction = Transaction(
            transaction_type="DIRECT_USAGE",
            item_type=item_type,
            material=material,
            width_inches=width,
            length_inches=length,
            micron_label=micron_label,
            is_printed=is_printed,
            buyer_name=buyer_name,
            zone_code=None,
            quantity_pieces=quantity,
            quantity_kg=weight,
            user_id=current_user.id,
            notes=notes,
            gusset_inches=None,
            flap_inches=None,
            brand_name=None,
            handle_type=None,
            gusset_type=gusset_type if item_type == "roll" else None,
            gusset_length_inches=gusset_length_inches if item_type == "roll" else None,
            color=color if item_type == "roll" else None,
            given_to=given_to,
        )
        db.session.add(transaction)

        db.session.commit()

        # Audit log
        current_app.log_audit(
            "transactions",
            transaction.id,
            "INSERT",
            None,
            {"type": "DIRECT_USAGE", "weight": weight, "given_to": given_to},
        )

        flash("Direct usage logged successfully", "success")
        return redirect(url_for("stock.direct_usage"))

    # GET request - show form
    return render_template(
        "direct_usage.html", materials=MATERIALS, item_types=ITEM_TYPES
    )


@stock_bp.route("/audit")
@login_required
def audit_log():
    if current_user.role not in ["owner", "store_keeper"]:
        flash("Unauthorized access", "error")
        return redirect(url_for("stock.stock_directory"))

    trans_type = request.args.get("type", "all")

    # Build query (Removed Item join because Transaction already has all item details)
    query = Transaction.query.join(User, Transaction.user_id == User.id)

    if trans_type != "all":
        query = query.filter(Transaction.transaction_type == trans_type)

    transactions = query.order_by(Transaction.executed_at.desc()).all()
    types = ["IN", "OUT", "RETURN", "DIRECT_USAGE", "AUDIT_ADD", "AUDIT_REMOVE"]

    return render_template(
        "audit_log.html",
        transactions=transactions,
        types=types,
        selected_type=trans_type,
    )


def _owner_required():
    if current_user.role != "owner":
        flash("Only the owner can access this page.", "error")
        return redirect(url_for("stock.stock_directory"))
    return None


# ---------------- Zone-wise stock audit (owner only) ----------------


@stock_bp.route("/zone-audit")
@login_required
def zone_audit_index():
    blocked = _owner_required()
    if blocked:
        return blocked

    zones = Zone.query.order_by(Zone.code).all()
    zone_status = {}
    for zone in zones:
        audit = (
            ZoneAudit.query.filter_by(zone_code=zone.code, status="open")
            .order_by(ZoneAudit.started_at.desc())
            .first()
        )
        latest = (
            ZoneAudit.query.filter_by(zone_code=zone.code)
            .order_by(ZoneAudit.started_at.desc())
            .first()
        )
        zone_status[zone.code] = {
            "open_audit": audit,
            "latest_audit": latest,
        }

    return render_template(
        "zone_audit_index.html",
        zones=zones,
        zone_status=zone_status,
    )


@stock_bp.route("/zone-audit/history")
@login_required
def zone_audit_history():
    blocked = _owner_required()
    if blocked:
        return blocked

    audits = list_audits()
    return render_template("zone_audit_history.html", audits=audits)


@stock_bp.route("/zone-audit/<int:audit_id>")
@login_required
def zone_audit_detail(audit_id):
    blocked = _owner_required()
    if blocked:
        return blocked

    audit = get_audit(audit_id)
    if audit is None:
        flash("Audit not found.", "error")
        return redirect(url_for("stock.zone_audit_history"))

    entries = (
        ZoneAuditEntry.query.filter_by(audit_id=audit.id)
        .outerjoin(Stock, ZoneAuditEntry.stock_id == Stock.id)
        .outerjoin(Item, Stock.item_id == Item.id)
        .order_by(Item.width_inches.asc().nullslast(), ZoneAuditEntry.item_name.asc())
        .all()
    )
    return render_template("zone_audit_detail.html", audit=audit, entries=entries)


@stock_bp.route("/zone-audit/zone/<zone_code>")
@login_required
def zone_audit_session(zone_code):
    blocked = _owner_required()
    if blocked:
        return blocked

    if not Zone.query.get(zone_code):
        flash("Unknown zone.", "error")
        return redirect(url_for("stock.zone_audit_index"))

    audit = start_or_resume_audit(zone_code, current_user.id)
    entries = (
        ZoneAuditEntry.query.filter_by(audit_id=audit.id)
        .outerjoin(Stock, ZoneAuditEntry.stock_id == Stock.id)
        .outerjoin(Item, Stock.item_id == Item.id)
        .order_by(Item.width_inches.asc().nullslast(), ZoneAuditEntry.item_name.asc())
        .all()
    )

    return render_template(
        "zone_audit_session.html",
        audit=audit,
        entries=entries,
        zone_code=zone_code,
        materials=MATERIALS,
    )


@stock_bp.route("/zone-audit/zone/<zone_code>/tick", methods=["POST"])
@login_required
def zone_audit_tick(zone_code):
    blocked = _owner_required()
    if blocked:
        return blocked

    audit = (
        ZoneAudit.query.filter_by(zone_code=zone_code, status="open")
        .order_by(ZoneAudit.started_at.desc())
        .first()
    )
    if audit is None:
        return jsonify({"ok": False, "error": "No open audit for this zone"}), 404

    try:
        data = request.get_json(force=True) or {}
        entry_id = int(data.get("entry_id"))
        checked = bool(data.get("checked"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid request"}), 400

    try:
        entry = tick_entry(audit.id, entry_id, checked, current_user.id)
    except AuditError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Save failed"}), 500

    return jsonify(
        {
            "ok": True,
            "entry_id": entry.id,
            "checked": entry.checked,
            "result": entry.result,
        }
    )


@stock_bp.route("/zone-audit/zone/<zone_code>/review")
@login_required
def zone_audit_review(zone_code):
    blocked = _owner_required()
    if blocked:
        return blocked

    audit = (
        ZoneAudit.query.filter_by(zone_code=zone_code, status="open")
        .order_by(ZoneAudit.started_at.desc())
        .first()
    )
    if audit is None:
        flash("No open audit for this zone.", "error")
        return redirect(url_for("stock.zone_audit_index"))

    data = review_data(audit.id)
    return render_template("zone_audit_review.html", **data, zone_code=zone_code)


@stock_bp.route("/zone-audit/zone/<zone_code>/finish", methods=["POST"])
@login_required
def zone_audit_finish(zone_code):
    blocked = _owner_required()
    if blocked:
        return blocked

    audit = (
        ZoneAudit.query.filter_by(zone_code=zone_code, status="open")
        .order_by(ZoneAudit.started_at.desc())
        .first()
    )
    if audit is None:
        flash("No open audit for this zone.", "error")
        return redirect(url_for("stock.zone_audit_index"))

    try:
        summary = finish_audit(audit.id, current_user.id)
    except AuditError as exc:
        flash(str(exc), "error")
        return redirect(url_for("stock.zone_audit_session", zone_code=zone_code))

    db.session.commit()
    current_app.log_audit(
        "zone_audits",
        audit.id,
        "UPDATE",
        {"status": "open"},
        {"status": "finished", "removed": summary["removed_count"]},
    )
    db.session.commit()

    flash(
        f"Zone audit finished. Removed {summary['removed_count']} wrong entry(-ies) "
        f"({summary['removed_kg']:.2f} kg); {summary['already_out_count']} record(s) were already out.",
        "success",
    )
    return redirect(url_for("stock.zone_audit_index"))


@stock_bp.route("/zone-audit/zone/<zone_code>/cancel", methods=["POST"])
@login_required
def zone_audit_cancel(zone_code):
    blocked = _owner_required()
    if blocked:
        return blocked

    audit = (
        ZoneAudit.query.filter_by(zone_code=zone_code, status="open")
        .order_by(ZoneAudit.started_at.desc())
        .first()
    )
    if audit is None:
        flash("No open audit for this zone.", "error")
        return redirect(url_for("stock.zone_audit_index"))

    try:
        cancel_audit(audit.id, current_user.id)
    except AuditError as exc:
        flash(str(exc), "error")
        return redirect(url_for("stock.zone_audit_session", zone_code=zone_code))

    db.session.commit()
    current_app.log_audit(
        "zone_audits",
        audit.id,
        "UPDATE",
        {"status": "open"},
        {"status": "cancelled"},
    )
    db.session.commit()

    flash("Audit cancelled. No stock was changed.", "info")
    return redirect(url_for("stock.zone_audit_index"))


# Merged Usage Report
@stock_bp.route("/usage-report")
@login_required
def usage_report():
    if current_user.role not in ["owner", "store_keeper"]:
        flash("Unauthorized access", "error")
        return redirect(url_for("stock.stock_directory"))

    from datetime import timedelta, time
    import re

    def normalize_name(name: str) -> str:
        """Strip, lower-case, remove leading honorifics (mr., mrs., ms., dr., eng.), collapse multiple spaces."""
        if not name:
            return ""
        name = name.strip().lower()
        # Remove common honorifics
        for honorific in ["mr.", "mrs.", "ms.", "dr.", "eng."]:
            if name.startswith(honorific):
                name = name[len(honorific) :].strip()
        # Collapse multiple spaces
        name = re.sub(r"\s+", " ", name)
        return name

    # Get date parameter (default to today)
    date_str = request.args.get("date")
    if date_str:
        try:
            selected_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            selected_date = datetime.now().date()
    else:
        selected_date = datetime.now().date()

    # Query OUT and DIRECT_USAGE transactions for the selected date
    # Use UTC date boundaries since timestamps are stored in UTC
    from datetime import timezone
    start_of_day = datetime.combine(selected_date, time.min).replace(tzinfo=timezone.utc)
    end_of_day = datetime.combine(selected_date, time.max).replace(tzinfo=timezone.utc)

    transactions = (
        Transaction.query.filter(
            Transaction.transaction_type.in_(["OUT", "DIRECT_USAGE"]),
            Transaction.executed_at >= start_of_day,
            Transaction.executed_at <= end_of_day,
        )
        .order_by(Transaction.executed_at.desc())
        .all()
    )

    # Group transactions by person (using normalize_name for matching)
    # Each entry: { name, total_kg, transaction_count, latest_executed_at }
    grouped_data = {}

    for tx in transactions:
        if tx.transaction_type == "OUT":
            # Determine if this is a supervisor or receiver
            user = User.query.get(tx.user_id)
            if user and user.role == "supervisor":
                # Supervisor usage
                name = user.username
            else:
                # Receiver - extract from notes
                receiver = None
                if tx.notes:
                    if "Given to:" in tx.notes:
                        receiver = tx.notes.split("Given to:")[-1].strip()
                    elif "Handed to" in tx.notes:
                        receiver = tx.notes.split("Handed to")[-1].strip()
                if receiver:
                    name = receiver.strip().title()
                else:
                    continue  # Skip if no receiver found

        elif tx.transaction_type == "DIRECT_USAGE":
            # Direct usage - use given_to field
            person_name = tx.given_to
            if not person_name and tx.notes:
                if "Machine/Line:" in tx.notes:
                    try:
                        person_name = (
                            tx.notes.split("Machine/Line:")[-1].split(".")[0].strip()
                        )
                    except:
                        pass
                elif "Given to:" in tx.notes:
                    try:
                        person_name = (
                            tx.notes.split("Given to:")[-1].split(".")[0].strip()
                        )
                    except:
                        pass

            if not person_name:
                person_name = "Unknown"
            name = person_name

        else:
            continue

        # Normalize name for grouping
        normalized = normalize_name(name)

        # Initialize or update grouped entry
        if normalized not in grouped_data:
            grouped_data[normalized] = {
                "name": name,  # Keep original formatted name
                "total_kg": 0.0,
                "transaction_count": 0,
                "latest_executed_at": tx.executed_at,
            }

        grouped_data[normalized]["total_kg"] += float(tx.quantity_kg or 0)
        grouped_data[normalized]["transaction_count"] += 1

        # Keep the latest timestamp (since query is already ordered by desc, first one is latest)
        if tx.executed_at > grouped_data[normalized]["latest_executed_at"]:
            grouped_data[normalized]["latest_executed_at"] = tx.executed_at

    # Convert to list and sort by latest_executed_at descending (newest first)
    usage_records = list(grouped_data.values())
    usage_records.sort(key=lambda x: x["latest_executed_at"], reverse=True)

    # Calculate totals from grouped data
    combined_total_kg = sum(r["total_kg"] for r in usage_records)
    combined_tx_count = sum(r["transaction_count"] for r in usage_records)

    return render_template(
        "usage_report.html",
        selected_date=selected_date,
        prev_date=selected_date - timedelta(days=1),
        next_date=selected_date + timedelta(days=1),
        usage_records=usage_records,
        combined_total_kg=combined_total_kg,
        combined_tx_count=combined_tx_count,
    )


@stock_bp.route("/out/<int:item_id>", methods=["GET", "POST"])
@login_required
def stock_out(item_id):
    # Only Store Keepers can do this
    if current_user.role != "store_keeper":
        flash("Permission denied.", "error")
        return redirect(url_for("stock.stock_directory"))

    item = db.session.get(Item, item_id)
    if not item:
        flash("Item not found.", "error")
        return redirect(url_for("stock.stock_directory"))

    if request.method == "POST":
        notes = sanitize_input(request.form.get("notes", ""), 500)

        if not notes:
            flash("Receiver name is required.", "error")
            return redirect(request.url)

        # Get selected stock records
        stock_ids = request.form.getlist("stock_id")
        if not stock_ids:
            flash("Please select at least one stock record.", "error")
            return redirect(request.url)

        total_deducted_pieces = 0.0
        total_deducted_kg = 0.0

        for stock_id in stock_ids:
            stock = db.session.get(Stock, int(stock_id))
            if not stock or stock.item_id != item.id:
                continue

            # Deduct exactly 1 piece per selected stock record
            qty = 1.0

            # Cast Decimal to float for comparison and arithmetic
            available_pieces = (
                float(stock.quantity_pieces) if stock.quantity_pieces else 0.0
            )

            if available_pieces < qty:
                flash(f"Insufficient stock in record #{stock_id}.", "error")
                return redirect(request.url)

            # Calculate proportional KG - cast to float to avoid Decimal issues
            available_kg = float(stock.quantity_kg) if stock.quantity_kg else 0.0
            if available_pieces > 0:
                kg_ratio = available_kg / available_pieces
                deduct_kg = qty * kg_ratio
            else:
                deduct_kg = 0.0

            # Deduct from stock - cast to float for arithmetic
            stock.quantity_pieces = available_pieces - qty
            stock.quantity_kg = available_kg - deduct_kg
            total_deducted_pieces += qty
            total_deducted_kg += deduct_kg

            # Log transaction
            transaction = Transaction(
                transaction_type="OUT",
                item_type=item.item_type,
                material=item.material,
                width_inches=item.width_inches,
                length_inches=item.length_inches,
                micron_label=item.micron_label,
                is_printed=item.is_printed,
                buyer_name=item.buyer_name,
                zone_code=stock.zone_code,
                quantity_pieces=qty,
                quantity_kg=deduct_kg,
                user_id=current_user.id,
                notes=f"Direct Stock Out - Given to: {notes}",
                gusset_inches=item.gusset_inches,
                flap_inches=item.flap_inches,
                brand_name=item.brand_name,
                handle_type=item.handle_type,
                gusset_type=item.gusset_type,
                gusset_length_inches=item.gusset_length_inches,
                color=item.color,
            )
            db.session.add(transaction)

        if total_deducted_pieces == 0:
            flash("No valid quantities entered.", "error")
            return redirect(request.url)

        db.session.commit()

        # Audit log
        current_app.log_audit(
            "stock",
            item.id,
            "DELETE",
            {"quantity": total_deducted_pieces},
            {"deducted": total_deducted_pieces},
        )

        flash(
            f"Successfully stocked out {total_deducted_pieces:.0f} pieces ({total_deducted_kg:.2f} kg) of {item.display_name}.",
            "success",
        )
        return redirect(url_for("stock.stock_directory"))

    # GET - show stock selection
    available_stocks = (
        Stock.query.filter_by(item_id=item.id)
        .filter(Stock.quantity_pieces > 0)
        .order_by(Stock.date_received.asc())
        .all()
    )

    if not available_stocks:
        flash("No stock available for this item.", "error")
        return redirect(url_for("stock.stock_directory"))

    # Calculate weight per piece for each stock record (cast to float to prevent Decimal formatting errors)
    stock_data = []
    for stock in available_stocks:
        qty_pieces = float(stock.quantity_pieces) if stock.quantity_pieces else 0.0
        qty_kg = float(stock.quantity_kg) if stock.quantity_kg else 0.0
        wt_per_piece = qty_kg / qty_pieces if qty_pieces > 0 else 0.0

        stock_data.append(
            {
                "id": stock.id,
                "zone_code": stock.zone_code,
                "quantity_pieces": qty_pieces,
                "quantity_kg": qty_kg,
                "wt_per_piece": wt_per_piece,
                "date_received": stock.date_received,
            }
        )

    return render_template("stock_out_select.html", item=item, stock_data=stock_data)

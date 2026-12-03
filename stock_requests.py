from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, jsonify
from flask_login import login_required, current_user
from models import db, Request, Item, Stock, Transaction
from datetime import datetime
from sqlalchemy import func
import re

requests_bp = Blueprint('requests', __name__)

def sanitize_input(text, max_length=200):
    """Sanitize user input to prevent XSS"""
    if not text:
        return ''
    # XSS prevention handled by Jinja2 auto-escaping in templates.
    return text[:max_length]

def validate_float(value, min_val=0, max_val=1000000):
    """Validate and convert to float"""
    try:
        val = float(value)
        if val < min_val or val > max_val:
            return None
        return val
    except (ValueError, TypeError):
        return None

@requests_bp.route('/')
@login_required
def requests_list():
    if current_user.role == 'supervisor':
        # Supervisors see only their own requests
        requests = Request.query.filter_by(requested_by=current_user.id)\
            .order_by(Request.created_at.desc()).all()
    elif current_user.role == 'store_keeper':
        # Store keeper sees pending requests
        requests = Request.query.filter_by(status='pending')\
            .order_by(Request.created_at.desc()).all()
    else:
        # Owners see all requests (read-only)
        requests = Request.query.order_by(Request.created_at.desc()).all()
    
    # Count pending requests
    pending_count = Request.query.filter_by(status='pending').count()
    
    return render_template('requests.html', requests=requests, pending_count=pending_count)

@requests_bp.route('/new', methods=['POST'])
@login_required
def create_request():
    if current_user.role != 'supervisor':
        flash('Only supervisors can create requests', 'error')
        return redirect(url_for('stock.stock_directory'))
    
    item_id = validate_float(request.form.get('item_id'), 1, 1000000)
    quantity = validate_float(request.form.get('quantity', 0), 0.01, 100000)
    notes = sanitize_input(request.form.get('notes', ''), 500)
    
    if item_id is None or quantity is None:
        flash('Invalid input data', 'error')
        return redirect(url_for('stock.stock_directory'))
    
    # Verify item exists
    item = Item.query.get(int(item_id))
    if not item:
        flash('Item not found', 'error')
        return redirect(url_for('stock.stock_directory'))
    
    request_obj = Request(
        requested_by=current_user.id,
        item_id=int(item_id),
        quantity_pieces_requested=quantity,
        notes=notes,
        status='pending'
    )
    
    db.session.add(request_obj)
    db.session.commit()
    
    # Audit log
    current_app.log_audit('requests', request_obj.id, 'INSERT', 
                         None, {'item_id': item_id, 'quantity': quantity})
    
    flash('Request submitted successfully', 'success')
    return redirect(url_for('requests.requests_list'))

@requests_bp.route('/<int:request_id>/fulfill', methods=['GET'])
@login_required
def fulfill_request_view(request_id):
    """Show stock selection for fulfilling a request"""
    if current_user.role != 'store_keeper':
        flash('Only store keepers can fulfill requests', 'error')
        return redirect(url_for('requests.requests_list'))
    
    req = Request.query.get_or_404(request_id)
    
    if req.status != 'pending':
        flash('Request already fulfilled', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Get available stock for this item
    available_stocks = Stock.query.filter_by(item_id=req.item_id)\
        .filter(Stock.quantity_pieces > 0)\
        .order_by(Stock.date_received.asc()).all()
    
    total_available = sum(s.quantity_pieces for s in available_stocks)
    if total_available < req.quantity_pieces_requested:
        flash(f'Insufficient stock available. Available: {total_available:.2f}, Requested: {req.quantity_pieces_requested:.2f}', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Prepare stock data with weight_per_piece
    stocks_data = []
    for stock in available_stocks:
        weight_per_piece = stock.quantity_kg / stock.quantity_pieces if stock.quantity_pieces > 0 else 0
        stocks_data.append({
            'id': stock.id,
            'zone_code': stock.zone_code,
            'quantity_pieces': stock.quantity_pieces,
            'quantity_kg': stock.quantity_kg,
            'weight_per_piece': weight_per_piece,
            'date_received': stock.date_received
        })
    
    return render_template('request_fulfill_select.html', 
                         req=req, 
                         stocks_data=stocks_data,
                         total_available=total_available)

@requests_bp.route('/<int:request_id>/fulfill', methods=['POST'])
@login_required
def fulfill_request(request_id):
    if current_user.role != 'store_keeper':
        flash('Only store keepers can fulfill requests', 'error')
        return redirect(url_for('requests.requests_list'))
    
    req = Request.query.get_or_404(request_id)
    
    if req.status != 'pending':
        flash('Request already fulfilled', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Get receiver name from form
    receiver_name = sanitize_input(request.form.get('receiver_name', ''), 500)
    if not receiver_name:
        flash('Receiver name is required.', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Get selected stock records
    stock_ids = request.form.getlist('stock_id')
    
    if not stock_ids:
        flash('Please select at least one stock record.', 'error')
        return redirect(url_for('requests.fulfill_request_view', request_id=request_id))
    
    # Validate selections - each checked stock = 1 piece deducted
    total_selected = len(stock_ids)
    
    if total_selected < req.quantity_pieces_requested:
        flash(f'Selected quantity ({total_selected}) is less than requested ({req.quantity_pieces_requested:.0f})', 'error')
        return redirect(url_for('requests.fulfill_request_view', request_id=request_id))
    
    # Get item details for transaction
    item = Item.query.get(req.item_id)
    if not item:
        flash('Item no longer exists', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Deduct from selected stock records (1 piece each)
    total_deducted_pieces = 0
    total_deducted_kg = 0
    
    for stock_id in stock_ids:
        # Use row-level locking to prevent race conditions
        stock = Stock.query.with_for_update().get(int(stock_id))
        if not stock:
            flash(f'Stock record #{stock_id} not found.', 'error')
            return redirect(url_for('requests.fulfill_request_view', request_id=request_id))
        
        if stock.quantity_pieces < 1:
            flash(f'Insufficient stock in record #{stock_id}.', 'error')
            return redirect(url_for('requests.fulfill_request_view', request_id=request_id))
        
        qty = 1.0
        
        # Calculate proportional KG (cast to Decimal-safe float, like stock.py)
        original_pieces = stock.quantity_pieces
        if original_pieces > 0:
            kg_ratio = float(stock.quantity_kg) / float(original_pieces)
            deduct_kg = qty * kg_ratio
            stock.quantity_kg = float(stock.quantity_kg) - deduct_kg
        else:
            deduct_kg = 0
        
        # Deduct from stock (float math, like stock.py)
        stock.quantity_pieces = float(stock.quantity_pieces) - qty
        total_deducted_pieces += qty
        total_deducted_kg += deduct_kg
        
        # Create transaction
        transaction = Transaction(
            transaction_type='OUT',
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
            request_id=req.id,
            user_id=req.requested_by,  # Use supervisor's ID for usage tracking
            notes=f"Stock OUT - Request #{req.id} by {req.requester.username} - Given to: {receiver_name}",
            gusset_inches=item.gusset_inches,
            flap_inches=item.flap_inches,
            brand_name=item.brand_name,
            handle_type=item.handle_type,
            gusset_type=item.gusset_type,
            gusset_length_inches=item.gusset_length_inches,
            color=item.color
        )
        db.session.add(transaction)
    
    # Update request
    req.status = 'completed'
    req.fulfilled_by = current_user.id
    req.fulfilled_at = datetime.utcnow()
    
    db.session.commit()
    
    # Audit log
    current_app.log_audit('requests', req.id, 'UPDATE', 
                         {'status': 'pending'}, {'status': 'completed', 'fulfilled_by': current_user.id, 'receiver': receiver_name})
    
    flash(f'Request fulfilled successfully. Deducted {total_deducted_pieces:.0f} pieces ({total_deducted_kg:.2f} kg).', 'success')
    return redirect(url_for('requests.requests_list'))

@requests_bp.route('/<int:request_id>/cancel', methods=['POST'])
@login_required
def cancel_request(request_id):
    """Cancel a request (store keeper only)"""
    if current_user.role != 'store_keeper':
        flash('Only store keepers can cancel requests', 'error')
        return redirect(url_for('requests.requests_list'))
    
    req = Request.query.get_or_404(request_id)
    
    if req.status != 'pending':
        flash('Can only cancel pending requests', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Get cancellation reason
    reason = sanitize_input(request.form.get('cancel_reason', ''), 500)
    if not reason:
        flash('Cancellation reason is required', 'error')
        return redirect(url_for('requests.requests_list'))
    
    # Update request status
    req.status = 'cancelled'
    req.cancelled_by = current_user.id
    req.cancelled_at = datetime.utcnow()
    req.cancel_reason = reason
    
    db.session.commit()
    
    # Audit log
    current_app.log_audit('requests', req.id, 'UPDATE', 
                         {'status': 'pending'}, {'status': 'cancelled', 'cancelled_by': current_user.id, 'reason': reason})
    
    flash('Request cancelled successfully', 'success')
    return redirect(url_for('requests.requests_list'))
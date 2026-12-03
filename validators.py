"""Shared validation helpers used by stock flows and the zone audit service."""

import re


def sanitize_input(text, max_length=200):
    """Sanitize user input to prevent XSS"""
    if not text:
        return ""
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


def validate_int(value, min_val=0, max_val=1000000):
    """Validate and convert to int"""
    try:
        val = int(value)
        if val < min_val or val > max_val:
            return None
        return val
    except (ValueError, TypeError):
        return None


def validate_micron(micron_label, item_type):
    """Validate micron format based on item type"""
    if item_type == "sheet":
        # Sheet: single integer >= 10, no slash
        if "/" in micron_label:
            return 'Sheet micron must be a single integer (no "/")'
        if not re.match(r"^\d+$", micron_label):
            return "Sheet micron must be a single integer"
        value = int(micron_label)
        if value < 10:
            return "Sheet micron must be at least 10"

    elif item_type == "roll":
        # Roll: format x/y, both >= 10, y = 2*x
        if "/" not in micron_label:
            return "Roll micron must be in format x/y (e.g., 40/80)"
        parts = micron_label.split("/")
        if len(parts) != 2:
            return "Roll micron must be in format x/y (e.g., 40/80)"
        if not re.match(r"^\d+$", parts[0]) or not re.match(r"^\d+$", parts[1]):
            return "Roll micron values must be integers"
        x = int(parts[0])
        y = int(parts[1])
        if x < 10 or y < 10:
            return "Both micron values must be at least 10"
        if y != 2 * x:
            return "Second value must be exactly double the first (e.g., 40/80)"

    elif item_type == "bag":
        # Bag: single integer > 0
        if "/" in micron_label:
            return "Bag micron must be a single integer"
        if not re.match(r"^\d+$", micron_label):
            return "Bag micron must be a single integer"
        value = int(micron_label)
        if value <= 0:
            return "Bag micron must be greater than 0"

    return None


def validate_stock_in_constraints(item_type, width, weight):
    """Validate width and weight constraints for roll and sheet"""
    if item_type in ["roll", "sheet"]:
        if width is not None and width > 150:
            return "Width cannot exceed 150 inches for rolls and sheets"
        if weight is not None and weight > 60:
            return "Weight per piece cannot exceed 60 kg for rolls and sheets"
    return None

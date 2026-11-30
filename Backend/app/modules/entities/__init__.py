"""
Entities module (companies / business units).
Kept import-light on purpose: auth.models imports Entity, so importing the
router here would create a circular import. Import the router from
app.modules.entities.router directly.
"""

from app.modules.entities.models import Entity

__all__ = ["Entity"]

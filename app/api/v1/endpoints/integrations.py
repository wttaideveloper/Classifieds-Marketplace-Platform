"""Platform readiness of the calendar and meeting integrations (Super Admin)."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.integration_schema import IntegrationReadiness
from app.services import integration_readiness
from app.services import service_booking_service as bookings

router = APIRouter(tags=["Integrations"])


@router.get("/readiness", response_model=IntegrationReadiness, summary="Are the calendar and meeting integrations set up on this server? (Super Admin)",
            description="For Google Calendar, Outlook Calendar, Zoom, Google Meet and Teams: whether the OAuth client id and secret are present, the NAMES of any missing "
                        "settings, the exact redirect URI to register at the provider, the scopes requested, the Super Admin switch, and how many businesses are "
                        "connected. Also the token encryption key, the frontend address, the SMTP sender for customer invitations and the database tables. "
                        "No secret or key is ever returned. `configured: true` does not prove the provider console is right: only a real connection does.")
def integration_readiness_report(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    actor = bookings.actor_from(db, user, extract_access_token(request))
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="Super Admin only")
    return integration_readiness.report(db, str(request.base_url))

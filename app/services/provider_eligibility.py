"""Who may be assigned as the provider of a business's Services (docs/eligible-providers.md).

Worked out on every request from the application and the member list, so a suspension or reinstatement shows at once:

* the individual provider whose own business this is, while their application is approved and the business is active (they are its
  tenant_owner, and stay one: nothing here changes a role);
* the business's active team members with a provider role (tenant_admin, internal_user);
* never any other tenant_owner.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.enterprise_model import Enterprise
from app.models.physician_model import PhysicianApplication
from app.services import chat_user_names
from app.services import event_notification_service as identity

PROVIDER_ROLES = {"provider", "internal_user", "tenant_admin"}
NEVER_AS_TEAM_MEMBER = {"tenant_owner", "super_admin"}
ACTIVE_BUSINESS = ("active", "approved")                     # "approved": rows from before the data migration


def eligible_providers(db: Session, enterprise: Enterprise, access_token: str | None = None) -> dict:
    application = db.query(PhysicianApplication).filter(PhysicianApplication.enterprise_id == enterprise.id).first()
    result = {"enterprise_id": enterprise.id, "tenant_id": enterprise.tenant_id,
              "business_type": "individual_provider" if application else "organisation",
              "providers": [], "ineligible_reason": None, "team_members_checked": True}
    if application:
        if application.status != "approved":
            result["ineligible_reason"] = "PROVIDER_SUSPENDED" if application.status == "suspended" else "PROVIDER_NOT_APPROVED"
        elif enterprise.status not in ACTIVE_BUSINESS:
            result["ineligible_reason"] = "ENTERPRISE_INACTIVE"
        if result["ineligible_reason"]:
            return result
        result["providers"].append({"user_id": application.user_id, "name": application.full_name, "eligibility": "individual_provider"})

    records = identity.owning_tenant_users(enterprise.tenant_id, access_token)[0] or []
    if not records:                                          # the lookup returns nothing when it fails
        if not application:
            raise HTTPException(503, {"code": "PROVIDER_CHECK_UNAVAILABLE",
                                      "message": "The business's members could not be checked right now. Try again shortly"})
        result["team_members_checked"] = False               # the individual is known without the identity service
    listed = {str(p["user_id"]) for p in result["providers"]}
    members = []
    for record in records:
        user_id = identity._user_id(record)
        roles = identity._roles(record) | {str(r).lower() for r in record.get("tenantRbacRoles") or []}
        if not user_id or str(user_id) in listed or not identity._active(record) or not roles & PROVIDER_ROLES or roles & NEVER_AS_TEAM_MEMBER:
            continue
        listed.add(str(user_id))
        members.append({"user_id": user_id, "name": chat_user_names.extract_display_name(record), "eligibility": "team_member"})
    result["providers"] += sorted(members, key=lambda m: ((m["name"] or "").casefold(), str(m["user_id"])))
    return result

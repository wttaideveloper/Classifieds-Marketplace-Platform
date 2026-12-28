"""Configurable Enterprise setup forms (docs/enterprise-forms.md).

Registered before the Enterprise router, so these paths are never read as an enterprise id. The section and field builder routes under
/enterprises/form-configuration/admin/{config_id}/common come from form_common, shared with the Event and Training builders.
"""
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user, require_form_configuration_super_admin as super_admin
from app.db.database import get_db
from app.form_builder.concurrency import ETagRoute
from app.schemas.enterprise_form_schema import (
    AssignFormRequest,
    Assignment,
    AssignmentDetail,
    AssignmentPage,
    FormAuditEntry,
    FormConfigurationCreate,
    FormConfigurationDetail,
    FormConfigurationSummary,
    FormConfigurationUpdate,
    FormDetails,
    FormDetailsUpdate,
    FormVersion,
    HistoryEntry,
    RegisterBasicRequest,
    RegisterBasicResult,
    SetupForm,
    SetupSubmit,
)
from app.schemas.enterprise_schema import EnterpriseSetupResult
from app.services import enterprise_form_service as forms, enterprise_form_setup as setup
from app.services.enterprise_form_registry import get_field_registry

router = APIRouter(route_class=ETagRoute)

ADMIN, FORMS, SETUP = "/form-configuration/admin", "Enterprise Form Configuration (Super Admin)", "Enterprise Setup Forms"
ASSIGN = "Enterprise Form Assignment (Super Admin)"


# ---------------------------------------------------------------- form management (Super Admin)

@router.get(ADMIN + "/field-registry", response_model=list[dict], tags=[FORMS], summary="The built-in Enterprise fields")
def field_registry(_: dict = Depends(super_admin)):
    return get_field_registry()


@router.get(ADMIN, response_model=list[FormConfigurationSummary], tags=[FORMS], summary="List Enterprise forms")
def list_forms(status_filter: str | None = Query(None, alias="status", description="draft, published, retired or active"), search: str | None = Query(None),
               page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return forms.list_configurations(db, status=status_filter, search=search, page=page, page_size=page_size)


@router.post(ADMIN, response_model=FormConfigurationDetail, status_code=status.HTTP_201_CREATED, tags=[FORMS], summary="Create an Enterprise form (draft)")
def create_form(payload: FormConfigurationCreate, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.create_configuration(db, payload, user)


@router.get(ADMIN + "/{config_id}", response_model=FormConfigurationDetail, tags=[FORMS], summary="One form, with its draft and latest published version")
def get_form(config_id: UUID, db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return forms.get_configuration(db, config_id)


@router.put(ADMIN + "/{config_id}", response_model=FormConfigurationDetail, tags=[FORMS], summary="Edit a form's name or draft",
            description="Published versions never change. Sections can also be edited one operation at a time with the `.../common/...` builder routes.")
def update_form(config_id: UUID, payload: FormConfigurationUpdate, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.update_configuration(db, config_id, payload, user)


@router.delete(ADMIN + "/{config_id}", response_model=dict, tags=[FORMS], summary="Delete a form that was never published")
def delete_form(config_id: UUID, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.delete_configuration(db, config_id, user)


@router.post(ADMIN + "/{config_id}/publish", response_model=FormVersion, tags=[FORMS], summary="Publish the draft as a new version")
def publish_form(config_id: UUID, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.publish_configuration(db, config_id, user)


@router.post(ADMIN + "/{config_id}/activate", response_model=FormConfigurationSummary, tags=[FORMS], summary="Make a published form assignable",
             description="Activating a global form makes it the default and deactivates the previous default.")
def activate_form(config_id: UUID, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.activate_configuration(db, config_id, user)


@router.post(ADMIN + "/{config_id}/deactivate", response_model=FormConfigurationSummary, tags=[FORMS], summary="Stop new assignments of a form")
def deactivate_form(config_id: UUID, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.deactivate_configuration(db, config_id, user)


@router.post(ADMIN + "/{config_id}/retire", response_model=FormConfigurationSummary, tags=[FORMS], summary="Retire a form for good",
             description="Businesses already given it keep it: their setup, details and editing use the version saved for them.")
def retire_form(config_id: UUID, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return forms.retire_configuration(db, config_id, user)


@router.get(ADMIN + "/{config_id}/versions", response_model=list[FormVersion], tags=[FORMS], summary="Version history")
def versions(config_id: UUID, db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return forms.list_versions(db, config_id)


@router.get(ADMIN + "/{config_id}/versions/{version_id}", response_model=FormVersion, tags=[FORMS], summary="One version")
def version(config_id: UUID, version_id: UUID, db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return forms.get_version(db, config_id, version_id)


@router.get(ADMIN + "/{config_id}/audit", response_model=list[FormAuditEntry], tags=[FORMS], summary="Audit history of a form")
def audit(config_id: UUID, db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return forms.list_audit(db, config_id)


# ---------------------------------------------------------------- assignment (Super Admin)

@router.get("/form-assignments", response_model=AssignmentPage, tags=[ASSIGN], summary="Who is waiting for a form, and who has one",
            description="`status=awaiting_assignment` is the pending list: businesses that opened setup and were told to wait, oldest first.")
def list_assignments(status_filter: str | None = Query(None, alias="status", pattern="^(awaiting_assignment|assigned|completed)$"), page: int = Query(1, ge=1),
                     page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    items, total = setup.list_assignments(db, status=status_filter, page=page, page_size=page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/form-assignments/basic", response_model=RegisterBasicResult, tags=[ASSIGN], summary="Keep the basic form for businesses approved earlier",
             description="For the one-time migration: list the tenants approved before forms were required. Anything already assigned or set up is skipped.")
def register_basic(body: RegisterBasicRequest, db: Session = Depends(get_db), user: dict = Depends(super_admin)):
    return setup.register_basic(db, user, body.tenant_ids)


@router.get("/form-assignments/{tenant_id}", response_model=AssignmentDetail, tags=[ASSIGN], summary="One business's assignment and its history")
def get_assignment(tenant_id: UUID, db: Session = Depends(get_db), _: dict = Depends(super_admin)):
    return setup.get_assignment(db, tenant_id)


@router.put("/form-assignments/{tenant_id}", response_model=Assignment, tags=[ASSIGN], summary="Assign or reassign a business's setup form",
            description=("Call after approving the tenant, with `data.tenant.id` of the approval answer. Safe to retry: the same form again keeps the saved version. "
                         "Can be changed until setup is completed. Errors (`detail.code`): SETUP_ALREADY_COMPLETED, ENTERPRISE_ALREADY_EXISTS, FORM_NOT_ASSIGNABLE, NO_DEFAULT_FORM (409), FORM_NOT_FOUND (404). "
                         "Marketplace does not check the tenant id with Auth."))
def assign(body: AssignFormRequest, tenant_id: UUID = Path(..., description="The tenant id from the approval answer"), db: Session = Depends(get_db),
           user: dict = Depends(super_admin)):
    return setup.assign(db, user, tenant_id, body)


# ---------------------------------------------------------------- setup (tenant owner), details and editing

@router.get("/me/setup-form", response_model=SetupForm, tags=[SETUP], summary="The setup form of my business",
            description="What the setup screen renders. `state` is that of GET /enterprises/me.")
def setup_form(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return setup.setup_form(db, user, extract_access_token(request))


@router.post("/me/setup-form", response_model=EnterpriseSetupResult, status_code=status.HTTP_201_CREATED, tags=[SETUP],
             summary="Set up my business's Enterprise from its form (tenant owner, once; safe to retry)",
             description=("201 when created; 200 with `created: false` when the business already had one. Errors (`detail.code`): INVALID_VALUES (422, with `errors[{field, code, message}]`), "
                          "FORM_VERSION_MISMATCH, FORM_ASSIGNMENT_PENDING, BUSINESS_EMAIL_IN_USE (409), OWNER_REQUIRED, TENANT_NOT_ACTIVE (403), TENANT_LOOKUP_FAILED (503)."))
def submit_setup(request: Request, response: Response, body: SetupSubmit = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    result, created = setup.submit(db, user, extract_access_token(request), body.version_id, body.values)
    if not created:
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/{enterprise_id}/form-details", response_model=FormDetails, tags=[SETUP], summary="An Enterprise's details with its form",
            description="The owner or an Enterprise Admin of that business, or a Super Admin. Custom values are returned only here.")
def form_details(request: Request, enterprise_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return setup.details(db, user, extract_access_token(request), enterprise_id)


@router.patch("/{enterprise_id}/form-details", response_model=FormDetails, tags=[SETUP], summary="Edit an Enterprise's details with its form version",
              description="Changes only the fields sent. Works after the form is deactivated or retired. Errors as for setup.")
def edit_form_details(request: Request, enterprise_id: UUID, body: FormDetailsUpdate, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return setup.edit(db, user, extract_access_token(request), enterprise_id, body.version_id, body.values)


@router.get("/{enterprise_id}/form-details/history", response_model=list[HistoryEntry], tags=[SETUP], summary="What was set up and changed, by whom")
def form_history(request: Request, enterprise_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return setup.history(db, user, extract_access_token(request), enterprise_id)

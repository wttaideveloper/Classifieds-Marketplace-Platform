from typing import Union
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_optional_current_user
from app.db.database import get_db
from app.schemas.individual_form_schema import (
    AssignmentIn,
    AssignmentResponse,
    FormAuditEntry,
    IndividualFormDetail,
    IndividualFormWrite,
    VersionResponse,
)
from app.services import individual_form_fields
from app.services import individual_form_service as individual
from app.schemas.common_schema import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.schemas.onboarding_form_schema import (
    OnboardingFormCreate,
    OnboardingFormDeleteResponse,
    OnboardingFormDuplicateRequest,
    OnboardingFormDuplicateResponse,
    OnboardingFormPaginatedResponse,
    OnboardingFormPublishRequest,
    OnboardingFormPublishResponse,
    OnboardingFormResponse,
    OnboardingFormUnpublishRequest,
    OnboardingFormUnpublishResponse,
    OnboardingFormUpdate,
    OnboardingFormUpdateResponse,
)
from app.services.onboarding_form_service import (
    create_onboarding_form_service,
    delete_onboarding_form_service,
    duplicate_onboarding_form_service,
    get_onboarding_form_service,
    list_onboarding_forms_service,
    publish_onboarding_form_service,
    unpublish_onboarding_form_service,
    update_onboarding_form_service,
)

router = APIRouter(tags=["Onboarding Forms"])


def require_form_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can manage onboarding forms")
    return user


def _is_admin(user: dict | None) -> bool:
    return bool(user) and user.get("role") == "super_admin"


def _parse_body(payload: dict, standard: type[BaseModel]):
    """registration_type "individual" is the versioned builder; anything else is the enterprise form, validated exactly as before."""
    model = IndividualFormWrite if payload.get("registration_type") == "individual" else standard
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError([{**error, "loc": ("body", *error["loc"])} for error in exc.errors(include_url=False)])


def _body_docs(*models: type[BaseModel]) -> dict:
    """Both body shapes in the API docs (the body is read as an object so that the right one can be chosen)."""
    def inline(node, definitions):
        if isinstance(node, list):
            return [inline(item, definitions) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return inline(definitions[node["$ref"].rsplit("/", 1)[-1]], definitions)
        return {key: inline(value, definitions) for key, value in node.items() if key != "$defs"}

    schemas = [inline(schema, schema.get("$defs", {})) for schema in (model.model_json_schema() for model in models)]
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": {"oneOf": schemas}}}}}


# ---------------------------------------------------------------- what the individual form builder can offer (declared before /{form_id})

@router.get("/field-types", summary="Field types of individual forms (Super Admin)")
def field_types(user: dict = Depends(require_form_admin)):
    return individual_form_fields.describe_types()


@router.get("/core-fields", summary="Built-in provider fields an individual form can use (Super Admin)")
def core_fields(user: dict = Depends(require_form_admin)):
    return individual_form_fields.describe_core_fields()


@router.post(
    "/",
    response_model=Union[IndividualFormDetail, OnboardingFormResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create Onboarding Form Template",
    description=(
        "Create a new onboarding form template. "
        "Supports form-level metadata (`enterprise_type`, `registration_type`) and "
        "fully configurable field properties (`locked`, `required`, `visible`, `order`, `options`). "
        "No fields are system-forced as locked."
    ),
    openapi_extra=_body_docs(OnboardingFormCreate, IndividualFormWrite),
)
def create_onboarding_form(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return create_onboarding_form_service(db, _parse_body(payload, OnboardingFormCreate), user)


@router.get(
    "/",
    response_model=OnboardingFormPaginatedResponse,
    status_code=status.HTTP_200_OK,
    summary="List Onboarding Form Templates",
    description=(
        "List onboarding form templates with pagination. "
        "Each item includes `enterprise_type` and `registration_type` metadata."
    ),
)
def list_onboarding_forms(
    entity_type: str | None = Query(None, description="Filter by entity type."),
    status_filter: str | None = Query(None, alias="status", description="Filter by status."),
    search: str | None = Query(None, description="Search by form name or description."),
    page: int = Query(DEFAULT_PAGE, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    registration_type: str | None = Query(None, description="enterprise | individual. Individual forms are listed for a Super Admin only."),
    scope: str | None = Query(None, description="global | selective (individual forms)"),
    db: Session = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
):
    return list_onboarding_forms_service(
        db,
        registration_type=registration_type,
        scope=scope,
        include_individual=_is_admin(user),
        entity_type=entity_type,
        status_filter=status_filter,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{form_id}",
    response_model=Union[IndividualFormDetail, OnboardingFormResponse],
    status_code=status.HTTP_200_OK,
    summary="Get Onboarding Form Template By ID",
    description=(
        "Get a full onboarding form template including sections, fields, "
        "`enterprise_type`, `registration_type`, and all saved field configuration."
    ),
)
def get_onboarding_form(
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
):
    return get_onboarding_form_service(db, form_id, is_admin=_is_admin(user))


@router.put(
    "/{form_id}",
    response_model=Union[IndividualFormDetail, OnboardingFormUpdateResponse],
    status_code=status.HTTP_200_OK,
    summary="Update Onboarding Form Template",
    description=(
        "Replace an onboarding form template structure and metadata. "
        "Field `locked`, `required`, `visible`, `order`, `field_type`, and `options` "
        "are persisted exactly as sent. No fields are system-forced as locked."
    ),
    openapi_extra=_body_docs(OnboardingFormUpdate, IndividualFormWrite),
)
def update_onboarding_form(
    payload: dict = Body(...),
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return update_onboarding_form_service(db, form_id, _parse_body(payload, OnboardingFormUpdate), user)


@router.put(
    "/{form_id}/publish",
    response_model=OnboardingFormPublishResponse,
    status_code=status.HTTP_200_OK,
    summary="Publish Onboarding Form Template",
)
def publish_onboarding_form(
    payload: OnboardingFormPublishRequest = Body(default_factory=OnboardingFormPublishRequest),
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return publish_onboarding_form_service(db, form_id, user)


@router.put(
    "/{form_id}/unpublish",
    response_model=OnboardingFormUnpublishResponse,
    status_code=status.HTTP_200_OK,
    summary="Unpublish Onboarding Form Template",
)
def unpublish_onboarding_form(
    payload: OnboardingFormUnpublishRequest = Body(default_factory=OnboardingFormUnpublishRequest),
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return unpublish_onboarding_form_service(db, form_id, user)


@router.post(
    "/{form_id}/duplicate",
    response_model=OnboardingFormDuplicateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Duplicate Onboarding Form Template",
)
def duplicate_onboarding_form(
    payload: OnboardingFormDuplicateRequest,
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return duplicate_onboarding_form_service(db, form_id, payload.name, user)


@router.delete(
    "/{form_id}",
    response_model=OnboardingFormDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Deactivate Onboarding Form Template",
)
def delete_onboarding_form(
    form_id: UUID = Path(..., description="Onboarding form identifier"),
    db: Session = Depends(get_db),
    user: dict = Depends(require_form_admin),
):
    return delete_onboarding_form_service(db, form_id, user)


# ---------------------------------------------------------------- individual forms: lifecycle, assignment, versions, audit (Super Admin)

def _detail(db: Session, form) -> IndividualFormDetail:
    return IndividualFormDetail.model_validate(individual.view(db, form))


@router.put("/{form_id}/activate", response_model=IndividualFormDetail, summary="Offer a published individual form to applicants")
def activate_form(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return _detail(db, individual.activate(db, user, form_id))


@router.put("/{form_id}/deactivate", response_model=IndividualFormDetail, summary="Stop offering an individual form (it stays published)")
def deactivate_individual_form(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return _detail(db, individual.deactivate(db, user, form_id))


@router.put("/{form_id}/retire", response_model=IndividualFormDetail, summary="Withdraw an individual form")
def retire_form(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return _detail(db, individual.retire(db, user, form_id))


@router.put("/{form_id}/restore", response_model=IndividualFormDetail, summary="Bring a retired individual form back, not active")
def restore_form(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return _detail(db, individual.restore(db, user, form_id))


@router.get("/{form_id}/assignments", response_model=AssignmentResponse, summary="Who a selective form applies to")
def get_assignments(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    form = individual.get_form(db, form_id)
    return AssignmentResponse(configuration_id=form.id, scope=form.scope or "global", assignment=individual.clean_assignment(db, form.assignment))


@router.put("/{form_id}/assignments", response_model=AssignmentResponse, summary="Assign a selective form by profession, specialty, domain, pillar, country")
def put_assignments(form_id: UUID, body: AssignmentIn = Body(...), db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    form = individual.set_assignment(db, user, form_id, body)
    return AssignmentResponse(configuration_id=form.id, scope=form.scope, assignment=form.assignment)


@router.get("/{form_id}/versions", response_model=list[VersionResponse], summary="Every version of an individual form, newest first")
def list_versions(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return individual.version_list(db, form_id)


@router.get("/{form_id}/versions/{version_id}", response_model=VersionResponse, summary="One version of an individual form")
def get_version(form_id: UUID, version_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return individual.version_view(db, form_id, version_id)


@router.get("/{form_id}/audit", response_model=list[FormAuditEntry], summary="Who changed and published an individual form")
def form_audit(form_id: UUID, db: Session = Depends(get_db), user: dict = Depends(require_form_admin)):
    return individual.audit_entries(db, form_id)

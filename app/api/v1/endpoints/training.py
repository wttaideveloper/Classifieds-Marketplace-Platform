from zoneinfo import ZoneInfo
from datetime import timedelta, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Body, Depends, Path, Query, Request, status
from sqlalchemy.orm import Session
from app.core.catalog_access import require_review_moderator
from app.services.review_common import ListOptions, review_list_params
from app.core.dependencies import extract_access_token, get_current_user, get_optional_current_user, get_web_session_cookie_token, require_event_form_builder_admin, require_roles
from app.db.database import get_db
from app.services.training_curriculum import save_builder_curriculum
from app.schemas.training_schema import AssessmentAttemptSummary, AssessmentAttemptReview, TrainingEnrolmentResponse, TrainingEnrolWaitlistResponse, TrainingModerationHistoryItem, TrainingReviewModerateRequest
from app.schemas.common_schema import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.schemas.training_schema import AnnouncementCreate, AssessmentCreate, AssessmentQuestionCreate, AssessmentReviewResponse, AssessmentSubmitCreate, AssessmentSubmitResponse, AssignmentCreate, AssignmentSubmitCreate, AssignmentSubmitResponse, LessonAttendanceBatchRequest, LessonAttendanceRosterResponse, LessonCreate, LessonProgressSaveRequest, LessonProgressSaveResponse, LessonQrCheckInRequest, LessonQrCheckInResponse, LessonReorderRequest, SectionReorderRequest, TrainingAssignmentResponse, TrainingProgressResponse, SectionCreate, TopicCreate, TrainingBatchCheckInRequest, TrainingBatchCheckInResponse, TrainingCheckInPreviewItem, TrainingCheckInRequest, TrainingCompleteLessonRequest, TrainingCompleteLessonResponse, TrainingCreate, TrainingDetailResponse, TrainingEnrolCheckInRequest, TrainingEnrolCheckInResponse, TrainingEnrolUncheckInRequest, TrainingEnrolUncheckInResponse, TrainingLiveSessionCreate, TrainingPaginatedResponse, TrainingResponse, TrainingReviewCreate, TrainingReviewListResponse, TrainingReviewResponse, TrainingStatusUpdate, TrainingSummaryResponse, TrainingUpdate, TrainingValidateQrRequest, TrainingValidateQrResponse, TrainingWishlistItemResponse, AssessmentSubmissionListResponse
from app.services.training_service import add_assessment_question_service, batch_mark_lesson_attendance_service, check_in_training_service, complete_lesson_service, create_assignment_service, create_live_session_service, create_training_announcement_service, create_training_service, delete_training_service, delete_training_assignment_service, duplicate_training_service, get_certificate_service, get_lesson_attendance_roster_service, get_live_sessions_service, get_training_admin_notes_service, get_training_progress_service, get_training_service, get_trainings_service, grade_assignment_service, qr_check_in_lesson_attendance_service, record_live_attendance_service, restore_training_service, submit_assessment_service, submit_assignment_service, update_training_service, update_training_status_service, publish_training_service, unpublish_training_service, suspend_training_service, cancel_training_service, delete_section_service, reorder_sections_service, reorder_lessons_service, get_lesson_service, list_lesson_topics_service, add_lesson_topic_service, update_lesson_topic_service, delete_lesson_topic_service, update_assessment_service, delete_assessment_service, delete_assessment_question_service, filter_assessments, get_secure_training_content_service, reply_discussion_service, get_moderation_history_service, list_training_announcements_service, get_live_attendance_service, export_live_attendance_service, approve_training_enrol_service, list_training_assignments_service
from app.services.training_service import (
    add_training_wishlist_service,
    create_training_review_service,
    delete_training_review_service,
    generate_training_notes_pdf_service,
    get_lesson_download_service,
    get_my_training_review_service,
    list_downloadable_lessons_service,
    list_training_reviews_service,
    list_training_wishlist_service,
    moderate_training_review_service,
    remove_training_wishlist_service,
)

router = APIRouter(tags=["Trainings"])


def _viewer(request: Request, db: Session, current_user: dict | None):
    from app.services.training_access import Viewer

    return Viewer(db, current_user, extract_access_token(request) if current_user else None)


def _redacted(request: Request, db: Session, current_user: dict, training_id: UUID, payload):
    """`payload` without the joining details this caller may not see."""
    from fastapi import HTTPException
    from app.repository.training_repo import get_training_by_id

    training = get_training_by_id(db, training_id)
    if training is None:
        raise HTTPException(404, "Training not found")
    return _viewer(request, db, current_user).redact(training, payload)


def _auth_token_from_request(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1]
    return get_web_session_cookie_token(request)


def require_training_manager(request: Request, training_id: UUID, db: Session = Depends(get_db),
                             current_user: dict = Depends(require_roles(["admin", "provider", "super_admin"]))):
    from app.repository.training_repo import require_training_owner
    token = _auth_token_from_request(request)
    training = require_training_owner(db, training_id, current_user, access_token=token, include_deleted=True)
    return {**current_user, "tenant_id": str(training.tenant_id or (training.enterprise.tenant_id if training.enterprise else ""))}


def _require_tenant_ownership_if_staff(request: Request, training_id: UUID, db: Session, current_user: dict):
    """Staff (admin/provider/super_admin) acting on someone else's enrolment/waitlist
    entry must own the training's tenant — same check require_training_manager applies
    to the curriculum endpoints. Learners are left untouched; they're scoped to their
    own participant_email by the caller instead."""
    if not current_user or current_user.get("role") not in ("admin", "provider", "super_admin"):
        return
    from app.repository.training_repo import require_training_owner
    token = _auth_token_from_request(request)
    require_training_owner(db, training_id, current_user, access_token=token)


from fastapi import File, Form, UploadFile
from fastapi.responses import FileResponse as FastAPIFileResponse
from app.schemas.training_schema import TrainingUploadPurpose, TrainingUploadResponse
from app.services.training_upload_service import save_training_upload, resolve_training_upload


@router.post(
    "/upload",
    response_model=TrainingUploadResponse,
    status_code=201,
    summary="Upload training media (lesson videos, PDFs, documents)",
    description=(
        "Upload a lesson video, PDF, or document. Validates file type, size, and "
        "purpose. Returns a publicly-served URL under /api/v1/trainings/upload/."
    ),
)
def upload_training_media(
    request: Request,
    file: UploadFile = File(..., description="File to upload."),
    purpose: TrainingUploadPurpose | None = Form(
        None,
        description="lesson_video | lesson_pdf | lesson_document | audio | image (inferred from content type when omitted)",
    ),
    field_key: str | None = Form(None, description="Configured media field core_key, stable_key or id. Required when the resolved form has upload policies."),
    training_id: UUID | None = Form(None, description="For edits: resolve the owned Training's historical configuration. Omit for the tenant's active form."),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_roles(["admin", "provider"])),
):
    from app.services.training_form_media import resolve_upload_field, policy_cap, validate_media_bytes
    from app.services.training_upload_service import MAX_SIZE_BYTES
    from fastapi import HTTPException
    field = resolve_upload_field(db, current_user, field_key, training_id)
    cap = policy_cap(field) if field else max(MAX_SIZE_BYTES.values())
    file_bytes = file.file.read(cap + 1) if file.file else b""
    if len(file_bytes) > cap:
        raise HTTPException(413, f"File exceeds maximum size of {cap} bytes")
    if field:
        validate_media_bytes(field, file_bytes, file.content_type, purpose.value if purpose else None)
    return save_training_upload(
        file_bytes,
        file.filename or "upload",
        file.content_type,
        purpose.value if purpose else None,
        db,
        current_user,
        access_token=extract_access_token(request),
    )


@router.get(
    "/upload/{stored_name}",
    summary="Serve uploaded training media file",
    description=(
        "Streams a previously uploaded training media file by its stored name. **Public (no Authorization) "
        "for cover images only**: an image (jpg/jpeg/png/gif/webp) used as the `primary_image` or in the "
        "`gallery_images` of a *published* training can be loaded with a plain image URL, with "
        "`Cache-Control: public`. Every other file — videos, PDFs, documents, lesson thumbnails, and images "
        "of draft/unpublished trainings — requires a login (401 without one)."
    ),
)
def download_training_media(
    stored_name: str = Path(..., description="Stored file name returned by the upload endpoint."),
    db: Session = Depends(get_db),
    current_user: dict | None = Depends(get_optional_current_user),
):
    from fastapi import HTTPException
    from app.services.training_upload_service import is_published_cover, public_image_media_type

    path = resolve_training_upload(stored_name)
    image_type = public_image_media_type(stored_name)
    if image_type and is_published_cover(db, stored_name):
        # Public cover art: a plain <Image> URL works with no Authorization header. Cacheable
        # by CDNs/browsers; nosniff stops a client treating it as anything but an image.
        return FastAPIFileResponse(
            path=str(path), media_type=image_type,
            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )
    if current_user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return FastAPIFileResponse(path=str(path))

@router.post("/", response_model=TrainingResponse, status_code=201)
def create_training(request: Request, data: TrainingCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_roles(["admin", "provider"]))):
    """403 when `enterprise_id`, `location_id` or `tenant_id` belongs to another business: an Enterprise Admin or Provider creates only under their own."""
    return create_training_service(db, data, current_user, access_token=extract_access_token(request))

@router.get("/", response_model=TrainingPaginatedResponse)
def list_trainings(request: Request, search: str | None = Query(None), category: str | None = Query(None), provider: str | None = Query(None, description="provider/instructor_id"), tenant_id: UUID | None = Query(None), enterprise_id: UUID | None = Query(None), location_id: UUID | None = Query(None), status_filter: str | None = Query(None, alias="status"), delivery_mode: str | None = Query(None), min_price: str | None = Query(None), max_price: str | None = Query(None), duration: str | None = Query(None, description="course_type"), date_from: str | None = Query(None), date_to: str | None = Query(None), page: int = Query(DEFAULT_PAGE, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE), db: Session = Depends(get_db),
                   current_user: dict | None = Depends(get_optional_current_user)):
    from uuid import UUID as _UUID
    prov = None
    try: prov = _UUID(provider) if provider else None
    except: prov = None
    return get_trainings_service(db, viewer=_viewer(request, db, current_user), search=search, category=category, provider_id=prov, tenant_id=tenant_id, enterprise_id=enterprise_id, location_id=location_id, status=status_filter, delivery_mode=delivery_mode, min_price=min_price, max_price=max_price, duration=duration, date_from=date_from, date_to=date_to, page=page, page_size=page_size)

@router.get(
    "/reports/summary",
    response_model=TrainingSummaryResponse,
    summary="Training portfolio summary — scoped to the authenticated user's own tenant",
    description=(
        "Scope is always resolved server-side from the caller's session (tenant, "
        "falling back to the owning Enterprise's tenant for legacy rows) — there is "
        "no way to request another tenant's summary from the client. Super Admin sees "
        "the portfolio across all tenants."
    ),
)
def training_summary(request: Request, db: Session = Depends(get_db), current_user: dict = Depends(require_roles(["admin", "provider", "super_admin"]))):
    from app.services.training_service import get_training_summary_service
    token = _auth_token_from_request(request)
    return get_training_summary_service(db, current_user, access_token=token)

@router.get(
    "/form-configuration/active",
    summary="Resolved active Training form for authenticated Enterprise Admin",
    description=(
        "Authenticate → resolve tenant → active selective assignment → else active global. "
        "Returns 404 when none (frontend uses static Create Training wizard fallback)."
    ),
)
def get_active_training_form_configuration(
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_event_form_builder_admin),
):
    from app.schemas.training_form_config_schema import ActiveFormConfigurationResponse
    from app.services.training_form_config_service import get_active_form_configuration_service

    access_token = None
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        access_token = auth_header.split(" ", 1)[1].strip()
    if not access_token:
        access_token = get_web_session_cookie_token(request)

    return ActiveFormConfigurationResponse.model_validate(
        get_active_form_configuration_service(db, current_user, access_token=access_token)
    )


@router.get(
    "/{training_id}/form-configuration",
    summary="Historical Training form version used by this Training",
)
def get_training_form_configuration(
    training_id: UUID = Path(..., description="Training ID"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_training_manager),
):
    from app.schemas.training_form_config_schema import ActiveFormConfigurationResponse
    from app.services.training_form_config_service import get_training_form_configuration_service
    return ActiveFormConfigurationResponse.model_validate(get_training_form_configuration_service(db, training_id, current_user))


@router.get("/{training_id}", response_model=TrainingDetailResponse, summary="Get training detail")
def get_training(request: Request, training_id: UUID = Path(...), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import get_learner_training_detail_service
    return get_learner_training_detail_service(db, training_id, current_user, access_token=extract_access_token(request))

@router.put("/{training_id}", response_model=TrainingResponse)
def update_training(data: TrainingUpdate, training_id: UUID = Path(...), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return update_training_service(db, training_id, data, current_user)

@router.delete("/{training_id}")
def delete_training(training_id: UUID = Path(...), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    delete_training_service(db, training_id); return {"message":"Training deleted"}

@router.post("/{training_id}/duplicate", response_model=TrainingResponse, status_code=201)
def duplicate(training_id: UUID = Path(...), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return duplicate_training_service(db, training_id)

@router.patch("/{training_id}/status", response_model=TrainingResponse, summary="Update training status (generic transition)")
def update_status(request: Request, training_id: UUID, payload: TrainingStatusUpdate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    if payload.status in ("approved", "rejected", "needs_revision") and current_user.get("role") not in ("admin", "super_admin"):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Only Super Admin can approve/reject/request-changes")
    return update_training_status_service(db, training_id, payload.status, current_user, notes=payload.reason, access_token=extract_access_token(request))


@router.post("/{training_id}/publish", response_model=TrainingResponse, status_code=200, summary="Publish training")
def publish_training(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return publish_training_service(db, training_id, current_user, access_token=extract_access_token(request))


@router.post("/{training_id}/unpublish", response_model=TrainingResponse, status_code=200, summary="Unpublish training (sets status=unpublished)")
def unpublish_training(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return unpublish_training_service(db, training_id, current_user, access_token=extract_access_token(request))


@router.post("/{training_id}/suspend", response_model=TrainingResponse, status_code=200, summary="Suspend published training")
def suspend_training(request: Request, training_id: UUID, payload: TrainingStatusUpdate | None = None, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    reason = payload.reason if payload else None
    return suspend_training_service(db, training_id, reason=reason, current_user=current_user, access_token=extract_access_token(request))


@router.post("/{training_id}/cancel", response_model=TrainingResponse, status_code=200, summary="Cancel training")
def cancel_training(request: Request, training_id: UUID, payload: TrainingStatusUpdate | None = None, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    reason = payload.reason if payload else None
    return cancel_training_service(db, training_id, reason=reason, current_user=current_user, access_token=extract_access_token(request))


@router.post("/{training_id}/archive", response_model=TrainingResponse, status_code=200, summary="Archive training")
def archive_training(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return update_training_status_service(db, training_id, "archived", current_user, access_token=extract_access_token(request))


@router.post(
    "/{training_id}/restore",
    response_model=TrainingResponse,
    status_code=200,
    summary="Restore archived training to draft",
    description="Transitions archived → draft and clears is_deleted. Equivalent to PATCH status with {\"status\":\"draft\"}.",
)
def restore_training(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return restore_training_service(db, training_id, current_user, access_token=extract_access_token(request))

@router.get(
    "/{training_id}/moderation-history",
    response_model=list[TrainingModerationHistoryItem],
    summary="Admin moderation / rejection history",
    description=(
        "Every approval-workflow and lifecycle action on the Training, oldest first — approved, rejected, changes "
        "requested (`needs_revision`), published, unpublished, submitted, suspended, cancelled, archived — plus "
        "enrolment approve/reject decisions. Each item carries its own `created_at` (ISO 8601 UTC, trailing Z), the "
        "time that action happened; it is not the Training's `updated_at`."
    ),
)
def moderation_history(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return get_moderation_history_service(db, training_id)

# Builder - sections / lessons (T7) - stored as JSONB on training
@router.get("/{training_id}/sections")
def list_sections(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    t = get_training_service(db, training_id)
    return _redacted(request, db, current_user, training_id, t.sections or [])

@router.post("/{training_id}/sections", status_code=201)
def add_section(training_id: UUID, payload: SectionCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    import uuid
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    secs = list(obj.sections or [])
    new = {"id": str(uuid.uuid4()), **payload.model_dump(mode="json")}
    secs.append(new)
    obj.sections = secs
    return save_builder_curriculum(db, obj, new["id"])

@router.put("/{training_id}/sections/{section_id}")
def update_section(training_id: UUID, section_id: str, payload: SectionCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    from sqlalchemy.orm.attributes import flag_modified
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    for s in obj.sections or []:
        if s.get("id")==section_id:
            changes = payload.model_dump(exclude_unset=True, mode="json")
            if "items" in changes and "lessons" not in changes:
                s.pop("lessons", None)
            s.update(changes)
            return save_builder_curriculum(db, obj, section_id)
    from fastapi import HTTPException; raise HTTPException(404, "Section not found")

@router.delete("/{training_id}/sections/{section_id}", summary="Delete section/module")
def delete_section(training_id: UUID, section_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return delete_section_service(db, training_id, section_id)

@router.get("/{training_id}/sections/{section_id}/lessons/{lesson_id}", summary="Get single lesson")
def get_lesson(request: Request, training_id: UUID, section_id: str, lesson_id: str, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return _redacted(request, db, current_user, training_id, get_lesson_service(db, training_id, section_id, lesson_id, current_user))

@router.get("/{training_id}/sections/{section_id}/lessons/{lesson_id}/topics", summary="List lesson topics")
def list_topics(training_id: UUID, section_id: str, lesson_id: str, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return list_lesson_topics_service(db, training_id, section_id, lesson_id)

@router.post("/{training_id}/sections/{section_id}/lessons/{lesson_id}/topics", status_code=201, summary="Add lesson topic")
def add_topic(training_id: UUID, section_id: str, lesson_id: str, payload: TopicCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return add_lesson_topic_service(db, training_id, section_id, lesson_id, payload)

@router.put("/{training_id}/sections/{section_id}/lessons/{lesson_id}/topics/{topic_id}", summary="Update lesson topic")
def update_topic(training_id: UUID, section_id: str, lesson_id: str, topic_id: str, payload: TopicCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return update_lesson_topic_service(db, training_id, section_id, lesson_id, topic_id, payload)

@router.delete("/{training_id}/sections/{section_id}/lessons/{lesson_id}/topics/{topic_id}", summary="Delete lesson topic")
def delete_topic(training_id: UUID, section_id: str, lesson_id: str, topic_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return delete_lesson_topic_service(db, training_id, section_id, lesson_id, topic_id)

@router.post(
    "/{training_id}/sections/reorder",
    summary="Reorder sections/modules",
    description="Body: {\"section_orders\": [{\"id\": \"...\", \"order\": 0}, ...]}. "
                "Every id must belong to this training; sections left out keep their "
                "relative order and are appended after the ones listed. Returns the "
                "sections in their new order — a subsequent GET /content reflects it.",
)
def reorder_sections(training_id: UUID, payload: SectionReorderRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return reorder_sections_service(db, training_id, payload)

@router.post("/{training_id}/modules/reorder", summary="Reorder modules (alias)")
def reorder_modules(training_id: UUID, payload: SectionReorderRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return reorder_sections_service(db, training_id, payload)

@router.post(
    "/{training_id}/sections/{section_id}/lessons/reorder",
    summary="Reorder lessons within a section",
    description="Body: either {\"lesson_orders\": [{\"id\": \"...\", \"order\": 0}, ...]} "
                "(matching section_orders) or {\"order\": [\"lesson-2-id\", \"lesson-1-id\"]} "
                "(plain sequence). Every id must belong to this section. Returns the "
                "lessons in their new order — a subsequent GET /content reflects it.",
)
def reorder_lessons(training_id: UUID, section_id: str, payload: LessonReorderRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return reorder_lessons_service(db, training_id, section_id, payload)

def _meeting_choice(data: dict) -> tuple:
    """Taken out of the lesson: meeting settings are kept with the meeting, not in the curriculum learners read."""
    return data.pop("meeting_provider", None), data.pop("auto_generate", None)


def _save_lesson(db: Session, training, section_id: str, lesson_id: str, choice: tuple, user: dict):
    from app.services import meeting_service as ms
    from app.services import training_live_lessons

    switch = training_live_lessons.preset_meeting(db, training, lesson_id, *choice)
    after = None
    if switch:
        def after():
            ms.save_settings(db, user, training_live_lessons.target(db, training, lesson_id), {"provider"}, switch, None, None)
    return save_builder_curriculum(db, training, section_id, lesson_id, after_commit=after)


@router.post("/{training_id}/sections/{section_id}/lessons", status_code=201)
def add_lesson(training_id: UUID, section_id: str, payload: LessonCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    import uuid
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    # Validate prerequisites exist within training
    if payload.prerequisites:
        all_ids = {l.get("id") for s in (obj.sections or []) for l in s.get("lessons", [])}
        for pid in payload.prerequisites:
            if pid not in all_ids and pid != section_id:
                from fastapi import HTTPException; raise HTTPException(status_code=400, detail=f"Prerequisite lesson {pid} not found")
    for s in obj.sections or []:
        if s.get("id")==section_id:
            lessons = s.get("lessons", [])
            new = {"id": str(uuid.uuid4()), **payload.model_dump(mode="json")}
            choice = _meeting_choice(new)
            lessons.append(new)
            s["lessons"] = lessons
            return _save_lesson(db, obj, section_id, new["id"], choice, current_user)
    from fastapi import HTTPException; raise HTTPException(404, "Section not found")

@router.put("/{training_id}/sections/{section_id}/lessons/{lesson_id}")
def update_lesson(training_id: UUID, section_id: str, lesson_id: str, payload: LessonCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    from sqlalchemy.orm.attributes import flag_modified
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    for s in obj.sections or []:
        if s.get("id")==section_id:
            for ls in s.get("lessons", []):
                if ls.get("id")==lesson_id:
                    changes = payload.model_dump(exclude_unset=True, mode="json")
                    choice = _meeting_choice(changes)
                    ls.update(changes)
                    return _save_lesson(db, obj, section_id, lesson_id, choice, current_user)
    from fastapi import HTTPException; raise HTTPException(404, "Lesson not found")

@router.delete("/{training_id}/sections/{section_id}/lessons/{lesson_id}")
def delete_lesson(training_id: UUID, section_id: str, lesson_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    from sqlalchemy.orm.attributes import flag_modified
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    for s in obj.sections or []:
        if s.get("id")==section_id:
            s["lessons"]=[l for l in s.get("lessons",[]) if l.get("id")!=lesson_id]; flag_modified(obj, "sections"); db.commit()
            from app.services import scheduling_sync
            scheduling_sync.training_changed(training_id)
            return {"message":"Deleted"}
    from fastapi import HTTPException; raise HTTPException(404, "Section not found")

@router.delete(
    "/{training_id}/sections/{section_id}/lessons/{lesson_id}/media",
    summary="Remove one attachment from a lesson media list",
    description=(
        "Removes a single attachment URL from a lesson's documents, videos, or notes list. "
        "Use this when emptying a list client-side is not possible — the lesson PUT merges, "
        "so omitted lists are preserved. Returns the updated lesson."
    ),
)
def delete_lesson_media(training_id: UUID, section_id: str, lesson_id: str, kind: str = Query("documents", description="documents | videos | notes"), url: str = Query(..., description="Attachment URL to remove (for documents: the item's url)"), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    if kind not in ("documents", "videos", "notes"):
        from fastapi import HTTPException; raise HTTPException(422, f"kind must be one of documents|videos|notes, got '{kind}'")
    obj = get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    for s in obj.sections or []:
        if s.get("id")==section_id:
            for ls in s.get("lessons", []):
                if ls.get("id")==lesson_id:
                    items = ls.get(kind) or []
                    kept = [i for i in items if (i.get("url") if isinstance(i, dict) else i) != url]
                    if len(kept) == len(items):
                        from fastapi import HTTPException; raise HTTPException(404, f"Attachment not found in lesson {kind}")
                    ls[kind] = kept
                    return save_builder_curriculum(db, obj, section_id, lesson_id)
            from fastapi import HTTPException; raise HTTPException(404, "Lesson not found")
    from fastapi import HTTPException; raise HTTPException(404, "Section not found")

# Enrol, waitlist, assessments, assignments, progress, live-sessions, announcements
@router.get("/my/enrolments", summary="Participant dashboard — enrolled/active/completed/cancelled")
def my_enrolments(request: Request, status: str | None = Query(None, description="enrolled|pending_approval|cancelled|waitlisted"), db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import list_my_enrolments_service
    email = current_user.get("email")
    if not email:
        from fastapi import HTTPException; raise HTTPException(400, "Email not found in token")
    try:  # attach this learner's application user id to their older enrolments (saved before ids were recorded)
        from app.services.training_learner_identity import link_caller_enrolments
        link_caller_enrolments(db, current_user, extract_access_token(request))
    except Exception:
        db.rollback()
    return list_my_enrolments_service(db, email, status_filter=status)

@router.get("/my/wishlist", response_model=list[TrainingWishlistItemResponse], summary="My saved/wishlisted trainings")
def my_wishlist(db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return list_training_wishlist_service(db, UUID(str(current_user["id"])))

@router.post("/{training_id}/enrol", status_code=201, response_model=TrainingEnrolmentResponse | TrainingEnrolWaitlistResponse, summary="Enrol in Training")
def enrol(request: Request, training_id: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import create_training_enrol_service
    coupon = payload.get("coupon_code")
    return create_training_enrol_service(db, training_id, payload, coupon_code=coupon, current_user=current_user, access_token=extract_access_token(request))


@router.post(
    "/{training_id}/enroll",
    status_code=201,
    response_model=TrainingEnrolmentResponse | TrainingEnrolWaitlistResponse,
    summary="Enroll in Training (alias of /enrol)",
    description="Identical to POST /{training_id}/enrol — American-spelling alias for frontend clients that call /enroll.",
)
def enroll(request: Request, training_id: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return enrol(request, training_id, payload, db, current_user)


@router.post(
    "/{training_id}/reviews", response_model=TrainingReviewResponse, status_code=201,
    summary="Rate & review — verified (must be enrolled)",
    description=(
        "One review per learner. A new review is `approved` and public at once. Sending it again edits it and keeps "
        "its status (approved stays approved, pending stays pending), except that editing a `rejected` review sends it "
        "back to `pending` (a resubmission) until a Super Admin decides. `comment` is optional, at most 2000 characters. "
        "The answer carries `status_label` (Approved | Waiting for Approval | Not Approved), `is_public` and `edit_label` "
        "(Save Changes | Resubmit Review) for the Ratings & Reviews section."
    ),
)
def create_review(request: Request, training_id: UUID, payload: TrainingReviewCreate, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from fastapi import HTTPException
    email = current_user.get("email")
    if not email:
        raise HTTPException(403, "Enrolled participants only")
    payload = payload.model_copy(update={"participant_email": email})
    return create_training_review_service(db, training_id, payload, access_token=_auth_token_from_request(request))


@router.get(
    "/{training_id}/reviews", response_model=TrainingReviewListResponse, summary="List approved reviews with average rating",
    description=(
        "Public. Approved reviews only, newest first, without email addresses. `average_rating` is the mean of the "
        "approved reviews and is null when there are none (show \"No ratings yet\"). Optional `sort` "
        "(newest|oldest|highest|lowest), `rating`, `with_comment`, `page` and `page_size` change which reviews are "
        "listed; the average, `count` and `rating_distribution` always cover all approved reviews. A signed-in caller "
        "also gets `my_review`: their own review in any status (e.g. `pending`), never anyone else's."
    ),
)
def list_reviews(
    training_id: UUID, opts: ListOptions = Depends(review_list_params), db: Session = Depends(get_db),
    current_user: dict | None = Depends(get_optional_current_user),
):
    return list_training_reviews_service(db, training_id, opts, current_user)


@router.get(
    "/{training_id}/reviews/me", response_model=TrainingReviewResponse | None,
    summary="My review of this training (any status), or null",
)
def my_review(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return get_my_training_review_service(db, training_id, current_user)


@router.patch(
    "/{training_id}/reviews/{review_id}/moderate", response_model=TrainingReviewResponse,
    summary="Approve, reject or reset a review",
    description=(
        "Super Admin only. Enterprise Admins and providers can look at reviews but get 403. Allowed moves: "
        "approved -> rejected | pending, pending -> approved | rejected, rejected -> approved. The same status again "
        "does nothing; any other move is 409. Approving or rejecting notifies the author and the owning Enterprise Admins."
        " `reason` is required when rejecting or moving to pending (3 to 500 characters, else 422); it is saved in the moderation history, sent in the notification metadata and shown to the review's author."
    ),
)
def moderate_review(
    request: Request, training_id: UUID, review_id: UUID, payload: TrainingReviewModerateRequest,
    db: Session = Depends(get_db), access=Depends(require_review_moderator), current_user: dict = Depends(get_current_user),
):
    return moderate_training_review_service(
        db, training_id, review_id, payload.action, access, access_token=_auth_token_from_request(request), actor=current_user,
        reason=payload.reason,
    )


@router.delete(
    "/{training_id}/reviews/{review_id}", summary="Delete a review",
    description=(
        "The review's own author, or a Super Admin. Enterprise Admins and providers cannot delete a customer's review. A Super Admin's delete keeps the review for its author with moderation_status `deleted` (hidden from everyone else). "
        "A Super Admin deleting someone else's review is recorded in the moderation history."
        " To delete someone else's review a Super Admin must send `reason` in the body (or `?reason=`), 3 to 500 characters, else 422; the author sees it."
    ),
)
def delete_review(
    request: Request, training_id: UUID, review_id: UUID,
    payload: dict | None = Body(None),
    reason: str | None = Query(None, description="The same as the body field `reason`, for clients that cannot send a body with DELETE"),
    db: Session = Depends(get_db), current_user: dict = Depends(get_current_user),
):
    return delete_training_review_service(
        db, training_id, review_id, current_user, access_token=_auth_token_from_request(request),
        reason=((payload or {}).get("reason") if (payload or {}).get("reason") is not None else reason),
    )


@router.post("/{training_id}/wishlist", response_model=TrainingWishlistItemResponse, status_code=201, summary="Save training to wishlist")
def add_wishlist(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return add_training_wishlist_service(db, UUID(str(current_user["id"])), training_id)


@router.delete("/{training_id}/wishlist", summary="Remove training from wishlist")
def remove_wishlist(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return remove_training_wishlist_service(db, UUID(str(current_user["id"])), training_id)


@router.get("/{training_id}/enrolments")
def list_enrolments(training_id: UUID, db: Session=Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.models.training_model import TrainingEnrolment
    from app.services import training_holds
    training_holds.expire_stale(db, training_id)
    rows = db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id==training_id).all()
    extras = training_holds.enrolment_extras(db, training_id, rows)
    return [
        {
            "id": str(r.id),
            "training_id": str(r.training_id),
            "participant_name": r.participant_name,
            "participant_email": r.participant_email,
            "group_enrol": r.group_enrol,
            "status": r.status,
            "coupon_code": r.coupon_code,
            "access_expires_at": r.access_expires_at.isoformat() if r.access_expires_at else None,
            "qr_code": r.qr_code,
            "checked_in_at": r.checked_in_at.isoformat() if r.checked_in_at else None,
            "checked_out_at": r.checked_out_at.isoformat() if r.checked_out_at else None,
            "created_at": r.created_at.isoformat(),
            "cancel_reason": r.cancel_reason,
            "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else None,
            "cancelled_by": f"cancelled_by_{r.cancelled_by_role}" if r.status == "cancelled" and r.cancelled_by_role else None,
            **extras[r.id],
        }
        for r in rows
    ]

@router.get("/{training_id}/content", summary="Secure enrolled content — draft/preview/release gated")
def secure_content(request: Request, training_id: UUID, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    return _redacted(request, db, current_user, training_id, get_secure_training_content_service(db, training_id, current_user))

@router.get("/{training_id}/downloads", summary="Offline-download manifest — lessons cacheable for offline viewing")
def list_downloads(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return list_downloadable_lessons_service(db, training_id, current_user)

@router.get("/{training_id}/sections/{section_id}/lessons/{lesson_id}/download", summary="Download URL for one offline-enabled lesson")
def download_lesson(training_id: UUID, section_id: str, lesson_id: str, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return get_lesson_download_service(db, training_id, section_id, lesson_id, current_user)

@router.get("/{training_id}/notes.pdf", summary="Auto-generated course notes PDF — offline reading")
def download_notes_pdf(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    pdf_bytes = generate_training_notes_pdf_service(db, training_id, current_user)
    return StreamingResponse(
        BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=training_{training_id}_notes.pdf"},
    )

@router.delete("/{training_id}/enrolments/{enrol_id}", summary="Cancel enrolment — access-expiry & waitlist",
               description="The learner cancels their own enrolment, or the business cancels one learner. The business must give `reason` (422 "
                           "CANCELLATION_REASON_REQUIRED): the enrolment becomes cancelled_by_merchant, the order is fully refunded when it was paid "
                           "online (`refund`), the learner is told why, and the seat goes to the waitlist. Also POST .../cancel with the reason in the body.")
def cancel_enrol(request: Request, training_id: UUID, enrol_id: UUID, reason: str | None = Query(None, max_length=500), db: Session = Depends(get_db),
                 current_user: dict = Depends(get_current_user)):
    return _cancel_enrolment(request, training_id, enrol_id, reason, db, current_user)


@router.post("/{training_id}/enrolments/{enrol_id}/cancel", summary="Cancel enrolment (with a reason in the body)",
             description="Body `{\"reason\": \"...\"}`; required when the business cancels. See DELETE /{training_id}/enrolments/{enrol_id}.")
def cancel_enrol_with_reason(request: Request, training_id: UUID, enrol_id: UUID, payload: dict = Body(default_factory=dict), db: Session = Depends(get_db),
                             current_user: dict = Depends(get_current_user)):
    reason = payload.get("reason") if isinstance(payload, dict) else None
    return _cancel_enrolment(request, training_id, enrol_id, str(reason)[:500] if reason else None, db, current_user)


def _cancel_enrolment(request: Request, training_id: UUID, enrol_id: UUID, reason: str | None, db: Session, current_user: dict):
    from app.models.training_model import TrainingEnrolment
    from app.services.training_service import cancel_training_enrol_service
    email = (current_user.get("email") or "").strip().lower()
    # allow staff to cancel any enrolment — but only within their own tenant's training. A member of staff cancelling their own
    # enrolment is a learner cancelling.
    if current_user.get("role") in ["admin","provider","super_admin"]:
        own = db.query(TrainingEnrolment).filter(TrainingEnrolment.id == enrol_id, TrainingEnrolment.training_id == training_id).first()
        if own is None or (own.participant_email or "").strip().lower() != email:
            _require_tenant_ownership_if_staff(request, training_id, db, current_user)
            return cancel_training_enrol_service(db, training_id, enrol_id, access_token=extract_access_token(request), reason=reason, by_staff=True,
                                                 actor_id=str(current_user.get("id")) if current_user.get("id") else None)
    return cancel_training_enrol_service(db, training_id, enrol_id, participant_email=current_user.get("email"), access_token=extract_access_token(request),
                                         reason=reason, actor_id=str(current_user.get("id")) if current_user.get("id") else None)

@router.post("/{training_id}/enrolments/{enrol_id}/approve", summary="Approve/Reject enrolment with optional reason")
def approve_enrol(request: Request, training_id: UUID, enrol_id: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    action = payload.get("action", "approve")
    reason = payload.get("reason")
    return approve_training_enrol_service(db, training_id, enrol_id, action, reason=reason, current_user=current_user, access_token=extract_access_token(request))

@router.post("/{training_id}/enrolments/validate-qr", response_model=TrainingValidateQrResponse, summary="Validate an enrolment QR code (read-only scan)")
def validate_enrolment_qr(training_id: UUID, payload: TrainingValidateQrRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import validate_training_qr_service
    return validate_training_qr_service(db, training_id, payload.qr_code)

@router.post("/{training_id}/enrolments/check-in", response_model=TrainingEnrolCheckInResponse, summary="Check in a participant by enrolment_id or qr_code")
def check_in_enrolment(training_id: UUID, payload: TrainingEnrolCheckInRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import check_in_enrolment_service
    return check_in_enrolment_service(db, training_id, payload.enrolment_id, payload.qr_code, current_user)

@router.post("/{training_id}/enrolments/uncheck-in", response_model=TrainingEnrolUncheckInResponse, summary="Undo a participant check-in")
def uncheck_in_enrolment(training_id: UUID, payload: TrainingEnrolUncheckInRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import uncheck_in_enrolment_service
    return uncheck_in_enrolment_service(db, training_id, payload.enrolment_id, payload.qr_code)

@router.get("/{training_id}/enrolments/check-in-preview", response_model=list[TrainingCheckInPreviewItem], summary="Batch check-in — list enrolments with eligibility computed server-side")
def enrolment_check_in_preview(training_id: UUID, status_filter: str | None = Query(None, alias="status", description="Filter: enrolled|attended|cancelled|waitlisted"), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import list_training_checkin_preview_service
    return list_training_checkin_preview_service(db, training_id, status_filter)

@router.post("/{training_id}/batch-check-in", response_model=TrainingBatchCheckInResponse, summary="Batch check-in multiple participants")
def batch_check_in_enrolments(training_id: UUID, payload: TrainingBatchCheckInRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import batch_check_in_training_enrolments_service
    return batch_check_in_training_enrolments_service(db, training_id, payload.participants, current_user)

@router.post("/{training_id}/checkout", status_code=201, summary="Checkout — Training")
def checkout_training(request: Request, training_id: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import create_training_checkout_service
    from app.schemas.training_schema import TrainingCheckoutRequest
    # allow dict or typed
    from app.services import training_holds
    req = TrainingCheckoutRequest(**payload) if isinstance(payload, dict) else payload
    order = create_training_checkout_service(db, training_id, req, current_user=current_user, access_token=extract_access_token(request))
    out = training_holds.order_view(order, training_holds.payment_links(db, [str(order.id)]).get(str(order.id)))
    out["enrolment_status"] = getattr(order, "enrolment_status", None)
    return out

@router.get("/{training_id}/orders", summary="List Training Orders")
def list_training_orders(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import get_training_orders_service
    return get_training_orders_service(db, training_id)

@router.post("/{training_id}/waitlist", status_code=201, summary="Join waitlist — dedup + capacity aware")
def join_waitlist(request: Request, training_id: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import join_waitlist_service
    return join_waitlist_service(db, training_id, payload, current_user, access_token=extract_access_token(request))

@router.delete("/{training_id}/waitlist/{entry_id}")
def leave_waitlist(request: Request, training_id: UUID, entry_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import leave_waitlist_service
    is_staff = current_user and current_user.get("role") in ("admin", "provider", "super_admin")
    if is_staff:
        _require_tenant_ownership_if_staff(request, training_id, db, current_user)
    email = current_user.get("email") if current_user and not is_staff else None
    return leave_waitlist_service(db, training_id, entry_id, participant_email=email, access_token=extract_access_token(request))

@router.post("/{training_id}/assessments", status_code=201, summary="Create quizzes/tests/assessments/surveys — supports pre-course/module/final/feedback level, pass/attempt/time, publication, randomise")
def create_assessment(training_id: UUID, payload: AssessmentCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    import uuid
    t = get_training_by_id(db, training_id)
    if not t: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    arr = list(t.assessments or []); new={"id": str(uuid.uuid4()), **payload.model_dump(mode="json")}; arr.append(new); t.assessments=arr; db.commit(); return new

@router.get("/{training_id}/assessments", summary="List assessments — filter by module_id / lesson_id")
def list_assessments(training_id: UUID, module_id: str | None = Query(None, description="Filter by section/module id"), lesson_id: str | None = Query(None, description="Filter by lesson id"), randomize: bool = Query(False, description="Randomise questions/answers"), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.repository.training_repo import get_training_by_id
    import random as _rnd, copy
    t = get_training_by_id(db, training_id)
    if not t: from fastapi import HTTPException; raise HTTPException(404, "Training not found")
    out = filter_assessments(copy.deepcopy(t.assessments or []), module_id, lesson_id)
    role = current_user.get("role") if current_user else None
    if role not in ["admin", "provider"]:
        for a in out:
            for q in a.get("questions",[]):
                q.pop("correct_answer", None)
                q.pop("explanation", None)
    if randomize:
        for a in out:
            qs=a.get("questions",[])
            _rnd.shuffle(qs)
            for q in qs:
                if q.get("options"): _rnd.shuffle(q["options"])
            a["questions"]=qs
    return out

@router.get(
    "/{training_id}/assessments/{aid}",
    summary="Get assessment details by ID — full question set for taking/reviewing an assessment",
    responses={
        200: {
            "description": "Assessment with its questions. `correct_answer`/`explanation` are included for admin/provider only — learners get the same question set with those two fields stripped.",
            "content": {
                "application/json": {
                    "example": {
                        "id": "8f14e45f-ceea-4c19-b0a9-3fb6dbe1e6a1",
                        "title": "Module 1 Quiz",
                        "module_id": "module-1",
                        "lesson_id": None,
                        "pass_percent": 70,
                        "attempts_allowed": 3,
                        "attempts_made": 1,
                        "time_limit_minutes": 20,
                        "publication": "immediate",
                        "questions": [
                            {
                                "id": "q1",
                                "question_text": "Which planet is known as the Red Planet?",
                                "question_type": "mcq",
                                "options": ["Earth", "Mars", "Jupiter", "Venus"],
                                "correct_answer": "Mars",
                                "points": 1,
                                "explanation": "Mars appears red due to iron oxide on its surface.",
                            },
                            {
                                "id": "q2",
                                "question_text": "Select all prime numbers.",
                                "question_type": "multiple_select",
                                "options": ["2", "3", "4", "9"],
                                "correct_answer": "2,3",
                                "points": 2,
                                "explanation": None,
                            },
                            {
                                "id": "q3",
                                "question_text": "The sky is blue due to Rayleigh scattering.",
                                "question_type": "true_false",
                                "options": ["True", "False"],
                                "correct_answer": "True",
                                "points": 1,
                                "explanation": None,
                            },
                            {
                                "id": "q4",
                                "question_text": "What is the capital of France?",
                                "question_type": "short_answer",
                                "options": None,
                                "correct_answer": None,
                                "points": 1,
                                "explanation": "Manually graded — free text answer.",
                            },
                            {
                                "id": "q5",
                                "question_text": "Explain the water cycle in your own words.",
                                "question_type": "essay",
                                "options": None,
                                "correct_answer": None,
                                "points": 5,
                                "explanation": "Manually graded — free text answer.",
                            },
                        ],
                    }
                }
            },
        },
        404: {"description": "Training or assessment not found"},
    },
)
def get_assessment(training_id: UUID, aid: str, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import get_assessment_service
    return get_assessment_service(db, training_id, aid, current_user)

@router.put("/{training_id}/assessments/{aid}", summary="Update assessment metadata")
def update_assessment(training_id: UUID, aid: str, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return update_assessment_service(db, training_id, aid, payload)

@router.delete("/{training_id}/assessments/{aid}", summary="Delete assessment")
def delete_assessment(training_id: UUID, aid: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return delete_assessment_service(db, training_id, aid)

@router.get("/{training_id}/question-bank", summary="Question bank — reusable questions")
def question_bank(training_id: UUID, db: Session=Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import get_question_bank_service
    return get_question_bank_service(db, training_id)

@router.post("/{training_id}/assessments/{aid}/questions", status_code=201)
def add_question(training_id: UUID, aid: str, payload: AssessmentQuestionCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return add_assessment_question_service(db, training_id, aid, payload)

@router.delete("/{training_id}/assessments/{aid}/questions/{qid}", summary="Delete assessment question")
def delete_question(training_id: UUID, aid: str, qid: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return delete_assessment_question_service(db, training_id, aid, qid)

@router.post("/{training_id}/assessments/{aid}/submit", status_code=201, response_model=AssessmentSubmitResponse, summary="Submit — automatic scoring, pass/attempt/time enforced")
def submit_assessment(training_id: UUID, aid: str, payload: AssessmentSubmitCreate, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    email = current_user.get("email") if current_user else "user@example.com"
    from app.services.assessment_attempts import _context
    _context(db, training_id, aid, current_user)
    return submit_assessment_service(db, training_id, aid, payload, participant_email=email)

@router.get(
    "/{training_id}/assessments/{aid}/submissions", response_model=AssessmentSubmissionListResponse,
    summary="List learners' attempts at a quiz or exam (staff)",
    description=(
        "For the training's Enterprise Admin or Provider (and a Super Admin): every attempt, any learner, newest first. "
        "`status`: all | pending (waiting for manual grading) | evaluated. `search` matches the learner's name or email. "
        "`from_date` / `to_date` are UTC ISO 8601 (`Z`, an offset, or a bare date that covers the whole day), inclusive. "
        "`submission_id` is the `{sid}` of `.../submissions/{sid}/review` and `.../grade`."
    ),
)
def list_assessment_submissions(
    training_id: UUID, aid: str,
    status: Literal["all", "pending", "evaluated"] = Query("all", description="all | pending | evaluated"),
    search: str | None = Query(None, description="Learner name or email (partial, any case)."),
    from_date: str | None = Query(None, description="Submitted at or after this UTC ISO 8601 time."),
    to_date: str | None = Query(None, description="Submitted at or before this UTC ISO 8601 time."),
    order: Literal["newest", "oldest"] = Query("newest", description="Sort by submission time."),
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager),
):
    from app.services import assessment_attempts as svc
    from app.services.training_service import _get_training_or_404
    return svc.list_submissions(db, _get_training_or_404(db, training_id), aid, status=status, search=search, from_date=from_date,
                                to_date=to_date, order=order, page=page, page_size=page_size)


@router.post("/{training_id}/assessments/{aid}/submissions/{sid}/grade", summary="Manual evaluation for written answers")
def grade_assessment(training_id: UUID, aid: str, sid: UUID, payload: dict, db: Session=Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import grade_assessment_manual_service
    return grade_assessment_manual_service(db, training_id, aid, str(sid), int(payload.get("score") or payload.get("grade") or 0), payload.get("feedback"))

@router.get("/{training_id}/assessments/{aid}/submissions/{sid}/review", response_model=AssessmentReviewResponse, summary="Answer explanations & result review")
def review_assessment(request: Request, training_id: UUID, aid: str, sid: UUID, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import get_assessment_result_service
    from app.services.assessment_attempts import _allowed, _context
    from app.models.training_model import TrainingAssessmentSubmission
    from fastapi import HTTPException
    if current_user.get("role") in ("admin", "provider", "super_admin"):
        from app.repository.training_repo import require_training_owner
        require_training_owner(db, training_id, current_user, access_token=extract_access_token(request))
    else:
        _, email = _context(db, training_id, aid, current_user)
        submission = db.query(TrainingAssessmentSubmission).filter_by(id=sid, training_id=training_id,
            assessment_id=str(aid), participant_email=email).first()
        if not submission:
            raise HTTPException(404, "Submission not found")
        if not _allowed(submission.review_snapshot):
            raise HTTPException(403, "Results are not available for review")
    return get_assessment_result_service(db, training_id, aid, str(sid), current_user)

@router.get(
    "/{training_id}/assignments",
    response_model=list[TrainingAssignmentResponse],
    summary="List training assignments — visible to any enrolled/authenticated user, not just admin/provider",
)
def list_assignments(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return list_training_assignments_service(db, training_id, current_user)


@router.get("/{training_id}/assignments/{aid}/attempts", response_model=list[AssessmentAttemptSummary], summary="My assessment attempts")
def assessment_attempts(training_id: UUID, aid: str, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services import assessment_attempts as svc
    return svc.attempts(db, training_id, aid, current_user)


@router.get("/{training_id}/assignments/{aid}/attempts/{attempt_id}", response_model=AssessmentAttemptReview, summary="Review my assessment attempt")
def assessment_attempt_review(training_id: UUID, aid: str, attempt_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services import assessment_attempts as svc
    return svc.review(db, training_id, aid, attempt_id, current_user)

@router.post("/{training_id}/assignments", status_code=201, response_model=TrainingAssignmentResponse)
def create_assignment(training_id: UUID, payload: AssignmentCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return create_assignment_service(db, training_id, payload)

@router.delete("/{training_id}/assignments/{aid}", summary="Delete training assignment")
def delete_assignment(training_id: UUID, aid: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return delete_training_assignment_service(db, training_id, aid)

@router.post("/{training_id}/assignments/{aid}/submit", status_code=201, response_model=AssignmentSubmitResponse, summary="Submit text/links/images/videos/documents — resubmission allowed")
def submit_assignment(training_id: UUID, aid: str, payload: AssignmentSubmitCreate, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    email = current_user.get("email") if current_user else "user@example.com"
    return submit_assignment_service(db, training_id, aid, payload, participant_email=email)

@router.post("/{training_id}/assignments/{aid}/submissions/{sid}/grade", summary="Instructor feedback & grading")
def grade_assignment(training_id: UUID, aid: str, sid: UUID, payload: dict, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import grade_assignment_service
    return grade_assignment_service(db, training_id, aid, str(sid), payload.get("grade") or "0", payload.get("feedback"))

@router.post("/{training_id}/progress/complete-lesson", response_model=TrainingCompleteLessonResponse, summary="Mark a lesson complete — updates overall progress and resume position")
def complete_lesson(training_id: UUID, payload: TrainingCompleteLessonRequest, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import complete_lesson_service
    email = payload.participant_email or (current_user.get("email") if current_user else None)
    if not email: from fastapi import HTTPException; raise HTTPException(400, "participant_email required")
    return complete_lesson_service(db, training_id, payload.lesson_id, email)

@router.post(
    "/{training_id}/lessons/{lesson_id}/progress",
    response_model=LessonProgressSaveResponse,
    summary="Save lesson/video playback position — for resume-from-where-you-stopped",
    description="Not the same as marking a lesson complete (POST .../progress/complete-lesson) — this only records the current scrub position. is_completed in the response reflects existing completion state and is not changed by this call.",
)
def save_lesson_progress(training_id: UUID, lesson_id: str, payload: LessonProgressSaveRequest, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import save_lesson_progress_service
    email = current_user.get("email") if current_user else None
    if not email:
        from fastapi import HTTPException; raise HTTPException(400, "participant_email required")
    data = save_lesson_progress_service(db, training_id, lesson_id, payload, email)
    return {"message": "Progress saved", "data": data}

@router.get("/{training_id}/live-sessions/{session_id}/attendance", summary="List live session attendance")
def get_live_attendance(training_id: UUID, session_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return get_live_attendance_service(db, training_id, session_id)

@router.get("/{training_id}/live-sessions/{session_id}/attendance/export", summary="Export live session attendance CSV")
def export_live_attendance(training_id: UUID, session_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from fastapi.responses import StreamingResponse
    csv_content, sid = export_live_attendance_service(db, training_id, session_id)
    return StreamingResponse(iter([csv_content]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=training_{training_id}_session_{sid}_attendance.csv"})

@router.post("/{training_id}/live-sessions/{session_id}/attendance", summary="Record live session attendance")
def live_attendance(request: Request, training_id: UUID, session_id: str, payload: dict | None = None, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from fastapi import HTTPException
    from app.services.training_service import validate_training_qr_service
    qr_code = (payload or {}).get("qr_code")
    email = (payload or {}).get("participant_email")
    if qr_code:
        require_training_manager(request, training_id, db, current_user)
        # Admin physical-venue scan path: resolves the learner via the same
        # training-scoped, cancelled/expired-checked QR lookup validate-qr already
        # uses, then records attendance through the same call as self-attendance.
        email = validate_training_qr_service(db, training_id, qr_code, lesson_id=session_id)["participant_email"]
    email = email or current_user.get("email")
    if not email:
        raise HTTPException(400, "participant_email required")
    if email != current_user.get("email"):
        require_training_manager(request, training_id, db, current_user)
    result = record_live_attendance_service(db, training_id, session_id, email)
    return {**result, "status": "success", "message": "Attendance recorded",
            "attendance": {"joined_at": result["recorded_at"], "participant_email": email}}

@router.post(
    "/{training_id}/lessons/{lesson_id}/attendance",
    summary="Record lesson-wise attendance",
    description="Lesson-scoped counterpart to /live-sessions/{session_id}/attendance, for a "
                "live/venue LESSON nested inside a session (day-wise check-in). Body: {} for "
                "self check-in, or {\"qr_code\": \"...\"} for an admin venue scan. A section id "
                "is not accepted here — use the session-wise endpoint for that.",
)
def lesson_attendance(request: Request, training_id: UUID, lesson_id: str, payload: dict | None = None, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from fastapi import HTTPException
    from app.services.training_service import record_lesson_attendance_service, validate_training_qr_service
    qr_code = (payload or {}).get("qr_code")
    email = (payload or {}).get("participant_email")
    if qr_code:
        require_training_manager(request, training_id, db, current_user)
        email = validate_training_qr_service(db, training_id, qr_code, lesson_id=lesson_id)["participant_email"]
    email = email or current_user.get("email")
    if not email:
        raise HTTPException(400, "participant_email required")
    if email != current_user.get("email"):
        require_training_manager(request, training_id, db, current_user)
    result = record_lesson_attendance_service(db, training_id, lesson_id, email)
    return {**result, "status": "success", "message": "Attendance recorded",
            "attendance": {"joined_at": result["recorded_at"], "participant_email": email}}

@router.get(
    "/{training_id}/lessons/{lesson_id}/attendance/roster",
    response_model=LessonAttendanceRosterResponse,
    summary="Load a lesson's enrolled participants and attendance status (admin)",
    description="Enterprise admin/provider only. Lists every actively enrolled participant "
                "with their current attendance status for this lesson — any lesson type "
                "(video/text/quiz/live/venue/...), separate from the live/venue self-check-in flow.",
)
def get_lesson_attendance_roster(training_id: UUID, lesson_id: str, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return get_lesson_attendance_roster_service(db, training_id, lesson_id)

@router.post(
    "/{training_id}/lessons/{lesson_id}/attendance/roster",
    response_model=LessonAttendanceRosterResponse,
    summary="Batch mark/update lesson attendance (admin)",
    description="Enterprise admin/provider only. Identified by enrolment_id, not participant "
                "email. status is 'attended'|'absent'|'not_marked' — 'not_marked' clears any "
                "previously recorded status. Every enrolment_id must belong to this training and "
                "be an active enrolment, or the whole batch is rejected with 422 (no partial "
                "writes). Returns the refreshed roster, including who marked each status and when. "
                "Marking a learner 'attended' also completes this lesson for them and updates their progress "
                "totals (is_completed, completed_by_attendance, progress on each participant). 'absent' and "
                "'not_marked' never complete a lesson; changing attended to either undoes only the completion "
                "attendance created, never one the learner completed themselves. Repeating 'attended' changes "
                "nothing. Quiz/exam lessons are completed by submitting the assessment, not by attendance.",
)
def batch_mark_lesson_attendance(training_id: UUID, lesson_id: str, payload: LessonAttendanceBatchRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return batch_mark_lesson_attendance_service(db, training_id, lesson_id, payload.records, current_user)

@router.post(
    "/{training_id}/lessons/{lesson_id}/attendance/scan",
    response_model=LessonQrCheckInResponse,
    summary="QR check-in — mark lesson attendance from a scan (admin)",
    description="Enterprise admin/provider only. The lesson is identified by the URL path "
                "and must match the lesson embedded in the QR code. Legacy enrolment-only "
                "QR codes remain supported for a selected lesson. Verifies the participant "
                "is enrolled in this training and the lesson belongs to it, then marks them "
                "Attended in the same attendance roster the manual batch-mark endpoint uses. "
                "Idempotent: re-scanning an already-attended participant returns "
                "result='already_attended' and creates no duplicate record. "
                "The scan also completes the lesson for the learner and updates their progress totals "
                "(is_completed, completed_by_attendance, progress in the response), exactly like marking "
                "them 'attended' on the roster.",
)
def qr_check_in_lesson_attendance(training_id: UUID, lesson_id: str, payload: LessonQrCheckInRequest, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return qr_check_in_lesson_attendance_service(db, training_id, lesson_id, payload.qr_code, current_user)

@router.get("/{training_id}/certificate", summary="Digital completion certificate")
def get_certificate(training_id: UUID, participant_email: str | None = Query(None), db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    participant_email = participant_email or (current_user.get("email") if current_user else None)
    if not participant_email:
        from fastapi import HTTPException; raise HTTPException(status_code=400, detail="participant_email required")
    # Only owner or admin/provider can fetch certificate
    if current_user and current_user.get("role") not in ("admin", "provider") and current_user.get("email") != participant_email:
        from fastapi import HTTPException; raise HTTPException(status_code=403, detail="Not authorized to view this certificate")
    from app.services.training_service import get_certificate_service
    return get_certificate_service(db, training_id, participant_email)

@router.get("/{training_id}/certificate.pdf", summary="Certificate of Completion — real generated PDF")
def download_certificate_pdf(training_id: UUID, participant_email: str | None = Query(None), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    from app.services.training_service import generate_certificate_pdf_service
    participant_email = participant_email or (current_user.get("email") if current_user else None)
    if not participant_email:
        from fastapi import HTTPException; raise HTTPException(status_code=400, detail="participant_email required")
    if current_user and current_user.get("role") not in ("admin", "provider") and current_user.get("email") != participant_email:
        from fastapi import HTTPException; raise HTTPException(status_code=403, detail="Not authorized to view this certificate")
    pdf_bytes = generate_certificate_pdf_service(db, training_id, participant_email)
    return StreamingResponse(
        BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=training_{training_id}_certificate.pdf"},
    )

@router.get("/{training_id}/progress", response_model=TrainingProgressResponse, summary="Training progress — includes resume_section_id/resume_lesson_id and per-lesson playback position")
def progress(training_id: UUID, participant_email: str | None = Query(None), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    email = participant_email or (current_user.get("email") if current_user else None)
    if participant_email and current_user and current_user.get("role") not in ("admin", "provider") and current_user.get("email") != participant_email:
        from fastapi import HTTPException; raise HTTPException(status_code=403, detail="Not authorized to view this participant's progress")
    return get_training_progress_service(db, training_id, participant_email=email)

@router.get("/{training_id}/dashboards/participant")
def dash_participant(training_id: UUID, participant_email: str | None = Query(None), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.services.training_service import get_training_participant_dashboard_service
    email = participant_email or (current_user.get("email") if current_user else None)
    return get_training_participant_dashboard_service(db, training_id, participant_email=email)

@router.get("/{training_id}/dashboards/provider")
def dash_provider(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import get_training_provider_dashboard_service
    return get_training_provider_dashboard_service(db, training_id)

@router.get("/{training_id}/reports", summary="Training reports with optional date range")
def training_reports(training_id: UUID, type: str = Query("enrolment", description="enrolment|attendance|engagement|assessment|progress|completion|revenue"), date_from: str | None = Query(None), date_to: str | None = Query(None), db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.services.training_service import get_training_reports_service
    return get_training_reports_service(db, training_id, type, date_from=date_from, date_to=date_to)

@router.post("/{training_id}/check-in", summary="Participant self-check-in via pass_code/qr_payload")
def check_in(training_id: UUID, payload: TrainingCheckInRequest, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return check_in_training_service(db, training_id, payload.participant_email, payload.pass_code)

@router.post("/{training_id}/live-sessions", status_code=201)
def create_live(training_id: UUID, payload: TrainingLiveSessionCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return create_live_session_service(db, training_id, payload)

@router.get("/{training_id}/live-sessions")
def list_live(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return _redacted(request, db, current_user, training_id, get_live_sessions_service(db, training_id))

@router.get("/{training_id}/calendar.ics", summary="Calendar integration — add-to-calendar ICS",
            description="The Training and every scheduled session (curriculum Live and Venue lessons and standalone live sessions), in UTC. Online entries carry the "
                        "joining instruction; meeting links are included only for the signed-in business that owns the Training.")
def calendar_ics(request: Request, training_id: UUID, db: Session=Depends(get_db), current_user: dict | None = Depends(get_optional_current_user)):
    from fastapi import HTTPException
    from fastapi.responses import PlainTextResponse
    from app.repository.training_repo import get_training_by_id, require_training_owner
    from app.models.training_model import TrainingLiveSession
    from app.services import meeting_service as ms
    from app.services import training_live_lessons
    from app.services.calendar_service import event_to_ics
    from app.services.schedule_entries import _meeting_of
    obj=get_training_by_id(db, training_id)
    if not obj: raise HTTPException(404,"Training not found")
    owner = False
    if current_user and current_user.get("role") in ("admin", "provider", "super_admin"):
        try:
            require_training_owner(db, training_id, current_user, access_token=extract_access_token(request))
            owner = True
        except HTTPException:
            owner = False
    try:
        local = ZoneInfo(obj.time_zone or "UTC")
    except Exception:
        local = ZoneInfo("UTC")

    def as_session(sid, title, begins_utc, minutes):
        """event_to_ics reads dates and clock times in the Training's own zone."""
        begins = begins_utc.replace(tzinfo=timezone.utc).astimezone(local)
        ends = begins + timedelta(minutes=minutes)
        return {"id": sid, "title": title, "speaker": "", "session_date": begins.date().isoformat(), "start_time": begins.strftime("%H:%M"),
                "end_time": ends.strftime("%H:%M") if ends.date() == begins.date() else "", "duration_minutes": minutes}

    sess, meetings = [], {}
    for ls in db.query(TrainingLiveSession).filter(TrainingLiveSession.training_id==training_id).all():
        if not ls.scheduled_at or (ls.status or "scheduled") == "cancelled":
            continue
        try:
            minutes = int(ls.duration_minutes or 60)
        except ValueError:
            minutes = 60
        sess.append(as_session(str(ls.id), ls.title, ms._utc(ls.scheduled_at, obj), minutes))
        if owner:
            meetings[str(ls.id)] = _meeting_of(db, ms.training_session_target(obj, ls))
    if owner or obj.status in ("published", "completed"):
        for lesson in training_live_lessons.lessons(obj):
            sess.append(as_session(lesson.id, lesson.title, lesson.start_utc, lesson.minutes))
            if owner:
                meetings[lesson.id] = _meeting_of(db, training_live_lessons.target(db, obj, lesson.id))
    online_sessions = len(sess)
    if owner or obj.status in ("published", "completed"):
        for lesson in training_live_lessons.venue_lessons(obj):
            sess.append({**as_session(lesson.id, lesson.title, lesson.start_utc, lesson.minutes), "location": lesson.location, "in_person": True})
    sess.sort(key=lambda s: (s["session_date"], s["start_time"]))
    # map training to event-like for ICS generation
    class _E: pass
    e=_E(); e.id=obj.id; e.title=obj.title; e.description=obj.description or ""; e.start_date=obj.start_date; e.end_date=obj.end_date; e.venue=obj.venue if obj.delivery_mode in ("physical", "hybrid") else None
    e.sessions=[]; e.time_zone=obj.time_zone; e.delivery_mode="online" if obj.delivery_mode in ("online", "hybrid") or online_sessions else obj.delivery_mode
    ics=event_to_ics(e, sess, meetings=meetings or None, thing="course")
    return PlainTextResponse(content=ics, media_type="text/calendar", headers={"Content-Disposition": f"attachment; filename=training_{training_id}.ics"})

@router.get("/{training_id}/meeting-link", summary="Secure meeting link — enrolled only (auto/manual)",
            description="The owning business, a Super Admin, or a learner with an active, unexpired enrolment in a published or completed Training. Others get 403.")
def meeting_link(request: Request, training_id: UUID, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.models.training_model import TrainingLiveSession
    from app.repository.training_repo import get_training_by_id
    from fastapi import HTTPException
    training=get_training_by_id(db, training_id)
    if not training: raise HTTPException(404,"Training not found")
    if not _viewer(request, db, current_user).can_join(training):
        raise HTTPException(403,"Enrolled participants only")
    lives=db.query(TrainingLiveSession).filter(TrainingLiveSession.training_id==training_id).all()
    return {"training_id": str(training_id), "meeting_links": [{"session_id": str(ls.id), "title": ls.title, "meeting_link": ls.meeting_link, "provider": ls.meeting_provider} for ls in lives]}

# Discussion / Q&A
from app.schemas.training_schema import TrainingDiscussionCreate, TrainingDiscussionReply, TrainingDiscussionResponse

@router.get("/{training_id}/discussions", response_model=list[TrainingDiscussionResponse], summary="Discussion — Q&A list")
def list_discussions(training_id: UUID, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.repository.training_repo import get_training_by_id
    obj=get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404,"Training not found")
    return getattr(obj, "discussions", []) or []

@router.post("/{training_id}/discussions", response_model=TrainingDiscussionResponse, status_code=201, summary="Post Q&A")
def post_discussion(request: Request, training_id: UUID, payload: TrainingDiscussionCreate, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.repository.training_repo import get_training_by_id
    from sqlalchemy.orm.attributes import flag_modified
    import uuid as _uuid
    obj=get_training_by_id(db, training_id)
    if not obj: from fastapi import HTTPException; raise HTTPException(404,"Training not found")
    disc=list(getattr(obj, "discussions", []) or [])
    
    question_text = payload.question or payload.text or ""
    entry={"id": str(_uuid.uuid4()), "author": current_user.get("email","anonymous"), "author_id": current_user.get("id"), "question": question_text, "answer": None, "created_at": __import__("datetime").datetime.utcnow().isoformat()}
    if not entry["question"].strip():
        from fastapi import HTTPException; raise HTTPException(400, "Question is required")
    disc.append(entry)
    obj.discussions=disc
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(obj, "discussions")
    db.commit()
    # Tell the owning Enterprise Admin(s) about a learner's question (after the save; never able to fail the post).
    try:
        from app.services import training_workflow_notifications
        training_workflow_notifications.notify_discussion_question(obj, entry, author=current_user, access_token=extract_access_token(request))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("could not queue the discussion-question notification")
    return entry

@router.post("/{training_id}/discussions/{discussion_id}/replies", response_model=TrainingDiscussionResponse, status_code=201, summary="Reply to Q&A / mark answer")
def reply_discussion(training_id: UUID, discussion_id: str, payload: TrainingDiscussionReply, db: Session=Depends(get_db), current_user: dict = Depends(get_current_user)):
    return reply_discussion_service(db, training_id, discussion_id, payload.model_dump(), current_user)

@router.post("/{training_id}/announcements", summary="Create persisted announcement")
def announce(training_id: UUID, payload: AnnouncementCreate, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return create_training_announcement_service(db, training_id, payload, current_user)

@router.get("/{training_id}/announcements", summary="List training announcements")
def list_announcements(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return list_training_announcements_service(db, training_id)


# ---- Training Order Status & Refund ----

from app.schemas.training_schema import TrainingOrderStatusUpdate, TrainingRefundRequest, TrainingRefundApproveRequest
from app.services.training_service import update_training_order_status_service, request_training_refund_service, approve_training_refund_service


@router.patch(
    "/{training_id}/orders/{order_id}/status",
    summary="Update Training Order Status (Admin/Provider)",
)
def update_training_order_status(
    training_id: UUID,
    order_id: UUID,
    payload: TrainingOrderStatusUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_training_manager),
):
    return update_training_order_status_service(db, training_id, order_id, payload)


@router.post(
    "/{training_id}/orders/{order_id}/refund",
    summary="Request Training Refund",
)
def request_training_refund(
    training_id: UUID,
    order_id: UUID,
    payload: TrainingRefundRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return request_training_refund_service(db, training_id, order_id, payload)


@router.get("/{training_id}/admin-notes", summary="Latest super-admin reject/request-changes message")
def get_training_admin_notes(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    return get_training_admin_notes_service(db, training_id)

@router.post("/{training_id}/resubmit", response_model=TrainingResponse, summary="Resubmit training after requested changes")
def resubmit_training(request: Request, training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from app.repository.training_repo import get_training_by_id
    from fastapi import HTTPException
    training = get_training_by_id(db, training_id)
    if not training:
        raise HTTPException(status_code=404, detail="Training not found")
    if training.status not in ("needs_revision", "draft", "rejected"):
        raise HTTPException(status_code=400, detail=f"Cannot resubmit training in '{training.status}' status")
    return update_training_status_service(db, training_id, "pending_approval", current_user, access_token=extract_access_token(request))


@router.post(
    "/{training_id}/orders/{order_id}/refund/approve",
    summary="Approve or Reject Training Refund (Admin/Provider)",
)
def approve_training_refund(
    training_id: UUID,
    order_id: UUID,
    payload: TrainingRefundApproveRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_training_manager),
):
    return approve_training_refund_service(db, training_id, order_id, payload)


@router.get("/{training_id}/enrolments/export", summary="Export training enrolments CSV")
def export_enrolments(training_id: UUID, db: Session = Depends(get_db), current_user: dict = Depends(require_training_manager)):
    from fastapi.responses import StreamingResponse
    from app.services.training_service import export_training_enrolments_service
    content = export_training_enrolments_service(db, training_id, current_user)
    return StreamingResponse(iter([content]), media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=training_{training_id}_enrolments.csv"})

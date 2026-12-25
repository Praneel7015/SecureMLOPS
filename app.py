import hashlib
import logging
import os
import shutil
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from dotenv import load_dotenv
load_dotenv()

from flask import Flask, abort, g, redirect, request, send_from_directory, session, url_for, jsonify
from werkzeug.utils import secure_filename

from auth.auth_service import (
    UserStoreError,
    authenticate_user,
    find_account,
    register_user,
    upsert_google_user,
    get_display_name,
    get_user,
)
from core.runtime import get_device
from Detection.adversarial import PHOTO_REASONS
from Detection.custom_pipeline import process_custom_image
from Detection.model_loader import load_model as load_default_model
from Detection.preprocessing import preprocess_image_with_size
from decision.engine import decide_risk
from rate_limit.service import AttemptLimiter, RateLimiter
from training.config import (
    DRIFT_BASELINE_DIR,
    MAX_DATASET_UPLOAD_BYTES,
    MAX_MODEL_UPLOAD_BYTES,
    SUPPORTED_MODELS,
)
from training.job_manager import bootstrap_job_manager, submit_training_job
from training.model_factory import load_model_from_checkpoint
from training.registry import get_dataset, get_model, list_datasets, list_models, save_dataset_metadata
from training.validator import safe_load_checkpoint, validate_dataset_zip, validate_training_config
from utils.logging_setup import configure_logging, log_security_event, one_line
from validation.image_validator import validate_image_path, validate_image_upload
from drift.baseline_manager import load_baseline
from drift.detector import analyze_drift
from drift.telemetry import list_events as list_drift_events
from drift.telemetry import record_event as record_drift_event
from drift.telemetry import summarize_events
from Detection.poisoning import evaluate_runtime_poison_suspicion, merge_runtime_poison_suspicion
from training.dataset_scanner import evaluate_training_start, scan_dataset_for_poisoning
from telemetry import init_event_store
from telemetry.events import EventSeverity, EventSource, EventType, emit_event
from telemetry.aggregator import get_dashboard_summary, get_recent_activity, get_security_event_summary, get_system_status
from telemetry.queries import export_events, query_events, get_event_by_id

from auth.secret_key import load_secret_key
from access_analysis import analyse_request


BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
DATASET_UPLOAD_DIR = UPLOAD_DIR / "datasets"
MODEL_UPLOAD_DIR = UPLOAD_DIR / "models"
IMAGE_DIR = BASE_DIR / "images"
MAX_IMAGE_UPLOAD_BYTES = 5 * 1024 * 1024
# Form fields and part headers that come with an upload, or a whole small request.
MAX_SMALL_REQUEST_BYTES = 1024 * 1024
# Requests larger than this are refused before they are read.
UPLOAD_LIMITS = {
    "api_training_dataset_upload": MAX_DATASET_UPLOAD_BYTES,
    "analyze": MAX_IMAGE_UPLOAD_BYTES + MAX_MODEL_UPLOAD_BYTES,
    "api_inference": MAX_IMAGE_UPLOAD_BYTES + MAX_MODEL_UPLOAD_BYTES,
}
_REACT_DIST_CANDIDATES = [
    BASE_DIR / "frontend" / "dist",
    BASE_DIR / "Design SecureMLOPS UI" / "dist",  # legacy folder name fallback
]
REACT_DIST_DIR = next((p for p in _REACT_DIST_CANDIDATES if p.exists()), _REACT_DIST_CANDIDATES[0])
REACT_ASSETS_DIR = REACT_DIST_DIR / "assets"
UPLOAD_DIR.mkdir(exist_ok=True)
DATASET_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MODEL_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = load_secret_key()
app.config["UPLOAD_FOLDER"] = str(UPLOAD_DIR)
# Set APP_HTTPS=1 when browsers reach the app over HTTPS.
APP_HTTPS = os.environ.get("APP_HTTPS") == "1"
app.config["SESSION_COOKIE_SECURE"] = APP_HTTPS
# Strict would drop the cookie on the way back from Google.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}
if APP_HTTPS:
    SECURITY_HEADERS["Strict-Transport-Security"] = "max-age=31536000"

# ── Google OAuth (optional) ───────────────────────────────────────────────────
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
# In dev the SPA runs on Vite (5173) and proxies to Flask, so the browser-facing
# redirect URI must point at the Vite origin. Override per-environment via env.
GOOGLE_REDIRECT_URI = os.environ.get(
    "GOOGLE_REDIRECT_URI", "http://localhost:5173/auth/google/callback"
).strip()
# Frontend landing/home to return to after the OAuth round-trip.
FRONTEND_HOME = os.environ.get("FRONTEND_HOME", "/").strip() or "/"

oauth = None
google_oauth = None
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    try:
        from authlib.integrations.flask_client import OAuth

        oauth = OAuth(app)
        google_oauth = oauth.register(
            name="google",
            client_id=GOOGLE_CLIENT_ID,
            client_secret=GOOGLE_CLIENT_SECRET,
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile"},
        )
    except Exception as exc:  # pragma: no cover - config/runtime guard
        google_oauth = None
        print(f"  \033[93m! Google OAuth disabled: {exc}\033[0m")


def _google_enabled() -> bool:
    return google_oauth is not None


rate_limiter = RateLimiter()
login_limiter = AttemptLimiter(limit=5, window_seconds=15 * 60)
register_limiter = AttemptLimiter(limit=20, window_seconds=15 * 60)
configure_logging(BASE_DIR / "logs" / "security.log")
init_event_store(BASE_DIR / "training_state" / "security_events.db")
bootstrap_job_manager()

# ── Terminal colour helpers ───────────────────────────────────────────────────

_R = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_GREEN = "\033[92m"
_YELLOW = "\033[93m"
_RED = "\033[91m"
_CYAN = "\033[96m"
_BLUE = "\033[94m"
_MAGENTA = "\033[95m"
_WHITE = "\033[97m"

_METHOD_COLORS = {
    "GET":    _BLUE,
    "POST":   _MAGENTA,
    "PUT":    _YELLOW,
    "DELETE": _RED,
}

_terminal_logger = logging.getLogger("secureml.access")


def _status_color(code: int) -> str:
    if code < 300:
        return _GREEN
    if code < 400:
        return _YELLOW
    return _RED


def _startup_banner(host: str, port: int) -> None:
    print(f"\n{_CYAN}{_BOLD}┌───────────────────────────────────────────┐{_R}")
    print(f"{_CYAN}{_BOLD}│   Echelon · Security for ML Intelligence  │{_R}")
    print(f"{_CYAN}{_BOLD}└───────────────────────────────────────────┘{_R}")
    print(f"  {_GREEN}●{_R} Running on {_BOLD}http://{host}:{port}{_R}")
    print(f"  {_DIM}Model:  EfficientNet-B0 (ImageNet pretrained){_R}")
    print(f"  {_DIM}Press Ctrl+C to stop{_R}\n")
    print(f"  {_DIM}{'TIME':8}  {'METHOD':6}  {'STATUS':6}  {'PATH':<42}  DURATION{_R}")
    print(f"  {_DIM}{'─'*80}{_R}")


# ── Request lifecycle hooks ───────────────────────────────────────────────────

@app.before_request
def _before():
    g.t0 = time.perf_counter()
    limit = UPLOAD_LIMITS.get(request.endpoint, 0)
    request.max_content_length = limit + MAX_SMALL_REQUEST_BYTES


@app.before_request
def _refuse_other_sites():
    """Browsers say where a request came from, so forged forms are easy to refuse."""
    if request.method == "POST" and request.headers.get("Sec-Fetch-Site") in {
        "cross-site",
        "same-site",
    }:
        return jsonify({"success": False, "message": "Requests from other sites are refused."}), 403


@app.before_request
def _check_session():
    """Sign out sessions whose account is gone or has a new password."""
    username = session.get("user")
    if username is None:
        return
    record = get_user(username)
    if record is None or record.get("session_token") != session.get("token"):
        session.clear()


def _start_session(key: str) -> None:
    session.clear()
    session["user"] = key
    session["token"] = (get_user(key) or {}).get("session_token")


@app.after_request
def _after(response):
    ms = (time.perf_counter() - g.t0) * 1000
    now = datetime.now().strftime("%H:%M:%S")
    method = request.method
    path = one_line(request.path)
    code = response.status_code
    response.headers.update(SECURITY_HEADERS)

    mc = _METHOD_COLORS.get(method, _WHITE)
    sc = _status_color(code)

    # Skip noisy static-file requests from terminal view
    if not path.startswith("/static"):
        print(
            f"  {_DIM}{now}{_R}  "
            f"{mc}{method:<6}{_R}  "
            f"{sc}{code}{_R}  "
            f"{path:<42}  "
            f"{_DIM}{ms:.1f}ms{_R}"
        )

    return response


PRIVATE_FIELDS = {"dataset_dir", "file_path", "drift_baseline_path"}


def _wants_json() -> bool:
    return (
        request.is_json
        or request.args.get("format") == "json"
        or "application/json" in request.headers.get("Accept", "")
    )


def _address() -> str:
    return one_line(request.remote_addr)


def _json_object() -> dict:
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _limit_arg(default: int, highest: int) -> int:
    return min(max(1, request.args.get("limit", default, type=int)), highest)


def _public(record: dict) -> dict:
    """Leave out where files are on the server."""
    return {k: v for k, v in record.items() if k not in PRIVATE_FIELDS}


def _serve_react_index():
    react_index = REACT_DIST_DIR / "index.html"
    if react_index.exists():
        return send_from_directory(str(REACT_DIST_DIR), "index.html")
    return "React frontend build not found. Run npm run build in frontend.", 503


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/", methods=["GET"])
def index():
    return _serve_react_index()


@app.route("/assets/<path:filename>", methods=["GET"])
def react_assets(filename):
    if REACT_ASSETS_DIR.exists():
        return send_from_directory(str(REACT_ASSETS_DIR), filename)
    return "", 404


@app.route("/vite.svg", methods=["GET"])
def react_vite_icon():
    if REACT_DIST_DIR.exists():
        return send_from_directory(str(REACT_DIST_DIR), "vite.svg")
    return "", 404


@app.route("/api/bootstrap", methods=["GET"])
def api_bootstrap():
    username = session.get("user")
    record = get_user(username) if username else None
    return jsonify(
        {
            "authenticated": bool(username),
            "username": username,
            "display_name": (record or {}).get("display_name") if record else username,
            "email": (record or {}).get("email") if record else None,
            "google_enabled": _google_enabled(),
            "sample_images": list_sample_images(),
            "max_upload_size_mb": MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024),
            "max_dataset_upload_mb": MAX_DATASET_UPLOAD_BYTES // (1024 * 1024),
            "max_model_upload_mb": MAX_MODEL_UPLOAD_BYTES // (1024 * 1024),
            "supported_models": [
                {"id": key, "label": value["label"]} for key, value in SUPPORTED_MODELS.items()
            ],
        }
    )


@app.route("/login", methods=["POST"])
def login():
    if request.is_json:
        payload = _json_object()
        identifier = str(payload.get("identifier") or payload.get("username") or "").strip()
        password = str(payload.get("password", ""))
    else:
        identifier = (request.form.get("identifier") or request.form.get("username") or "").strip()
        password = request.form.get("password", "")

    # Counted per account and address, so one address cannot lock out another.
    account = find_account(identifier)
    attempt = (account or identifier.lower()[:254], request.remote_addr)
    if not login_limiter.allow(attempt):
        message = "Too many failed logins. Try again in 15 minutes."
        if _wants_json():
            return jsonify({"success": False, "message": message}), 429
        return redirect(url_for("index", login_error=message))

    success, message, key = authenticate_user(identifier, password)
    if not success:
        # An unknown name is not logged: people type passwords into that field.
        _terminal_logger.warning(
            "LOGIN_FAILED user=%s ip=%s", one_line(account or "(unknown)"), _address()
        )
        if account and login_limiter.used_up(attempt):
            emit_event(
                severity=EventSeverity.HIGH,
                event_type=EventType.LOGIN_THROTTLED,
                source=EventSource.ACCESS,
                title="Repeated failed logins",
                description=f"{login_limiter.limit} failed logins to this account in 15 minutes.",
                metadata={"ip": request.remote_addr},
                owner=account,
            )
        if _wants_json():
            return jsonify({"success": False, "message": message}), 401
        return redirect(url_for("index", login_error=message))

    login_limiter.reset(attempt)
    _start_session(key)
    _terminal_logger.info("LOGIN user=%s ip=%s", one_line(key), _address())
    if _wants_json():
        return jsonify(
            {
                "success": True,
                "message": "Login successful.",
                "username": key,
                "display_name": get_display_name(key),
            }
        )
    return redirect(url_for("index"))


@app.route("/register", methods=["POST"])
def register():
    if not register_limiter.allow(request.remote_addr):
        message = "Too many sign-ups. Try again in 15 minutes."
        if _wants_json():
            return jsonify({"success": False, "message": message}), 429
        return redirect(url_for("index", register_error=message))

    if request.is_json:
        payload = _json_object()
    else:
        payload = request.form
    name = str(payload.get("name", "")).strip()
    email = str(payload.get("email", "")).strip()
    password = str(payload.get("password", ""))

    success, message, key = register_user(name, email, password)
    if not success:
        if _wants_json():
            return jsonify({"success": False, "message": message}), 400
        return redirect(url_for("index", register_error=message))

    # Sign the new user in immediately.
    _start_session(key)
    _terminal_logger.info("SIGNUP user=%s ip=%s", one_line(key), _address())
    if _wants_json():
        return jsonify(
            {
                "success": True,
                "message": "Welcome to Echelon.",
                "username": key,
                "display_name": get_display_name(key),
            }
        )
    return redirect(url_for("index"))


@app.route("/auth/google", methods=["GET"])
def auth_google():
    if not _google_enabled():
        return redirect(f"{FRONTEND_HOME}?auth_error=google_not_configured")
    return google_oauth.authorize_redirect(GOOGLE_REDIRECT_URI)


@app.route("/auth/google/callback", methods=["GET"])
def auth_google_callback():
    if not _google_enabled():
        return redirect(f"{FRONTEND_HOME}?auth_error=google_not_configured")
    try:
        token = google_oauth.authorize_access_token()
        info = token.get("userinfo") or google_oauth.userinfo()
    except Exception as exc:  # pragma: no cover - upstream/transport guard
        _terminal_logger.warning("GOOGLE auth failed: %s", one_line(exc))
        return redirect(f"{FRONTEND_HOME}?auth_error=google_failed")

    google_id = info.get("sub")
    email = info.get("email")
    name = info.get("name") or info.get("given_name")
    if not google_id:
        return redirect(f"{FRONTEND_HOME}?auth_error=google_failed")

    verified = info.get("email_verified") in (True, "true")
    key = upsert_google_user(google_id, email, name, email_verified=verified)
    if key is None:
        _terminal_logger.warning("GOOGLE email in use ip=%s", _address())
        return redirect(f"{FRONTEND_HOME}?auth_error=email_in_use")
    _start_session(key)
    _terminal_logger.info("LOGIN user=%s ip=%s (google)", one_line(key), _address())
    return redirect(FRONTEND_HOME)


@app.route("/api/inference", methods=["POST"])
def api_inference():
    return analyze()


@app.route("/api/training/datasets", methods=["POST"])
def api_training_dataset_upload():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to upload datasets."}), 401

    rate_state = rate_limiter.check(username, request.remote_addr or "local", mode="training")
    if not rate_state["allowed"]:
        return jsonify({"success": False, "message": rate_state["message"]}), 429

    dataset_file = request.files.get("dataset")
    if not dataset_file or not dataset_file.filename:
        return jsonify({"success": False, "message": "Dataset ZIP is required."}), 400

    access_result = analyse_request(
        user_id=username,
        input_identifier=dataset_file.filename,
        request_type="training",
        response_status="200",
    )
    if not access_result["allowed"]:
        return jsonify({"success": False, "message": access_result["reason"]}), 403

    dataset_id = uuid.uuid4().hex
    dataset_dir = DATASET_UPLOAD_DIR / dataset_id
    dataset_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dataset_dir / "upload.zip"
    dataset_file.save(zip_path)

    validation = validate_dataset_zip(zip_path, dataset_dir)
    if not validation.ok:
        shutil.rmtree(dataset_dir, ignore_errors=True)
        emit_event(
            severity=EventSeverity.WARNING,
            event_type=EventType.TRAINING_DATASET_VALIDATION_FAILED,
            source=EventSource.VALIDATION,
            title="Dataset validation failed",
            description=validation.message,
            metadata={"source_name": dataset_file.filename, "issues": validation.issues},
            owner=username,
        )
        return jsonify({"success": False, "message": validation.message}), 400

    if validation.issues:
        emit_event(
            severity=EventSeverity.WARNING,
            event_type=EventType.TRAINING_DATASET_VALIDATION_WARNING,
            source=EventSource.TRAINING,
            title="Dataset validation warnings",
            description=f"{len(validation.issues)} warning(s) during dataset validation.",
            metadata={"source_name": dataset_file.filename, "issues": validation.issues},
            owner=username,
        )

    poisoning_scan = scan_dataset_for_poisoning(
        validation.dataset_dir,
        dataset_id=dataset_id,
        owner=username,
        source_name=dataset_file.filename,
    )

    metadata = {
        "dataset_dir": str(validation.dataset_dir),
        "class_names": validation.class_names,
        "image_count": validation.image_count,
        "class_distribution": validation.class_distribution,
        "source_name": dataset_file.filename,
        "owner": username,
        "poisoning_scan": poisoning_scan,
    }
    record = save_dataset_metadata(dataset_id, metadata)
    zip_path.unlink(missing_ok=True)
    emit_event(
        severity=EventSeverity.INFO,
        event_type=EventType.TRAINING_DATASET_UPLOADED,
        source=EventSource.TRAINING,
        title="Dataset uploaded",
        description=f"Dataset {dataset_id} validated with {validation.image_count} images.",
        metadata={
            "dataset_id": dataset_id,
            "image_count": validation.image_count,
            "class_names": validation.class_names,
            "source_name": dataset_file.filename,
            "poisoning_scan_status": poisoning_scan.get("scan_status"),
            "dataset_risk_level": poisoning_scan.get("dataset_risk_level"),
            "suspicious_count": poisoning_scan.get("suspicious_count"),
            "training_decision": poisoning_scan.get("training_decision"),
        },
        owner=username,
    )

    return jsonify(
        {
            "success": True,
            "message": "Dataset uploaded, validated, and security scanned.",
            "dataset": _public(record),
            "security_report": poisoning_scan,
        }
    )


@app.route("/api/training/datasets/<dataset_id>/images/<path:relative_path>")
def api_training_dataset_image(dataset_id: str, relative_path: str):
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view dataset images."}), 401

    dataset = get_dataset(dataset_id)
    if not dataset:
        return jsonify({"success": False, "message": "Dataset not found."}), 404
    owner = dataset.get("owner")
    if owner != username:
        return jsonify({"success": False, "message": "Dataset access denied."}), 403

    dataset_dir = dataset.get("dataset_dir")
    if not dataset_dir:
        return jsonify({"success": False, "message": "Image not found."}), 404
    return send_from_directory(dataset_dir, relative_path)


@app.route("/api/training/datasets", methods=["GET"])
def api_training_dataset_list():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view datasets."}), 401
    return jsonify({"success": True, "datasets": [_public(d) for d in list_datasets(owner=username)]})


@app.route("/api/training/start", methods=["POST"])
def api_training_start():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to start training."}), 401

    rate_state = rate_limiter.check(username, request.remote_addr or "local", mode="training")
    if not rate_state["allowed"]:
        return jsonify({"success": False, "message": rate_state["message"]}), 429

    payload = _json_object()
    dataset_id = str(payload.get("dataset_id", "")).strip()
    if not dataset_id:
        return jsonify({"success": False, "message": "dataset_id is required."}), 400

    dataset = get_dataset(dataset_id)
    if not dataset:
        return jsonify({"success": False, "message": "Dataset not found."}), 404
    owner = dataset.get("owner")
    if owner != username:
        return jsonify({"success": False, "message": "Dataset access denied."}), 403

    access_result = analyse_request(
        user_id=username,
        input_identifier=f"training:{dataset_id}",
        request_type="training",
        response_status="200",
    )
    if not access_result["allowed"]:
        return jsonify({"success": False, "message": access_result["reason"]}), 403

    ok, message, cleaned = validate_training_config(payload)
    if not ok:
        return jsonify({"success": False, "message": message}), 400

    dataset_dir = dataset.get("dataset_dir")
    if not dataset_dir or not Path(dataset_dir).exists():
        return jsonify({"success": False, "message": "Dataset directory missing."}), 400

    security_override = bool(payload.get("security_override", False))
    allowed, security_message, _scan = evaluate_training_start(
        dataset,
        security_override=security_override,
        owner=username,
    )
    if not allowed:
        return jsonify(
            {
                "success": False,
                "message": security_message,
                "security_report": dataset.get("poisoning_scan"),
                "requires_override": bool((dataset.get("poisoning_scan") or {}).get("allow_override")),
            }
        ), 403

    try:
        job = submit_training_job(dataset_id, dataset_dir, cleaned, owner=username)
    except RuntimeError:
        return jsonify({"success": False, "message": "Training queue is full. Try again later."}), 429

    return jsonify(
        {
            "success": True,
            "job": job,
            "security_message": security_message,
            "security_report": dataset.get("poisoning_scan"),
        }
    )


@app.route("/api/training/jobs", methods=["GET"])
def api_training_jobs():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view jobs."}), 401
    from training.progress_tracker import list_jobs
    return jsonify({"success": True, "jobs": list_jobs(owner=username)})


@app.route("/api/training/jobs/<job_id>", methods=["GET"])
def api_training_job_status(job_id: str):
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view jobs."}), 401
    from training.progress_tracker import get_job
    job = get_job(job_id)
    if not job:
        return jsonify({"success": False, "message": "Job not found."}), 404
    if job.get("owner") != username:
        return jsonify({"success": False, "message": "Job access denied."}), 403
    return jsonify({"success": True, "job": job})


@app.route("/api/training/models", methods=["GET"])
def api_training_models():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view models."}), 401
    return jsonify({"success": True, "models": [_public(m) for m in list_models(owner=username)]})


@app.route("/api/training/models/<model_id>/download", methods=["GET"])
def api_training_model_download(model_id: str):
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to download models."}), 401

    model = get_model(model_id)
    if not model:
        return jsonify({"success": False, "message": "Model not found."}), 404
    if model.get("owner") != username:
        return jsonify({"success": False, "message": "Model access denied."}), 403

    file_path = Path(model.get("file_path", ""))
    if not file_path.exists():
        return jsonify({"success": False, "message": "Model file missing."}), 404

    return send_from_directory(str(file_path.parent), file_path.name, as_attachment=True)


@app.route("/api/monitoring/drift", methods=["GET"])
def api_monitoring_drift():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view monitoring."}), 401
    events = list_drift_events(owner=username)
    return jsonify({"success": True, "events": events, "summary": summarize_events(events)})


@app.route("/api/dashboard/summary", methods=["GET"])
def api_dashboard_summary():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view dashboard."}), 401
    return jsonify({"success": True, "summary": get_dashboard_summary(owner=username)})


@app.route("/api/dashboard/activity", methods=["GET"])
def api_dashboard_activity():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view activity."}), 401
    limit = _limit_arg(20, 100)
    return jsonify(
        {
            "success": True,
            "activity": get_recent_activity(limit=limit, owner=username),
        }
    )


@app.route("/api/dashboard/security-summary", methods=["GET"])
def api_dashboard_security_summary():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in."}), 401
    limit = _limit_arg(10, 50)
    return jsonify(
        {
            "success": True,
            "events": get_security_event_summary(limit=limit, owner=username),
        }
    )


@app.route("/api/dashboard/status", methods=["GET"])
def api_dashboard_status():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in."}), 401
    return jsonify({"success": True, "status": get_system_status(owner=username)})


@app.route("/api/security/events", methods=["GET"])
def api_security_events():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to view security logs."}), 401

    page = min(max(1, request.args.get("page", 1, type=int)), 1_000_000)
    page_size = min(max(1, request.args.get("page_size", 50, type=int)), 200)
    since_id = request.args.get("since_id")

    result = query_events(
        severity=request.args.get("severity") or None,
        event_type=request.args.get("event_type") or None,
        source=request.args.get("source") or None,
        model=request.args.get("model") or None,
        category=request.args.get("category") or None,
        search=request.args.get("search") or None,
        date_from=request.args.get("date_from") or None,
        date_to=request.args.get("date_to") or None,
        owner=username,
        page=page,
        page_size=page_size,
        order=request.args.get("order", "DESC"),
    )

    if since_id:
        # Live polling: return only events newer than since_id (by timestamp/id)
        anchor = get_event_by_id(since_id)
        if anchor:
            filtered = [
                event
                for event in result["events"]
                if event["timestamp"] > anchor["timestamp"]
                or (event["timestamp"] == anchor["timestamp"] and event["id"] != since_id)
            ]
            result["events"] = filtered
            result["pagination"]["has_new"] = len(filtered) > 0

    return jsonify({"success": True, **result})


@app.route("/api/security/events/export", methods=["GET"])
def api_security_events_export():
    username = session.get("user")
    if not username:
        return jsonify({"success": False, "message": "Please log in to export logs."}), 401

    export_format = (request.args.get("format") or "json").lower()
    if export_format not in {"json", "csv"}:
        return jsonify({"success": False, "message": "Unsupported export format."}), 400

    content, content_type, filename = export_events(
        format=export_format,
        owner=username,
        severity=request.args.get("severity") or None,
        event_type=request.args.get("event_type") or None,
        source=request.args.get("source") or None,
        model=request.args.get("model") or None,
        category=request.args.get("category") or None,
        search=request.args.get("search") or None,
        date_from=request.args.get("date_from") or None,
        date_to=request.args.get("date_to") or None,
    )

    from flask import Response

    return Response(
        content,
        mimetype=content_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/logout", methods=["POST"])
def logout():
    user = session.get("user", "unknown")
    session.clear()
    _terminal_logger.info("LOGOUT user=%s ip=%s", one_line(user), _address())
    if _wants_json():
        return jsonify({"success": True, "message": "Logged out."})
    return redirect(url_for("index"))


@app.route("/settings", methods=["GET"])
def settings():
    username = session.get("user")
    if not username:
        if _wants_json():
            return jsonify({"success": False, "message": "Please log in to access settings."}), 401
        return _serve_react_index()

    if _wants_json():
        return jsonify({"success": True, "username": username})
    return _serve_react_index()


@app.route("/analyze", methods=["POST"])
def analyze():
    username = session.get("user")
    wants_json = _wants_json()

    if not username:
        if wants_json:
            return jsonify({"success": False, "message": "Please log in before submitting an image."}), 401
        return redirect(url_for("index"))

    result = {"timestamp": _now(), "username": username}
    sample_images = list_sample_images()

    # ── Rate limiting ─────────────────────────────────────────────────────────
    rate_state = rate_limiter.check(username, request.remote_addr or "local")
    if not rate_state["allowed"]:
        _terminal_logger.warning("RATE_LIMIT user=%s", one_line(username))
        decision = decide_risk(rate_limited=True)
        result.update(
            status=decision["status"],
            risk_level=decision["risk_level"],
            decision_reason=rate_state["message"],
            rate_limit_message=rate_state["message"],
            integrity={"ok": True, "message": "Integrity verified."},
        )
        _finalise(result)
        log_security_event(username, result)
        if wants_json:
            return jsonify(
                {
                    "success": False,
                    "message": rate_state["message"],
                    "result": result,
                    "selected_image_url": None,
                    "sample_images": sample_images,
                    "selected_sample": request.form.get("sample_image") or None,
                }
            ), 429
        return redirect(url_for("index"))

    # ── Input validation ──────────────────────────────────────────────────────
    uploaded_file = request.files.get("image")
    uploaded_model = request.files.get("model")
    selected_sample = request.form.get("sample_image", "").strip()
    selected_image_url = None

    if uploaded_file and uploaded_file.filename:
        is_valid, validation_message = validate_image_upload(uploaded_file, MAX_IMAGE_UPLOAD_BYTES)
        input_identifier = uploaded_file.filename
    elif selected_sample:
        sample_path = _safe_sample(selected_sample)
        is_valid, validation_message = (
            validate_image_path(sample_path, MAX_IMAGE_UPLOAD_BYTES)
            if sample_path
            else (False, "Selected sample image is invalid.")
        )
        input_identifier = selected_sample

    else:
        is_valid, validation_message = False, "Please upload an image or choose one from the sample gallery."
        input_identifier = "__no_input__"

    if not is_valid:
        _terminal_logger.warning(
            "VALIDATE_FAIL user=%s reason=%s", one_line(username), one_line(validation_message)
        )
        emit_event(
            severity=EventSeverity.WARNING,
            event_type=EventType.VALIDATION_IMAGE_FAILED,
            source=EventSource.VALIDATION,
            title="Image validation failed",
            description=validation_message,
            metadata={"filename": input_identifier},
            owner=username,
        )
        decision = decide_risk(validation_error=validation_message)
        result.update(
            status=decision["status"],
            risk_level=decision["risk_level"],
            decision_reason=validation_message,
            rate_limit_message=rate_state["message"],
            validation_message=validation_message,
            integrity={"ok": True, "message": "Integrity verified."},
        )
        _finalise(result)
        log_security_event(username, result)
        if wants_json:
            return jsonify(
                {
                    "success": False,
                    "message": validation_message,
                    "result": result,
                    "selected_image_url": _sample_url(selected_sample),
                    "sample_images": sample_images,
                    "selected_sample": selected_sample or None,
                }
            ), 400
        return redirect(url_for("index"))

    # ── Integrity check ───────────────────────────────────────────────────────
    try:
        from integrity.checker import verify_integrity
    except Exception as exc:
        _terminal_logger.exception("INTEGRITY_RUNTIME_UNAVAILABLE error=%s", exc)
        verify_integrity = None

    if verify_integrity is None:
        integrity = {"ok": False, "message": "Integrity runtime unavailable on this machine."}
    else:
        integrity = verify_integrity()

    if not integrity["ok"]:
        _terminal_logger.warning("INTEGRITY_FAIL details=%s", integrity.get("details"))
        emit_event(
            severity=EventSeverity.HIGH,
            event_type=EventType.INTEGRITY_FAILURE,
            source=EventSource.INTEGRITY,
            title="Integrity check failed",
            description=integrity["message"],
            metadata={"details": integrity.get("details")},
            owner=username,
        )
        decision = decide_risk(integrity_ok=False)
        result.update(
            status=decision["status"],
            risk_level=decision["risk_level"],
            decision_reason=integrity["message"],
            rate_limit_message=rate_state["message"],
            validation_message=validation_message,
            integrity=integrity,
        )
        _finalise(result)
        log_security_event(username, result)
        if wants_json:
            return jsonify(
                {
                    "success": False,
                    "message": integrity["message"],
                    "result": result,
                    "selected_image_url": _sample_url(selected_sample),
                    "sample_images": sample_images,
                    "selected_sample": selected_sample or None,
                }
            ), 503
        return redirect(url_for("index"))
    # ────────────────────────────────────────────────────────────────────────
    # ── ACCESS ANALYSIS  ───────────────────────
    # ────────────────────────────────────────────────────────────────────────
    access_result = analyse_request(
        user_id          = username,
        input_identifier = input_identifier,
        request_type     = "inference",
        response_status  = "200",           # optimistic; updated below if blocked
    )

    if not access_result["allowed"]:
        _terminal_logger.warning(
            "ACCESS_BLOCK user=%s risk=%.3f reason=%s",
            one_line(username), access_result["final_risk"], access_result["reason"],
        )
        result.update(
            status              = "blocked",
            risk_level          = _access_risk_level(access_result["final_risk"]),
            decision_reason     = access_result["reason"],
            rate_limit_message  = rate_state["message"],
            validation_message  = validation_message,
            integrity           = integrity,
            access_analysis     = access_result,
        )
        _finalise(result)
        log_security_event(username, result)
        if wants_json:
            return jsonify(
                {
                    "success": False,
                    "message": f"Access blocked: {access_result['reason']}",
                    "result": result,
                    "selected_image_url": _sample_url(selected_sample),
                    "sample_images": sample_images,
                    "selected_sample": selected_sample or None,
                }
            ), 403
        return redirect(url_for("index"))
    # ── Optional custom model validation ───────────────────────────────────
    custom_model = None
    model_meta = None
    model_path = None
    if uploaded_model and uploaded_model.filename:
        custom_model, model_meta, model_error, model_path = _load_custom_model(uploaded_model)
        if model_error:
            _terminal_logger.warning(
                "MODEL_VALIDATE_FAIL user=%s reason=%s", one_line(username), one_line(model_error)
            )
            event_type = EventType.INTEGRITY_MALFORMED_CHECKPOINT
            if "architecture" in model_error.lower():
                event_type = EventType.INTEGRITY_ARCHITECTURE_MISMATCH
            elif "unsupported" in model_error.lower():
                event_type = EventType.INTEGRITY_UNSUPPORTED_ARCHITECTURE
            elif "load" in model_error.lower() or "reconstruct" in model_error.lower():
                event_type = EventType.INTEGRITY_RECONSTRUCTION_FAILURE
            emit_event(
                severity=EventSeverity.HIGH,
                event_type=event_type,
                source=EventSource.INTEGRITY,
                title="Model checkpoint validation failed",
                description=model_error,
                metadata={"checkpoint_filename": uploaded_model.filename if uploaded_model else None},
                owner=username,
            )
            decision = decide_risk(validation_error=model_error)
            result.update(
                status=decision["status"],
                risk_level=decision["risk_level"],
                decision_reason=model_error,
                rate_limit_message=rate_state["message"],
                validation_message=model_error,
                integrity=integrity,
                access_analysis=access_result,
            )
            _finalise(result)
            log_security_event(username, result)
            if wants_json:
                return jsonify(
                    {
                        "success": False,
                        "message": model_error,
                        "result": result,
                        "selected_image_url": _sample_url(selected_sample),
                        "sample_images": sample_images,
                        "selected_sample": selected_sample or None,
                    }
                ), 400
            return redirect(url_for("index"))
    # ── Save file ─────────────────────────────────────────────────────────────
    if uploaded_file and uploaded_file.filename:
        filename = one_line(uploaded_file.filename)[:200]
        suffix = ".png" if filename.lower().endswith(".png") else ".jpg"
        file_path = _user_image_dir(username) / f"{uuid.uuid4().hex}{suffix}"
        uploaded_file.save(file_path)
        selected_image_url = url_for("uploaded_file", filename=file_path.name)
    else:
        sample_path = _safe_sample(selected_sample)
        filename = sample_path.name
        file_path = _user_image_dir(username) / f"{uuid.uuid4().hex}{sample_path.suffix}"
        shutil.copy2(sample_path, file_path)
        selected_image_url = url_for("sample_image", filename=sample_path.name)

    # ── ML pipeline ───────────────────────────────────────────────────────────
    model_source = "default"
    model_type = "efficientnet-b0"
    model_name = "EfficientNet-B0"
    model_info = {
        "model_source": "default",
        "model_name": "EfficientNet-B0",
        "model_type": "EfficientNet-B0",
        "checkpoint_loaded": True,
        "class_names": _default_class_names(),
        "num_classes": 1000,
        "model_created_at": None,
        "reconstruction_status": "default_loaded",
    }
    try:
        if custom_model is not None and model_meta is not None:
            model_source = "uploaded"
            model_type = model_meta["model_type"]
            model_name = model_meta.get("model_name", model_type)
            model_info = {
                "model_source": "uploaded",
                "model_name": model_name,
                "model_type": model_type,
                "checkpoint_loaded": bool(model_meta.get("checkpoint_loaded")),
                "class_names": model_meta.get("class_names"),
                "num_classes": model_meta.get("num_classes"),
                "model_created_at": model_meta.get("created_at"),
                "reconstruction_status": "success",
            }
            _terminal_logger.info(
                "MODEL_LOAD user=%s source=uploaded name=%s type=%s classes=%s",
                one_line(username),
                one_line(model_name),
                model_type,
                model_meta.get("num_classes"),
            )
            _terminal_logger.info(
                "INFERENCE user=%s file=%s model=%s",
                one_line(username),
                one_line(filename),
                one_line(model_name),
            )
            detection = process_custom_image(
                str(file_path),
                custom_model,
                model_meta["class_names"],
                model_meta["image_size"],
                get_device(),
            )
        else:
            from Detection.ml_pipeline import process_image
            _terminal_logger.info("MODEL_LOAD user=%s source=default name=%s", one_line(username), model_name)
            _terminal_logger.info("INFERENCE user=%s file=%s", one_line(username), one_line(filename))
            detection = process_image(str(file_path))
    except Exception as exc:
        _terminal_logger.exception("ML_RUNTIME_UNAVAILABLE error=%s", exc)
        emit_event(
            severity=EventSeverity.CRITICAL,
            event_type=EventType.SYSTEM_BACKEND_FAILURE,
            source=EventSource.SYSTEM,
            title="ML runtime unavailable",
            description=f"Analysis failed ({type(exc).__name__}).",
            metadata={"model_name": model_name, "model_source": model_source},
            owner=username,
        )
        _terminal_logger.warning(
            "MODEL_FALLBACK user=%s source=%s name=%s reason=%s",
            one_line(username),
            model_source,
            one_line(model_name),
            type(exc).__name__,
        )
        decision = decide_risk(validation_error="ML runtime unavailable")
        result.update(
            status=decision["status"],
            risk_level=decision["risk_level"],
            decision_reason="ML runtime is unavailable on this machine. Frontend remains operational.",
            rate_limit_message=rate_state["message"],
            validation_message=validation_message,
            integrity=integrity,
            filename=filename,
            prediction=None,
            confidence=None,
            verdict="unknown",
            anomaly=True,
            adversarial=False,
            issues=["ml runtime unavailable"],
            detection={
                "label": "N/A",
                "confidence": None,
                "verdict": "unknown",
                "anomaly": True,
                "adversarial": False,
                "issues": ["ml runtime unavailable"],
                "top5": [],
                "top1_confidence": None,
                "top2_confidence": None,
                "margin": None,
                "normalized_entropy": None,
                "fgsm_confidence_drop": None,
                "transform_confidence_drop": None,
                "transform_instability": [],
            },
        )
        _finalise(result)
        log_security_event(username, result)
        if model_path:
            model_path.unlink(missing_ok=True)
        if wants_json:
            return jsonify(
                {
                    "success": False,
                    "message": "ML runtime unavailable",
                    "result": result,
                    "selected_image_url": selected_image_url,
                    "sample_images": sample_images,
                    "selected_sample": selected_sample or None,
                }
            ), 503
        return redirect(url_for("index"))
    finally:
        if model_path:
            model_path.unlink(missing_ok=True)

    drift_info = {
        "score": None,
        "severity": "UNAVAILABLE",
        "status": "No drift baseline available",
        "distance": None,
        "z_score": None,
        "reference": None,
        "projection": None,
    }
    try:
        baseline = _load_drift_baseline(model_meta if custom_model is not None else model_info)
        image_size = model_meta["image_size"] if custom_model is not None and model_meta else 224
        input_tensor = preprocess_image_with_size(str(file_path), image_size)
        drift_model = custom_model if custom_model is not None else load_default_model()
        drift_info = analyze_drift(drift_model, model_type, input_tensor, baseline, get_device())
    except Exception as exc:
        _terminal_logger.exception("DRIFT_FAILURE")
        emit_event(
            severity=EventSeverity.WARNING,
            event_type=EventType.DRIFT_BASELINE_LOAD_FAILURE,
            source=EventSource.DRIFT,
            title="Drift baseline load failure",
            description=f"Drift evaluation failed ({type(exc).__name__}).",
            metadata={"model_name": model_name, "model_type": model_type},
            owner=username,
        )
        drift_info = {
            "score": None,
            "severity": "UNAVAILABLE",
            "status": "Drift evaluation failed.",
            "distance": None,
            "z_score": None,
            "reference": None,
            "projection": None,
        }

    detection.update(
        drift_score=drift_info.get("score"),
        drift_severity=drift_info.get("severity"),
        drift_status=drift_info.get("status"),
        drift_distance=drift_info.get("distance"),
        drift_reference=drift_info.get("reference"),
        drift_projection=drift_info.get("projection"),
    )

    try:
        runtime_suspicion = evaluate_runtime_poison_suspicion(str(file_path))
        merge_runtime_poison_suspicion(detection, runtime_suspicion)
    except Exception as exc:
        _terminal_logger.exception("RUNTIME_POISON_SUSPICION_FAILURE error=%s", exc)
        merge_runtime_poison_suspicion(
            detection,
            {
                "runtime_poison_suspicion": False,
                "runtime_poison_probability": None,
                "runtime_poison_severity": "UNAVAILABLE",
                "runtime_poison_status": "Runtime suspicion analysis unavailable.",
                "runtime_poison_available": False,
            },
        )

    if drift_info.get("score") is not None:
        projection = drift_info.get("projection") or (None, None)
        record_drift_event(
            {
                "owner": username,
                "model_name": model_name,
                "model_type": model_type,
                "score": drift_info.get("score"),
                "severity": drift_info.get("severity"),
                "status": drift_info.get("status"),
                "distance": drift_info.get("distance"),
                "reference": drift_info.get("reference"),
                "projection_x": projection[0],
                "projection_y": projection[1],
                "filename": filename,
            }
        )

    decision = decide_risk(ml_result=detection)

    _terminal_logger.info(
        "DECISION user=%s verdict=%s risk=%s action=%s label=%s conf=%.2f",
        one_line(username),
        detection["verdict"],
        decision["risk"],
        decision["action"],
        one_line(detection["label"]),
        detection["confidence"],
    )

    result.update(
        status=decision["status"],
        risk_level=decision["risk_level"],
        decision_reason=f"Risk score: {decision['risk']:.3f}",
        risk_breakdown=decision["breakdown"],
        rate_limit_message=rate_state["message"],
        validation_message=validation_message,
        integrity=integrity,
        filename=filename,
        model_type=model_info.get("model_type"),
        model_source=model_info.get("model_source"),
        model_name=model_info.get("model_name"),
        checkpoint_loaded=model_info.get("checkpoint_loaded"),
        class_names=model_info.get("class_names"),
        num_classes=model_info.get("num_classes"),
        model_created_at=model_info.get("model_created_at"),
        reconstruction_status=model_info.get("reconstruction_status"),
        prediction=detection["label"] if decision["status"] != "blocked" else None,
        confidence=detection["confidence"] if decision["status"] != "blocked" else None,
        verdict=detection["verdict"],
        anomaly=detection["anomaly"],
        adversarial=detection["adversarial"],
        adversarial_available=detection["adversarial_available"],
        issues=detection["issues"],
        drift_score=detection.get("drift_score"),
        drift_severity=detection.get("drift_severity"),
        drift_status=detection.get("drift_status"),
        drift_distance=detection.get("drift_distance"),
        drift_reference=detection.get("drift_reference"),
        drift_projection=detection.get("drift_projection"),
        runtime_poison_suspicion=detection.get("runtime_poison_suspicion"),
        runtime_poison_probability=detection.get("runtime_poison_probability"),
        runtime_poison_severity=detection.get("runtime_poison_severity"),
        runtime_poison_status=detection.get("runtime_poison_status"),
        runtime_poison_available=detection.get("runtime_poison_available"),
        detection=detection,
        access_analysis=access_result,
    )
    _finalise(result)
    log_security_event(username, result)
    if wants_json:
        return jsonify(
            {
                "success": True,
                "message": "Analysis completed.",
                "result": result,
                "selected_image_url": selected_image_url,
                "sample_images": sample_images,
                "selected_sample": selected_sample or None,
            }
        )
    return redirect(url_for("index"))


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    username = session.get("user")
    if not username:
        abort(401)
    # Only the caller's own folder is ever searched, so another user's image,
    # a dataset or a model gives the same 404 as a file that does not exist.
    response = send_from_directory(_user_image_dir(username), filename)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/sample-images/<path:filename>")
def sample_image(filename):
    return send_from_directory(str(IMAGE_DIR), filename)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _user_image_dir(username: str) -> Path:
    """Return the folder that holds one user's analysed images."""
    owner = hashlib.sha256(username.encode("utf-8")).hexdigest()
    folder = Path(app.config["UPLOAD_FOLDER"]) / "images" / owner
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def list_sample_images() -> list:
    return [
        {"name": p.name, "url": url_for("sample_image", filename=p.name)} for p in _sample_paths()
    ]


def _sample_paths() -> list[Path]:
    allowed = {".jpg", ".jpeg", ".png"}
    return [p for p in sorted(IMAGE_DIR.iterdir()) if p.is_file() and p.suffix.lower() in allowed]


def _safe_sample(filename: str):
    """Find a sample by its name. User text never becomes part of a path."""
    return next((p for p in _sample_paths() if p.name == filename), None)


def _sample_url(selected_sample: str):
    path = _safe_sample(selected_sample)
    return url_for("sample_image", filename=path.name) if path else None


def _default_class_names() -> list[str] | None:
    try:
        from torchvision.models import EfficientNet_B0_Weights
        return list(EfficientNet_B0_Weights.DEFAULT.meta.get("categories", []))
    except Exception:
        return None


def _load_drift_baseline(model_meta: dict | None) -> dict | None:
    if not model_meta:
        return None
    baseline = model_meta.get("drift_baseline")
    if isinstance(baseline, dict):
        return baseline
    path = model_meta.get("drift_baseline_path")
    if path:
        # The path comes from an uploaded file, so take only the name from it.
        return load_baseline(DRIFT_BASELINE_DIR / PureWindowsPath(str(path)).name)
    return None


def _load_custom_model(uploaded_model):
    if not uploaded_model or not uploaded_model.filename:
        return None, None, None, None

    filename = secure_filename(uploaded_model.filename)
    if not filename.lower().endswith((".pt", ".pth")):
        return None, None, "Only .pt checkpoints are supported.", None

    model_path = MODEL_UPLOAD_DIR / f"{uuid.uuid4().hex}.pt"
    uploaded_model.save(model_path)

    if model_path.stat().st_size > MAX_MODEL_UPLOAD_BYTES:
        model_path.unlink(missing_ok=True)
        return None, None, "Model file exceeds upload limit.", None

    device = get_device()
    ok, message, checkpoint = safe_load_checkpoint(model_path, device)
    if not ok:
        model_path.unlink(missing_ok=True)
        return None, None, message, None

    try:
        model, meta = load_model_from_checkpoint(checkpoint, device)
    except Exception:
        _terminal_logger.exception("MODEL_LOAD failed")
        model_path.unlink(missing_ok=True)
        return None, None, "Failed to load model: its weights do not fit its model type.", None

    meta["model_name"] = filename
    meta["checkpoint_loaded"] = True
    return model, meta, None, model_path

def _access_risk_level(risk: float) -> str:
    if risk <= 0.35:
        return "LOW"
    elif risk <= 0.65:
        return "MEDIUM"
    return "HIGH"

def _finalise(result: dict) -> None:
    result["pipeline_steps"] = _build_pipeline(result)
    result["audit_log"] = _build_audit(result)
    result["verdict_style"] = {"allowed": "allow", "allowed_with_warning": "warn", "blocked": "block"}.get(
        result.get("status"), "warn"
    )


# ── Pipeline builder (unchanged logic, same data fed to new template) ─────────

def _build_pipeline(result: dict) -> list:
    detection = result.get("detection") or {}
    status = result.get("status")
    failure_stage = _failure_stage(result)
    access = result.get("access_analysis") or {}

    step_order = ["auth", "rate", "validate", "preprocess", "integrity", "access", "predict", "anomaly", "adversarial", "drift", "decision"]

    steps = [
        {
            "id": "auth", "number": "1", "title": "Authentication", "label": "Identity Check",
            "body": "User session was verified before request processing started.",
            "details": [{"label": "User", "value": result.get("username", "Guest")}, {"label": "Session", "value": "Authenticated"}],
        },
        {
            "id": "rate", "number": "2", "title": "Rate Limiting", "label": "Flood Protection",
            "body": "The request was checked against the per-user throttling policy.",
            "details": [{"label": "Policy", "value": "5 req / 60 sec"}, {"label": "Result", "value": result.get("rate_limit_message", "Not evaluated")}],
        },
        {
            "id": "validate", "number": "3", "title": "Input Validation", "label": "File Safety Check",
            "body": result.get("validation_message", "Uploaded image passed format, size, and readability checks."),
            "details": [{"label": "Formats", "value": "JPG, JPEG, PNG"}, {"label": "Max Size", "value": "5 MB"}],
        },
        {
            "id": "preprocess", "number": "4", "title": "Preprocessing", "label": "Image Preparation",
            "body": "Image converted to RGB and transformed into a model-ready tensor.",
            "details": [
                {"label": "Color", "value": "RGB"},
                {"label": "Transform", "value": f"{result.get('model_name', 'EfficientNet-B0')} default"},
            ],
        },
        {
            "id": "integrity", "number": "5", "title": "Model Integrity", "label": "Fingerprint Verify",
            "body": "Protected source files and model weights hashed and compared against stored fingerprints.",
            "details": [{"label": "Config", "value": "config/integrity.json"}, {"label": "Result", "value": (result.get("integrity") or {}).get("message", "Not evaluated")}],
        },
        # ── NEW: Access Analysis pipeline step ────────────────────────────
        {
            "id": "access", "number": "6", "title": "Access Analysis", "label": "Behaviour Check",
            "body": access.get("reason", "Behavioural access analysis completed."),
            "details": [
                {"label": "Access Risk",  "value": f"{access.get('final_risk', 0):.3f}"},
                {"label": "Frequency",    "value": f"{(access.get('breakdown') or {}).get('frequency_risk', 0):.3f}"},
                {"label": "Timing",       "value": f"{(access.get('breakdown') or {}).get('timing_risk', 0):.3f}"},
                {"label": "Repetition",   "value": f"{(access.get('breakdown') or {}).get('repetition_risk', 0):.3f}"},
                {"label": "Hist. Avg",    "value": f"{access.get('historical_avg'):.3f}" if access.get("historical_avg") is not None else "N/A"},
                {"label": "Decision",     "value": access.get("decision", "N/A")},
            ],
        },
        {
            "id": "predict", "number": "6", "title": "AI Prediction", "label": "Model Inference",
            "body": "Classifier generated ranked labels for the input image.",
            "details": [
                {"label": "Model", "value": result.get("model_name", "EfficientNet-B0")},
                {"label": "Source", "value": result.get("model_source", "default").title()},
                {"label": "Top Label", "value": detection.get("label", "N/A")},
                {"label": "Confidence", "value": _pct(detection.get("confidence"))},
            ],
            "top5": detection.get("top5", []),
        },
        {
            "id": "anomaly", "number": "7", "title": "Anomaly Detection", "label": "Statistical Check",
            "body": _join_reasons(detection.get("issues", []), "Confidence distribution within expected bounds.", {"low top-1 confidence", "high prediction uncertainty", "small gap between top predictions"}),
            "details": [
                {"label": "Top-1", "value": _pct(detection.get("top1_confidence"))},
                {"label": "Top-2", "value": _pct(detection.get("top2_confidence"))},
                {"label": "Margin", "value": _dec(detection.get("margin"))},
                {"label": "Norm Entropy", "value": _dec(detection.get("normalized_entropy"))},
            ],
        },
        {
            "id": "adversarial", "number": "8", "title": "Adversarial Detection", "label": "Attack Probe",
            "body": _join_reasons(detection.get("issues", []), "No sign of alterations.", PHOTO_REASONS),
            "details": [
                {"label": "Alteration Score", "value": _dec(detection.get("adversarial_score"))},
                {"label": "Sticker Score", "value": _dec(detection.get("sticker_score"))},
            ],
        },
        {
            "id": "drift", "number": "9", "title": "Drift Detection", "label": "Distribution Shift",
            "body": detection.get("drift_status", "No drift baseline available."),
            "details": [
                {"label": "Severity", "value": detection.get("drift_severity", "UNAVAILABLE")},
                {"label": "Score", "value": _dec(detection.get("drift_score"))},
                {"label": "Distance", "value": _dec(detection.get("drift_distance"))},
                {"label": "Reference", "value": detection.get("drift_reference") or "N/A"},
            ],
        },
        {
            "id": "decision", "number": "10", "title": "Risk Decision", "label": "Final Verdict",
            "body": result.get("decision_reason", "No decision recorded."),
            "details": [
                {"label": "System Status", "value": (status or "unknown").replace("_", " ").title()},
                {"label": "Risk Level", "value": result.get("risk_level", "N/A")},
                {"label": "ML Verdict", "value": result.get("verdict", "N/A").title()},
            ],
        },
    ]

    for step in steps:
        step.setdefault("top5", [])
        step["status"] = "pass"
        step["badge"] = "PASS"

        if failure_stage:
            fi = step_order.index(failure_stage)
            ci = step_order.index(step["id"])
            if ci > fi:
                step["status"] = "pending"
                step["badge"] = "SKIPPED"
                continue
            if step["id"] == failure_stage:
                step["status"] = "fail"
                step["badge"] = "BLOCKED"
                continue

        if step["id"] == "anomaly":
            if detection.get("anomaly"):
                step["status"] = "warn"
                step["badge"] = "WARN"
        elif step["id"] == "adversarial":
            if detection.get("adversarial"):
                step["status"] = "fail"
                step["badge"] = "ADVERSARIAL"
            elif detection and not detection.get("adversarial_available"):
                step["status"] = "warn"
                step["badge"] = "NOT CHECKED"
        elif step["id"] == "decision":
            if status == "allowed":
                step["badge"] = "ALLOW"
            elif status == "allowed_with_warning":
                step["status"] = "warn"
                step["badge"] = "WARN"
            elif status == "blocked":
                step["status"] = "fail"
                step["badge"] = "BLOCK"

    return steps


def _build_audit(result: dict) -> list:
    access = result.get("access_analysis") or {}
    logs = [
        {"stage": "AUTH", "decision": "pass", "message": f'User "{result.get("username", "unknown")}" authenticated.'},
        {"stage": "RATE", "decision": "pass", "message": result.get("rate_limit_message", "Rate check completed.")},
    ]
    if result.get("validation_message"):
        logs.append({"stage": "VALIDATE", "decision": "pass", "message": result["validation_message"]})

    integrity = result.get("integrity")
    if integrity:
        logs.append({
            "stage": "INTEGRITY",
            "decision": "pass" if integrity.get("ok") else "fail",
            "message": integrity.get("message", "Integrity check completed."),
        })

    # ── Access Analysis audit entry ───────────────────────────────────────────
    if access:
        _dec_map = {"ALLOW": "pass", "MONITOR": "warn", "BLOCK": "fail"}
        logs.append({
            "stage":    "ACCESS",
            "decision": _dec_map.get(access.get("decision", "ALLOW"), "pass"),
            "message":  (
                f"{access.get('reason', 'Access analysis completed.')} "
                f"(risk={access.get('final_risk', 0):.3f})"
            ),
        })
    
    det = result.get("detection")
    if det:
        logs.append({"stage": "PREDICT", "decision": "pass", "message": f'"{det.get("label", "?")}" at {_pct(det.get("confidence"))}.'})
        logs.append({
            "stage": "ANOMALY",
            "decision": "warn" if det.get("anomaly") else "pass",
            "message": "Suspicious confidence profile detected." if det.get("anomaly") else "Confidence profile normal.",
        })
        if det.get("adversarial"):
            decision, message = "fail", "The photo may have been altered to fool the model."
        elif det.get("adversarial_available"):
            decision, message = "pass", "No sign of alterations."
        else:
            decision, message = "warn", "The photo was not checked for alterations."
        logs.append({"stage": "ADVERSARIAL", "decision": decision, "message": message})

    final = {"allowed": "pass", "allowed_with_warning": "warn", "blocked": "fail"}.get(result.get("status"), "warn")
    logs.append({"stage": "DECISION", "decision": final, "message": result.get("decision_reason", "Decision completed.")})
    return logs


def _failure_stage(result: dict):
    if result.get("status") != "blocked":
        return None
    reason = (result.get("decision_reason") or "").lower()
    integrity = result.get("integrity") or {}
    detection = result.get("detection") or {}
    access = result.get("access_analysis") or {}

    if not integrity.get("ok", True):
        return "integrity"
    if any(k in reason for k in ("rate limit", "cooldown", "too many", "burst", "bot")):
        return "rate"
    if result.get("validation_message") and result.get("decision_reason") == result.get("validation_message"):
        return "validate"
    if access.get("decision") == "BLOCK":
        return "access"
    if detection.get("adversarial"):
        return "adversarial"
    return "decision"


def _pct(v):
    return f"{v * 100:.2f}%" if v is not None else "N/A"


def _dec(v):
    return f"{v:.3f}" if v is not None else "N/A"


def _join_reasons(reasons, fallback, allowed):
    filtered = [r for r in reasons if r in allowed]
    return "; ".join(filtered) if filtered else fallback


@app.errorhandler(413)
def _too_large(_e):
    if _wants_json():
        return jsonify({"success": False, "message": "The upload is too large."}), 413
    return redirect(url_for("index"))


@app.errorhandler(UserStoreError)
def _accounts_unavailable(exc):
    """Refuse everyone instead of treating a damaged file as an empty one."""
    _terminal_logger.error("%s", exc)
    return jsonify({"success": False, "message": "Accounts are unavailable. Ask the administrator."}), 503


if __name__ == "__main__":
    HOST = "127.0.0.1"
    PORT = int(os.environ.get("PORT", 5000))
    _startup_banner(HOST, PORT)
    # Suppress werkzeug's own request logger to avoid duplicate lines
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    # The debugger can run code from the browser, so it is opt-in.
    app.run(host=HOST, port=PORT, debug=os.environ.get("FLASK_DEBUG") == "1")

"""Request parsing and validation.

Written as plain functions instead of a schema library so the exact rules are
visible in one place. Anything that fails here is a 4xx and never reaches the
database.
"""

import hashlib
import json
from dataclasses import dataclass

MAX_BODY_BYTES = 256 * 1024
MAX_REVISION = 2**63 - 1  # stored as bigint

EVENT_FIELDS = {"event_id", "document_id", "revision", "operation", "supplier", "visibility", "excerpt"}
CONTENT_FIELDS = ("supplier", "visibility", "excerpt")
VISIBILITIES = ("operations", "finance")

SUPPORTED_QUESTION = "what are the payment terms?"


class ValidationFailed(Exception):
    def __init__(self, message: str, status_code: int = 422, code: str = "invalid_request"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def _reject_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValidationFailed(f"duplicate JSON key: {key}", 400, "malformed_json")
        obj[key] = value
    return obj


def _reject_constant(name):
    raise ValidationFailed(f"unsupported JSON value: {name}", 400, "malformed_json")


def parse_json_object(raw: bytes) -> dict:
    if len(raw) > MAX_BODY_BYTES:
        raise ValidationFailed("request body too large", 413, "body_too_large")
    try:
        text = raw.decode("utf-8")
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_constant)
    except ValidationFailed:
        raise
    except (UnicodeDecodeError, ValueError):
        raise ValidationFailed("body is not valid JSON", 400, "malformed_json")
    if not isinstance(data, dict):
        raise ValidationFailed("body must be a JSON object", 400, "malformed_json")
    return data


def canonical_json(value) -> str:
    # Key order is irrelevant for retries, so sort keys before hashing.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_supplier(name: str) -> str:
    """Key used for supplier matching, both at ingest and at query time."""
    return name.strip().casefold()


def _non_blank_string(data: dict, field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailed(f"{field} must be a non-empty string")
    return value


@dataclass(frozen=True)
class FeedEvent:
    event_id: str
    document_id: str
    revision: int
    operation: str
    supplier: str | None
    visibility: str | None
    excerpt: str | None
    payload: dict

    @property
    def payload_sha256(self) -> str:
        return sha256_hex(canonical_json(self.payload))

    @property
    def business_fields(self) -> dict:
        fields = {"operation": self.operation}
        if self.operation == "upsert":
            fields.update(supplier=self.supplier, visibility=self.visibility, excerpt=self.excerpt)
        return fields

    @property
    def business_sha256(self) -> str:
        return sha256_hex(canonical_json(self.business_fields))


def validate_event(data: dict) -> FeedEvent:
    unknown = set(data) - EVENT_FIELDS
    if unknown:
        raise ValidationFailed(f"unknown fields: {', '.join(sorted(unknown))}")

    event_id = _non_blank_string(data, "event_id")
    document_id = _non_blank_string(data, "document_id")

    revision = data.get("revision")
    # bool is a subclass of int in Python, so check the exact type.
    if type(revision) is not int or revision < 1 or revision > MAX_REVISION:
        raise ValidationFailed("revision must be a positive integer")

    operation = data.get("operation")
    if operation not in ("upsert", "withdraw"):
        raise ValidationFailed("operation must be 'upsert' or 'withdraw'")

    if operation == "withdraw":
        present = [f for f in CONTENT_FIELDS if f in data]
        if present:
            raise ValidationFailed(f"withdraw must not include: {', '.join(present)}")
        supplier = visibility = excerpt = None
    else:
        missing = [f for f in CONTENT_FIELDS if f not in data]
        if missing:
            raise ValidationFailed(f"upsert requires: {', '.join(missing)}")
        supplier = _non_blank_string(data, "supplier")
        visibility = data["visibility"]
        if visibility not in VISIBILITIES:
            raise ValidationFailed("visibility must be 'operations' or 'finance'")
        excerpt = data["excerpt"]
        if not isinstance(excerpt, str):
            raise ValidationFailed("excerpt must be a string")

    return FeedEvent(
        event_id=event_id,
        document_id=document_id,
        revision=revision,
        operation=operation,
        supplier=supplier,
        visibility=visibility,
        excerpt=excerpt,
        payload=data,
    )


@dataclass(frozen=True)
class AnswerRequest:
    supplier: str
    question: str


def validate_answer_request(data: dict) -> AnswerRequest:
    unknown = set(data) - {"supplier", "question"}
    if unknown:
        raise ValidationFailed(f"unknown fields: {', '.join(sorted(unknown))}")
    supplier = _non_blank_string(data, "supplier")
    question = data.get("question")
    if not isinstance(question, str):
        raise ValidationFailed("question must be a string")
    if question.strip().lower() != SUPPORTED_QUESTION:
        raise ValidationFailed(
            "only 'What are the payment terms?' is supported in this pilot",
            400,
            "unsupported_question",
        )
    return AnswerRequest(supplier=supplier.strip(), question=question)

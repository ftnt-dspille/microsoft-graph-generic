"""Pydantic models for every operation: the input a playbook sends and the output it gets back.

``OPERATION_MODELS`` maps each operation to ``(InputModel, OutputModel)``. The connector still
returns plain dicts; these models are the contract. Tests validate the live-captured success
fixtures against the output model, and the coverage gate fails when an operation has no entry.
Output models allow extra keys so a Graph field added later does not break a playbook.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


# --- inputs -------------------------------------------------------------------

class NoInput(_Model):
    """Operations that take no parameters (the platform still sends an empty object)."""


class GraphRequestInput(_Model):
    url: str = Field(min_length=1, description="Graph path such as /v1.0/users; full URLs are refused.")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    query_params: Optional[dict[str, Any]] = None
    request_body: Optional[Any] = None
    extra_headers: Optional[dict[str, str]] = None
    paginate: bool = False
    max_pages: int = Field(default=10, ge=1, le=100)
    download: bool = False
    api_version: Optional[Literal["v1.0", "beta"]] = None


class GraphBatchInput(_Model):
    requests: list[dict[str, Any]] = Field(min_length=1, max_length=20)
    api_version: Optional[Literal["v1.0", "beta"]] = None


class CompleteDeviceLoginInput(_Model):
    wait_seconds: int = Field(default=120, ge=5, le=600)


class CompleteAuthLoginInput(_Model):
    redirected_url: Optional[str] = None
    code: Optional[str] = None


# --- outputs ------------------------------------------------------------------

class HealthOutput(_Model):
    connected: bool
    graph_host: str
    api_version: str
    auth_method: str
    scopes: list[str] = []


class GraphResponse(_Model):
    """Result of a Graph request: a JSON response, a paginated merge, a download or raw text."""
    status_code: Optional[int] = None  # absent on a paginated merge
    response: Optional[Any] = None
    items: Optional[list[Any]] = None
    count: Optional[int] = None
    pages: Optional[int] = None
    response_text: Optional[str] = None
    content_base64: Optional[str] = None
    content_type: Optional[str] = None
    size: Optional[int] = None


class BatchItem(_Model):
    id: str
    status: int
    headers: dict[str, Any] = {}
    body: Optional[Any] = None


class GraphBatchOutput(_Model):
    status_code: int
    responses: list[BatchItem]
    total: int
    failed_count: int
    failed_ids: list[str] = []


class DeviceLoginStart(_Model):
    user_code: str
    verification_uri: str
    expires_in: int
    message: str
    scopes: list[str] = []


class AuthCodeUrl(_Model):
    authorization_url: str
    redirect_uri: str
    instructions: str


class LoginResult(_Model):
    signed_in: bool
    username: Optional[str] = None
    scopes: Optional[str] = None
    expires_on: Optional[int] = None


OPERATION_MODELS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "health_check": (NoInput, HealthOutput),
    "execute_graph_request": (GraphRequestInput, GraphResponse),
    "execute_api_request": (GraphRequestInput, GraphResponse),
    "graph_batch": (GraphBatchInput, GraphBatchOutput),
    "start_device_login": (NoInput, DeviceLoginStart),
    "complete_device_login": (CompleteDeviceLoginInput, LoginResult),
    "get_auth_code_url": (NoInput, AuthCodeUrl),
    "complete_auth_login": (CompleteAuthLoginInput, LoginResult),
}

//! Inter-Process Communication (IPC) bridge for native backend requests.
//!
//! Exposes the single narrow Tauri command `backend_request` which accepts
//! a raw `tauri::ipc::Request<'_>` to prevent macro argument deserialization errors
//! from echoing sensitive inputs. All parsing, validation, origin checks, and
//! authentication pairing are verified defensively before network execution.

use serde::{Deserialize, Serialize};

use crate::backend_http::{
    BackendHttpAuth, BackendHttpClient, BackendHttpError, BackendHttpResponse,
};
use crate::backend_operation::{BackendOperation, Direction, EdgeType, NeighborhoodQuery};
use crate::backend_origin::BackendOrigin;

/// Managed client state held by the Tauri application.
pub(crate) type BackendClientState = Result<BackendHttpClient, BackendHttpError>;

/// Strict DTO for the top-level IPC payload.
///
/// Disallows all unknown fields and borrows string slices directly from the
/// parsed JSON `Value` to prevent copying or materializing untrusted inputs.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct BackendIpcRequestDto<'a> {
    origin: &'a str,
    operation: OperationDto<'a>,
    auth: AuthDto<'a>,
}

/// Allowed operation variants available through native backend IPC.
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum OperationDto<'a> {
    Health {},
    Login {},
    Me {},
    Logout {},
    ConceptCatalog {
        #[serde(default)]
        limit: Option<u16>,
        #[serde(default)]
        cursor: Option<&'a str>,
    },
    ConceptDetail {
        id: &'a str,
    },
    ConceptNeighborhood {
        id: &'a str,
        #[serde(default)]
        direction: Option<DirectionDto>,
        #[serde(default)]
        edge_types: Option<Vec<EdgeTypeDto>>,
        #[serde(default)]
        max_depth: Option<u8>,
        #[serde(default)]
        max_nodes: Option<u16>,
        #[serde(default)]
        max_edges: Option<u16>,
    },
    LearnerDimensions {
        id: &'a str,
    },
    LessonPlanCatalog {
        #[serde(default)]
        limit: Option<u16>,
        #[serde(default)]
        cursor: Option<&'a str>,
    },
    LessonPlanSubgraph {
        id: &'a str,
        #[serde(default)]
        max_nodes: Option<u16>,
        #[serde(default)]
        max_edges: Option<u16>,
    },
    DocumentMetadata {
        id: &'a str,
    },
    DocumentContent {
        id: &'a str,
    },
}

#[derive(Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum DirectionDto {
    Predecessors,
    Successors,
}

impl From<DirectionDto> for Direction {
    fn from(dto: DirectionDto) -> Self {
        match dto {
            DirectionDto::Predecessors => Direction::Predecessors,
            DirectionDto::Successors => Direction::Successors,
        }
    }
}

#[derive(Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum EdgeTypeDto {
    PrerequisiteOf,
    Implies,
    DerivedFrom,
    Generalizes,
    AnalogousTo,
    AppliedIn,
}

impl From<EdgeTypeDto> for EdgeType {
    fn from(dto: EdgeTypeDto) -> Self {
        match dto {
            EdgeTypeDto::PrerequisiteOf => EdgeType::PrerequisiteOf,
            EdgeTypeDto::Implies => EdgeType::Implies,
            EdgeTypeDto::DerivedFrom => EdgeType::DerivedFrom,
            EdgeTypeDto::Generalizes => EdgeType::Generalizes,
            EdgeTypeDto::AnalogousTo => EdgeType::AnalogousTo,
            EdgeTypeDto::AppliedIn => EdgeType::AppliedIn,
        }
    }
}

/// Strict authentication DTO.
///
/// Intentionally does not derive `Serialize`, `Debug`, or `Clone` to prevent
/// credentials from ever being formatted or serialized.
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum AuthDto<'a> {
    None {},
    Login {
        username: &'a str,
        password: &'a str,
    },
    Bearer {
        token: &'a str,
    },
}

impl<'a> AuthDto<'a> {
    fn into_backend_auth(self) -> BackendHttpAuth<'a> {
        match self {
            Self::None {} => BackendHttpAuth::None,
            Self::Login { username, password } => BackendHttpAuth::Login { username, password },
            Self::Bearer { token } => BackendHttpAuth::Bearer(token),
        }
    }
}

/// Structured IPC error response rejected to the frontend.
///
/// Always exposes explicit null for absent metadata (`status`, `retry_after_seconds`).
#[derive(Serialize, Debug, PartialEq, Eq)]
pub(crate) struct BackendIpcError {
    pub(crate) code: &'static str,
    pub(crate) status: Option<u16>,
    pub(crate) retry_after_seconds: Option<u16>,
}

impl BackendIpcError {
    pub(crate) const fn invalid_request() -> Self {
        Self {
            code: "invalid_request",
            status: None,
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn client_unavailable() -> Self {
        Self {
            code: "client_unavailable",
            status: None,
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn timeout() -> Self {
        Self {
            code: "timeout",
            status: None,
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn network() -> Self {
        Self {
            code: "network",
            status: None,
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn protocol() -> Self {
        Self {
            code: "protocol",
            status: None,
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn unauthorized() -> Self {
        Self {
            code: "unauthorized",
            status: Some(401),
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn rate_limited(retry_after_seconds: Option<u16>) -> Self {
        Self {
            code: "rate_limited",
            status: Some(429),
            retry_after_seconds,
        }
    }

    pub(crate) const fn unavailable() -> Self {
        Self {
            code: "unavailable",
            status: Some(503),
            retry_after_seconds: None,
        }
    }

    pub(crate) const fn http_status(status: u16) -> Self {
        Self {
            code: "http_status",
            status: Some(status),
            retry_after_seconds: None,
        }
    }
}

impl std::fmt::Display for BackendIpcError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "backend ipc error: {}", self.code)
    }
}

impl std::error::Error for BackendIpcError {}

impl From<BackendHttpError> for BackendIpcError {
    fn from(err: BackendHttpError) -> Self {
        match err {
            BackendHttpError::InvalidRequest => Self::invalid_request(),
            BackendHttpError::ClientUnavailable => Self::client_unavailable(),
            BackendHttpError::Timeout => Self::timeout(),
            BackendHttpError::Network => Self::network(),
            BackendHttpError::Protocol => Self::protocol(),
            BackendHttpError::Unauthorized => Self::unauthorized(),
            BackendHttpError::RateLimited(retry) => Self::rate_limited(retry),
            BackendHttpError::Unavailable => Self::unavailable(),
            BackendHttpError::HttpStatus(code) => Self::http_status(code),
        }
    }
}

/// Structured successful IPC response returned to the frontend.
#[derive(Serialize, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub(crate) enum BackendIpcResponse {
    Json {
        value: serde_json::Value,
    },
    Bytes {
        content_type: &'static str,
        bytes: Vec<u8>,
    },
    NoContent,
}

impl std::fmt::Debug for BackendIpcResponse {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Json { value } => f.debug_struct("Json").field("value", value).finish(),
            Self::Bytes {
                content_type,
                bytes,
            } => f
                .debug_struct("Bytes")
                .field("content_type", content_type)
                .field("length", &bytes.len())
                .finish(),
            Self::NoContent => f.write_str("NoContent"),
        }
    }
}

/// Validate field bounds on the borrowed `serde_json::Value` before copying or materializing.
fn validate_value_bounds(val: &serde_json::Value) -> Result<(), BackendIpcError> {
    if let Some(origin) = val.get("origin").and_then(|v| v.as_str()) {
        if origin.len() > 2048 {
            return Err(BackendIpcError::invalid_request());
        }
    }
    if let Some(op) = val.get("operation").and_then(|v| v.as_object()) {
        if let Some(id) = op.get("id").and_then(|v| v.as_str()) {
            if id.len() > 36 {
                return Err(BackendIpcError::invalid_request());
            }
        }
        if let Some(cursor) = op.get("cursor").and_then(|v| v.as_str()) {
            if cursor.len() > 25 {
                return Err(BackendIpcError::invalid_request());
            }
        }
        if let Some(arr) = op.get("edge_types").and_then(|v| v.as_array()) {
            if arr.len() > 6 {
                return Err(BackendIpcError::invalid_request());
            }
        }
    }
    if let Some(auth) = val.get("auth").and_then(|v| v.as_object()) {
        if let Some(username) = auth.get("username").and_then(|v| v.as_str()) {
            if username.len() > 64 {
                return Err(BackendIpcError::invalid_request());
            }
        }
        if let Some(password) = auth.get("password").and_then(|v| v.as_str()) {
            if password.len() > 1024 {
                return Err(BackendIpcError::invalid_request());
            }
        }
        if let Some(token) = auth.get("token").and_then(|v| v.as_str()) {
            if token.len() > 128 {
                return Err(BackendIpcError::invalid_request());
            }
        }
    }
    Ok(())
}

/// Core request processing logic taking a borrowed `InvokeBody` and `BackendHttpClient`.
pub(crate) async fn handle_backend_request(
    body: &tauri::ipc::InvokeBody,
    client: &BackendHttpClient,
) -> Result<BackendIpcResponse, BackendIpcError> {
    let val = match body {
        tauri::ipc::InvokeBody::Json(val) => val,
        tauri::ipc::InvokeBody::Raw(_) => return Err(BackendIpcError::invalid_request()),
    };

    if !val.is_object() {
        return Err(BackendIpcError::invalid_request());
    }

    validate_value_bounds(val)?;

    let req_dto =
        BackendIpcRequestDto::deserialize(val).map_err(|_| BackendIpcError::invalid_request())?;

    let origin =
        BackendOrigin::parse(req_dto.origin).map_err(|_| BackendIpcError::invalid_request())?;

    let edge_types_mapped: Option<Vec<EdgeType>> = match &req_dto.operation {
        OperationDto::ConceptNeighborhood { edge_types, .. } => edge_types
            .as_ref()
            .map(|vec| vec.iter().copied().map(Into::into).collect()),
        _ => None,
    };

    let operation = match req_dto.operation {
        OperationDto::Health {} => BackendOperation::Health,
        OperationDto::Login {} => BackendOperation::Login,
        OperationDto::Me {} => BackendOperation::Me,
        OperationDto::Logout {} => BackendOperation::Logout,
        OperationDto::ConceptCatalog { limit, cursor } => {
            BackendOperation::ConceptCatalog { limit, cursor }
        }
        OperationDto::ConceptDetail { id } => BackendOperation::ConceptDetail { id },
        OperationDto::ConceptNeighborhood {
            id,
            direction,
            max_depth,
            max_nodes,
            max_edges,
            ..
        } => {
            let query = NeighborhoodQuery {
                direction: direction.map(Into::into),
                edge_types: edge_types_mapped.as_deref(),
                max_depth,
                max_nodes,
                max_edges,
            };
            BackendOperation::ConceptNeighborhood { id, query }
        }
        OperationDto::LearnerDimensions { id } => BackendOperation::LearnerDimensions { id },
        OperationDto::LessonPlanCatalog { limit, cursor } => {
            BackendOperation::LessonPlanCatalog { limit, cursor }
        }
        OperationDto::LessonPlanSubgraph {
            id,
            max_nodes,
            max_edges,
        } => BackendOperation::LessonPlanSubgraph {
            id,
            max_nodes,
            max_edges,
        },
        OperationDto::DocumentMetadata { id } => BackendOperation::DocumentMetadata { id },
        OperationDto::DocumentContent { id } => BackendOperation::DocumentContent { id },
    };

    let auth = req_dto.auth.into_backend_auth();

    let res = client
        .execute(&origin, &operation, auth)
        .await
        .map_err(BackendIpcError::from)?;

    let response = match res {
        BackendHttpResponse::Json(value) => BackendIpcResponse::Json { value },
        BackendHttpResponse::Bytes {
            content_type,
            bytes,
        } => BackendIpcResponse::Bytes {
            content_type,
            bytes,
        },
        BackendHttpResponse::NoContent => BackendIpcResponse::NoContent,
    };

    Ok(response)
}

/// The sole exposed Tauri command for backend communication.
#[tauri::command]
pub(crate) async fn backend_request(
    request: tauri::ipc::Request<'_>,
    state: tauri::State<'_, BackendClientState>,
) -> Result<BackendIpcResponse, BackendIpcError> {
    let client = match state.inner() {
        Ok(client) => client,
        Err(_) => return Err(BackendIpcError::client_unavailable()),
    };
    handle_backend_request(request.body(), client).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    const VALID_UUID: &str = "018f3a5b-7c8d-7e9f-8a1b-2c3d4e5f6a7b";
    const VALID_CURSOR: &str = "v1.AAAAAAAAAAAAAAAAAAAAAA";
    const VALID_ORIGIN: &str = "http://localhost:8000";
    const VALID_TOKEN: &str = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOP123";

    #[test]
    fn test_all_supported_operations_accepted_by_dto() {
        let cases = vec![
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "health" },
                    "auth": { "kind": "none" }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "login" },
                    "auth": { "kind": "login", "username": "valid_user", "password": "valid_password_123" }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "me" },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "logout" },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "concept_catalog", "limit": 50, "cursor": VALID_CURSOR },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "concept_catalog", "limit": null, "cursor": null },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "concept_detail", "id": VALID_UUID },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": {
                        "kind": "concept_neighborhood",
                        "id": VALID_UUID,
                        "direction": "successors",
                        "edge_types": ["prerequisite_of", "implies"],
                        "max_depth": 3,
                        "max_nodes": 20,
                        "max_edges": 50
                    },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "learner_dimensions", "id": VALID_UUID },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "lesson_plan_catalog" },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "document_metadata", "id": VALID_UUID },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
            (
                serde_json::json!({
                    "origin": VALID_ORIGIN,
                    "operation": { "kind": "document_content", "id": VALID_UUID },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }),
                true,
            ),
        ];

        for (val, expected_ok) in cases {
            assert!(val.is_object());
            assert!(validate_value_bounds(&val).is_ok());
            let parsed = BackendIpcRequestDto::deserialize(&val);
            assert_eq!(parsed.is_ok(), expected_ok, "failed on: {val:?}");
        }
    }

    #[test]
    fn test_lesson_plan_subgraph_ipc_accepted() {
        let cases = vec![
            // All optional omitted
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": {
                    "kind": "lesson_plan_subgraph",
                    "id": VALID_UUID
                },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // Optional explicit nulls
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": {
                    "kind": "lesson_plan_subgraph",
                    "id": VALID_UUID,
                    "max_nodes": null,
                    "max_edges": null
                },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // Only max_nodes
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": {
                    "kind": "lesson_plan_subgraph",
                    "id": VALID_UUID,
                    "max_nodes": 50
                },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // Only max_edges
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": {
                    "kind": "lesson_plan_subgraph",
                    "id": VALID_UUID,
                    "max_edges": 150
                },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // Both bounds within valid range
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": {
                    "kind": "lesson_plan_subgraph",
                    "id": VALID_UUID,
                    "max_nodes": 500,
                    "max_edges": 2000
                },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
        ];

        for val in cases {
            assert!(val.is_object());
            assert!(validate_value_bounds(&val).is_ok());
            let parsed = BackendIpcRequestDto::deserialize(&val);
            assert!(
                parsed.is_ok(),
                "failed on valid lesson_plan_subgraph: {val:?}"
            );
        }
    }

    #[test]
    fn test_closed_field_sets_rejects_extra_fields() {
        let extra_field_cases = vec![
            // extra top-level field
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" },
                "auth": { "kind": "none" },
                "extra": 123
            }),
            // extra field in health operation
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health", "unexpected": true },
                "auth": { "kind": "none" }
            }),
            // extra field in concept_detail
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_detail", "id": VALID_UUID, "extra": "forbidden" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // extra field in lesson_plan_subgraph
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": VALID_UUID, "extra": "forbidden" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // extra field in auth none
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" },
                "auth": { "kind": "none", "token": "not_allowed" }
            }),
            // extra field in auth bearer
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "me" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN, "extra": 42 }
            }),
            // extra field in auth login
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "login" },
                "auth": { "kind": "login", "username": "user", "password": "password12345", "role": "admin" }
            }),
        ];

        for val in extra_field_cases {
            let res = BackendIpcRequestDto::deserialize(&val);
            assert!(res.is_err(), "expected error for extra fields in: {val:?}");
        }
    }

    #[test]
    fn test_missing_required_fields_rejected() {
        let missing_cases = vec![
            serde_json::json!({
                "operation": { "kind": "health" },
                "auth": { "kind": "none" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "auth": { "kind": "none" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_detail" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "me" },
                "auth": { "kind": "bearer" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "login" },
                "auth": { "kind": "login", "username": "user" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
        ];

        for val in missing_cases {
            let res = BackendIpcRequestDto::deserialize(&val);
            assert!(res.is_err(), "expected error for missing field in: {val:?}");
        }
    }

    #[test]
    fn test_malformed_and_coercion_rejected() {
        let invalid_cases = vec![
            // string where number expected
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_catalog", "limit": "50" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // number where string expected
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_detail", "id": 12345 },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // invalid direction variant
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_neighborhood", "id": VALID_UUID, "direction": "sideways" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // invalid edge type variant
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_neighborhood", "id": VALID_UUID, "edge_types": ["unknown_edge"] },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // invalid operation kind
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "unknown_operation" },
                "auth": { "kind": "none" }
            }),
            // invalid auth kind
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" },
                "auth": { "kind": "basic", "username": "a", "password": "b" }
            }),
            // invalid type for max_nodes
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": VALID_UUID, "max_nodes": "not_a_number" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // invalid type for max_edges
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": VALID_UUID, "max_edges": true },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // invalid type for id (number)
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": 12345 },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
        ];

        for val in invalid_cases {
            let res = BackendIpcRequestDto::deserialize(&val);
            assert!(
                res.is_err(),
                "expected error for malformed payload: {val:?}"
            );
        }
    }

    #[test]
    fn test_oversized_bounds_rejected_before_materializing() {
        let oversized_origin = format!("http://localhost:8000/{}", "a".repeat(2048));
        let val_origin = serde_json::json!({
            "origin": oversized_origin,
            "operation": { "kind": "health" },
            "auth": { "kind": "none" }
        });
        assert!(validate_value_bounds(&val_origin).is_err());

        let oversized_id = format!("{VALID_UUID}extra");
        let val_id = serde_json::json!({
            "origin": VALID_ORIGIN,
            "operation": { "kind": "concept_detail", "id": oversized_id },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        });
        assert!(validate_value_bounds(&val_id).is_err());

        let val_subgraph_id = serde_json::json!({
            "origin": VALID_ORIGIN,
            "operation": { "kind": "lesson_plan_subgraph", "id": oversized_id },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        });
        assert!(validate_value_bounds(&val_subgraph_id).is_err());

        let oversized_cursor = format!("{VALID_CURSOR}extra");
        let val_cursor = serde_json::json!({
            "origin": VALID_ORIGIN,
            "operation": { "kind": "concept_catalog", "cursor": oversized_cursor },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        });
        assert!(validate_value_bounds(&val_cursor).is_err());

        let val_edges = serde_json::json!({
            "origin": VALID_ORIGIN,
            "operation": {
                "kind": "concept_neighborhood",
                "id": VALID_UUID,
                "edge_types": [
                    "prerequisite_of",
                    "implies",
                    "derived_from",
                    "generalizes",
                    "analogous_to",
                    "applied_in",
                    "prerequisite_of"
                ]
            },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        });
        assert!(validate_value_bounds(&val_edges).is_err());
    }

    #[tokio::test]
    async fn test_secret_canaries_never_echoed_in_errors() {
        let client = BackendHttpClient::new().unwrap();
        let canary = "SECRET_CANARY_VALUE_XYZ_987";

        let cases = vec![
            // canary in unknown field
            tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" },
                "auth": { "kind": "none" },
                "canary_field": canary
            })),
            // canary in invalid origin
            tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": format!("https://{canary}@invalid-origin.com"),
                "operation": { "kind": "health" },
                "auth": { "kind": "none" }
            })),
            // canary in invalid credentials
            tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "login" },
                "auth": { "kind": "login", "username": "ab", "password": canary }
            })),
            // raw bytes body
            tauri::ipc::InvokeBody::Raw(canary.as_bytes().to_vec()),
        ];

        for body in cases {
            let err = handle_backend_request(&body, &client).await.unwrap_err();
            assert_eq!(err, BackendIpcError::invalid_request());
            let json_str = serde_json::to_string(&err).unwrap();
            let display_str = err.to_string();
            let debug_str = format!("{err:?}");

            assert!(
                !json_str.contains(canary),
                "JSON string echoed canary: {json_str}"
            );
            assert!(
                !display_str.contains(canary),
                "Display echoed canary: {display_str}"
            );
            assert!(
                !debug_str.contains(canary),
                "Debug echoed canary: {debug_str}"
            );
        }
    }

    #[tokio::test]
    async fn test_operation_auth_pairing_fails_before_network() {
        let client = BackendHttpClient::new().unwrap();

        let mismatched_pairs = vec![
            // health requires none, bearer given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "health" },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }),
            // login requires login auth, none given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "login" },
                "auth": { "kind": "none" }
            }),
            // me requires bearer, none given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "me" },
                "auth": { "kind": "none" }
            }),
            // logout requires bearer, none given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "logout" },
                "auth": { "kind": "none" }
            }),
            // concept_catalog requires bearer, login given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "concept_catalog" },
                "auth": { "kind": "login", "username": "valid_user", "password": "valid_password_123" }
            }),
            // lesson_plan_subgraph requires bearer, none given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": VALID_UUID },
                "auth": { "kind": "none" }
            }),
            // lesson_plan_subgraph requires bearer, login given
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "lesson_plan_subgraph", "id": VALID_UUID },
                "auth": { "kind": "login", "username": "valid_user", "password": "valid_password_123" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "document_metadata", "id": VALID_UUID },
                "auth": { "kind": "none" }
            }),
            serde_json::json!({
                "origin": VALID_ORIGIN,
                "operation": { "kind": "document_content", "id": VALID_UUID },
                "auth": { "kind": "none" }
            }),
        ];

        for val in mismatched_pairs {
            let body = tauri::ipc::InvokeBody::Json(val);
            let res = handle_backend_request(&body, &client).await;
            assert_eq!(
                res.err(),
                Some(BackendIpcError::invalid_request()),
                "mismatched pair did not fail locally with invalid_request"
            );
        }
    }

    #[tokio::test]
    async fn test_typed_requests_reach_only_the_expected_loopback_routes() {
        use std::time::Duration;
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let mut received = Vec::new();
            for response in [
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4\r\nConnection: close\r\n\r\nnull",
                "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n",
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4\r\nConnection: close\r\n\r\nnull",
            ] {
                let (stream, _) = listener.accept().await.unwrap();
                let mut stream = BufReader::new(stream);
                let mut headers = Vec::new();
                loop {
                    let mut line = String::new();
                    assert_ne!(stream.read_line(&mut line).await.unwrap(), 0);
                    if line == "\r\n" {
                        break;
                    }
                    headers.push(line.trim_end_matches("\r\n").to_owned());
                }
                received.push(headers);
                stream.get_mut().write_all(response.as_bytes()).await.unwrap();
            }
            received
        });
        let client = BackendHttpClient::new().unwrap();
        let health = tauri::ipc::InvokeBody::Json(serde_json::json!({
            "origin": origin,
            "operation": { "kind": "health" },
            "auth": { "kind": "none" }
        }));
        let logout = tauri::ipc::InvokeBody::Json(serde_json::json!({
            "origin": origin,
            "operation": { "kind": "logout" },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        }));
        let subgraph = tauri::ipc::InvokeBody::Json(serde_json::json!({
            "origin": origin,
            "operation": {
                "kind": "lesson_plan_subgraph",
                "id": VALID_UUID,
                "max_nodes": 10,
                "max_edges": 20,
            },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        }));
        let (health_result, logout_result, subgraph_result, requests) =
            tokio::time::timeout(Duration::from_secs(5), async {
                let health_result = handle_backend_request(&health, &client).await;
                let logout_result = handle_backend_request(&logout, &client).await;
                let subgraph_result = handle_backend_request(&subgraph, &client).await;
                (
                    health_result,
                    logout_result,
                    subgraph_result,
                    server.await.unwrap(),
                )
            })
            .await
            .expect("loopback requests completed");
        assert_eq!(
            health_result,
            Ok(BackendIpcResponse::Json {
                value: serde_json::Value::Null
            })
        );
        assert_eq!(logout_result, Ok(BackendIpcResponse::NoContent));
        assert_eq!(
            subgraph_result,
            Ok(BackendIpcResponse::Json {
                value: serde_json::Value::Null
            })
        );
        assert_eq!(requests[0][0], "GET /health HTTP/1.1");
        assert_eq!(requests[1][0], "POST /api/v1/auth/logout HTTP/1.1");
        assert_eq!(
            requests[2][0],
            format!(
                "GET /api/v1/lesson-plans/{VALID_UUID}/subgraph?max_nodes=10&max_edges=20 HTTP/1.1"
            )
        );
        assert!(!requests[0]
            .iter()
            .any(|line| line.to_ascii_lowercase().starts_with("authorization:")));
        assert!(
            requests[1]
                .iter()
                .any(|line| line
                    .eq_ignore_ascii_case(&format!("authorization: Bearer {VALID_TOKEN}")))
        );
        let subgraph_auth = requests[2]
            .iter()
            .find(|line| {
                line.split_once(':')
                    .is_some_and(|(name, _)| name.trim().eq_ignore_ascii_case("authorization"))
            })
            .expect("subgraph authorization header present");
        let (_, token_val) = subgraph_auth.split_once(':').unwrap();
        assert_eq!(token_val.trim(), format!("Bearer {VALID_TOKEN}"));
    }

    #[tokio::test]
    async fn test_document_content_ipc_returns_bounded_typed_bytes() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = format!("http://{}", listener.local_addr().unwrap());
        let response_body = b"document\0\xff".to_vec();
        let server_body = response_body.clone();
        let server = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = Vec::new();
            let mut chunk = [0u8; 1024];
            while !request.windows(4).any(|window| window == b"\r\n\r\n") {
                let count = stream.read(&mut chunk).await.unwrap();
                assert_ne!(count, 0, "request ended before headers completed");
                request.extend_from_slice(&chunk[..count]);
            }
            let request_text = std::str::from_utf8(&request).unwrap();
            assert!(request_text.starts_with(&format!(
                "GET /api/v1/documents/{VALID_UUID}/content HTTP/1.1\r\n"
            )));
            assert!(request_text.to_ascii_lowercase().contains(&format!(
                "authorization: bearer {}",
                VALID_TOKEN.to_ascii_lowercase()
            )));

            let response_headers = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                server_body.len()
            );
            stream.write_all(response_headers.as_bytes()).await.unwrap();
            stream.write_all(&server_body).await.unwrap();
        });

        let client = BackendHttpClient::new().unwrap();
        let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
            "origin": origin,
            "operation": { "kind": "document_content", "id": VALID_UUID },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        }));
        let (response, ()) = tokio::time::timeout(Duration::from_secs(5), async {
            let response = handle_backend_request(&body, &client).await;
            server.await.unwrap();
            (response, ())
        })
        .await
        .expect("document content request completed");

        assert_eq!(
            response,
            Ok(BackendIpcResponse::Bytes {
                content_type: "text/plain",
                bytes: response_body,
            })
        );
        assert!(!format!("{response:?}").contains("document"));
    }

    #[tokio::test]
    async fn test_lesson_plan_subgraph_invalid_cases_rejected_before_network() {
        let client = BackendHttpClient::new().unwrap();

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let origin = format!("http://{}", listener.local_addr().unwrap());
        for (id, max_nodes, max_edges) in [
            ("invalid-uuid-format", None, None),
            (VALID_UUID, Some(0), None),
            (VALID_UUID, Some(501), None),
            (VALID_UUID, None, Some(0)),
            (VALID_UUID, None, Some(2001)),
            ("550e8400-e29b-41d4-a716-446655440000-oversized", None, None),
        ] {
            let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": origin,
                "operation": { "kind": "lesson_plan_subgraph", "id": id, "max_nodes": max_nodes, "max_edges": max_edges },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }));
            assert_eq!(
                handle_backend_request(&body, &client).await,
                Err(BackendIpcError::invalid_request())
            );
        }
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }

    #[tokio::test]
    async fn test_document_operations_reject_bad_ids_auth_and_origins_before_network() {
        let client = BackendHttpClient::new().unwrap();
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let local_origin = format!("http://{}", listener.local_addr().unwrap());
        let invalid_ids = [
            "550E8400-E29B-41D4-A716-446655440000",
            "550e8400-e29b-41d4-a716-44665544000g",
            "550e8400e29b41d4a716446655440000",
            "../content",
        ];

        for id in invalid_ids {
            for kind in ["document_metadata", "document_content"] {
                let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
                    "origin": &local_origin,
                    "operation": { "kind": kind, "id": id },
                    "auth": { "kind": "bearer", "token": VALID_TOKEN }
                }));
                assert_eq!(
                    handle_backend_request(&body, &client).await,
                    Err(BackendIpcError::invalid_request())
                );
            }
        }

        for origin in [
            "http://example.test",
            "https://example.test/",
            "https://EXAMPLE.test",
            "ftp://example.test",
        ] {
            let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": origin,
                "operation": { "kind": "document_content", "id": VALID_UUID },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }));
            assert_eq!(
                handle_backend_request(&body, &client).await,
                Err(BackendIpcError::invalid_request())
            );
        }

        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }

    #[test]
    fn test_configured_canonical_https_origins_accepted_at_ipc() {
        for origin in [
            "https://example.test",
            "https://127.0.0.1:8443",
            "https://localhost:8443",
            "https://tailnet-host.ts.net:8443",
            "https://backend.namespace.svc.cluster.local",
        ] {
            let val = serde_json::json!({
                "origin": origin,
                "operation": { "kind": "health" },
                "auth": { "kind": "none" }
            });
            assert!(validate_value_bounds(&val).is_ok());
            assert!(BackendIpcRequestDto::deserialize(&val).is_ok());
            assert_eq!(BackendOrigin::parse(origin).unwrap().as_str(), origin);
        }
    }

    #[tokio::test]
    async fn test_remote_http_and_non_canonical_https_rejected_before_network() {
        let client = BackendHttpClient::new().unwrap();

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();

        let invalid_origins = [
            "http://example.test",
            "http://192.168.1.1:8000",
            "http://remote.tailnet.ts.net:8000",
            "http://127.0.0.2:8000",
            "http://localhost.example.test",
            "https://example.test/",
            "https://example.test:443",
            "https://EXAMPLE.test",
            "https://user:secret@example.test",
            "https://example.test?query=1",
            "https://example.test#section",
            "ftp://example.test",
        ];

        for origin in invalid_origins {
            let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
                "origin": origin,
                "operation": { "kind": "document_content", "id": VALID_UUID },
                "auth": { "kind": "bearer", "token": VALID_TOKEN }
            }));
            assert_eq!(
                handle_backend_request(&body, &client).await,
                Err(BackendIpcError::invalid_request()),
                "origin should have been rejected before network: {origin}"
            );
        }

        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }

    #[tokio::test]
    async fn test_typed_requests_adopt_exact_canonical_https_origin() {
        use std::time::Duration;
        use tokio::io::AsyncReadExt;
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let origin = format!("https://127.0.0.1:{port}");

        let server = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 1024];
            let n = stream.read(&mut buf).await.unwrap();
            // Client must have initiated an exact TLS handshake
            assert!(n >= 5, "expected TLS ClientHello bytes, got {n}");
            assert_eq!(buf[0], 0x16, "expected TLS Handshake record (0x16)");
            assert_eq!(
                buf[1], 0x03,
                "expected TLS record layer version major (0x03)"
            );
            assert_eq!(
                buf[5], 0x01,
                "expected TLS ClientHello handshake type (0x01)"
            );
            // Drop stream without completing handshake to simulate TLS network abort
            drop(stream);
        });

        let client = BackendHttpClient::new().unwrap();
        let body = tauri::ipc::InvokeBody::Json(serde_json::json!({
            "origin": origin,
            "operation": { "kind": "document_content", "id": VALID_UUID },
            "auth": { "kind": "bearer", "token": VALID_TOKEN }
        }));

        let (ipc_result, ()) = tokio::time::timeout(Duration::from_secs(5), async {
            let res = handle_backend_request(&body, &client).await;
            let () = server.await.unwrap();
            (res, ())
        })
        .await
        .expect("https probe completed");

        // Fails closed as sanitized network error without leaking TLS or URL internals
        assert_eq!(ipc_result, Err(BackendIpcError::network()));
        let serialized = serde_json::to_value(&ipc_result.unwrap_err()).unwrap();
        assert_eq!(
            serialized,
            serde_json::json!({ "code": "network", "status": null, "retry_after_seconds": null })
        );
    }

    #[test]
    fn test_failure_metadata_exact_format() {
        let cases = vec![
            (
                BackendIpcError::invalid_request(),
                serde_json::json!({ "code": "invalid_request", "status": null, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::client_unavailable(),
                serde_json::json!({ "code": "client_unavailable", "status": null, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::timeout(),
                serde_json::json!({ "code": "timeout", "status": null, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::network(),
                serde_json::json!({ "code": "network", "status": null, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::protocol(),
                serde_json::json!({ "code": "protocol", "status": null, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::unauthorized(),
                serde_json::json!({ "code": "unauthorized", "status": 401, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::rate_limited(Some(120)),
                serde_json::json!({ "code": "rate_limited", "status": 429, "retry_after_seconds": 120 }),
            ),
            (
                BackendIpcError::rate_limited(None),
                serde_json::json!({ "code": "rate_limited", "status": 429, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::unavailable(),
                serde_json::json!({ "code": "unavailable", "status": 503, "retry_after_seconds": null }),
            ),
            (
                BackendIpcError::http_status(404),
                serde_json::json!({ "code": "http_status", "status": 404, "retry_after_seconds": null }),
            ),
        ];

        for (err, expected_json) in cases {
            let serialized = serde_json::to_value(&err).unwrap();
            assert_eq!(serialized, expected_json);
        }
    }

    #[test]
    fn test_json_null_vs_no_content_serialization() {
        let json_null = BackendIpcResponse::Json {
            value: serde_json::Value::Null,
        };
        assert_eq!(
            serde_json::to_value(&json_null).unwrap(),
            serde_json::json!({ "kind": "json", "value": null })
        );

        let json_val = BackendIpcResponse::Json {
            value: serde_json::json!({ "authenticated": true }),
        };
        assert_eq!(
            serde_json::to_value(&json_val).unwrap(),
            serde_json::json!({ "kind": "json", "value": { "authenticated": true } })
        );

        let no_content = BackendIpcResponse::NoContent;
        assert_eq!(
            serde_json::to_value(&no_content).unwrap(),
            serde_json::json!({ "kind": "no_content" })
        );

        let bytes = BackendIpcResponse::Bytes {
            content_type: "application/pdf",
            bytes: vec![0, 255, 17],
        };
        assert_eq!(
            serde_json::to_value(&bytes).unwrap(),
            serde_json::json!({
                "kind": "bytes",
                "content_type": "application/pdf",
                "bytes": [0, 255, 17]
            })
        );
        assert_eq!(
            format!("{bytes:?}"),
            "Bytes { content_type: \"application/pdf\", length: 3 }"
        );
    }
}

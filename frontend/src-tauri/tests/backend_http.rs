use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::task::JoinHandle;

#[path = "../src/backend_http.rs"]
mod backend_http;
#[path = "../src/backend_operation.rs"]
mod backend_operation;
#[path = "../src/backend_origin.rs"]
mod backend_origin;

use backend_http::{
    is_accepted_json_media_type, BackendHttpAuth, BackendHttpClient, BackendHttpError,
    BackendHttpResponse,
};
use backend_operation::BackendOperation;
use backend_origin::BackendOrigin;

#[derive(Clone, Debug)]
struct RecordedRequest {
    method: String,
    path_and_query: String,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl RecordedRequest {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

enum ServerAction {
    Respond(Vec<u8>),
    StallBody { headers: Vec<u8>, delay: Duration },
}

impl From<Vec<u8>> for ServerAction {
    fn from(v: Vec<u8>) -> Self {
        ServerAction::Respond(v)
    }
}

struct TestServer {
    origin: BackendOrigin,
    requests: Arc<Mutex<Vec<RecordedRequest>>>,
    connections: Arc<AtomicUsize>,
    stall_started: Arc<AtomicBool>,
    server_task: Option<JoinHandle<()>>,
}

impl TestServer {
    async fn start<I, T>(actions: I) -> Self
    where
        I: IntoIterator<Item = T>,
        T: Into<ServerAction>,
    {
        let action_queue: Arc<Mutex<Vec<ServerAction>>> =
            Arc::new(Mutex::new(actions.into_iter().map(Into::into).collect()));
        let requests: Arc<Mutex<Vec<RecordedRequest>>> = Arc::new(Mutex::new(Vec::new()));

        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind loopback socket");
        let local_addr = listener.local_addr().expect("local addr");
        let origin = BackendOrigin::parse(&format!("http://127.0.0.1:{}", local_addr.port()))
            .expect("valid origin");

        let requests_clone = Arc::clone(&requests);
        let actions_clone = Arc::clone(&action_queue);
        let connections = Arc::new(AtomicUsize::new(0));
        let connection_count = Arc::clone(&connections);
        let stall_started = Arc::new(AtomicBool::new(false));
        let stall_written = Arc::clone(&stall_started);

        let server_task = tokio::spawn(async move {
            loop {
                let accept_res =
                    tokio::time::timeout(Duration::from_secs(3), listener.accept()).await;
                let Ok(Ok((mut stream, _))) = accept_res else {
                    break;
                };

                connection_count.fetch_add(1, Ordering::SeqCst);
                let mut buf = Vec::new();
                let mut chunk = [0u8; 4096];
                let mut header_end = None;
                let mut content_length: usize = 0;

                while buf.len() < 65536 {
                    let read_res =
                        tokio::time::timeout(Duration::from_secs(2), stream.read(&mut chunk)).await;
                    let Ok(Ok(n)) = read_res else {
                        break;
                    };
                    if n == 0 {
                        break;
                    }
                    buf.extend_from_slice(&chunk[..n]);

                    if header_end.is_none() {
                        if let Some(pos) = find_subsequence(&buf, b"\r\n\r\n") {
                            header_end = Some(pos);
                            if let Ok(headers_str) = std::str::from_utf8(&buf[..pos]) {
                                for line in headers_str.lines() {
                                    if let Some((k, v)) = line.split_once(':') {
                                        if k.trim().eq_ignore_ascii_case("content-length") {
                                            if let Ok(cl) = v.trim().parse::<usize>() {
                                                content_length = cl.min(65536);
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    if let Some(end) = header_end {
                        let total_expected = end + 4 + content_length;
                        if buf.len() >= total_expected {
                            break;
                        }
                    }
                }

                if let Some(pos) = header_end {
                    let header_part = &buf[..pos];
                    let body_part = if buf.len() > pos + 4 {
                        buf[pos + 4..].to_vec()
                    } else {
                        Vec::new()
                    };

                    if let Ok(header_str) = std::str::from_utf8(header_part) {
                        let mut lines = header_str.lines();
                        if let Some(req_line) = lines.next() {
                            let mut parts = req_line.split_whitespace();
                            let method = parts.next().unwrap_or("").to_string();
                            let path_and_query = parts.next().unwrap_or("").to_string();

                            let mut headers = Vec::new();
                            for line in lines {
                                if let Some((k, v)) = line.split_once(':') {
                                    headers.push((k.trim().to_string(), v.trim().to_string()));
                                }
                            }

                            requests_clone.lock().unwrap().push(RecordedRequest {
                                method,
                                path_and_query,
                                headers,
                                body: body_part,
                            });
                        }
                    }
                }

                let next_action = {
                    let mut q = actions_clone.lock().unwrap();
                    if !q.is_empty() {
                        Some(q.remove(0))
                    } else {
                        None
                    }
                };

                match next_action {
                    Some(ServerAction::Respond(resp_bytes)) => {
                        let _ = stream.write_all(&resp_bytes).await;
                        let _ = stream.flush().await;
                    }
                    Some(ServerAction::StallBody { headers, delay }) => {
                        if stream.write_all(&headers).await.is_ok() {
                            stall_written.store(true, Ordering::SeqCst);
                            tokio::time::sleep(delay).await;
                        }
                    }
                    None => {
                        let fallback =
                            b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                        let _ = stream.write_all(fallback).await;
                        let _ = stream.flush().await;
                    }
                }
            }
        });

        Self {
            origin,
            requests,
            connections,
            stall_started,
            server_task: Some(server_task),
        }
    }

    fn origin(&self) -> &BackendOrigin {
        &self.origin
    }

    fn requests(&self) -> Vec<RecordedRequest> {
        self.requests.lock().unwrap().clone()
    }

    async fn shutdown(mut self) {
        if let Some(task) = self.server_task.take() {
            task.abort();
            let _ = task.await;
        }
    }
}

impl Drop for TestServer {
    fn drop(&mut self) {
        if let Some(task) = self.server_task.take() {
            task.abort();
        }
    }
}

fn find_subsequence(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

fn synthetic_response(status: u16, reason: &str, headers: &[(&str, &str)], body: &[u8]) -> Vec<u8> {
    let mut resp = format!("HTTP/1.1 {status} {reason}\r\n");
    let mut has_cl = false;
    let mut has_ct = false;
    let mut has_conn = false;
    for (k, v) in headers {
        if k.eq_ignore_ascii_case("content-length") {
            has_cl = true;
        }
        if k.eq_ignore_ascii_case("content-type") {
            has_ct = true;
        }
        if k.eq_ignore_ascii_case("connection") {
            has_conn = true;
        }
        resp.push_str(&format!("{k}: {v}\r\n"));
    }
    if !has_cl
        && status != 204
        && !headers
            .iter()
            .any(|(k, _)| k.eq_ignore_ascii_case("transfer-encoding"))
    {
        resp.push_str(&format!("Content-Length: {}\r\n", body.len()));
    }
    if !has_ct && status != 204 && !body.is_empty() {
        resp.push_str("Content-Type: application/json\r\n");
    }
    if !has_conn {
        resp.push_str("Connection: close\r\n");
    }
    resp.push_str("\r\n");
    let mut bytes = resp.into_bytes();
    bytes.extend_from_slice(body);
    bytes
}

const VALID_BEARER: &str = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ1234567";

#[tokio::test]
async fn test_accepted_operations_method_body_headers() {
    let server = TestServer::start(vec![
        synthetic_response(200, "OK", &[], b"{\"status\":\"ok\"}"),
        synthetic_response(200, "OK", &[], b"{\"token\":\"auth_token_value\"}"),
        synthetic_response(200, "OK", &[], b"{\"user_id\":\"1234\"}"),
        synthetic_response(200, "OK", &[], b"{\"logged_out\":true}"),
        synthetic_response(200, "OK", &[], b"{\"items\":[]}"),
    ])
    .await;

    let client = BackendHttpClient::new().unwrap();

    // 1. Health: GET /health, no auth, no body
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"status": "ok"}))
    );

    // 2. Login: POST /api/v1/auth/login, no Authorization header, JSON payload with credentials
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Login,
            BackendHttpAuth::Login {
                username: "alice",
                password: "valid_password_1234",
            },
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"token": "auth_token_value"}))
    );

    // 3. Me: protected GET /api/v1/auth/me, Bearer auth, bodyless
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Me,
            BackendHttpAuth::Bearer(VALID_BEARER),
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"user_id": "1234"}))
    );

    // 4. Logout: protected POST /api/v1/auth/logout, Bearer auth, bodyless
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Logout,
            BackendHttpAuth::Bearer(VALID_BEARER),
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"logged_out": true}))
    );

    // 5. ConceptCatalog: protected GET with query params, Bearer auth, bodyless
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::ConceptCatalog {
                limit: Some(10),
                cursor: None,
            },
            BackendHttpAuth::Bearer(VALID_BEARER),
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"items": []}))
    );

    let reqs = server.requests();
    assert_eq!(reqs.len(), 5);

    // Verify Health receipt
    assert_eq!(reqs[0].method, "GET");
    assert_eq!(reqs[0].path_and_query, "/health");
    assert!(reqs[0].header("authorization").is_none());
    assert!(reqs[0].body.is_empty());

    // Verify Login receipt
    assert_eq!(reqs[1].method, "POST");
    assert_eq!(reqs[1].path_and_query, "/api/v1/auth/login");
    assert!(reqs[1].header("authorization").is_none());
    assert_eq!(reqs[1].header("content-type"), Some("application/json"));
    let login_body: serde_json::Value = serde_json::from_slice(&reqs[1].body).unwrap();
    assert_eq!(login_body["username"], "alice");
    assert_eq!(login_body["password"], "valid_password_1234");

    // Verify Me receipt
    let expected_auth = format!("Bearer {VALID_BEARER}");
    assert_eq!(reqs[2].method, "GET");
    assert_eq!(reqs[2].path_and_query, "/api/v1/auth/me");
    assert_eq!(
        reqs[2].header("authorization"),
        Some(expected_auth.as_str())
    );
    assert!(reqs[2].body.is_empty());

    // Verify Logout receipt
    assert_eq!(reqs[3].method, "POST");
    assert_eq!(reqs[3].path_and_query, "/api/v1/auth/logout");
    assert_eq!(
        reqs[3].header("authorization"),
        Some(expected_auth.as_str())
    );
    assert!(reqs[3].body.is_empty());

    // Verify ConceptCatalog receipt
    assert_eq!(reqs[4].method, "GET");
    assert_eq!(reqs[4].path_and_query, "/api/v1/graph/concepts?limit=10");
    assert_eq!(
        reqs[4].header("authorization"),
        Some(expected_auth.as_str())
    );
    assert!(reqs[4].body.is_empty());

    server.shutdown().await;
}

#[tokio::test]
async fn test_invalid_combinations_never_connect() {
    let server = TestServer::start(Vec::<Vec<u8>>::new()).await;
    let client = BackendHttpClient::new().unwrap();

    let invalid_calls = [
        // Health rejects Bearer or Login
        (
            BackendOperation::Health,
            BackendHttpAuth::Bearer(VALID_BEARER),
        ),
        (
            BackendOperation::Health,
            BackendHttpAuth::Login {
                username: "alice",
                password: "valid_password_1234",
            },
        ),
        // Login rejects None or Bearer
        (BackendOperation::Login, BackendHttpAuth::None),
        (
            BackendOperation::Login,
            BackendHttpAuth::Bearer(VALID_BEARER),
        ),
        // Login rejects malformed username (< 3 chars or forbidden chars)
        (
            BackendOperation::Login,
            BackendHttpAuth::Login {
                username: "al",
                password: "valid_password_1234",
            },
        ),
        (
            BackendOperation::Login,
            BackendHttpAuth::Login {
                username: "alice@domain",
                password: "valid_password_1234",
            },
        ),
        // Login rejects malformed password (< 12 chars)
        (
            BackendOperation::Login,
            BackendHttpAuth::Login {
                username: "alice",
                password: "short",
            },
        ),
        // Protected GET/Logout rejects None or malformed Bearer (< 43 chars)
        (BackendOperation::Me, BackendHttpAuth::None),
        (BackendOperation::Me, BackendHttpAuth::Bearer("short_token")),
        (BackendOperation::Logout, BackendHttpAuth::None),
        (
            BackendOperation::Logout,
            BackendHttpAuth::Bearer("short_token"),
        ),
        // Operation with out-of-range parameter (limit > 500)
        (
            BackendOperation::ConceptCatalog {
                limit: Some(501),
                cursor: None,
            },
            BackendHttpAuth::Bearer(VALID_BEARER),
        ),
    ];

    for (op, auth) in invalid_calls {
        let res = client.execute(server.origin(), &op, auth).await;
        assert_eq!(res, Err(BackendHttpError::InvalidRequest));
    }

    assert_eq!(server.connections.load(Ordering::SeqCst), 0);

    server.shutdown().await;
}

#[tokio::test]
async fn test_redirect_3xx_never_followed() {
    // 3xx response with Location header: client must never follow redirect
    let server = TestServer::start(vec![synthetic_response(
        302,
        "Found",
        &[("Location", "/health"), ("Content-Length", "0")],
        b"",
    )])
    .await;

    let client = BackendHttpClient::new().unwrap();
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;

    assert_eq!(res, Err(BackendHttpError::Protocol));
    // Proven on same listener: exactly 1 request made, no second request followed
    assert_eq!(server.requests().len(), 1);

    server.shutdown().await;
}

#[tokio::test]
async fn test_status_codes_and_retry_after() {
    let server = TestServer::start(vec![
        // Valid Retry-After: 120 seconds
        synthetic_response(429, "Too Many Requests", &[("Retry-After", "120")], b""),
        // Invalid Retry-After (non-numeric)
        synthetic_response(429, "Too Many Requests", &[("Retry-After", "invalid")], b""),
        // Invalid Retry-After (0 is out of 1..=3600 bound)
        synthetic_response(429, "Too Many Requests", &[("Retry-After", "0")], b""),
        // Invalid Retry-After (3601 is out of 1..=3600 bound)
        synthetic_response(429, "Too Many Requests", &[("Retry-After", "3601")], b""),
        // Missing Retry-After
        synthetic_response(429, "Too Many Requests", &[], b""),
        // 401 Unauthorized
        synthetic_response(401, "Unauthorized", &[], b""),
        // 503 Service Unavailable
        synthetic_response(503, "Service Unavailable", &[], b""),
        // Other non-success status: 500 Internal Server Error
        synthetic_response(500, "Internal Server Error", &[], b""),
        // Other non-success status: 404 Not Found
        synthetic_response(404, "Not Found", &[], b""),
    ])
    .await;

    let client = BackendHttpClient::new().unwrap();

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::RateLimited(Some(120))));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::RateLimited(None)));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::RateLimited(None)));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::RateLimited(None)));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::RateLimited(None)));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Unauthorized));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Unavailable));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::HttpStatus(500)));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::HttpStatus(404)));

    server.shutdown().await;
}

#[tokio::test]
async fn test_accepted_json_media_types_and_payloads() {
    let server = TestServer::start(vec![
        // Standard application/json
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/json")],
            b"{\"key\":\"val\"}",
        ),
        // Structured +json media type
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/vnd.saraswati+json")],
            b"{\"active\":true}",
        ),
        // application/json with JSON null
        synthetic_response(200, "OK", &[("Content-Type", "application/json")], b"null"),
        // 204 No Content
        synthetic_response(204, "No Content", &[], b""),
        // application/json with parameters
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/json; charset=utf-8")],
            b"12345",
        ),
    ])
    .await;

    let client = BackendHttpClient::new().unwrap();

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"key": "val"}))
    );

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"active": true}))
    );

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(res, BackendHttpResponse::Json(serde_json::Value::Null));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(res, BackendHttpResponse::NoContent);

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(res, BackendHttpResponse::Json(serde_json::json!(12345)));

    server.shutdown().await;
}

#[tokio::test]
async fn test_document_metadata_and_content_routes_with_bearer_auth() {
    let document_id = "550e8400-e29b-41d4-a716-446655440000";
    let pdf = b"%PDF-1.7\x00\xff";
    let plain = b"binary-safe plain \x00\xff";
    let markdown = b"# Binary-safe markdown \x00";
    let server = TestServer::start(vec![
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/json")],
            br#"{"id":"550e8400-e29b-41d4-a716-446655440000","media_type":"application/pdf"}"#,
        ),
        synthetic_response(200, "OK", &[("Content-Type", "application/pdf")], pdf),
        synthetic_response(200, "OK", &[("Content-Type", "text/plain")], plain),
        synthetic_response(200, "OK", &[("Content-Type", "text/markdown")], markdown),
    ])
    .await;
    let client = BackendHttpClient::new().unwrap();

    assert_eq!(
        client
            .execute(
                server.origin(),
                &BackendOperation::DocumentMetadata { id: document_id },
                BackendHttpAuth::Bearer(VALID_BEARER),
            )
            .await
            .unwrap(),
        BackendHttpResponse::Json(serde_json::json!({
            "id": document_id,
            "media_type": "application/pdf"
        }))
    );

    for (media_type, expected_bytes) in [
        ("application/pdf", pdf.as_slice()),
        ("text/plain", plain.as_slice()),
        ("text/markdown", markdown.as_slice()),
    ] {
        let response = client
            .execute(
                server.origin(),
                &BackendOperation::DocumentContent { id: document_id },
                BackendHttpAuth::Bearer(VALID_BEARER),
            )
            .await
            .unwrap();
        assert_eq!(
            response,
            BackendHttpResponse::Bytes {
                content_type: media_type,
                bytes: expected_bytes.to_vec(),
            }
        );
        let debug = format!("{response:?}");
        assert!(debug.contains("length"));
        assert!(!debug.contains("binary-safe plain"));
        assert!(!debug.contains("Binary-safe markdown"));
    }

    let requests = server.requests();
    assert_eq!(requests.len(), 4);
    assert_eq!(requests[0].method, "GET");
    assert_eq!(
        requests[0].path_and_query,
        format!("/api/v1/documents/{document_id}")
    );
    assert_eq!(
        requests[1].path_and_query,
        format!("/api/v1/documents/{document_id}/content")
    );
    for request in &requests {
        assert_eq!(
            request.header("authorization"),
            Some(format!("Bearer {VALID_BEARER}").as_str())
        );
        assert!(request.body.is_empty());
    }

    server.shutdown().await;
}

#[tokio::test]
async fn test_document_content_rejects_unsupported_media_and_oversized_responses() {
    let mut oversized_chunk = format!("{:x}\r\n", 1_048_577).into_bytes();
    oversized_chunk.resize(oversized_chunk.len() + 1_048_577, b'\xff');
    oversized_chunk.extend_from_slice(b"\r\n0\r\n\r\n");
    let chunked_response = synthetic_response(
        200,
        "OK",
        &[
            ("Content-Type", "application/pdf"),
            ("Transfer-Encoding", "chunked"),
        ],
        &oversized_chunk,
    );
    let server = TestServer::start(vec![
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/octet-stream")],
            b"must not be treated as a document",
        ),
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "text/plain; charset=utf-8")],
            b"accepted media type parameters",
        ),
        synthetic_response(204, "No Content", &[], b""),
        synthetic_response(
            200,
            "OK",
            &[
                ("Content-Type", "application/pdf"),
                ("Content-Length", "1048577"),
            ],
            b"",
        ),
        chunked_response,
    ])
    .await;
    let client = BackendHttpClient::new().unwrap();
    let operation = BackendOperation::DocumentContent {
        id: "550e8400-e29b-41d4-a716-446655440000",
    };

    assert_eq!(
        client
            .execute(
                server.origin(),
                &operation,
                BackendHttpAuth::Bearer(VALID_BEARER),
            )
            .await,
        Err(BackendHttpError::Protocol)
    );
    assert_eq!(
        client
            .execute(
                server.origin(),
                &operation,
                BackendHttpAuth::Bearer(VALID_BEARER),
            )
            .await,
        Ok(BackendHttpResponse::Bytes {
            content_type: "text/plain",
            bytes: b"accepted media type parameters".to_vec(),
        })
    );
    for _ in 0..3 {
        assert_eq!(
            client
                .execute(
                    server.origin(),
                    &operation,
                    BackendHttpAuth::Bearer(VALID_BEARER),
                )
                .await,
            Err(BackendHttpError::Protocol)
        );
    }

    server.shutdown().await;
}

#[tokio::test]
async fn test_document_backend_errors_are_sanitized() {
    let canary = "BACKEND_DOCUMENT_ERROR_CANARY";
    let server = TestServer::start(vec![synthetic_response(
        500,
        "Internal Server Error",
        &[("Content-Type", "text/plain")],
        canary.as_bytes(),
    )])
    .await;
    let client = BackendHttpClient::new().unwrap();

    let error = client
        .execute(
            server.origin(),
            &BackendOperation::DocumentContent {
                id: "550e8400-e29b-41d4-a716-446655440000",
            },
            BackendHttpAuth::Bearer(VALID_BEARER),
        )
        .await
        .unwrap_err();
    assert_eq!(error, BackendHttpError::HttpStatus(500));
    assert!(!error.to_string().contains(canary));
    assert!(!format!("{error:?}").contains(canary));
    assert!(std::error::Error::source(&error).is_none());
    assert!(server.requests()[0].body.is_empty());

    server.shutdown().await;
}

#[tokio::test]
async fn test_malformed_and_media_type_regressions() {
    let server = TestServer::start(vec![
        // Malformed JSON syntax
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/json")],
            b"{ bad json",
        ),
        // Invalid UTF-8 bytes
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application/json")],
            b"\xFF\xFE\xFD",
        ),
        // Media regression 1: text/json must be rejected
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "text/json")],
            b"{\"ok\":true}",
        ),
        // Media regression 2: internal whitespace around slash must be rejected
        synthetic_response(
            200,
            "OK",
            &[("Content-Type", "application / vnd.saraswati+json")],
            b"{\"ok\":true}",
        ),
    ])
    .await;

    let client = BackendHttpClient::new().unwrap();

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    // Direct unit assertions verifying exact WebView parser compliance
    assert!(is_accepted_json_media_type("application/json"));
    assert!(is_accepted_json_media_type(
        "application/vnd.saraswati+json"
    ));
    assert!(is_accepted_json_media_type("application/problem+json"));
    assert!(is_accepted_json_media_type(
        "application/json; charset=utf-8"
    ));
    assert!(is_accepted_json_media_type(
        "application/json ; charset=utf-8"
    ));
    assert!(is_accepted_json_media_type("APPLICATION/JSON"));
    assert!(is_accepted_json_media_type(
        "application/vnd.saraswati+JSON"
    ));
    assert!(is_accepted_json_media_type(" application/json "));
    assert!(is_accepted_json_media_type("\tapplication/json\t"));

    assert!(!is_accepted_json_media_type("text/json"));
    assert!(!is_accepted_json_media_type(
        "application / vnd.saraswati+json"
    ));
    assert!(!is_accepted_json_media_type(
        "application/ vnd.saraswati+json"
    ));
    assert!(!is_accepted_json_media_type(
        "application /vnd.saraswati+json"
    ));
    assert!(!is_accepted_json_media_type(""));
    assert!(!is_accepted_json_media_type("application/"));
    assert!(!is_accepted_json_media_type("/json"));
    assert!(!is_accepted_json_media_type("application/+json"));
    assert!(!is_accepted_json_media_type("text/plain"));
    assert!(!is_accepted_json_media_type("image/png"));
    assert!(!is_accepted_json_media_type("application/json/extra"));

    server.shutdown().await;
}

#[tokio::test]
async fn test_encoding_and_oversized_bodies() {
    // Both are valid JSON: a missing streaming cap must not pass this test.
    fn chunked_json(len: usize) -> Vec<u8> {
        let mut body = format!("{:x}\r\n", len - 1).into_bytes();
        body.push(b'"');
        body.resize(body.len() + len - 2, b'a');
        body.extend_from_slice(b"\r\n1\r\n\"\r\n0\r\n\r\n");
        synthetic_response(
            200,
            "OK",
            &[
                ("Content-Type", "application/json"),
                ("Transfer-Encoding", "chunked"),
            ],
            &body,
        )
    }

    let server = TestServer::start(vec![
        // Non-identity Content-Encoding (gzip)
        synthetic_response(
            200,
            "OK",
            &[
                ("Content-Type", "application/json"),
                ("Content-Encoding", "gzip"),
            ],
            b"{}",
        ),
        // Permitted identity Content-Encoding
        synthetic_response(
            200,
            "OK",
            &[
                ("Content-Type", "application/json"),
                ("Content-Encoding", "identity"),
            ],
            b"{\"ok\":true}",
        ),
        // Declared Content-Length exceeding 1 MiB before read (1048577)
        synthetic_response(
            200,
            "OK",
            &[
                ("Content-Type", "application/json"),
                ("Content-Length", "1048577"),
            ],
            b"",
        ),
        chunked_json(1_048_576),
        chunked_json(1_048_577),
    ])
    .await;

    let client = BackendHttpClient::new().unwrap();

    // 1. Non-identity rejected
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    // 2. Identity accepted
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(
        res,
        BackendHttpResponse::Json(serde_json::json!({"ok": true}))
    );

    // 3. Oversized declared rejected before read
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    let exact_limit = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await
        .unwrap();
    assert_eq!(
        match exact_limit {
            BackendHttpResponse::Json(value) => value.as_str().unwrap().len(),
            _ => panic!("expected JSON response"),
        },
        1_048_574
    );

    // One extra byte of otherwise valid JSON must be rejected.
    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;
    assert_eq!(res, Err(BackendHttpError::Protocol));

    server.shutdown().await;
}

#[tokio::test]
async fn test_stalled_body_times_out() {
    let stall_headers = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 500\r\nConnection: close\r\n\r\n{\"data\":".to_vec();

    let server = TestServer::start(vec![ServerAction::StallBody {
        headers: stall_headers,
        delay: Duration::from_secs(2),
    }])
    .await;

    let client = BackendHttpClient::with_timeout_for_test(Duration::from_millis(500)).unwrap();

    let res = client
        .execute(
            server.origin(),
            &BackendOperation::Health,
            BackendHttpAuth::None,
        )
        .await;

    assert_eq!(res, Err(BackendHttpError::Timeout));
    assert!(server.stall_started.load(Ordering::SeqCst));

    server.shutdown().await;
}

#[test]
fn test_errors_are_typed_without_sources() {
    let variants = [
        BackendHttpError::InvalidRequest,
        BackendHttpError::ClientUnavailable,
        BackendHttpError::Timeout,
        BackendHttpError::Network,
        BackendHttpError::Protocol,
        BackendHttpError::Unauthorized,
        BackendHttpError::RateLimited(Some(30)),
        BackendHttpError::RateLimited(None),
        BackendHttpError::Unavailable,
        BackendHttpError::HttpStatus(404),
        BackendHttpError::HttpStatus(500),
    ];

    for err in variants {
        assert!(std::error::Error::source(&err).is_none());
        assert!(!err.to_string().is_empty());
        assert!(!format!("{err:?}").is_empty());
    }
}

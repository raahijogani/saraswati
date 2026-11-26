//! Bounded native HTTP execution layer for backend communication.
//!
//! Enforces defensive transport: HTTP loopback only; HTTPS canonical origins with ordinary TLS,
//! strict auth/operation mapping, no redirects, bounded streaming reads, and safe redacted error types.

use std::time::Duration;

use crate::backend_operation::{BackendMethod, BackendOperation};
use crate::backend_origin::BackendOrigin;

const MAX_RESPONSE_BYTES: usize = 1_048_576; // 1 MiB
const DEFAULT_TIMEOUT: Duration = Duration::from_secs(10);

/// Bounded authentication credentials for backend operations.
///
/// Intentionally does not derive `Debug` or `Serialize` to prevent accidental
/// credential leakage in logs or format strings.
pub(crate) enum BackendHttpAuth<'a> {
    None,
    Login {
        username: &'a str,
        password: &'a str,
    },
    Bearer(&'a str),
}

/// Redacted error variants for backend HTTP execution.
///
/// Exposes only safe typed variants without raw error messages, underlying sources,
/// credentials, or URL context.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum BackendHttpError {
    InvalidRequest,
    ClientUnavailable,
    Timeout,
    Network,
    Protocol,
    Unauthorized,
    RateLimited(Option<u16>),
    Unavailable,
    HttpStatus(u16),
}

/// Successful backend payload. Binary document bytes remain distinct from JSON.
pub(crate) enum BackendHttpResponse {
    Json(serde_json::Value),
    Bytes {
        content_type: &'static str,
        bytes: Vec<u8>,
    },
    NoContent,
}

impl std::fmt::Debug for BackendHttpResponse {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Json(value) => f.debug_tuple("Json").field(value).finish(),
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

impl PartialEq for BackendHttpResponse {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Json(left), Self::Json(right)) => left == right,
            (
                Self::Bytes {
                    content_type: left_type,
                    bytes: left_bytes,
                },
                Self::Bytes {
                    content_type: right_type,
                    bytes: right_bytes,
                },
            ) => left_type == right_type && left_bytes == right_bytes,
            (Self::NoContent, Self::NoContent) => true,
            _ => false,
        }
    }
}

impl Eq for BackendHttpResponse {}

impl std::fmt::Display for BackendHttpError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidRequest => f.write_str("invalid backend request"),
            Self::ClientUnavailable => f.write_str("backend http client unavailable"),
            Self::Timeout => f.write_str("backend request timed out"),
            Self::Network => f.write_str("backend network error"),
            Self::Protocol => f.write_str("backend protocol error"),
            Self::Unauthorized => f.write_str("backend authentication required"),
            Self::RateLimited(Some(secs)) => {
                write!(f, "backend rate limited, retry after {secs} seconds")
            }
            Self::RateLimited(None) => f.write_str("backend rate limited"),
            Self::Unavailable => f.write_str("backend service unavailable"),
            Self::HttpStatus(code) => write!(f, "backend http status {code}"),
        }
    }
}

impl std::error::Error for BackendHttpError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        None
    }
}

/// Reusable bounded HTTP client for backend communication.
pub(crate) struct BackendHttpClient {
    client: reqwest::Client,
}

impl BackendHttpClient {
    /// Creates a new `BackendHttpClient` with standard defensive configuration:
    /// fixed 10s timeout through body, no redirects, no proxies, no compression,
    /// and no retries.
    pub(crate) fn new() -> Result<Self, BackendHttpError> {
        Self::build_client(DEFAULT_TIMEOUT)
    }

    #[cfg(test)]
    #[allow(dead_code)]
    pub(crate) fn with_timeout_for_test(timeout: Duration) -> Result<Self, BackendHttpError> {
        Self::build_client(timeout)
    }

    #[cfg(test)]
    #[allow(dead_code)]
    pub(crate) fn with_root_certificate_for_test(
        cert: reqwest::Certificate,
    ) -> Result<Self, BackendHttpError> {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .retry(reqwest::retry::never())
            .timeout(DEFAULT_TIMEOUT)
            .no_gzip()
            .no_brotli()
            .no_zstd()
            .no_deflate()
            .add_root_certificate(cert)
            .build()
            .map_err(|_| BackendHttpError::ClientUnavailable)?;

        Ok(Self { client })
    }

    #[cfg(test)]
    #[allow(dead_code)]
    pub(crate) fn with_timeout_and_root_cert_for_test(
        timeout: Duration,
        cert: reqwest::Certificate,
    ) -> Result<Self, BackendHttpError> {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .retry(reqwest::retry::never())
            .timeout(timeout)
            .no_gzip()
            .no_brotli()
            .no_zstd()
            .no_deflate()
            .add_root_certificate(cert)
            .build()
            .map_err(|_| BackendHttpError::ClientUnavailable)?;

        Ok(Self { client })
    }

    fn build_client(timeout: Duration) -> Result<Self, BackendHttpError> {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .retry(reqwest::retry::never())
            .timeout(timeout)
            .no_gzip()
            .no_brotli()
            .no_zstd()
            .no_deflate()
            .build()
            .map_err(|_| BackendHttpError::ClientUnavailable)?;

        Ok(Self { client })
    }

    /// Executes an accepted backend operation against a validated origin.
    pub(crate) async fn execute(
        &self,
        origin: &BackendOrigin,
        operation: &BackendOperation<'_>,
        auth: BackendHttpAuth<'_>,
    ) -> Result<BackendHttpResponse, BackendHttpError> {
        // Recompute typed operation route
        let route = operation
            .route()
            .map_err(|_| BackendHttpError::InvalidRequest)?;

        let is_login_op = matches!(operation, BackendOperation::Login);
        let is_document_content = matches!(operation, BackendOperation::DocumentContent { .. });
        let bearer_required = route.bearer_required();

        // Validate auth strictly according to operation policy
        let mut login_payload: Option<Vec<u8>> = None;
        let mut bearer_token: Option<&str> = None;

        match auth {
            BackendHttpAuth::Login { username, password } => {
                if !is_login_op {
                    return Err(BackendHttpError::InvalidRequest);
                }
                if !is_canonical_username(username) || !is_valid_password(password) {
                    return Err(BackendHttpError::InvalidRequest);
                }
                let payload_val = serde_json::json!({
                    "username": username,
                    "password": password,
                });
                let payload_bytes = serde_json::to_vec(&payload_val)
                    .map_err(|_| BackendHttpError::InvalidRequest)?;
                login_payload = Some(payload_bytes);
            }
            BackendHttpAuth::Bearer(token) => {
                if !bearer_required || is_login_op {
                    return Err(BackendHttpError::InvalidRequest);
                }
                if !is_canonical_bearer(token) {
                    return Err(BackendHttpError::InvalidRequest);
                }
                bearer_token = Some(token);
            }
            BackendHttpAuth::None => {
                if is_login_op || bearer_required {
                    return Err(BackendHttpError::InvalidRequest);
                }
            }
        }

        // Validate origin and assemble URL
        let origin_str = origin.as_str();
        let path_and_query = route.path_and_query();
        let full_url_str = format!("{origin_str}{path_and_query}");

        let url =
            reqwest::Url::parse(&full_url_str).map_err(|_| BackendHttpError::InvalidRequest)?;

        // Only send HTTP to already accepted exact loopback origin
        if url.scheme() == "http" {
            match url.host_str() {
                Some("localhost" | "127.0.0.1" | "[::1]") => {}
                _ => return Err(BackendHttpError::InvalidRequest),
            }
        } else if url.scheme() != "https" {
            return Err(BackendHttpError::InvalidRequest);
        }

        // Map GET/POST explicitly
        let mut req = match route.method() {
            BackendMethod::Get => self.client.get(url),
            BackendMethod::Post => self.client.post(url),
        };

        // Attach Authorization header only when Bearer is required
        if let Some(token) = bearer_token {
            let mut auth_val = reqwest::header::HeaderValue::from_str(&format!("Bearer {token}"))
                .map_err(|_| BackendHttpError::InvalidRequest)?;
            auth_val.set_sensitive(true);
            req = req.header(reqwest::header::AUTHORIZATION, auth_val);
        }

        // GET and Logout never send any body
        if route.method() == BackendMethod::Get || matches!(operation, BackendOperation::Logout) {
            // no body sent
        } else if let Some(body) = login_payload {
            req = req
                .header(reqwest::header::CONTENT_TYPE, "application/json")
                .body(body);
        }

        // Send request
        let mut response = req.send().await.map_err(map_reqwest_error)?;

        // 3xx including same-origin -> Protocol, never follow
        let status = response.status();
        if status.is_redirection() {
            return Err(BackendHttpError::Protocol);
        }

        // Error status mapping; drop error bodies immediately without inspection
        if status == reqwest::StatusCode::UNAUTHORIZED {
            return Err(BackendHttpError::Unauthorized);
        }
        if status == reqwest::StatusCode::TOO_MANY_REQUESTS {
            let retry_after = parse_retry_after(response.headers());
            return Err(BackendHttpError::RateLimited(retry_after));
        }
        if status == reqwest::StatusCode::SERVICE_UNAVAILABLE {
            return Err(BackendHttpError::Unavailable);
        }
        if !status.is_success() {
            return Err(BackendHttpError::HttpStatus(status.as_u16()));
        }

        // 204 -> no content without reading body
        if status == reqwest::StatusCode::NO_CONTENT {
            return if is_document_content {
                Err(BackendHttpError::Protocol)
            } else {
                Ok(BackendHttpResponse::NoContent)
            };
        }

        // Validate the operation-specific media type before reading any body.
        let content_type_headers: Vec<_> = response
            .headers()
            .get_all(reqwest::header::CONTENT_TYPE)
            .iter()
            .collect();
        if content_type_headers.len() != 1 {
            return Err(BackendHttpError::Protocol);
        }
        let content_type_str = content_type_headers[0]
            .to_str()
            .map_err(|_| BackendHttpError::Protocol)?;
        let document_content_type = if is_document_content {
            Some(
                accepted_document_content_type(content_type_str)
                    .ok_or(BackendHttpError::Protocol)?,
            )
        } else {
            if !is_accepted_json_media_type(content_type_str) {
                return Err(BackendHttpError::Protocol);
            }
            None
        };

        // Reject non-identity Content-Encoding
        for enc in response
            .headers()
            .get_all(reqwest::header::CONTENT_ENCODING)
        {
            let enc_str = enc.to_str().map_err(|_| BackendHttpError::Protocol)?;
            if !enc_str.trim().eq_ignore_ascii_case("identity") {
                return Err(BackendHttpError::Protocol);
            }
        }

        // Reject declared Content-Length > 1,048,576 before reading
        for cl in response.headers().get_all(reqwest::header::CONTENT_LENGTH) {
            let cl_str = cl.to_str().map_err(|_| BackendHttpError::Protocol)?;
            let cl_num = cl_str
                .trim()
                .parse::<u64>()
                .map_err(|_| BackendHttpError::Protocol)?;
            if cl_num > MAX_RESPONSE_BYTES as u64 {
                return Err(BackendHttpError::Protocol);
            }
        }

        // Stream chunk() only, checking remaining size before appending
        let mut body = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(map_reqwest_error)? {
            let remaining = MAX_RESPONSE_BYTES
                .checked_sub(body.len())
                .ok_or(BackendHttpError::Protocol)?;
            if chunk.len() > remaining {
                return Err(BackendHttpError::Protocol);
            }
            body.extend_from_slice(&chunk);
        }

        if let Some(content_type) = document_content_type {
            return Ok(BackendHttpResponse::Bytes {
                content_type,
                bytes: body,
            });
        }

        // Parse from exact bounded bytes with serde_json::from_slice (keep recursion bound)
        let value: serde_json::Value =
            serde_json::from_slice(&body).map_err(|_| BackendHttpError::Protocol)?;

        Ok(BackendHttpResponse::Json(value))
    }
}

fn map_reqwest_error(err: reqwest::Error) -> BackendHttpError {
    if err.is_timeout() {
        BackendHttpError::Timeout
    } else if err.is_redirect() {
        BackendHttpError::Protocol
    } else {
        BackendHttpError::Network
    }
}

fn is_canonical_username(username: &str) -> bool {
    let bytes = username.as_bytes();
    if bytes.len() < 3 || bytes.len() > 64 {
        return false;
    }
    if !matches!(bytes[0], b'a'..=b'z' | b'0'..=b'9') {
        return false;
    }
    bytes[1..]
        .iter()
        .all(|&b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-'))
}

fn is_valid_password(password: &str) -> bool {
    if password.len() > 1024 {
        return false;
    }
    let char_count = password.chars().count();
    if !(12..=128).contains(&char_count) {
        return false;
    }
    if password.contains('\0') {
        return false;
    }
    true
}

fn is_canonical_bearer(token: &str) -> bool {
    let bytes = token.as_bytes();
    if !(43..=128).contains(&bytes.len()) {
        return false;
    }
    bytes
        .iter()
        .all(|&b| matches!(b, b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'-'))
}

fn is_http_tchar(b: u8) -> bool {
    matches!(
        b,
        b'a'..=b'z'
            | b'A'..=b'Z'
            | b'0'..=b'9'
            | b'!'
            | b'#'
            | b'$'
            | b'%'
            | b'&'
            | b'\''
            | b'*'
            | b'+'
            | b'-'
            | b'.'
            | b'^'
            | b'_'
            | b'`'
            | b'|'
            | b'~'
    )
}

fn is_http_token(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(is_http_tchar)
}

pub(crate) fn is_accepted_json_media_type(header_val: &str) -> bool {
    let raw = header_val.split_once(';').map_or(header_val, |(m, _)| m);
    let media_type = raw.trim_matches([' ', '\t']);
    if media_type.eq_ignore_ascii_case("application/json") {
        return true;
    }
    let Some((type_part, subtype_part)) = media_type.split_once('/') else {
        return false;
    };
    if !is_http_token(type_part) {
        return false;
    }
    let Some(prefix) = subtype_part.len().checked_sub(5).and_then(|idx| {
        let suffix = subtype_part.get(idx..)?;
        if suffix.eq_ignore_ascii_case("+json") {
            subtype_part.get(..idx)
        } else {
            None
        }
    }) else {
        return false;
    };
    is_http_token(prefix)
}

fn accepted_document_content_type(header_val: &str) -> Option<&'static str> {
    let media_type = header_val
        .split(';')
        .next()
        .unwrap_or_default()
        .trim_matches([' ', '\t']);
    [
        ("application/pdf", "application/pdf"),
        ("text/plain", "text/plain"),
        ("text/markdown", "text/markdown"),
    ]
    .into_iter()
    .find_map(|(accepted, canonical)| {
        media_type
            .eq_ignore_ascii_case(accepted)
            .then_some(canonical)
    })
}

fn parse_retry_after(headers: &reqwest::header::HeaderMap) -> Option<u16> {
    let mut iter = headers.get_all(reqwest::header::RETRY_AFTER).iter();
    let first = iter.next()?;
    if iter.next().is_some() {
        return None;
    }
    let s = first.to_str().ok()?;
    if s.is_empty() || s.len() > 4 {
        return None;
    }
    if !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let parsed = s.parse::<u16>().ok()?;
    if (1..=3600).contains(&parsed) {
        Some(parsed)
    } else {
        None
    }
}

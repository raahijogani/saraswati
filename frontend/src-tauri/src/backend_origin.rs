//! Validate exact canonical origins supplied by the desktop frontend.
//!
//! This checks syntax and the loopback HTTP policy, not DNS, reachability,
//! certificate validity, or whether a host belongs to a tailnet.

use url::{Origin, Url};

const MAX_ORIGIN_BYTES: usize = 2048;

pub(crate) struct BackendOrigin(String);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct InvalidBackendOrigin;

impl std::fmt::Display for InvalidBackendOrigin {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("invalid backend origin")
    }
}

impl std::error::Error for InvalidBackendOrigin {}

impl BackendOrigin {
    pub(crate) fn parse(value: &str) -> Result<Self, InvalidBackendOrigin> {
        if value.is_empty()
            || value.len() > MAX_ORIGIN_BYTES
            || value
                .bytes()
                .any(|b| !b.is_ascii_graphic() || matches!(b, b'\\' | b'?' | b'#' | b'@' | b'%'))
        {
            return Err(InvalidBackendOrigin);
        }

        let parsed = Url::parse(value).map_err(|_| InvalidBackendOrigin)?;
        match (parsed.scheme(), parsed.host_str()) {
            ("http", Some("localhost" | "127.0.0.1" | "[::1]")) | ("https", Some(_)) => {}
            _ => return Err(InvalidBackendOrigin),
        }

        let origin = parsed.origin();
        if !matches!(origin, Origin::Tuple(..)) || origin.ascii_serialization() != value {
            return Err(InvalidBackendOrigin);
        }

        Ok(Self(value.to_owned()))
    }

    pub(crate) fn as_str(&self) -> &str {
        &self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_canonical_serialization_without_rewriting() {
        for value in [
            "http://localhost",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://[::1]:8000",
            "https://example.test",
            "https://backend.example.test:8443",
            "https://backend.namespace.svc.cluster.local",
            "https://[2001:db8::1]:8443",
            "https://192.0.2.1",
            "https://xn--bcher-kva.example",
        ] {
            assert_eq!(BackendOrigin::parse(value).unwrap().as_str(), value);
        }
    }

    #[test]
    fn rejects_network_http_and_canonicalization_aliases() {
        for value in [
            "http://example.test",
            "http://192.0.2.1",
            "http://localhost.example.test",
            "http://localhost.",
            "http://127.0.0.2:8000",
            "http://127.1:8000",
            "http://0177.0.0.1:8000",
            "http://2130706433:8000",
            "http://[0:0:0:0:0:0:0:1]:8000",
            "http://[::ffff:7f00:1]:8000",
            "http://LOCALHOST:8000",
            "HTTPS://example.test",
            "https://Example.test",
            "http://localhost:80",
            "https://example.test:443",
            "http://localhost:08000",
            "https://[2001:0db8::1]",
        ] {
            assert!(BackendOrigin::parse(value).is_err(), "{value}");
        }
    }

    #[test]
    fn rejects_non_origin_urls_and_ambiguous_input() {
        for value in [
            "",
            "localhost:8000",
            "//example.test",
            "http://",
            "https:///example.test",
            "https://:8000",
            "https://example.test:",
            "https://example.test:65536",
            "https://example.test/",
            "https://example.test/%2f",
            "https://example%2etest",
            "https://user:secret@example.test",
            "https://@example.test",
            "https://example.test?",
            "https://example.test?foo=bar",
            "https://example.test#",
            "https://example.test#section",
            "ftp://example.test",
            "blob:https://example.test",
            "data:text/plain,hello",
            "file:///etc/hosts",
            "https:\\example.test",
            " https://example.test",
            "https://exam\tple.test",
            "https://example.test\n",
            "https://example.test\0",
            "https://bücher.example",
        ] {
            assert!(BackendOrigin::parse(value).is_err(), "{value:?}");
        }
    }

    #[test]
    fn length_bound_and_redacted_error() {
        let bound = format!("https://{}examplex", "a.".repeat(1016));
        let oversized = format!("{bound}a");
        assert_eq!(bound.len(), MAX_ORIGIN_BYTES);
        assert_eq!(oversized.len(), MAX_ORIGIN_BYTES + 1);
        assert_eq!(BackendOrigin::parse(&bound).unwrap().as_str(), bound);
        assert!(BackendOrigin::parse(&oversized).is_err());

        let error = BackendOrigin::parse("https://credential-canary@example.test")
            .err()
            .unwrap();
        assert_eq!(error.to_string(), "invalid backend origin");
        assert_eq!(format!("{error:?}"), "InvalidBackendOrigin");
        assert!(std::error::Error::source(&error).is_none());
    }
}
